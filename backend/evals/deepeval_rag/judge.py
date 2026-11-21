"""The DeepEval judge, backed by RiskNode's own provider chain (no OpenAI key).

    DEEPEVAL_JUDGE_PROVIDER=deploy        # default; any provider in app/llm/providers.yaml
    DEEPEVAL_JUDGE_MODEL=<model id>       # optional: another model at the same provider, own quota

The judge is a pinned dspy.LM from build_pinned_lm, so the ledger's rate-limit queueing, key
stripping and the trains_on_prompts gate apply exactly as in production: a private dataset can
never reach a public-only provider. On top of that, transient failures back off politely so a
free-tier limit pauses a batch instead of failing it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import random
import re
import time
from collections.abc import Callable

import dspy
from dspy import lm15
from pydantic import BaseModel, ValidationError

import evals.deepeval_rag  # noqa: F401  (telemetry and dotenv switches, before deepeval)
from app.llm import build_pinned_lm, load_config
from app.llm.providers import ChainConfig, ProviderSpec

try:
    from deepeval.models import DeepEvalBaseLLM
except ImportError:  # the offline suite runs without the eval-only dependencies
    class DeepEvalBaseLLM:
        def __init__(self, model=None, *args, **kwargs):
            self.name = model
            self.model = self.load_model()

logger = logging.getLogger(__name__)

DEFAULT_PROVIDER = "deploy"
TRANSIENT = (lm15.RateLimitError, lm15.TimeoutError, lm15.ServerError, lm15.TransportError)
_TRANSIENT_TEXT = re.compile(r"\b(429|500|502|503|504)\b|rate.?limit|quota|overloaded|timed? ?out|unavailable", re.I)
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)
ERROR_CHARS = 200


class JudgeError(RuntimeError):
    pass


def judge_spec(config: ChainConfig, provider: str, model: str | None) -> tuple[ChainConfig, str]:
    """The config and provider name to pin. A model override is a separate ledger entry."""
    spec = config.get(provider)
    if not model or model == spec.model:
        return config, provider
    judge: ProviderSpec = dataclasses.replace(spec, name=f"{provider}-judge", model=model,
                                              priority=max(s.priority for s in config.providers) + 1)
    return dataclasses.replace(config, providers=config.providers + (judge,)), judge.name


def build_judge_lm(data_class: str, provider: str | None = None, model: str | None = None,
                   env=None) -> tuple[dspy.LM, str]:
    env = os.environ if env is None else env
    provider = (provider or env.get("DEEPEVAL_JUDGE_PROVIDER", "")).strip() or DEFAULT_PROVIDER
    model = (model or env.get("DEEPEVAL_JUDGE_MODEL", "")).strip() or None
    config, name = judge_spec(load_config(), provider, model)
    lm = build_pinned_lm(name, data_class, config=config, env=env, temperature=0.0, max_tokens=8000,
                         cache=False, patience_s=600)
    return lm, f"{provider}/{config.get(name).model}"


def outermost_json(text: str) -> str:
    """The JSON object in a reply that may wrap it in a fence or put reasoning before it."""
    fenced = _FENCE.findall(text)
    for candidate in [*fenced, text]:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start != -1 and end > start:
            return candidate[start : end + 1]
    raise JudgeError("the reply contains no JSON object")


def parse_json(text: str, schema: type[BaseModel] | None = None):
    data = json.loads(outermost_json(text))
    return schema.model_validate(data) if schema is not None else data


def is_transient(exc: Exception) -> bool:
    if isinstance(exc, (lm15.AuthError, lm15.InvalidRequestError)):
        return False
    return isinstance(exc, TRANSIENT) or bool(_TRANSIENT_TEXT.search(str(exc)))


def short_error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {' '.join(str(exc).split())[:ERROR_CHARS]}"


class JudgeClient:
    """Text in, text or a validated schema out, with backoff and one JSON repair attempt."""

    def __init__(self, lm: dspy.LM, name: str, *, attempts: int = 5, base_s: float = 5.0, max_s: float = 120.0,
                 sleep: Callable[[float], None] = time.sleep, jitter: Callable[[], float] = random.random):
        self.lm, self.name = lm, name
        self.attempts, self.base_s, self.max_s = attempts, base_s, max_s
        self._sleep, self._jitter = sleep, jitter
        self.calls = 0

    def complete(self, prompt: str) -> str:
        for attempt in range(1, self.attempts + 1):
            try:
                self.calls += 1
                out = self.lm(messages=[{"role": "user", "content": prompt}])[0]
                return out["text"] if isinstance(out, dict) else out
            except Exception as exc:
                if not is_transient(exc) or attempt == self.attempts:
                    raise JudgeError(short_error(exc)) from None
                hint = getattr(exc, "retry_after", None)
                wait = min(self.max_s, float(hint) if hint else self.base_s * 2 ** (attempt - 1))
                wait += self._jitter() * min(5.0, wait / 4)
                logger.warning("judge %s busy (%s); retry %d in %.0fs", self.name, type(exc).__name__, attempt, wait)
                self._sleep(wait)
        raise AssertionError("unreachable")

    def generate(self, prompt: str, schema: type[BaseModel] | None = None):
        text = self.complete(prompt)
        if schema is None:
            return text
        try:
            return parse_json(text, schema)
        except (JudgeError, json.JSONDecodeError, ValidationError) as exc:
            problem = " ".join(str(exc).split())[:600]
            repair = (f"{prompt}\n\nYour previous reply could not be used ({problem}). Reply again with only one "
                      f"JSON object that matches the requested format, and nothing else.")
            try:
                return parse_json(self.complete(repair), schema)
            except (json.JSONDecodeError, ValidationError) as again:
                raise JudgeError(f"invalid JSON from the judge after one repair: {short_error(again)}") from None


class RiskNodeJudge(DeepEvalBaseLLM):
    """A DeepEvalBaseLLM over JudgeClient. Never holds or prints a key."""

    def __init__(self, client: JudgeClient):
        self.client = client
        super().__init__(client.name)

    def load_model(self, *args, **kwargs):
        return self.client

    def generate(self, prompt: str, schema: type[BaseModel] | None = None, **kwargs):
        return self.client.generate(prompt, schema)

    async def a_generate(self, prompt: str, schema: type[BaseModel] | None = None, **kwargs):
        return await asyncio.to_thread(self.client.generate, prompt, schema)

    def get_model_name(self, *args, **kwargs) -> str:
        return self.client.name

    def supports_log_probs(self):
        return False


def make_judge(data_class: str, provider: str | None = None, model: str | None = None) -> RiskNodeJudge:
    lm, name = build_judge_lm(data_class, provider, model)
    return RiskNodeJudge(JudgeClient(lm, name))
