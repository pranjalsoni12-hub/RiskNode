"""DeepEval harness: dataset and governance, judge, runner, scoring, aggregation, comparison, Langfuse.

Offline throughout: stub LMs, HashEncoder, in-memory Qdrant and a fake Langfuse client. The few
tests that build DeepEval objects skip unless the eval virtualenv (requirements-eval.txt) is used.
"""

import asyncio
import json
from collections import Counter
from datetime import datetime, timezone
from types import SimpleNamespace

import dspy
import pytest
from dspy import lm15
from pydantic import BaseModel

from app.llm import load_config
from app.llm.ledger import ProviderLedger
from app.llm.providers import ProviderConfigError
from evals.deepeval_rag import langfuse_log
from evals.deepeval_rag.compare_experiments import load_experiments, render_results, render_table
from evals.deepeval_rag.dataset import (CASE_TYPES, Dataset, DatasetError, check_document, check_room, load_cases,
                                        read_jsonl, write_jsonl)
from evals.deepeval_rag.judge import JudgeClient, JudgeError, RiskNodeJudge, build_judge_lm, judge_spec, parse_json
from evals.deepeval_rag.run_deepeval import (CHECKS, LEGAL_STEPS, METRICS, deterministic_checks, evaluated_rows,
                                             has_errors, merge_retry, recheck)
from evals.deepeval_rag.run_inference import RecordingExtract, UnitCache, format_output, run
from evals.deepeval_rag.summarize_and_compare import aggregate, metric_stats, snapshot
from ingestion.tag import DIMENSIONS
from rag.pipeline import RiskPipeline
from tests.fakes import RoutingClient, fake_lm
from tests.test_pipeline import FEE, handlers
from tests.test_retrieval import HashEncoder

SPA = ("SHARE PURCHASE AGREEMENT\n\nbetween the Sellers and the Purchaser.\n\n"
       "Section 8.3 Reverse Termination Fee. " + FEE + " pursuant to Section 9.1(b).\n\n"
       + "Section 8.1 Exclusivity. The Sellers shall not solicit any other offer for the shares. " * 12)
MSA = ("MASTER SERVICES AGREEMENT\n\nbetween Apex Bank Limited and the Service Provider.\n\n"
       + "Clause 14.2 Change of Control. ZEBRAQUARTZ consent of the Bank is required for any transfer. " * 12)


# --- dataset and governance -------------------------------------------------------------------

def test_golden_dataset_covers_every_dimension_side_and_case_type():
    data = load_cases()
    cases = data.cases
    assert 20 <= len(cases) <= 24 and data.data_class == "public"
    assert {(c["dimension"], c["side"]) for c in cases} == {(d, s) for d in DIMENSIONS for s in ("buy", "vendor")}
    assert set(Counter(c["case_type"] for c in cases)) == set(CASE_TYPES)
    assert all(set(c["documents"]) <= set(data.meta["documents"]) for c in cases)
    # Cases that share a pipeline output must expect the same rating.
    ratings = {}
    for c in cases:
        ratings.setdefault((tuple(c["documents"]), c["dimension"], c["side"]), set()).add(c["expected_rating"])
    assert all(len(r) == 1 for r in ratings.values()), ratings
    assert all(c["must_not_cite"] for c in cases if c["case_type"] == "cross_document_trap")


def _dataset_file(tmp_path, documents):
    path = tmp_path / "cases.jsonl"
    write_jsonl(path, [{"_meta": {"data_class": "public", "documents": ["spa.txt"]}},
                       {"id": "c1", "case_type": "core", "dimension": "deal_protection", "side": "buy",
                        "question": "q", "expected_rating": "Red", "expected_answer": "a", "documents": documents}])
    return path


@pytest.mark.parametrize("name", ["gate.jsonl", "gate_core.jsonl", "sealed.jsonl", "frozen-sealed.txt",
                                  "../datasets/frozen/val.txt", "datasets/frozen/gate.jsonl", "notes.docx"])
def test_loader_refuses_frozen_splits_and_paths(tmp_path, name):
    with pytest.raises(DatasetError):
        load_cases(_dataset_file(tmp_path, [name]))


