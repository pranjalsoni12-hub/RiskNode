"""Phase 3 pipeline: provider-aware packing, quote verification, StrictExtract, GEPA tracking."""

import json
import re

import dspy
import pytest
from dspy import lm15
from qdrant_client import models

from app.llm.budget import Limits
from app.llm.engine import ChainMember, FallbackEngine, prompt_tokens
from app.llm.ledger import ProviderLedger
from app.llm.providers import ProviderSpec
from datasets.build_maud import maud_dir
from datasets.build_question_catalog import build_catalog, gold_answers, load_catalog
from evals.prompt_length import with_length_penalty
from ingestion.classify import analysed, classify
from rag.context import Passage, pack, plan_batches, prompt_overhead, render_questions
from rag.pipeline import MatterContext, RiskPipeline
from rag.quotes import verify_quote
from rag.signatures import ExtractFacts
from rag.strict_extract import check
from retrieval.encoder import Vectors
from retrieval.matter_index import Hit
from tests.fakes import RoutingClient, fake_lm

FEE = "The Company shall pay Parent a termination fee of $10,000,000 if this Agreement is terminated"


def vec(_text=""):
    return Vectors([0.0] * 384, models.SparseVector(indices=[], values=[]))


def make_hits(n=40, parent_chars=5000, child_chars=900):
    """n hits from one long document; hit i's parent is [i*P, (i+1)*P) and its child a slice of it."""
    doc = "".join(f"Section {i}.1 " + (f"{FEE} under Section {i}. " * 60)[: parent_chars - 14] for i in range(n))
    hits = []
    for i in range(n):
        ps, pe = i * parent_chars, (i + 1) * parent_chars
        hits.append(Hit(f"c{i}", "d1", 1.0 / (i + 1), ps, ps + child_chars, doc[ps : ps + child_chars], ps, pe, doc[ps:pe]))
    return doc, hits


def handlers(facts_fn=None, answers_fn=None):
    def facts(prompt):
        pid = re.search(r"\[(P\d+)\]", prompt)
        return {
            "facts": facts_fn(prompt) if facts_fn else [{"statement": "fee", "quote": FEE, "passage_id": pid.group(1) if pid else "P1"}],
            "answers": answers_fn(prompt) if answers_fn else [],
        }

    return {
        "advice": lambda p: {"discussion": "d", "advice": {"extract": "quote verbatim"}},
        "executive_summary": lambda p: {"executive_summary": "Fee terms need review [F1]."},
        "finding": lambda p: {"finding": {"rating": "Amber", "rationale": "r", "fact_ids": ["E1"],
                                          "recommended_action": "a", "clause_found": True}},
        "facts": facts,
    }


@pytest.fixture
def ledger(tmp_path):
    return ProviderLedger(tmp_path / "ledger.db")


def matter(hits):
    return MatterContext(retrieve=lambda q, k: hits[:k], encode=vec, jurisdiction="US")


# --- packing ----------------------------------------------------------------------------

def test_pack_prefers_parents_then_children_and_never_overlaps():
    _, hits = make_hits(4, parent_chars=2000, child_chars=400)
    wide = pack(hits, 10_000)
    assert [p.end - p.start for p in wide] == [2000] * 4
    tight = pack(hits, 700)  # one parent (~500 tokens) fits, then only a child
    assert [p.end - p.start for p in tight] == [2000, 400][: len(tight)] and len(tight) == 2
    dup = pack([hits[0], hits[0]], 10_000)
    assert len(dup) == 1


