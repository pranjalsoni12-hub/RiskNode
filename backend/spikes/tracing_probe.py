"""Spike: do OpenInference DSPy spans carry token counts and latency for our chain?

    pip install openinference-instrumentation-dspy opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
    python3 -m spikes.tracing_probe

Captures spans in memory and reports which carry token attributes. If LANGFUSE_* keys are set,
the same spans also go to Langfuse's OTLP endpoint so they can be checked in the UI.
"""

import base64
import os

import dspy

from app.llm import build_lm, track_served_by
from spikes._common import load_env, require_module


class Probe(dspy.Signature):
    """Answer the question."""

    question: str = dspy.InputField()
    answer: str = dspy.OutputField()


def main() -> None:
    load_env()
    require_module("openinference.instrumentation.dspy", "openinference-instrumentation-dspy")
    require_module("opentelemetry.sdk", "opentelemetry-sdk")

    from openinference.instrumentation.dspy import DSPyInstrumentor
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    memory = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(memory))

    if os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        auth = base64.b64encode(
            f"{os.environ['LANGFUSE_PUBLIC_KEY']}:{os.environ['LANGFUSE_SECRET_KEY']}".encode()
        ).decode()
        base = os.environ.get("LANGFUSE_BASE_URL", "https://cloud.langfuse.com").rstrip("/")
        provider.add_span_processor(
            BatchSpanProcessor(
                OTLPSpanExporter(endpoint=f"{base}/api/public/otel/v1/traces", headers={"Authorization": f"Basic {auth}"})
            )
        )
        print(f"Also exporting to Langfuse at {base}")

    DSPyInstrumentor().instrument(tracer_provider=provider)

    with dspy.context(lm=build_lm("public", cache=False)), track_served_by() as served:
        result = dspy.Predict(Probe)(question="What is the capital of France? One word.")
    provider.force_flush()
    print(f"answer={result.answer!r} served_by={served}\n")

    has_tokens = False
    for span in memory.get_finished_spans():
        attrs = dict(span.attributes or {})
        token_attrs = {k: v for k, v in attrs.items() if "token" in k}
        duration_ms = (span.end_time - span.start_time) / 1e6
        print(f"{span.name}: {duration_ms:.0f} ms, kind={attrs.get('openinference.span.kind')}, tokens={token_attrs}")
        has_tokens = has_tokens or bool(token_attrs)

    print(
        "\nRESULT: token counts present on DSPy spans."
        if has_tokens
        else "\nRESULT: no token counts on DSPy spans. FallbackEngine must add its own LLM span with usage."
    )


if __name__ == "__main__":
    main()