def test_ordinary_names_and_rooms_are_allowed(tmp_path):
    assert check_document("aggregate_terms.pdf") == "aggregate_terms.pdf"  # "gate" inside a word is fine
    assert load_cases(_dataset_file(tmp_path, ["spa.txt"])).cases[0]["documents"] == ["spa.txt"]
    with pytest.raises(DatasetError):
        check_room(tmp_path / "datasets" / "frozen")


def test_jsonl_round_trip_is_atomic(tmp_path):
    rows = [{"id": "a", "text": "INR 15,00,00,000 – fee"}, {"id": "b", "n": [1, None]}]
    path = write_jsonl(tmp_path / "out" / "r.jsonl", rows)
    write_jsonl(path, rows)  # overwrite in place
    assert read_jsonl(path) == rows
    assert [p.name for p in path.parent.iterdir()] == ["r.jsonl"]  # no temp files left behind


# --- judge --------------------------------------------------------------------------------------

class Verdict(BaseModel):
    verdict: str
    reason: str = ""


class StubLM:
    """Replies in order; an exception in the queue is raised instead."""

    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def __call__(self, messages):
        self.prompts.append(messages[0]["content"])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return [reply]


def client(*replies, sleeps=None):
    return JudgeClient(StubLM(*replies), "stub/model", sleep=(sleeps.append if sleeps is not None else lambda s: None),
                       jitter=lambda: 0.0)


def test_judge_parses_fenced_or_prefixed_json_into_the_schema():
    assert parse_json('Thinking first.\n```json\n{"verdict": "yes", "reason": "r"}\n```', Verdict).verdict == "yes"
    assert parse_json('Answer: {"verdict": "no"} done', Verdict) == Verdict(verdict="no")
    assert client({"text": '{"verdict": "idk"}'}).generate("p", Verdict).verdict == "idk"  # dict outputs too


def test_judge_repairs_invalid_json_once_then_gives_up():
    judge = client("not json at all", '{"verdict": "yes"}')
    assert judge.generate("rate this", Verdict).verdict == "yes"
    assert "could not be used" in judge.lm.prompts[1] and judge.lm.prompts[1].startswith("rate this")
    with pytest.raises(JudgeError, match="after one repair"):
        client('{"wrong": 1}', '{"still": "wrong"}').generate("p", Verdict)


def test_judge_backs_off_on_rate_limits_but_not_on_auth_errors():
    sleeps = []
    judge = client(lm15.RateLimitError("429 too many requests", retry_after=7), lm15.ServerError("down", status=503),
                   '{"verdict": "yes"}', sleeps=sleeps)
    assert judge.generate("p", Verdict).verdict == "yes"
    assert sleeps == [7.0, 10.0] and judge.calls == 3  # Retry-After honoured, then exponential

    auth = client(lm15.AuthError("invalid key sk-should-not-matter", status=401))
    with pytest.raises(JudgeError, match="AuthError"):
        auth.complete("p")
    assert auth.calls == 1

    stuck = JudgeClient(StubLM(*[lm15.TimeoutError("timed out")] * 3), "stub/model", attempts=3, sleep=lambda s: None)
    with pytest.raises(JudgeError, match="TimeoutError"):
        stuck.complete("p")


def test_a_private_dataset_never_reaches_a_public_only_judge(tmp_path, monkeypatch):
    monkeypatch.setattr("app.llm.default_ledger", lambda: ProviderLedger(tmp_path / "ledger.db"))
    env = {"DEPLOY_API_KEY": "sk-secret-value\n", "GEMINI_API_KEY": "AQ.secret"}
    for provider in ("deploy", "gemini"):
        with pytest.raises(ProviderConfigError, match="not eligible for private"):
            build_judge_lm("private", provider, env=env)
    lm, name = build_judge_lm("public", None, env=env)  # default provider
    assert name == f"deploy/{load_config().get('deploy').model}" and "secret" not in name
    assert RiskNodeJudge(JudgeClient(lm, name)).get_model_name() == name


def test_a_judge_model_override_gets_its_own_ledger_entry():
    config, name = judge_spec(load_config(), "groq", "qwen/qwen3-32b")
    spec = config.get(name)
    assert name == "groq-judge" and spec.model == "qwen/qwen3-32b" and spec.trains_on_prompts is False
    assert judge_spec(load_config(), "groq", None)[1] == "groq"