def test_groq_budget_keeps_every_prompt_under_5000_tokens_and_output_clamped(ledger):
    _, hits = make_hits()
    client = RoutingClient(handlers())
    groq = fake_lm(client, ledger, name="groq", tpm=8000, max_input_tokens=5000, max_output_tokens=2500)
    with dspy.context(lm=groq, adapter=dspy.ChatAdapter()):
        result = RiskPipeline().extract_dimension(matter(hits), "deal_protection")
    extract_requests = [r for r in client.requests if "`facts`" in (r.system or "") or "facts" in str(r.system)]
    assert result.input_budget == 5000 and result.calls >= 2  # 32 deal-protection questions split for the output cap
    assert all(prompt_tokens(r) <= 5000 for r in client.requests)
    assert all(r.config.max_tokens == 2500 for r in client.requests)
    assert extract_requests and result.facts


def test_gemini_budget_packs_wide_parent_context(ledger):
    _, hits = make_hits()
    client = RoutingClient(handlers())
    gemini = fake_lm(client, ledger, name="gemini", trains=True, max_input_tokens=32000, max_output_tokens=8192)
    with dspy.context(lm=gemini, adapter=dspy.ChatAdapter()):
        result = RiskPipeline().extract_dimension(matter(hits), "deal_protection")
    assert result.calls == 1 and result.passages >= 20  # one call, ~24 parents of 1,250 tokens
    assert max(prompt_tokens(r) for r in client.requests) <= 32000


def test_cascade_to_a_smaller_provider_repacks_instead_of_failing(tmp_path):
    ledger = ProviderLedger(tmp_path / "l.db")
    _, hits = make_hits()
    big = RoutingClient(handlers())
    small = RoutingClient(handlers())
    failures = iter([lm15.ServerError("overloaded", status=503)])
    original = big.complete

    def flaky(request):
        exc = next(failures, None)
        if exc:
            raise exc
        return original(request)

    big.complete = flaky
    members = [
        ChainMember(ProviderSpec("big", 1, "https://b", "m-big", "B", True, max_input_tokens=32000, max_output_tokens=8192), big),
        ChainMember(ProviderSpec("small", 2, "https://s", "m-small", "S", True, max_input_tokens=5000, max_output_tokens=2500, tpm=8000), small),
    ]
    engine = FallbackEngine(members, ledger, data_class="public", max_queue_wait_s=300, cap_headroom=0.95, sleep=lambda s: None)
    lm = dspy.LM("risknode/t", engine=engine, temperature=0.0, max_tokens=8000, cache=False, num_retries=0)
    with dspy.context(lm=lm, adapter=dspy.ChatAdapter()):
        result = RiskPipeline().extract_dimension(matter(hits), "representations_and_warranties")
    assert result.input_budget == 5000 and result.facts
    assert small.requests and all(prompt_tokens(r) <= 5000 for r in small.requests)


def test_question_batching_respects_output_and_input_limits():
    questions = [q for q in load_catalog() if q["dimension"] == "material_adverse_change"]
    predictor = dspy.Predict(ExtractFacts)

    def overhead(batch):
        return prompt_overhead(predictor, dimension_brief="MAC", questions=render_questions(batch), passages="")

    groq = plan_batches(questions, Limits(5000, 2500), overhead)
    assert sum(len(b) for b, _ in groq) == len(questions) and all(len(b) <= 21 for b, _ in groq)
    assert all(ctx >= 1000 or len(b) == 1 for b, ctx in groq)
    gemini = plan_batches(questions, Limits(32000, 8000), overhead)
    assert len(gemini) == 1 and gemini[0][1] > 25_000
    assert plan_batches([], Limits(5000, 2500), overhead)[0][0] == []  # indemnification: facts only


# --- quotes and StrictExtract -----------------------------------------------------------

def test_quote_verification_normalises_but_never_invents():
    passage = "Section 7.5  The Company shall pay Parent a “Termination Fee” of\n$10,000,000 — in cash."
    span = verify_quote('the Company shall pay Parent a "Termination Fee" of $10,000,000 - in cash', passage, 1000)
    assert span is not None and passage[span[0] - 1000 : span[1] - 1000].startswith("The Company")
    assert verify_quote("Parent shall pay the Company a reverse termination fee", passage, 0) is None
    assert verify_quote("the Company", passage, 0) is None  # too short to mean anything
    assert verify_quote("The Company shall pay ... in cash", passage, 0) is None


