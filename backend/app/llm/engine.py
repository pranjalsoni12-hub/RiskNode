"""DSPy engine that sends one request through the provider chain, cascading on failure.

Implements DSPy 3.4's one-attempt engine contract (complete(Request) -> Response) and is
passed to dspy.LM(engine=...), so adapters, caching, callbacks and dspy.Refine work unchanged.
"""

from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from dspy import lm15
from dspy.clients.engines.base import validate_request

from app.llm.ledger import ProviderLedger
from app.llm.providers import DataClass, ProviderConfigError, ProviderSpec

logger = logging.getLogger(__name__)

# Failures that mean "this provider can't serve right now; try the next one".
# ContextLengthError and UnsupportedModelError subclass InvalidRequestError, which is otherwise
# not caught: a malformed request (400) and a bad key (AuthError, 401) raise instead.
CASCADE_ERRORS = (
    lm15.RateLimitError,
    lm15.TimeoutError,
    lm15.ServerError,
    lm15.TransportError,
    lm15.BillingError,
    lm15.ContextLengthError,
    lm15.UnsupportedModelError,
)

# Seconds a provider is benched after each failure type. Context overflow is about the
# request, not the provider, so it sets no cooldown.
_COOLDOWN_S = (
    (lm15.RateLimitError, 60.0),
    (lm15.BillingError, 3600.0),
    (lm15.UnsupportedModelError, 3600.0),
    (lm15.ServerError, 15.0),
    (lm15.TimeoutError, 5.0),
    (lm15.TransportError, 5.0),
)

_served_by: ContextVar[list[str] | None] = ContextVar("risknode_served_by", default=None)


@contextmanager
def track_served_by():
    """Collect "provider/model" for every LM call made inside the block."""
    calls: list[str] = []
    token = _served_by.set(calls)
    try:
        yield calls
    finally:
        _served_by.reset(token)


@dataclasses.dataclass(frozen=True)
class ChainMember:
    spec: ProviderSpec
    client: Any  # anything with complete(lm15.Request) -> lm15.Response, e.g. lm15.OpenAIChatLM


def _cooldown_for(exc: Exception) -> float:
    for error_type, seconds in _COOLDOWN_S:
        if isinstance(exc, error_type):
            if isinstance(exc, lm15.RateLimitError) and exc.retry_after:
                return float(exc.retry_after)
            return seconds
    return 0.0


CHARS_PER_TOKEN = 4  # the same estimate the pipeline packs context with


def prompt_tokens(request: lm15.Request) -> int:
    """Rough prompt size (4 characters per token) for budget, context and TPM checks."""
    chars = 0
    if isinstance(request.system, str):
        chars += len(request.system)
    elif request.system:
        chars += sum(len(getattr(part, "text", "") or "") for part in request.system)
    chars += sum(len(message.text or "") for message in request.messages)
    return chars // CHARS_PER_TOKEN


class ContextBudgetError(lm15.RateLimitError):
    """The prompt fits no provider that is available now. `fits_tokens` is the largest input
    budget among the providers skipped for size, so the caller can re-pack and retry."""

    def __init__(self, message: str, fits_tokens: int):
        super().__init__(message)
        self.fits_tokens = fits_tokens


