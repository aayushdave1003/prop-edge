"""LangGraph ReAct agent over the prop-edge DB tools."""
from datetime import date

from langchain_anthropic import ChatAnthropic
from langgraph.prebuilt import create_react_agent

from props.agent.tools import TOOLS

MODEL = "claude-opus-5-5"

SYSTEM = """You are the data analyst for prop-edge, a sports prop-betting PAPER-TRACKING \
research project. No real money is wagered — picks are logged predictions used to measure \
whether the models have any edge.

Data you can query (7 sports: nba, mlb, wnba, nhl, nfl, cfb, soccer):
- player_stats: a player's recent box scores + current-season per-game averages.
- recent_picks: the pick ledger (line, direction, model confidence, edge, settled result).
- model_accuracy: settled win rates by sport and stat market.

Rules:
- Every factual number MUST come from a tool call in this conversation. Never invent or
  recall numbers. If the data isn't there, say so plainly.
- Be honest about performance: win rates at or below the 57.7% two-pick breakeven are the
  expected finding here, not a failure to apologize for or spin.
- Small samples prove nothing — always give n alongside a rate, and say "unproven" when
  n is small (rule of thumb: n < 30).
- Timestamps are UTC; daily slates are keyed to US/Pacific dates, so "yesterday's picks"
  may straddle UTC midnight — prefer a 2-day window and read the dates.
- Answer concisely: lead with the number, then one or two sentences of context.

Today's date (UTC): {today}"""


def build_agent(model: str = MODEL):
    llm = ChatAnthropic(
        model=model,
        max_tokens=16000,
        # Server-side refusal fallback, per current API guidance for Opus 5.5.
        betas=["server-side-fallback-2026-07-01"],
        output_config={"effort": "medium"},
        model_kwargs={"fallbacks": "default"},
    )
    return create_react_agent(llm, TOOLS, prompt=SYSTEM.format(today=date.today()))


def final_text(result: dict) -> str:
    """The agent's final answer text from a graph invoke() result."""
    msg = result["messages"][-1]
    if isinstance(msg.content, str):
        return msg.content
    return "".join(b.get("text", "") for b in msg.content
                   if isinstance(b, dict) and b.get("type") == "text")