def test_check_maps_wrong_passage_ids_and_validates_answers():
    passages = [Passage("P1", "d", 0, 30, "x" * 30), Passage("P2", "d", 100, 100 + len(FEE), FEE)]
    q_single = {"id": "q1", "multi": False, "options": ["Yes", "No"]}
    q_multi = {"id": "q2", "multi": True, "options": ["A", "B"]}
    pred = {
        "facts": [{"statement": "s", "quote": FEE, "passage_id": "P1"}, {"statement": "s", "quote": "made up clause text here!", "passage_id": "P2"}],
        "answers": [
            {"question_id": "q1", "options": ["yes"]}, {"question_id": "q1", "options": ["No"]},
            {"question_id": "q2", "options": ["A", "B"]}, {"question_id": "q9", "options": []},
        ],
    }
    out = check(pred, passages, [q_single, q_multi])
    assert [(f["start"], f["end"]) for f in out.facts] == [(100, 100 + len(FEE))]
    assert out.answers == [{"question_id": "q1", "options": ["Yes"]}, {"question_id": "q2", "options": ["A", "B"]}]
    assert (out.dropped_facts, out.dropped_answers) == (1, 2) and out.reward == pytest.approx(3 / 6)


def test_strict_extract_drops_what_never_verifies(ledger):
    _, hits = make_hits(3, 2000, 400)
    bad = [{"statement": "x", "quote": "Parent shall pay a reverse termination fee of $1 billion", "passage_id": "P1"}]
    client = RoutingClient(handlers(facts_fn=lambda p: bad + [{"statement": "fee", "quote": FEE, "passage_id": "P1"}]))
    with dspy.context(lm=fake_lm(client, ledger), adapter=dspy.ChatAdapter()):
        result = RiskPipeline().extract_dimension(matter(hits), "indemnification_and_baskets")
    assert [f["quote"] for f in result.facts] == [FEE] and result.dropped_facts == 1
    assert len(client.requests) > 1  # Refine ran after the failed first attempt


def test_unparseable_first_attempt_goes_to_refine_instead_of_failing(ledger):
    _, hits = make_hits(3, 2000, 400)
    replies = iter([{"facts": "[{\"statement\": \"cut off mid-repl"}])  # truncated JSON, then good replies

    def facts(prompt):
        bad = next(replies, None)
        return bad if bad else {"facts": [{"statement": "fee", "quote": FEE, "passage_id": "P1"}], "answers": []}

    h = handlers()
    h["facts"] = facts
    with dspy.context(lm=fake_lm(RoutingClient(h), ledger), adapter=dspy.ChatAdapter()):
        result = RiskPipeline().extract_dimension(matter(hits), "indemnification_and_baskets")
    assert [f["quote"] for f in result.facts] == [FEE]


def test_engine_applies_the_providers_reasoning_effort(ledger):
    client = RoutingClient(handlers())
    lm = fake_lm(client, ledger, reasoning_effort="low")
    with dspy.context(lm=lm, adapter=dspy.ChatAdapter()):
        dspy.Predict(ExtractFacts)(dimension_brief="b", questions="q", passages="[P1]\n" + FEE)
    assert client.requests[0].config.reasoning.effort == "low"


# --- full program and GEPA tracking --------------------------------------------------------

def test_pipeline_prediction_carries_instruction_tokens_for_the_length_penalty(ledger):
    _, hits = make_hits(3, 2000, 400)
    with dspy.context(lm=fake_lm(RoutingClient(handlers()), ledger), adapter=dspy.ChatAdapter()):
        pred = RiskPipeline()(matter(hits), dimensions=["deal_protection", "indemnification_and_baskets"])
    assert pred.instruction_tokens > 0 and pred.executive_summary
    assert [r.finding["fact_ids"] for r in pred.dimensions] == [["E1"], ["E1"]]
    penalized = with_length_penalty(lambda g, p, *a: {"score": 1.0, "feedback": "ok"}, valset_size=20, cap_tokens=4000)
    scored = penalized(None, pred)
    assert 1.0 - 0.5 / 20 <= scored.score < 1.0


