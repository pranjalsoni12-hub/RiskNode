"""Provider chain configuration, loaded and validated from providers.yaml."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Literal

import yaml

DataClass = Literal["public", "private"]

DEFAULT_CONFIG_PATH = Path(__file__).with_name("providers.yaml")


class ProviderConfigError(ValueError):
    pass


@dataclasses.dataclass(frozen=True)
class ProviderSpec:
    name: str
    priority: int
    base_url: str
    model: str
    api_key_env: str
    trains_on_prompts: bool | None  # None means the provider's policy is unverified
    json_schema: bool = False
    compat: str | None = None
    daily_token_limit: int | None = None
    monthly_token_limit: int | None = None
    daily_request_limit: int | None = None
    min_interval_s: float = 0.0
    context_window: int | None = None
    max_input_tokens: int | None = None   # prompt budget; the pipeline packs context to fit it
    max_output_tokens: int | None = None  # each call's max_tokens is clamped to this
    tpm: int | None = None                # tokens per minute, charged as prompt + max_tokens
    excluded_regions: frozenset[str] = frozenset()  # organisation regions this provider may not serve
    reasoning_effort: str | None = None   # hidden-thinking dial for reasoning models (low, minimal, ...)
    policy_url: str | None = None
    verified_on: str | None = None

    def allows(self, data_class: DataClass) -> bool:
        # Private documents only go to providers verified not to train on prompts.
        return data_class == "public" or self.trains_on_prompts is False

    def serves_region(self, region: str | None) -> bool:
        return region is None or region.upper() not in self.excluded_regions

    def output_tokens(self, requested: int | None) -> int:
        if requested is None:
            return self.max_output_tokens or 0
        return min(requested, self.max_output_tokens) if self.max_output_tokens else requested

    def input_budget(self, requested_output: int | None, tpm_headroom: float = 0.95) -> int | None:
        """Largest prompt this provider takes alongside the (clamped) output allowance."""
        limits = [self.max_input_tokens]
        output = self.output_tokens(requested_output)
        if self.context_window:
            limits.append(self.context_window - output)
        if self.tpm:
            limits.append(int(self.tpm * tpm_headroom) - output)
        limits = [x for x in limits if x is not None]
        return max(0, min(limits)) if limits else None


@dataclasses.dataclass(frozen=True)
class ChainConfig:
    providers: tuple[ProviderSpec, ...]  # sorted by priority
    timeout_s: float
    max_queue_wait_s: float
    cap_headroom: float

    def get(self, name: str) -> ProviderSpec:
        for spec in self.providers:
            if spec.name == name:
                return spec
        raise ProviderConfigError(f"Unknown provider {name!r}; known: {[p.name for p in self.providers]}")

    def for_data_class(self, data_class: DataClass, region: str | None = None) -> tuple[ProviderSpec, ...]:
        return tuple(spec for spec in self.providers if spec.allows(data_class) and spec.serves_region(region))


def _trains_on_prompts(value, name: str) -> bool | None:
    if isinstance(value, bool):
        return value
    if value == "unknown":
        return None
    raise ProviderConfigError(f"{name}: trains_on_prompts must be true, false or unknown, got {value!r}")


def _min_interval(raw: dict) -> float:
    intervals = [0.0]
    if raw.get("rps"):
        intervals.append(1.0 / float(raw["rps"]))
    if raw.get("rpm"):
        intervals.append(60.0 / float(raw["rpm"]))
    return max(intervals)


def load_config(path: str | Path = DEFAULT_CONFIG_PATH) -> ChainConfig:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    defaults = raw.get("defaults", {})
    specs = []
    for entry in raw["providers"]:
        name = entry["name"]
        spec = ProviderSpec(
            name=name,
            priority=int(entry["priority"]),
            base_url=entry["base_url"],
            model=entry["model"],
            api_key_env=entry["api_key_env"],
            trains_on_prompts=_trains_on_prompts(entry.get("trains_on_prompts", "unknown"), name),
            json_schema=bool(entry.get("json_schema", False)),
            compat=entry.get("compat"),
            daily_token_limit=entry.get("daily_token_limit"),
            monthly_token_limit=entry.get("monthly_token_limit"),
            daily_request_limit=entry.get("daily_request_limit"),
            min_interval_s=_min_interval(entry),
            context_window=entry.get("context_window"),
            max_input_tokens=entry.get("max_input_tokens"),
            max_output_tokens=entry.get("max_output_tokens"),
            tpm=entry.get("tpm"),
            excluded_regions=frozenset(str(r).upper() for r in entry.get("excluded_regions", ())),
            reasoning_effort=entry.get("reasoning_effort"),
            policy_url=entry.get("policy_url"),
            verified_on=str(entry["verified_on"]) if entry.get("verified_on") else None,
        )
        if spec.trains_on_prompts is False and not (spec.policy_url and spec.verified_on):
            raise ProviderConfigError(
                f"{name}: trains_on_prompts: false requires policy_url and verified_on (system.md rule 11)"
            )
        specs.append(spec)

    names = [s.name for s in specs]
    priorities = [s.priority for s in specs]
    if len(set(names)) != len(names) or len(set(priorities)) != len(priorities):
        raise ProviderConfigError("Provider names and priorities must be unique")

    return ChainConfig(
        providers=tuple(sorted(specs, key=lambda s: s.priority)),
        timeout_s=float(defaults.get("timeout_s", 90)),
        max_queue_wait_s=float(defaults.get("max_queue_wait_s", 2.0)),
        cap_headroom=float(defaults.get("cap_headroom", 0.95)),
    )
