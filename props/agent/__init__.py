"""Q&A agent over the prop-edge database (LangGraph + Claude, Langfuse-traced).

Read-only: every tool issues parameterized SELECTs through props.utils.db.
Run against prod:  DATABASE_URL="$RAILWAY_DATABASE_URL" python -m props.agent "question"
Eval (20 scored questions):  DATABASE_URL=... python -m props.agent.eval
"""
