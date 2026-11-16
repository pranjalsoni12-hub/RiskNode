"""Spike: per provider, confirm the model ID exists, test JSON-schema output, and read real limits.

    python3 -m spikes.providers_probe

Prints what to change in app/llm/providers.yaml (model, json_schema, limits). Then sends one
dspy.Predict call through the public chain to confirm the end-to-end path.
"""

import json
import os
import time

import dspy
import httpx

from app.llm import build_lm, load_config, track_served_by
from spikes._common import load_env

PROBE_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "probe",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"],
            "additionalProperties": False,
        },
    },
}


def limit_headers(response: httpx.Response) -> dict:
    return {k: v for k, v in response.headers.items() if k.startswith("x-ratelimit") or k == "retry-after"}


def probe(spec, key: str) -> None:
    headers = {"Authorization": f"Bearer {key}"}
    with httpx.Client(base_url=spec.base_url, headers=headers, timeout=60) as client:
        models = client.get("/models")
        if models.status_code == 200:
            ids = sorted(m.get("id", "") for m in models.json().get("data", []))
            # Gemini's compat /models returns IDs as "models/<id>".
            ids = [i.removeprefix("models/") for i in ids]
            found = spec.model in ids
            print(f"  model {spec.model!r}: {'FOUND' if found else 'NOT FOUND'}")
            if not found:
                print(f"  available: {ids}")
            if spec.model.endswith("-latest"):
                pinnable = [i for i in ids if "flash" in i and not i.endswith("-latest")]
                print(f"  {spec.model!r} is a rolling alias; pin one of these before GEPA: {pinnable}")
        else:
            print(f"  /models -> HTTP {models.status_code}: {models.text[:200]}")

        body = {
            "model": spec.model,
            "messages": [{"role": "user", "content": 'Return the JSON object {"ok": true}.'}],
            # Reasoning models (gpt-oss, Gemini 3.x) spend hidden tokens first; a small cap empties the reply.
            "max_tokens": 1000,
        }
        for label, response_format in (("json_schema", PROBE_SCHEMA), ("json_object", {"type": "json_object"})):
            started = time.monotonic()
            reply = client.post("/chat/completions", json={**body, "response_format": response_format})
            elapsed = time.monotonic() - started
            print(f"  {label}: HTTP {reply.status_code} in {elapsed:.2f}s")
            print(f"    limit headers: {json.dumps(limit_headers(reply))}")
            if reply.status_code == 200:
                data = reply.json()
                print(f"    usage: {data.get('usage')}")
                print(f"    content: {data['choices'][0]['message'].get('content')!r}")
                if label == "json_schema":
                    print(f"  -> json_schema works: set json_schema: true for {spec.name}")
                    break
            else:
                print(f"    error: {reply.text[:300]}")


class Probe(dspy.Signature):
    """Answer the question."""

    question: str = dspy.InputField()
    answer: str = dspy.OutputField()


def main() -> None:
    load_env()
    config = load_config()
    for spec in config.providers:
        print(f"\n== {spec.name} (priority {spec.priority}, {spec.base_url})")
        key = os.environ.get(spec.api_key_env)
        if not key:
            print(f"  SKIP: {spec.api_key_env} not set")
            continue
        try:
            probe(spec, key)
        except httpx.HTTPError as exc:
            print(f"  network error: {exc!r}")

    print("\n== end-to-end: dspy.Predict through the public chain")
    try:
        lm = build_lm("public", cache=False)
    except Exception as exc:  # no keys at all
        print(f"  SKIP: {exc}")
        return
    with dspy.context(lm=lm), track_served_by() as served:
        result = dspy.Predict(Probe)(question="What is the capital of France? One word.")
    print(f"  answer: {result.answer!r}  served by: {served}")


if __name__ == "__main__":
    main()