def test_deepeval_model_wrapper_returns_schema_instances():
    judge = RiskNodeJudge(client('{"verdict": "yes"}', '{"verdict": "no"}'))
    assert judge.generate("p", schema=Verdict) == Verdict(verdict="yes")
    assert asyncio.run(judge.a_generate("p", schema=Verdict)) == Verdict(verdict="no")
    assert judge.supports_log_probs() is False


# --- inference runner -------------------------------------------------------------------------

def test_recording_extract_keeps_successful_passages_and_delegates():
    class Inner:
        extract = "the predictor"

        def __init__(self):
            self.fail = False

        def __call__(self, **kwargs):
            if self.fail:
                raise RuntimeError("over budget")
            return "out"

    inner = Inner()
    rec = RecordingExtract(inner)
    assert rec(passages=["P1", "P2"]) == "out" and rec.extract == "the predictor"
    inner.fail = True
    with pytest.raises(RuntimeError):
        rec(passages=["P3"])
    assert rec.passages == ["P1", "P2"]


def test_output_is_rating_rationale_and_action():
    assert format_output({"rating": "Red", "rationale": "Why.", "recommended_action": "Do."}) == (
        "Rating: Red\nRationale: Why.\nRecommended action: Do.")


@pytest.fixture
def room(tmp_path):
    (tmp_path / "room").mkdir()
    (tmp_path / "room" / "spa.txt").write_text(SPA)
    (tmp_path / "room" / "msa.txt").write_text(MSA)
    cases = [{"id": f"dp-{side}", "case_type": "core", "dimension": "deal_protection", "side": side,
              "question": "Assess deal protection.", "expected_rating": "Red", "expected_answer": "Red. The fee.",
              "documents": ["spa.txt", "msa.txt"], "must_not_cite": ["Clause 14.2"], "key_figures": [["10,000,000"]]}
             for side in ("buy", "vendor")]
    return tmp_path, Dataset({"data_class": "public", "jurisdiction": "IN"}, cases)


def run_room(tmp_path, dataset, scope, cache_dir, lm_client):
    lm = fake_lm(lm_client, ProviderLedger(tmp_path / "ledger.db"), name="fake", trains=True)
    config = {"version": "t", "scope": scope, "top_k": 8, "model": "fake/m"}
    with dspy.context(lm=lm, adapter=dspy.ChatAdapter()):
        return run(dataset, version="t", scope=scope, top_k=8, model_name="fake/m", room_dir=tmp_path / "room",
                   cache=UnitCache(tmp_path / cache_dir, config), program=RiskPipeline(), encoder=HashEncoder(),
                   count_tokens=None, read_text=lambda name, data: data.decode(), log=lambda line: None)


def test_runner_records_the_exact_passages_and_honours_scope(room):
    tmp_path, dataset = room
    lm_client = RoutingClient(handlers())
    rows, stopped = run_room(tmp_path, dataset, "agreement", "cache-a", lm_client)
    assert stopped is None and [r["id"] for r in rows] == ["dp-buy", "dp-vendor"]
    for r in rows:
        assert r["retrieval_context"] and all(text in SPA for text in r["retrieval_context"])  # verbatim
        assert {s["document"] for s in r["retrieval_sources"]} == {"spa.txt"}
        assert r["actual_output"].startswith("Rating: Amber\n") and r["actual_rating"] == "Amber"
        assert r["config"]["agreement_scope"] == ["spa.txt"] and r["config"]["scope"] == "agreement"
        assert "client: buy-side" in rows[0]["input"] and r["expected_output"].startswith("Rating: Red\n")
    assert rows[0]["retrieval_context"] == rows[1]["retrieval_context"]  # one extraction, two sides

    calls = len(lm_client.requests)
    again, _ = run_room(tmp_path, dataset, "agreement", "cache-a", lm_client)
    assert len(lm_client.requests) == calls and again == rows  # resumed from the unit cache

    wide, _ = run_room(tmp_path, dataset, "all", "cache-b", RoutingClient(handlers()))
    assert {s["document"] for s in wide[0]["retrieval_sources"]} == {"spa.txt", "msa.txt"}
    assert any("ZEBRAQUARTZ" in text for text in wide[0]["retrieval_context"])


