"""Offline LM fakes: a provider client that answers by which signature the prompt is for."""

from __future__ import annotations

import json
from collections.abc import Callable

import dspy
from dspy import lm15

from app.llm.engine import ChainMember, FallbackEngine
from app.llm.ledger import ProviderLedger
from app.llm.providers import ProviderSpec


def chat_reply(**fields) -> str:
    parts = [f"[[ ## {k} ## ]]\n{v if isinstance(v, str) else json.dumps(v)}" for k, v in fields.items()]
    return "\n\n".join(parts) + "\n\n[[ ## completed ## ]]"


class RoutingClient:
    """Routes on the output-field markers in the system prompt. `handlers` maps a field name
    (facts, finding, executive_summary, advice) to fn(prompt_text) -> dict of output fields."""

    def __init__(self, handlers: dict[str, Callable[[str], dict]]):
        self.handlers = handlers
        self.requests: list[lm15.Request] = []

    def complete(self, request: lm15.Request) -> lm15.Response:
        self.requests.append(request)
        system = request.system if isinstance(request.system, str) else "".join(
            getattr(p, "text", "") or "" for p in (request.system or ())
        )
        prompt = system + "".join(m.text or "" for m in request.messages)
        outputs = system.split("Your output fields are:", 1)[-1].split("All interactions", 1)[0]
        for field_name, handler in self.handlers.items():
            if f"`{field_name}`" in outputs:
                text = chat_reply(**handler(prompt))
                break
        else:
            raise AssertionError("no handler for prompt")
        return lm15.Response(
            id=None, model=request.model, message=lm15.Message.assistant([lm15.TextPart(text)]),
            finish_reason="stop", usage=lm15.Usage(input_tokens=len(prompt) // 4, output_tokens=50, total_tokens=len(prompt) // 4 + 50),
        )


def fake_lm(client, ledger: ProviderLedger, *, name="fake", trains=False, max_tokens=8000, **spec_kw) -> dspy.LM:
    extra = {"policy_url": "https://example.com", "verified_on": "2026-11-04"} if trains is False else {}
    spec = ProviderSpec(name=name, priority=1, base_url="https://fake/v1", model=f"m-{name}", api_key_env="X",
                        trains_on_prompts=trains, **extra, **spec_kw)
    engine = FallbackEngine([ChainMember(spec, client)], ledger, data_class="private" if trains is False else "public",
                            max_queue_wait_s=300, cap_headroom=0.95, sleep=lambda s: None)
    return dspy.LM("risknode/fake", engine=engine, temperature=0.0, max_tokens=max_tokens, cache=False, num_retries=0)
