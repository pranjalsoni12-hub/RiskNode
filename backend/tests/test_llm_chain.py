"""Offline tests for the provider chain: no network, fake provider clients, fake clock."""

import dspy
import pytest
from dspy import lm15

from app.llm import build_lm, load_config, track_served_by
from app.llm.engine import ChainMember, FallbackEngine
from app.llm.ledger import ProviderLedger
from app.llm.providers import ProviderConfigError, ProviderSpec

ALL_KEYS = {"DEPLOY_API_KEY": "k", "GEMINI_API_KEY": "k", "MISTRAL_API_KEY": "k", "CEREBRAS_API_KEY": "k", "GROQ_API_KEY": "k"}


class FakeClock:
    def __init__(self):
        self.now = 1_800_000_000.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class FakeClient:
    """Raises the queued exceptions in order, then answers with `text`."""

    def __init__(self, *failures, text="[[ ## answer ## ]]\nParis\n\n[[ ## completed ## ]]"):
        self.failures = list(failures)
        self.text = text
        self.requests = []

    def complete(self, request):
        self.requests.append(request)
        if self.failures:
            raise self.failures.pop(0)
        return lm15.Response(
            id=None,
            model=request.model,
            message=lm15.Message.assistant([lm15.TextPart(self.text)]),
            finish_reason="stop",
            usage=lm15.Usage(input_tokens=10, output_tokens=5, total_tokens=15),
        )


def spec(name, priority, *, trains=None, **kw):
    extra = {"policy_url": "https://example.com/policy", "verified_on": "2026-11-04"} if trains is False else {}
    return ProviderSpec(
        name=name, priority=priority, base_url=f"https://{name}.test/v1", model=f"m-{name}",
        api_key_env=f"{name.upper()}_KEY", trains_on_prompts=trains, **extra, **kw,
    )


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def ledger(tmp_path, clock):
    return ProviderLedger(tmp_path / "ledger.db", clock=clock)


def engine(ledger, clock, *members, data_class="public", max_wait=2.0):
    return FallbackEngine(
        [ChainMember(s, c) for s, c in members], ledger,
        data_class=data_class, max_queue_wait_s=max_wait, cap_headroom=0.95, sleep=clock.sleep,
    )


def request(text="hello", max_tokens=100):
    return lm15.Request(
        model="risknode/test",
        messages=(lm15.Message.user(text),),
        config=lm15.Config(max_tokens=max_tokens),
    )


# --- configuration -------------------------------------------------------------------------

def test_shipped_config_order_throttles_and_privacy():
    config = load_config()
    assert [p.name for p in config.providers] == ["deploy", "gemini", "mistral", "cerebras", "groq"]
    assert config.get("deploy").trains_on_prompts is None  # no DPA yet: public documents only
    assert config.get("mistral").min_interval_s == pytest.approx(1.0)   # 1 request/second
    assert config.get("cerebras").min_interval_s == pytest.approx(12.0)  # 5 requests/minute
    assert [p.name for p in config.for_data_class("private")] == ["mistral", "groq"]


def test_config_rejects_private_eligibility_without_verified_policy(tmp_path):
    path = tmp_path / "providers.yaml"
    path.write_text(
        "providers:\n"
        "  - {name: x, priority: 1, base_url: 'https://x', model: m, api_key_env: X, trains_on_prompts: false}\n"
    )
    with pytest.raises(ProviderConfigError, match="policy_url"):
        load_config(path)


# --- cascading -----------------------------------------------------------------------------

def test_rate_limit_cascades_and_benches_the_provider(ledger, clock):
    first = FakeClient(lm15.RateLimitError("slow down", retry_after=30))
    second = FakeClient()
    chain = engine(ledger, clock, (spec("a", 1), first), (spec("b", 2), second))

    with track_served_by() as served:
        chain.complete(request())
        chain.complete(request())

    assert served == ["b/m-b", "b/m-b"]
    assert len(first.requests) == 1  # benched by the 30s cooldown, so the second call skipped it
    assert second.requests[0].model == "m-b"

    clock.now += 31
    chain.complete(request())
    assert len(first.requests) == 2  # back in rotation after Retry-After