def test_unit_cache_refuses_a_reused_version_with_another_config(tmp_path):
    UnitCache(tmp_path, {"version": "v1", "scope": "all", "top_k": 8, "model": "m"}).get_or_run("u", lambda: {"x": 1})
    with pytest.raises(SystemExit, match="new --version"):
        UnitCache(tmp_path, {"version": "v1", "scope": "agreement", "top_k": 8, "model": "m"}).get_or_run("u", dict)


# --- scoring ------------------------------------------------------------------------------------

def result_row(case_id="c1", dimension="deal_protection", side="buy", rating="Red", output=None, sources=("spa.txt",)):
    return {"id": case_id, "case_type": "core", "dimension": dimension, "side": side, "expected_rating": "Red",
            "actual_rating": rating, "actual_output": output or f"Rating: {rating}\nRationale: INR 15 crore fee.",
            "input": "q", "expected_output": "Rating: Red\nA", "retrieval_context": ["t"] * len(sources),
            "retrieval_sources": [{"document": d, "start": 0, "end": 1} for d in sources], "guards": [],
            "must_not_cite": ["Early Termination Charge"], "key_figures": [["15 crore"], ["90 days"]],
            "config": {"version": "v1", "scope": "all", "top_k": 8, "model": "deploy/m", "data_class": "public",
                       "agreement_scope": ["spa.txt"]}}


def test_deterministic_checks():
    checks = deterministic_checks(result_row(sources=("spa.txt", "msa.txt", "spa.txt", "spa.txt")))
    assert checks == {"rating_match": True, "agreement_scope": 0.75, "trap_clean": True, "figures_present": 0.5}
    bled = deterministic_checks(result_row(rating="Green", output="Rating: Green\nThe Early Termination Charge."))
    assert bled["rating_match"] is False and bled["trap_clean"] is False
    no_agreement = result_row()
    no_agreement["config"]["agreement_scope"], no_agreement["must_not_cite"] = [], []
    assert deterministic_checks(no_agreement)["agreement_scope"] is None
    assert deterministic_checks(no_agreement)["trap_clean"] is None


def metric(name, score, reason="because", error=None):
    return SimpleNamespace(name=name, score=score, reason=reason, error=error)


def test_evaluated_rows_map_scores_reasons_and_errors():
    results = [SimpleNamespace(name="c1", metrics_data=[
        metric("Answer Relevancy", 0.9), metric("Faithfulness", None, None, "judge timed out"),
        metric("Contextual Relevancy", 0.5), metric("Legal Correctness [GEval]", 0.7)])]
    [row] = evaluated_rows([result_row()], results, "deploy/m")
    m = row["metrics"]
    assert m["Answer Relevancy"] == {"score": 0.9, "passed": True, "reason": "because", "error": None}
    assert m["Faithfulness"] == {"score": None, "passed": None, "reason": None, "error": "judge timed out"}
    assert m["Contextual Relevancy"]["passed"] is False and m["Legal Correctness"]["passed"] is True  # 0.7 passes
    assert row["judge"] == "deploy/m" and set(row["checks"]) == set(CHECKS)
    [missing] = evaluated_rows([result_row("c2")], results, "deploy/m")
    assert all(v["error"] == "not evaluated" for v in missing["metrics"].values())


def test_retry_errors_replaces_only_the_errored_cases():
    good = scored("a", "deal_protection", "buy", [0.9, 0.8, 0.4, 1.0])
    bad = scored("b", "deal_protection", "vendor", [0.9, 0.8, 0.4, 1.0])
    bad["metrics"]["Faithfulness"] = {"score": None, "passed": None, "reason": None, "error": "timed out"}
    assert not has_errors(good) and has_errors(bad)
    fixed = scored("b", "deal_protection", "vendor", [0.5, 0.5, 0.5, 0.5])
    assert merge_retry([good, bad], [fixed]) == [good, fixed]


