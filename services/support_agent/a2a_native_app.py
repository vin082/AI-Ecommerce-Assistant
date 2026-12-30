"""Standalone native Google ADK `to_a2a()` server for `CustomerSupportAgent`.

Run locally with:
    .\\.venv\\Scripts\\uvicorn services.support_agent.a2a_native_app:app --port 8082

Serves the official A2A v1.0 Agent Card at `/.well-known/agent-card.json` and JSON-RPC 2.0
endpoints generated directly by `google.adk.a2a.utils.agent_to_a2a.to_a2a`.
"""

from __future__ import annotations

from ecom_support import config
from ecom_support.adk_a2a_native import build_native_a2a_app
from ecom_support.storage import SupportRepository
from services.support_agent.agent import CustomerSupportAgent

repo = SupportRepository()
agent = CustomerSupportAgent(repo=repo)
app = build_native_a2a_app(
    agent,
    host="127.0.0.1",
    port=8082,
    protocol="https" if config.SUPPORT_AGENT_URL.startswith("https://") else "http",
)
