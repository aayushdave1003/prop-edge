"""Langfuse tracing wrapper for agent runs, per the current official pattern:
a root `agent`-typed observation carries the question/answer as the trace's
input/output, `propagate_attributes` sets session/tags, and the LangChain
CallbackHandler nests the whole LangGraph run (generations, tools, tokens,
cost) underneath. One trace == one question answered.

Import this lazily and only when LANGFUSE_PUBLIC_KEY is set — the Langfuse
client must initialize AFTER the environment is loaded.
"""
import time

TRACE_NAME = "answer-prop-question"  # stable, verb-first; referenced by scores/dashboards

# The Anthropic SDK emits its own OTEL spans (scope com.anthropic.sdk.python).
# With the LangChain handler active they duplicate every generation — same call,
# same cost, nested twice — so trace cost double-counts. Export only our side.
_BLOCKED_SCOPES = {"com.anthropic.sdk.python"}
_client = None


def client():
    """The Langfuse client, constructed once with the span filter installed.
    Must be called before any bare get_client() so the singleton carries it."""
    global _client
    if _client is None:
        from langfuse import Langfuse
        from langfuse.span_filter import is_default_export_span
        _client = Langfuse(should_export_span=lambda span: (
            span.instrumentation_scope is None
            or span.instrumentation_scope.name not in _BLOCKED_SCOPES
        ) and is_default_export_span(span))
    return _client


def traced_ask(agent, question: str, *, tags: list[str],
               session_id: str | None = None, metadata: dict | None = None,
               recursion_limit: int = 25):
    """Run one agent question inside a Langfuse trace.

    Returns (result, final_answer, trace_id, latency_seconds).
    """
    from langfuse import propagate_attributes
    from langfuse.langchain import CallbackHandler

    from props.agent.graph import final_text

    lf = client()
    t0 = time.monotonic()
    with lf.start_as_current_observation(as_type="agent", name=TRACE_NAME) as root:
        trace_id = lf.get_current_trace_id()
        root.update(input={"question": question},
                    metadata=metadata or {})
        attrs = {"tags": tags}
        if session_id:
            attrs["session_id"] = session_id
        with propagate_attributes(**attrs):
            handler = CallbackHandler()
            result = agent.invoke(
                {"messages": [{"role": "user", "content": question}]},
                config={"callbacks": [handler], "recursion_limit": recursion_limit},
            )
        answer = final_text(result)
        root.update(output={"answer": answer})
    return result, answer, trace_id, time.monotonic() - t0


def untraced_ask(agent, question: str, recursion_limit: int = 25):
    """Same call shape without Langfuse (for --no-trace or missing keys)."""
    from props.agent.graph import final_text
    t0 = time.monotonic()
    result = agent.invoke(
        {"messages": [{"role": "user", "content": question}]},
        config={"recursion_limit": recursion_limit},
    )
    return result, final_text(result), None, time.monotonic() - t0