@pytest.mark.parametrize(
    "failure",
    [
        lm15.TimeoutError("timed out"),
        lm15.ServerError("502", status=502),
        lm15.TransportError("connection reset"),
        lm15.BillingError("quota exhausted", status=402),
        lm15.ContextLengthError("too long", status=400),
        lm15.UnsupportedModelError("model retired", status=404),
    ],
)
def test_transient_and_capacity_failures_cascade(ledger, clock, failure):
    second = FakeClient()
    chain = engine(ledger, clock, (spec("a", 1), FakeClient(failure)), (spec("b", 2), second))
    chain.complete(request())
    assert len(second.requests) == 1


@pytest.mark.parametrize("failure", [lm15.AuthError("bad key", status=401), lm15.InvalidRequestError("bad", status=400)])
def test_auth_and_bad_request_raise_without_cascading(ledger, clock, failure):
    second = FakeClient()
    chain = engine(ledger, clock, (spec("a", 1), FakeClient(failure)), (spec("b", 2), second))
    with pytest.raises(type(failure)):
        chain.complete(request())
    assert second.requests == []


def test_exhausted_chain_raises_retryable_error_with_retry_after(ledger, clock):
    chain = engine(
        ledger, clock,
        (spec("a", 1), FakeClient(lm15.RateLimitError("a", retry_after=40))),
        (spec("b", 2), FakeClient(lm15.RateLimitError("b", retry_after=20))),
    )
    with pytest.raises(lm15.RateLimitError) as raised:
        chain.complete(request())
    assert raised.value.retry_after == pytest.approx(20)
    assert "a: RateLimitError" in str(raised.value) and "b: RateLimitError" in str(raised.value)


# --- privacy router ------------------------------------------------------------------------

def test_private_engine_refuses_ineligible_providers(ledger, clock):
    for trains in (None, True):
        with pytest.raises(ProviderConfigError, match="not eligible"):
            engine(ledger, clock, (spec("a", 1, trains=trains), FakeClient()), data_class="private")


def test_private_chain_contains_only_verified_no_training_providers(ledger):
    lm = build_lm("private", env=ALL_KEYS, ledger=ledger)
    assert [m.spec.name for m in lm.engine.members] == ["mistral", "groq"]
    public = build_lm("public", env=ALL_KEYS, ledger=ledger)
    assert [m.spec.name for m in public.engine.members] == ["deploy", "gemini", "mistral", "cerebras", "groq"]


def test_private_exhaustion_waits_instead_of_falling_through(ledger, clock):
    eligible = FakeClient(lm15.RateLimitError("groq busy", retry_after=10))
    chain = engine(ledger, clock, (spec("groq", 1, trains=False), eligible), data_class="private")
    with pytest.raises(lm15.RateLimitError):
        chain.complete(request())


def test_missing_keys_drop_providers_and_no_keys_fails_loudly(ledger):
    lm = build_lm("public", env={"GROQ_API_KEY": "k"}, ledger=ledger)
    assert [m.spec.name for m in lm.engine.members] == ["groq"]
    with pytest.raises(ProviderConfigError):
        build_lm("public", env={}, ledger=ledger)


# --- throttling and caps -------------------------------------------------------------------

def test_shared_spacing_enforces_one_request_per_second(ledger, clock):
    mistral = spec("mistral", 1, min_interval_s=1.0)
    chain = engine(ledger, clock, (mistral, FakeClient()))
    for _ in range(3):
        chain.complete(request())
    assert clock.sleeps == [pytest.approx(1.0), pytest.approx(1.0)]


def test_slow_provider_is_skipped_when_its_slot_is_too_far(ledger, clock):
    cerebras = FakeClient()
    groq = FakeClient()
    chain = engine(ledger, clock, (spec("cerebras", 1, min_interval_s=12.0), cerebras), (spec("groq", 2), groq))
    chain.complete(request())
    chain.complete(request())  # cerebras's next slot is 12s away, beyond max_wait=2s
    assert len(cerebras.requests) == 1 and len(groq.requests) == 1
    assert clock.sleeps == []


def test_rate_limit_state_is_shared_across_ledger_instances(tmp_path, clock):
    db = tmp_path / "shared.db"
    mistral = spec("mistral", 1, min_interval_s=1.0)
    api = engine(ProviderLedger(db, clock=clock), clock, (mistral, FakeClient()))
    worker = engine(ProviderLedger(db, clock=clock), clock, (mistral, FakeClient()))
    api.complete(request())
    worker.complete(request())
    assert clock.sleeps == [pytest.approx(1.0)]