def test_recheck_refreshes_trap_phrases_without_touching_judge_scores():
    row = result_row(output="Rating: Red\nThere is no reverse termination fee for the Sellers.")
    row["must_not_cite"] = ["reverse termination fee"]  # too generic: flags a correct "no ... fee"
    graded = scored("c1", "deal_protection", "buy", [0.9, 0.8, 0.4, 1.0])
    graded["checks"] = deterministic_checks(row)
    assert graded["checks"]["trap_clean"] is False
    case = {"id": "c1", "must_not_cite": ["Early Termination Charge"], "key_figures": [["15 crore"]]}
    rows, rescored = recheck([row], [graded], [case])
    assert rows[0]["must_not_cite"] == ["Early Termination Charge"] and rescored[0]["checks"]["trap_clean"] is True
    assert rescored[0]["metrics"] == graded["metrics"]


def test_deepeval_timeouts_are_off_because_the_judge_bounds_its_own_calls():
    import os

    assert os.environ["DEEPEVAL_DISABLE_TIMEOUTS"] == "1" and os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] == "1"


def test_deepeval_objects_use_the_custom_judge_and_fixed_rubric():
    pytest.importorskip("deepeval")
    from evals.deepeval_rag.run_deepeval import build_metrics, to_test_case

    judge = RiskNodeJudge(client())
    metrics = build_metrics(judge)
    assert [m.__name__ for m in metrics] == list(METRICS)
    assert all(m.threshold == 0.7 and m.model is judge for m in metrics)
    assert metrics[-1].evaluation_steps == LEGAL_STEPS
    case = to_test_case(result_row())
    assert case.name == "c1" and case.retrieval_context == ["t"] and case.expected_output.startswith("Rating: Red")


# --- aggregation and comparison -----------------------------------------------------------------

def scored(case_id, dimension, side, scores, rating="Red"):
    row = result_row(case_id, dimension, side, rating)
    return {**{k: row[k] for k in ("id", "case_type", "dimension", "side", "expected_rating", "actual_rating")},
            "config": row["config"], "judge": "deploy/m", "threshold": 0.7,
            "metrics": {m: {"score": s, "passed": None if s is None else s >= 0.7, "reason": "r", "error": None}
                        for m, s in zip(METRICS, scores)},
            "checks": deterministic_checks(row)}


def test_metric_stats_count_errors_as_neither_pass_nor_fail():
    assert metric_stats([0.9, 0.5, None, 0.7]) == {"mean": 0.7, "passed": 2, "failed": 1, "errors": 1,
                                                   "pass_rate": 0.6667}
    assert metric_stats([None]) == {"mean": None, "passed": 0, "failed": 0, "errors": 1, "pass_rate": None}


def test_snapshot_records_config_and_breakdowns():
    rows = [scored("a", "deal_protection", "buy", [0.9, 0.8, 0.4, 1.0]),
            scored("b", "interim_covenants", "vendor", [0.6, None, 0.9, 0.2], rating="Green")]
    snap = snapshot(rows, now=datetime(2026, 11, 21, tzinfo=timezone.utc))
    assert {k: snap[k] for k in ("version", "scope", "top_k", "model", "judge", "cases")} == {
        "version": "v1", "scope": "all", "top_k": 8, "model": "deploy/m", "judge": "deploy/m", "cases": 2}
    assert snap["timestamp"] == "2026-11-21T00:00:00+00:00"
    assert snap["metrics"]["Faithfulness"] == {"mean": 0.8, "passed": 1, "failed": 0, "errors": 1, "pass_rate": 1.0}
    assert snap["checks"]["rating_match"] == {"mean": 0.5, "cases": 2}
    assert snap["by_side"]["vendor"]["metrics"]["Legal Correctness"]["failed"] == 1
    assert aggregate(rows)["metrics"]["Answer Relevancy"]["pass_rate"] == 0.5


def test_comparison_table_lines_up_versions(tmp_path):
    from evals.deepeval_rag.dataset import write_json

    now = datetime(2026, 11, 21, tzinfo=timezone.utc)
    for version, scores in (("v10", [1.0, 1.0, 1.0, 1.0]), ("v2", [0.5, 0.9, None, 0.75]), ("v1", [0.9, 0.8, 0.4, 1.0])):
        row = scored("a", "deal_protection", "buy", scores)
        row["config"] = {**row["config"], "version": version, "scope": "agreement" if version != "v1" else "all"}
        write_json(tmp_path / f"experiment_{version}.json", snapshot([row], now=now))
    exps = load_experiments(tmp_path)
    assert [e["version"] for e in exps] == ["v1", "v2", "v10"]
    table = render_table(exps).splitlines()
    assert table[0] == "| | **v1** | **v2** | **v10** |"
    assert "| Scope | all | agreement | agreement |" in table
    assert "| Contextual Relevancy | 0.400 (0/1 pass, 0%) | n/a (0/0 pass, n/a, 1 err) | 1.000 (1/1 pass, 100%) |" in table
    assert "| No ancillary-contract bleed | 100% (n=1) | 100% (n=1) | 100% (n=1) |" in table
    assert render_results(exps).startswith("# DeepEval RAG results") and "## Method" in render_results(exps)
    assert render_table([]) == "_No experiment snapshots yet._"
    kept = render_results(exps, "# old table\n\n## Findings\n\n- Hand-written.\n")
    assert kept.endswith("\n## Findings\n\n- Hand-written.\n") and "# old table" not in kept


