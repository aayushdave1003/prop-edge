"""CLI: ask the prop-edge data agent a question.

    DATABASE_URL="$RAILWAY_DATABASE_URL" python -m props.agent "How did our NBA picks do this week?"

Every run is traced to Langfuse when LANGFUSE_PUBLIC_KEY/LANGFUSE_SECRET_KEY
(and LANGFUSE_HOST for non-default regions) are set; otherwise it runs untraced.
"""
import argparse
import os

from props.agent.graph import MODEL, build_agent


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("question", help="natural-language question about prop-edge data")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--no-trace", action="store_true", help="skip Langfuse tracing")
    args = ap.parse_args()

    agent = build_agent(model=args.model)
    tracing = not args.no_trace and bool(os.getenv("LANGFUSE_PUBLIC_KEY"))
    if tracing:
        from props.agent.tracing import client, traced_ask
        result, answer, trace_id, latency = traced_ask(agent, args.question,
                                                       tags=["cli"])
        client().flush()
    else:
        from props.agent.tracing import untraced_ask
        result, answer, trace_id, latency = untraced_ask(agent, args.question)

    tool_calls = [tc["name"] for m in result["messages"]
                  for tc in (getattr(m, "tool_calls", None) or [])]
    print(answer)
    print(f"\n--- {latency:.1f}s · tools used: {', '.join(tool_calls) or 'none'}"
          + (f" · trace {trace_id}" if trace_id else " · untraced"))


if __name__ == "__main__":
    main()