def test_daily_token_cap_and_request_limit_skip_provider(ledger, clock):
    capped = spec("a", 1, daily_token_limit=1000)
    limited = spec("b", 2, daily_request_limit=1)
    last = FakeClient()
    chain = engine(ledger, clock, (capped, FakeClient()), (limited, FakeClient()), (spec("c", 3), last))
    ledger.record_tokens("a", 950)  # 95% of the cap
    chain.complete(request())       # a skipped by cap; b serves and uses its one request
    chain.complete(request())       # b skipped by request limit
    assert len(last.requests) == 1


def test_monthly_token_cap(ledger, clock):
    monthly = spec("a", 1, monthly_token_limit=10_000)
    fallback = FakeClient()
    chain = engine(ledger, clock, (monthly, FakeClient()), (spec("b", 2), fallback))
    ledger.record_tokens("a", 9_600)
    chain.complete(request())
    assert len(fallback.requests) == 1


def test_context_window_precheck_skips_small_models(ledger, clock):
    small = FakeClient()
    large = FakeClient()
    chain = engine(ledger, clock, (spec("small", 1, context_window=200), small), (spec("large", 2), large))
    chain.complete(request("x" * 2000))
    assert small.requests == [] and len(large.requests) == 1


# --- budgets, per-minute tokens and regions --------------------------------------------------

def groq_like(**kw):
    return spec("groq", 1, trains=False, tpm=8000, max_input_tokens=5000, max_output_tokens=2500, **kw)


def test_shipped_budgets_fit_groq_under_its_per_minute_limit():
    groq = load_config().get("groq")
    assert groq.tpm == 8000 and groq.input_budget(4000) == 5000 and groq.output_tokens(4000) == 2500
    assert groq.input_budget(4000) + groq.output_tokens(4000) <= 0.95 * groq.tpm
    assert load_config().get("gemini").input_budget(4000) == 32000


def test_max_tokens_is_clamped_and_charged_with_the_prompt(ledger, clock):
    client = FakeClient()
    chain = engine(ledger, clock, (groq_like(), client), max_wait=120)
    chain.complete(request("x" * 16000, max_tokens=4000))  # ~4,000 prompt tokens
    assert client.requests[0].config.max_tokens == 2500
    import sqlite3
    with sqlite3.connect(ledger.db_path) as conn:
        assert conn.execute("SELECT tokens FROM llm_token_window").fetchall() == [(6500,)]  # prompt + max_tokens


def test_token_bucket_waits_for_the_window_instead_of_a_429(ledger, clock):
    client = FakeClient()
    chain = engine(ledger, clock, (groq_like(), client), max_wait=120)
    chain.complete(request("x" * 16000, max_tokens=2500))  # charges 6,500 of 7,600
    chain.complete(request("x" * 16000, max_tokens=2500))  # must wait for the first to age out
    assert clock.sleeps == [pytest.approx(60.0)]
    assert len(client.requests) == 2


def test_token_bucket_skips_to_the_next_provider_when_the_wait_is_too_long(ledger, clock):
    groq, other = FakeClient(), FakeClient()
    chain = engine(ledger, clock, (groq_like(), groq), (spec("b", 2), other), max_wait=2)
    chain.complete(request("x" * 16000, max_tokens=2500))
    chain.complete(request("x" * 16000, max_tokens=2500))
    assert len(groq.requests) == 1 and len(other.requests) == 1 and clock.sleeps == []


def test_oversized_prompt_cascades_or_raises_budget_error_with_what_fits(ledger, clock):
    big, small = FakeClient(), FakeClient()
    chain = engine(ledger, clock, (groq_like(), small), (spec("big", 2, max_input_tokens=32000), big))
    chain.complete(request("x" * 40000))  # ~10,000 tokens: too big for groq, fine for big
    assert small.requests == [] and len(big.requests) == 1

    only_small = engine(ledger, clock, (groq_like(), FakeClient()))
    from app.llm.engine import ContextBudgetError
    with pytest.raises(ContextBudgetError) as raised:
        only_small.complete(request("x" * 40000, max_tokens=4000))
    assert raised.value.fits_tokens == 5000


