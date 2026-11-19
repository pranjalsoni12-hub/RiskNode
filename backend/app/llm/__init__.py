"""RiskNode LLM access: a privacy-aware provider chain exposed as ordinary dspy.LM objects.

    lm = build_lm("private")            # cascading chain, private-eligible providers only
    lm = build_pinned_lm("gemini")      # one provider, no fallback (GEPA, gate)
    with dspy.context(lm=lm), track_served_by() as served:
        ...
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping

import dspy
from dspy import lm15
from dspy._vendor.lm15.transports import StdlibTransport

from app.llm.engine import ChainMember, FallbackEngine, track_served_by
from app.llm.ledger import ProviderLedger
from app.llm.providers import ChainConfig, DataClass, ProviderConfigError, ProviderSpec, load_config
from app.paths import db_path

__all__ = [
    "ProviderConfigError",
    "build_lm",
    "build_pinned_lm",
    "default_ledger",
    "load_config",
    "track_served_by",
]

logger = logging.getLogger(__name__)

def default_ledger() -> ProviderLedger:
    return ProviderLedger(db_path())


def _members(specs: tuple[ProviderSpec, ...], env: Mapping[str, str], timeout_s: float) -> list[ChainMember]:
    members = []
    for spec in specs:
        key = (env.get(spec.api_key_env) or "").strip()  # a pasted secret often ends in a newline
        if not key:
            logger.warning("%s not set; %s left out of the chain", spec.api_key_env, spec.name)
            continue
        client = lm15.OpenAIChatLM(
            api_key=key,
            base_url=spec.base_url,
            compat=spec.compat,
            transport=StdlibTransport(connect_timeout=10.0, read_timeout=timeout_s),
        )
        members.append(ChainMember(spec=spec, client=client))
    return members


def _lm(engine: FallbackEngine, name: str, temperature: float, max_tokens: int, cache: bool) -> dspy.LM:
    # The engine already cascades; one outer retry covers the case where every provider was
    # briefly unavailable.
    return dspy.LM(
        f"risknode/{name}",
        engine=engine,
        temperature=temperature,
        max_tokens=max_tokens,
        cache=cache,
        num_retries=1,
    )


def build_lm(
    data_class: DataClass = "public",
    *,
    region: str | None = None,
    config: ChainConfig | None = None,
    ledger: ProviderLedger | None = None,
    env: Mapping[str, str] | None = None,
    temperature: float = 0.0,
    max_tokens: int = 4000,
    cache: bool = True,
    patience_s: float = 0.0,
) -> dspy.LM:
    """The cascading chain, restricted to providers allowed for this data class and the
    matter's organisation region (e.g. Gemini's free tier may not serve EEA, UK or CH users)."""
    config = config or load_config()
    specs = config.for_data_class(data_class, region)
    members = _members(specs, os.environ if env is None else env, config.timeout_s)
    if not members:
        raise ProviderConfigError(
            f"No API key set for any {data_class}-eligible provider serving region {region or 'any'}; "
            f"set one of {[s.api_key_env for s in specs]}"
        )
    engine = FallbackEngine(
        members,
        ledger or default_ledger(),
        data_class=data_class,
        max_queue_wait_s=config.max_queue_wait_s,
        cap_headroom=config.cap_headroom,
        patience_s=patience_s,
    )
    return _lm(engine, f"{data_class}-chain", temperature, max_tokens, cache)


def build_pinned_lm(
    provider: str,
    data_class: DataClass = "public",
    *,
    config: ChainConfig | None = None,
    ledger: ProviderLedger | None = None,
    env: Mapping[str, str] | None = None,
    max_queue_wait_s: float = 300.0,
    temperature: float = 0.0,
    max_tokens: int = 4000,
    cache: bool = True,
    patience_s: float = 0.0,
) -> dspy.LM:
    """One provider with no fallback, for GEPA and the gate. Waits for rate-limit slots."""
    config = config or load_config()
    spec = config.get(provider)
    if not spec.allows(data_class):
        raise ProviderConfigError(f"{provider} is not eligible for {data_class} data")
    members = _members((spec,), os.environ if env is None else env, config.timeout_s)
    if not members:
        raise ProviderConfigError(f"{spec.api_key_env} is required for the pinned model {provider}")
    engine = FallbackEngine(
        members,
        ledger or default_ledger(),
        data_class=data_class,
        max_queue_wait_s=max_queue_wait_s,
        cap_headroom=config.cap_headroom,
        patience_s=patience_s,
    )
    return _lm(engine, f"{provider}-pinned", temperature, max_tokens, cache)
