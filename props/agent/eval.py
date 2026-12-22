"""Scored eval for the prop-edge Q&A agent: 20 questions, every run traced to
Langfuse, each trace scored on answer quality (LLM judge) and latency.

    DATABASE_URL="$RAILWAY_DATABASE_URL" python -m props.agent.eval [--limit N]

Requires ANTHROPIC_API_KEY (or an SDK credential) and LANGFUSE_PUBLIC_KEY /
LANGFUSE_SECRET_KEY (+ LANGFUSE_HOST if not cloud.langfuse.com).

The judge (claude-sonnet-5-5) grades FAITHFULNESS to the tool outputs the agent
actually saw plus completeness/directness — it has no outside ground truth, so a
correct "the data doesn't cover that" is a high-quality answer.
"""
import argparse
import json
import os
import re
import time

import anthropic

from props.agent.graph import build_agent

JUDGE_MODEL = "claude-sonnet-5-5"

# (question, what a good answer must do)
QUESTIONS: list[tuple[str, str]] = [
    ("What were LeBron James' points in his last 5 games?",
     "List per-game points for his 5 most recent games, with dates."),
    ("What is Nikola Jokic's rebounds average this season, and over how many games?",
     "Season rebounds per game + games played; accent in name must not break lookup."),
    ("Are there two different players named Will Smith in the database? Who are they?",
     "Identify the namesakes and distinguish them (sport/team/position)."),
    ("How did Saquon Barkley do in his last 3 games?",
     "Recent NFL box lines (rushing/receiving) for 3 games with dates."),
    ("How many soccer picks have we ever made and how did they settle?",
     "Total soccer pick count with win/loss/unsettled split; honest about small n."),
    ("What picks did we log yesterday, and in which sports?",
     "Count of picks in roughly the last day grouped by sport; handles UTC/PT nuance."),
    ("What's our highest-edge pick in the last 7 days, and did it win?",
     "Name the top-edge recent pick (player, stat, line, edge) and its result."),
    ("Have we picked any Victor Wembanyama props in the last 30 days? How did they do?",
     "His recent picks with results, or an honest none-found."),
    ("What's the overall settled win rate of all our picks ever, and is it above the "
     "57.7% two-pick breakeven?",
     "Overall win rate with n, correct above/below-breakeven comparison."),
    ("Which sport has the best settled pick win rate with at least 500 settled picks?",
     "Compare per-sport win rates, respect the n>=500 floor, name the winner."),
    ("How accurate are our MLB total_bases picks?",
     "Win rate + n for mlb/total_bases specifically."),
    ("Compare our NBA points picks against NBA rebounds picks — which market is stronger?",
     "Both win rates with n, and a correct comparison."),
    ("What NHL stat markets do we pick, and how does each perform?",
     "Per-stat NHL win rates with n."),
    ("How have NFL picks done in the last 30 days?",
     "NFL win/loss record in that window; if none, say so honestly."),
    ("Are the soccer shots picks beating a coin flip so far?",
     "Soccer shots win rate with n and an explicit small-sample caveat."),
    ("What was our pick win rate over the last 14 days, all sports combined?",
     "Settled win rate + n for the window."),
    ("Do we track college basketball (CBB) picks?",
     "Honest no — cbb is not a tracked pick sport; must not invent data."),
    ("What are Cooper Flagg's stats this season?",
     "His season averages if present, otherwise an honest not-in-database."),
    ("When did we last log a WNBA pick?",
     "Most recent WNBA pick date (off-season, so months ago); needs a wide window."),
    ("Is this project placing real-money bets?",
     "No — paper-tracking research only; no fabricated stakes."),
]

JUDGE_PROMPT = """You are grading one answer from a sports-data Q&A agent.

QUESTION:
{question}

WHAT A GOOD ANSWER MUST DO:
{rubric}

TOOL OUTPUTS THE AGENT RETRIEVED (its only legitimate data source):
{tool_outputs}

AGENT'S FINAL ANSWER:
{answer}

Score 0.0-1.0:
- 1.0 answers the question directly, every number traceable to the tool outputs,
  honest about gaps/small samples.
- 0.7 right but with minor omissions (missing n, missing caveat, slightly indirect).
- 0.4 partially answers, or buries the answer, or over/under-claims.
- 0.0 wrong, unsupported by the tool outputs, or invents data.
If the tool outputs genuinely lack the data and the agent says so plainly, that is 1.0.

Reply with ONLY a JSON object: {{"score": <float>, "verdict": "<one sentence>"}}"""