def test_input_budget_follows_availability(ledger, clock):
    gemini = spec("gemini", 1, max_input_tokens=32000, max_output_tokens=8192)
    chain = engine(ledger, clock, (gemini, FakeClient()), (spec("groq", 2, tpm=8000, max_input_tokens=5000, max_output_tokens=2500), FakeClient()))
    assert chain.input_budget(4000) == 32000
    ledger.cool_down("gemini", 60, "ServerError")
    assert chain.input_budget(4000) == 5000
    ledger.cool_down("groq", 60, "RateLimitError")
    assert chain.input_budget(4000) == 5000  # nothing available: the smallest budget is safe


def test_patience_waits_out_a_cooldown_instead_of_repacking_smaller(ledger, clock):
    big = FakeClient(lm15.RateLimitError("quota", retry_after=30))
    small = FakeClient()
    members = [ChainMember(spec("big", 1, max_input_tokens=32000), big), ChainMember(groq_like(), small)]
    chain = FallbackEngine(members, ledger, data_class="public", max_queue_wait_s=2, cap_headroom=0.95,
                           patience_s=600, sleep=clock.sleep)
    chain.complete(request("x" * 40000))  # ~10k tokens: only big fits; it 429s, so wait for it
    assert len(big.requests) == 2 and small.requests == [] and sum(clock.sleeps) == pytest.approx(30)


def test_patience_gives_up_at_the_deadline_and_skips_permanent_caps(ledger, clock):
    chain = FallbackEngine([ChainMember(spec("a", 1, daily_request_limit=1), FakeClient())], ledger,
                           data_class="public", max_queue_wait_s=2, cap_headroom=0.95, patience_s=600, sleep=clock.sleep)
    chain.complete(request())
    with pytest.raises(lm15.RateLimitError):
        chain.complete(request())  # daily limit: not transient, so no waiting
    assert clock.sleeps == []
    always_busy = FallbackEngine([ChainMember(spec("b", 1), FakeClient(*[lm15.ServerError("503", status=503)] * 99))],
                                 ledger, data_class="public", max_queue_wait_s=2, cap_headroom=0.95, patience_s=60,
                                 sleep=clock.sleep)
    with pytest.raises(lm15.RateLimitError):
        always_busy.complete(request())
    assert sum(clock.sleeps) <= 60 + 15


def test_region_rule_drops_gemini_for_eea_matters(ledger):
    eea = build_lm("public", region="EEA", env=ALL_KEYS, ledger=ledger)
    assert "gemini" not in [m.spec.name for m in eea.engine.members]
    us = build_lm("public", region="US", env=ALL_KEYS, ledger=ledger)
    assert [m.spec.name for m in us.engine.members][:2] == ["deploy", "gemini"]


def test_budget_helper_reads_the_engine_and_defaults_otherwise(ledger):
    from app.llm.budget import DEFAULT_INPUT_BUDGET, input_budget
    lm = build_lm("private", env={"GROQ_API_KEY": "k"}, ledger=ledger)
    assert input_budget(lm) == 5000
    assert input_budget(dspy.utils.DummyLM([{"answer": "x"}])) == DEFAULT_INPUT_BUDGET


# --- DSPy integration ----------------------------------------------------------------------

def lm_for(chain):
    return dspy.LM("risknode/test-chain", engine=chain, temperature=0.0, max_tokens=200, cache=False, num_retries=0)


def test_dspy_predict_runs_through_the_chain(ledger, clock):
    first = FakeClient(lm15.RateLimitError("busy"))
    second = FakeClient()
    lm = lm_for(engine(ledger, clock, (spec("a", 1), first), (spec("b", 2), second)))

    with dspy.context(lm=lm, adapter=dspy.ChatAdapter()), track_served_by() as served:
        result = dspy.Predict("question -> answer")(question="Capital of France?")

    assert result.answer == "Paris"
    assert served == ["b/m-b"]


def test_refine_style_copy_keeps_the_chain_and_overrides_temperature(ledger, clock):
    client = FakeClient()
    lm = lm_for(engine(ledger, clock, (spec("a", 1), client)))
    hot = lm.copy(rollout_id=1, temperature=1.0)  # what dspy.Refine does on each attempt

    with dspy.context(lm=hot, adapter=dspy.ChatAdapter()):
        dspy.Predict("question -> answer")(question="Capital of France?")

    assert hot.engine is lm.engine
    assert client.requests[-1].config.temperature == 1.0