class FallbackEngine:
    supports_function_calling = False
    supports_reasoning = False

    def __init__(
        self,
        members: Sequence[ChainMember],
        ledger: ProviderLedger,
        *,
        data_class: DataClass,
        max_queue_wait_s: float,
        cap_headroom: float,
        patience_s: float = 0.0,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not members:
            raise ProviderConfigError(f"No usable providers for {data_class} data")
        for member in members:
            if not member.spec.allows(data_class):
                raise ProviderConfigError(
                    f"{member.spec.name} is not eligible for {data_class} data (trains_on_prompts="
                    f"{member.spec.trains_on_prompts})"
                )
        self.members = tuple(members)
        self.ledger = ledger
        self.data_class = data_class
        self.max_queue_wait_s = max_queue_wait_s
        self.cap_headroom = cap_headroom
        self.patience_s = patience_s  # 0 for interactive calls; background jobs wait out brief outages
        self._sleep = sleep

    @property
    def supports_response_schema(self) -> bool:
        # Any member may serve a call, so native JSON schema is only claimed if all support it.
        return all(member.spec.json_schema for member in self.members)

    def serving_limits(self, max_tokens: int | None = None) -> tuple[int | None, int | None]:
        """Read-only: (prompt budget, output allowance) of the provider that would serve a call now.

        None means unconfigured. If no member is available right now, the smallest limits are
        returned, since packing small is always safe.
        """
        limits = []
        for member in self.members:
            spec = member.spec
            budget = spec.input_budget(max_tokens, self.cap_headroom)
            output = spec.output_tokens(max_tokens) or None
            limits.append((budget, output))
            if self.ledger.skip_reason(spec, self.cap_headroom) is not None:
                continue
            charge = (budget or 0) + (output or 0) if spec.tpm else 0
            if self.ledger.slot_wait(spec, charge, self.cap_headroom) <= self.max_queue_wait_s:
                return budget, output
        budgets = [b for b, _ in limits if b is not None]
        outputs = [o for _, o in limits if o is not None]
        return (min(budgets) if budgets else None, min(outputs) if outputs else None)

    def input_budget(self, max_tokens: int | None = None) -> int | None:
        return self.serving_limits(max_tokens)[0]

    def complete(self, request: lm15.Request) -> lm15.Response:
        """One pass down the chain; with `patience_s`, further passes while providers are only
        briefly unavailable (cooling down after a 429 or 5xx, or waiting for a rate slot)."""
        validate_request(request)
        prompt = prompt_tokens(request)
        deadline = self.ledger.now() + self.patience_s
        while True:
            response, skipped, too_large, transient = self._pass(request, prompt)
            if response is not None:
                return response
            remaining = deadline - self.ledger.now()
            if transient and remaining > 0:
                # Wait for the chain (including a larger provider) rather than fail or re-pack smaller.
                hint = self.ledger.seconds_until_available(m.spec.name for m in self.members) or 10.0
                wait = max(1.0, min(hint, remaining, 60.0))
                logger.info("LLM chain busy (%s); retrying in %.0fs", "; ".join(skipped), wait)
                self._sleep(wait)
                continue
            if too_large:
                raise ContextBudgetError(
                    f"Prompt (~{prompt} tokens) fits no available {self.data_class}-eligible provider: " + "; ".join(skipped),
                    fits_tokens=max(too_large),
                )
            raise lm15.RateLimitError(
                f"No {self.data_class}-eligible LLM provider could serve the request: " + "; ".join(skipped),
                retry_after=self.ledger.seconds_until_available(m.spec.name for m in self.members),
            )

    def _pass(self, request: lm15.Request, prompt: int):
        """Returns (response or None, skip reasons, budgets too small, any transient skip)."""
        skipped: list[str] = []
        too_large: list[int] = []  # budgets of available providers the prompt didn't fit
        transient = False

        for member in self.members:
            spec = member.spec
            if not spec.allows(self.data_class):  # checked at construction; re-checked per call
                raise ProviderConfigError(f"Refusing to send {self.data_class} data to {spec.name}")

            output = spec.output_tokens(request.config.max_tokens)
            budget = spec.input_budget(request.config.max_tokens, self.cap_headroom)
            reason = self.ledger.skip_reason(spec, self.cap_headroom)
            if reason is not None and reason.startswith("cooling down"):
                transient = True
            if reason is None and budget is not None and prompt > budget:
                reason = f"prompt (~{prompt} tokens) exceeds input budget {budget}"
                too_large.append(budget)
            if reason is None:
                charge = prompt + output if spec.tpm else 0
                wait = self.ledger.reserve_slot(spec, self.max_queue_wait_s, tokens=charge, tpm_headroom=self.cap_headroom)
                if wait is None:
                    reason = "rate-limit slot or per-minute token budget too far away"
                    transient = True
            if reason is not None:
                skipped.append(f"{spec.name}: {reason}")
                continue

            if wait > 0:
                self._sleep(wait)
            outgoing = dataclasses.replace(request, model=spec.model)
            config = request.config
            if output and output != config.max_tokens:
                config = dataclasses.replace(config, max_tokens=output)
            if spec.reasoning_effort and config.reasoning is None:
                # Hidden reasoning counts against max_tokens on 3.x Flash and gpt-oss; cap it per provider.
                config = dataclasses.replace(config, reasoning=lm15.Reasoning(effort=spec.reasoning_effort))
            if config is not request.config:
                outgoing = dataclasses.replace(outgoing, config=config)
            try:
                response = member.client.complete(outgoing)
            except CASCADE_ERRORS as exc:
                cooldown = _cooldown_for(exc)
                if cooldown:
                    self.ledger.cool_down(spec.name, cooldown, type(exc).__name__)
                logger.warning("LLM provider %s failed with %s; cascading: %s", spec.name, type(exc).__name__,
                               " ".join(str(exc).split())[:400])
                skipped.append(f"{spec.name}: {type(exc).__name__}")
                transient = True
                continue

            usage = response.usage
            tokens = usage.total_tokens or ((usage.input_tokens or 0) + (usage.output_tokens or 0)) or prompt + output
            self.ledger.record_tokens(spec.name, tokens)
            calls = _served_by.get()
            if calls is not None:
                calls.append(f"{spec.name}/{spec.model}")
            return response, skipped, too_large, transient

        return None, skipped, too_large, transient

    def stream(self, request: lm15.Request):
        return lm15.response_to_events(self.complete(request))

    def close(self) -> None:
        for member in self.members:
            close = getattr(member.client, "close", None)
            if close is not None:
                close()