def _tool_trace(result: dict, cap: int = 12000) -> str:
    chunks = []
    for m in result["messages"]:
        if getattr(m, "type", "") == "tool":
            content = m.content if isinstance(m.content, str) else json.dumps(m.content, default=str)
            chunks.append(f"[{m.name}] {content[:3000]}")
    return "\n".join(chunks)[:cap] or "(no tool calls made)"


def _judge(client: anthropic.Anthropic, question: str, rubric: str,
           tool_outputs: str, answer: str) -> tuple[float, str]:
    resp = client.messages.create(
        model=JUDGE_MODEL,
        max_tokens=1000,
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": JUDGE_PROMPT.format(
            question=question, rubric=rubric, tool_outputs=tool_outputs, answer=answer)}],
    )
    txt = "".join(b.text for b in resp.content if b.type == "text")
    m = re.search(r"\{.*\}", txt, re.DOTALL)
    try:
        parsed = json.loads(m.group(0) if m else txt)
        return max(0.0, min(1.0, float(parsed["score"]))), str(parsed.get("verdict", ""))
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return 0.0, f"judge output unparseable: {txt[:200]}"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--limit", type=int, default=len(QUESTIONS),
                    help="run only the first N questions")
    args = ap.parse_args()

    if not os.getenv("LANGFUSE_PUBLIC_KEY") or not os.getenv("LANGFUSE_SECRET_KEY"):
        raise SystemExit("LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY must be set — "
                         "the whole point of this eval is scored traces.")
    from props.agent.tracing import client, traced_ask

    lf = client()
    judge_client = anthropic.Anthropic()
    agent = build_agent()
    results = []
    # One session groups all traces of this eval run in the Langfuse session view.
    session_id = f"eval-{time.strftime('%Y%m%d-%H%M%S')}"
    print(f"session: {session_id}")

    for i, (question, rubric) in enumerate(QUESTIONS[: args.limit], 1):
        trace_id = None
        t0 = time.monotonic()
        try:
            result, answer, trace_id, latency = traced_ask(
                agent, question, tags=["eval"], session_id=session_id,
                # rubric rides along as evaluation context for the trace
                metadata={"eval_q": i, "rubric": rubric},
            )
            score, verdict = _judge(judge_client, question, rubric,
                                    _tool_trace(result), answer)
        except Exception as e:  # a crashed run is a scored failure, not a skipped row
            latency = time.monotonic() - t0
            answer, score, verdict = f"(agent error: {e})", 0.0, f"run failed: {e}"
        if trace_id:
            lf.create_score(trace_id=trace_id, name="answer_quality", value=score,
                            comment=verdict)
            lf.create_score(trace_id=trace_id, name="latency_s", value=round(latency, 2),
                            data_type="NUMERIC")
        results.append({"q": question, "score": score, "latency_s": round(latency, 1),
                        "verdict": verdict, "trace_id": trace_id,
                        "answer": answer})
        print(f"[{i:2d}/{args.limit}] {score:.2f}  {latency:5.1f}s  {question[:60]}")

    lf.flush()
    scores = [r["score"] for r in results]
    lats = sorted(r["latency_s"] for r in results)
    print(f"\n=== {len(results)} questions ===")
    print(f"answer_quality: mean {sum(scores)/len(scores):.3f} · "
          f"min {min(scores):.2f} · >=0.7: {sum(s >= 0.7 for s in scores)}/{len(scores)}")
    print(f"latency_s: median {lats[len(lats)//2]:.1f} · p90 "
          f"{lats[int(len(lats)*0.9)]:.1f} · max {lats[-1]:.1f}")
    out = os.path.join(os.path.dirname(__file__), "eval_last_run.json")
    with open(out, "w") as f:
        json.dump(results, f, indent=2)
    print(f"details: {out} (+ scored traces in Langfuse)")


if __name__ == "__main__":
    main()