# --- Langfuse -----------------------------------------------------------------------------------

class FakeLangfuse:
    """Records calls and runs the experiment like the SDK does: task, then evaluators, per item."""

    def __init__(self):
        self.datasets, self.items, self.runs, self.flushed = [], [], [], 0

    def create_dataset(self, **kwargs):
        self.datasets.append(kwargs)

    def create_dataset_item(self, **kwargs):
        self.items.append(kwargs)

    def get_dataset(self, name):
        return SimpleNamespace(items=[SimpleNamespace(id=i["id"], dataset_id="ds", metadata=i["metadata"],
                                                      input=i["input"]) for i in self.items])

    def run_experiment(self, *, data, task, evaluators, **kwargs):
        results = []
        for item in data:
            output = task(item=item)
            results.append((item.id, output, [e for ev in evaluators for e in ev(input=item.input, output=output)]))
        self.runs.append({**kwargs, "results": results})
        return SimpleNamespace(dataset_run_url="https://langfuse.example/run")

    def flush(self):
        self.flushed += 1


def test_langfuse_needs_all_three_settings():
    keys = {"LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "sk", "LANGFUSE_BASE_URL": "https://x"}
    assert langfuse_log.configured(keys)
    assert not langfuse_log.configured({**keys, "LANGFUSE_BASE_URL": " "})


def test_publish_syncs_items_and_logs_each_metric_with_its_reason_offline(monkeypatch, capsys):
    for key in langfuse_log.ENV:
        monkeypatch.delenv(key, raising=False)

    def no_network(*args, **kwargs):
        raise AssertionError("the real Langfuse client must not be built in tests")

    monkeypatch.setattr("langfuse.Langfuse", no_network)
    dataset = load_cases()
    first = dataset.cases[0]
    rows = [{**result_row(first["id"]), "id": first["id"]}]
    evaluated = [scored(first["id"], first["dimension"], first["side"], [0.9, None, 0.5, 0.8])]
    fake = FakeLangfuse()
    langfuse_log.publish(dataset, rows, evaluated, client=fake)

    assert fake.datasets[0]["name"] == "risknode-rag-golden-v1"
    assert len(fake.items) == len(dataset.cases)
    assert all(i["id"] == f"risknode-rag-golden-v1-{i['metadata']['case_id']}" for i in fake.items)
    [experiment] = fake.runs
    assert experiment["name"] == "risknode-rag" and experiment["run_name"].startswith("v1 scope=all k=8 20")
    assert langfuse_log.run_name(rows[0]["config"], datetime(2026, 11, 21, 9, 5, tzinfo=timezone.utc)) == (
        "v1 scope=all k=8 2026-11-21 09:05 UTC")
    assert experiment["metadata"]["judge"] == "deploy/m" and experiment["metadata"]["top_k"] == "8"
    [(item, output, evals)] = experiment["results"]  # only the cases this version covered
    assert item.endswith(first["id"]) and output["retrieval_context"] == ["t"]
    by_name = {e.name: e for e in evals}
    assert set(by_name) == {"Answer Relevancy", "Contextual Relevancy", "Legal Correctness", *CHECKS}
    assert by_name["Answer Relevancy"].value == 0.9 and by_name["Answer Relevancy"].comment == "r"
    assert fake.flushed == 1 and "langfuse.example/run" in capsys.readouterr().out


def test_results_are_json_serialisable_for_langfuse():
    row = result_row()
    assert json.loads(json.dumps(row)) == row
