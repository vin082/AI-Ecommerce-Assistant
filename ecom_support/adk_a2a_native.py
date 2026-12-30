"""Native Google ADK + `a2a-sdk` adapters (`to_a2a`, `RemoteA2aAgent`, protobuf `AgentCard`).

Complements `ecom_support/a2a.py` by exposing official Google ADK `google-adk[a2a]` helpers:
- `build_native_a2a_app(agent, ...)` wraps any ADK `BaseAgent` with `to_a2a()` -> Starlette ASGI app.
- `build_remote_a2a_agent(...)` wraps a remote Agent Card URL or `AgentCard` as an ADK `RemoteA2aAgent`.
- `to_native_agent_card(card)` converts our Pydantic `AgentCard` into `a2a.types.AgentCard` (v1.0 proto).
"""

from __future__ import annotations

from typing import Any

from google.adk.agents import BaseAgent

from ecom_support.a2a import AgentCard as LocalAgentCard

try:
    from a2a.types import (
        AgentCapabilities as NativeAgentCapabilities,
        AgentCard as NativeAgentCard,
        AgentInterface as NativeAgentInterface,
        AgentSkill as NativeAgentSkill,
    )
    from google.adk.a2a.utils.agent_to_a2a import to_a2a
    from google.adk.agents.remote_a2a_agent import RemoteA2aAgent

    ADK_A2A_AVAILABLE = True
except ImportError:  # pragma: no cover
    ADK_A2A_AVAILABLE = False
    NativeAgentCapabilities = Any  # type: ignore[assignment, misc]
    NativeAgentCard = Any  # type: ignore[assignment, misc]
    NativeAgentInterface = Any  # type: ignore[assignment, misc]
    NativeAgentSkill = Any  # type: ignore[assignment, misc]
    to_a2a = None  # type: ignore[assignment]
    RemoteA2aAgent = Any  # type: ignore[assignment, misc]


def _require_adk_a2a() -> None:
    if not ADK_A2A_AVAILABLE:
        raise RuntimeError(
            "Native ADK A2A requires `google-adk[a2a]` (`a2a-sdk`). Install it in .venv."
        )


def to_native_agent_card(card: LocalAgentCard) -> NativeAgentCard:
    """Convert local Pydantic AgentCard into an official `a2a.types.AgentCard` (protobuf)."""
    _require_adk_a2a()
    return NativeAgentCard(
        name=card.name,
        description=card.description,
        version=card.version,
        supported_interfaces=[
            NativeAgentInterface(
                url=card.url,
                protocol_binding="JSONRPC",
                protocol_version="1.0",
            )
        ],
        capabilities=NativeAgentCapabilities(
            streaming=card.capabilities.streaming,
            push_notifications=card.capabilities.pushNotifications,
        ),
        default_input_modes=list(card.defaultInputModes),
        default_output_modes=list(card.defaultOutputModes),
        skills=[
            NativeAgentSkill(
                id=s.id,
                name=s.name,
                description=s.description,
                tags=list(s.tags),
                examples=list(s.examples),
                input_modes=list(s.inputModes),
                output_modes=list(s.outputModes),
            )
            for s in card.skills
        ],
    )


def build_native_a2a_app(
    agent: BaseAgent,
    *,
    host: str = "127.0.0.1",
    port: int = 8082,
    protocol: str = "http",
    rpc_path: str = "",
    agent_card: Any | None = None,
) -> Any:
    """Expose any ADK BaseAgent as an official A2A v1.0 Starlette ASGI app via `to_a2a()`."""
    _require_adk_a2a()
    return to_a2a(
        agent,
        host=host,
        port=port,
        protocol=protocol,
        rpc_path=rpc_path,
        agent_card=agent_card,
    )


def build_remote_a2a_agent(
    *,
    name: str,
    agent_card: Any,
    description: str = "",
    timeout: float = 30.0,
    httpx_client: Any | None = None,
) -> Any:
    """Create a native Google ADK `RemoteA2aAgent` composable inside ADK orchestrators."""
    _require_adk_a2a()
    if isinstance(agent_card, LocalAgentCard):
        agent_card = to_native_agent_card(agent_card)
    return RemoteA2aAgent(
        name=name,
        agent_card=agent_card,
        description=description,
        timeout=timeout,
        httpx_client=httpx_client,
    )