# --- catalogue and classifier ------------------------------------------------------------

def test_catalog_and_gold_follow_maud_question_types():
    rows = [
        {"contract": "c", "dimension": "d", "question": "Q1-Answer", "subquestion": "<NONE>", "answer": "Yes", "label": "1"},
        {"contract": "c", "dimension": "d", "question": "Q2-Answer", "subquestion": "A", "answer": "A, B", "label": "1"},
        {"contract": "c", "dimension": "d", "question": "Q2-Answer", "subquestion": "C", "answer": "A, B", "label": "0"},
    ]
    catalog = {q["text"]: q for q in build_catalog(rows)}
    assert catalog["Q1"]["multi"] is False and catalog["Q1"]["options"] == ["Yes"]
    assert catalog["Q2"]["multi"] is True and catalog["Q2"]["options"] == ["A", "C"]
    gold = gold_answers(rows)
    assert gold[("c", catalog["Q1"]["id"])] == {"Yes"} and gold[("c", catalog["Q2"]["id"])] == {"A"}


def test_extraction_f1_scores_options_per_dimension():
    from evals.extraction_f1 import score

    dim_of = {"q1": "mac", "q2": "mac", "q3": "dp"}
    gold = {("c", "q1"): {"Yes"}, ("c", "q2"): {"A", "B"}, ("c", "q3"): {"X"}}
    predicted = {("c", "q1"): {"Yes"}, ("c", "q2"): {"A", "C"}}  # q3 unanswered
    report = score(gold, predicted, dim_of)
    mac = report["per_dimension"]["mac"]
    assert (mac["tp"], mac["fp"], mac["fn"]) == (2, 1, 1) and mac["f1"] == pytest.approx(2 / 3, abs=1e-4)
    assert mac["exact_match"] == 0.5 and report["per_dimension"]["dp"]["f1"] == 0.0
    assert report["macro_f1"] == pytest.approx((2 / 3) / 2, abs=1e-4)


def test_scope_classifier():
    assert classify("x.txt", "AGREEMENT AND PLAN OF MERGER\nby and among ...")[:2] == ("merger_agreement", "in_scope")
    assert classify("x.txt", "PLAN AND AGREEMENT OF MERGER")[1] == "in_scope"
    # The target's existing shareholders' agreement is a diligence document (in scope, not analysed).
    assert classify("x.txt", "SHAREHOLDERS' AGREEMENT\nbetween the shareholders of ...") == (
        "shareholders_agreement", "in_scope", None)
    assert not analysed("shareholders_agreement", "in_scope") and analysed("merger_agreement", "in_scope")
    doc_type, scope, reason = classify("x.txt", "TRANSITION SERVICES AGREEMENT")
    assert scope == "out_of_scope" and "due diligence" in reason
    assert classify("x.txt", "POST-CLOSING INTEGRATION UNDERTAKINGS")[:2] == ("post_closing_document", "out_of_scope")
    recital = "AGREEMENT AND PLAN OF MERGER\nWHEREAS, concurrently, certain holders entered into a Stockholders Agreement"
    assert classify("merger.txt", recital)[1] == "in_scope"  # the earliest title wins
    assert classify("notes.txt", "Board minutes")[:2] == ("unknown", "in_scope")


@pytest.mark.skipif(not maud_dir().exists(), reason="MAUD source data not present")
def test_every_maud_contract_classifies_in_scope():
    for path in sorted((maud_dir() / "contracts").glob("*.txt")):
        text = path.read_text(encoding="utf-8")
        assert classify(path.name, text)[1] == "in_scope", path.name
