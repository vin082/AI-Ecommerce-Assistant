"""Spec-compliant Agent2Agent (A2A) protocol contracts, server router, and client.

Implements Agent Card discovery (`/.well-known/agent-card.json` and `/.well-known/agent.json`)
and JSON-RPC 2.0 task execution (`message/send`, `tasks/get`) with zero extra required packages,
so the exact same A2A contract works offline in unit tests and over HTTPS on EU Cloud Run.
"""

from __future__ import annotations

import inspect
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Literal
from uuid import uuid4

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AgentSkill(BaseModel):
    id: str
    name: str
    description: str
    tags: list[str] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    inputModes: list[str] = Field(default_factory=lambda: ["application/json", "text/plain"])
    outputModes: list[str] = Field(default_factory=lambda: ["application/json", "text/plain"])


class AgentCapabilities(BaseModel):
    streaming: bool = False
    pushNotifications: bool = False
    stateTransitionHistory: bool = True


class AgentCard(BaseModel):
    name: str
    description: str
    url: str
    version: str = "1.0.0"
    protocolVersion: str = "0.2.6"
    capabilities: AgentCapabilities = Field(default_factory=AgentCapabilities)
    defaultInputModes: list[str] = Field(default_factory=lambda: ["application/json", "text/plain"])
    defaultOutputModes: list[str] = Field(default_factory=lambda: ["application/json", "text/plain"])
    skills: list[AgentSkill] = Field(default_factory=list)


class A2APart(BaseModel):
    kind: Literal["text", "data"] = "data"
    text: str | None = None
    data: dict[str, Any] | None = None


class A2AMessage(BaseModel):
    role: Literal["user", "agent"] = "user"
    messageId: str = Field(default_factory=lambda: str(uuid4()))
    parts: list[A2APart] = Field(default_factory=list)


class A2ATaskStatus(BaseModel):
    state: Literal["submitted", "working", "completed", "failed"] = "completed"
    timestamp: str = Field(default_factory=_utc_iso)
    message: A2AMessage | None = None


class A2AArtifact(BaseModel):
    artifactId: str = Field(default_factory=lambda: str(uuid4()))
    name: str = "result"
    parts: list[A2APart] = Field(default_factory=list)


class A2ATask(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    contextId: str = Field(default_factory=lambda: str(uuid4()))
    status: A2ATaskStatus = Field(default_factory=A2ATaskStatus)
    artifacts: list[A2AArtifact] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class JsonRpcRequest(BaseModel):
    jsonrpc: Literal["2.0"] = "2.0"
    id: str | int | None = Field(default_factory=lambda: str(uuid4()))
    method: str
    params: dict[str, Any] = Field(default_factory=dict)


class JsonRpcError(BaseModel):
    code: int
    message: str
    data: Any = None


class JsonRpcResponse(BaseModel):
    jsonrpc: Literal["2.0"] = "2.0"
    id: str | int | None = None
    result: Any = None
    error: JsonRpcError | None = None


SkillHandler = Callable[[dict[str, Any], dict[str, Any]], Any | Awaitable[Any]]


class A2AServer:
    """Lightweight A2A server managing an AgentCard, skill handlers, and task store."""

    def __init__(self, agent_card: AgentCard) -> None:
        self.agent_card = agent_card
        self._handlers: dict[str, SkillHandler] = {}
        self._tasks: dict[str, A2ATask] = {}

    def register_skill(self, skill_id: str, handler: SkillHandler) -> None:
        self._handlers[skill_id] = handler

    async def handle_rpc(self, rpc: JsonRpcRequest) -> JsonRpcResponse:
        if rpc.method == "tasks/get":
            task_id = str(rpc.params.get("id", "")).strip()
            task = self._tasks.get(task_id)
            if task is None:
                return JsonRpcResponse(
                    id=rpc.id,
                    error=JsonRpcError(code=-32001, message=f"A2A task not found: {task_id}"),
                )
            return JsonRpcResponse(id=rpc.id, result=task.model_dump(mode="json"))

        if rpc.method != "message/send":
            return JsonRpcResponse(
                id=rpc.id,
                error=JsonRpcError(code=-32601, message=f"Unsupported A2A method: {rpc.method}"),
            )

        raw_msg = rpc.params.get("message") or {}
        metadata = dict(rpc.params.get("metadata") or {})
        context_id = str(raw_msg.get("contextId") or metadata.get("context_id") or uuid4())

        # Extract structured payload or text from A2A message parts
        payload: dict[str, Any] = {}
        for part in raw_msg.get("parts") or []:
            if isinstance(part, dict):
                if part.get("kind") == "data" and isinstance(part.get("data"), dict):
                    payload.update(part["data"])
                elif part.get("kind") == "text" and part.get("text"):
                    payload.setdefault("text", str(part["text"]))

        skill_id = str(metadata.get("skill") or payload.get("skill") or "").strip()
        if not skill_id and len(self._handlers) == 1:
            skill_id = next(iter(self._handlers))

        handler = self._handlers.get(skill_id)
        if handler is None:
            return JsonRpcResponse(
                id=rpc.id,
                error=JsonRpcError(
                    code=-32602,
                    message=f"Unknown or missing A2A skill '{skill_id}'. Available: {sorted(self._handlers)}",
                ),
            )

        task = A2ATask(
            contextId=context_id,
            status=A2ATaskStatus(state="working"),
            metadata={"skill": skill_id, "agent": self.agent_card.name},
        )
        try:
            res = handler(payload, metadata)
            if inspect.isawaitable(res):
                res = await res
            result_data = res if isinstance(res, dict) else {"value": res}
            task.status = A2ATaskStatus(
                state="completed",
                message=A2AMessage(
                    role="agent",
                    parts=[A2APart(kind="data", data=result_data)],
                ),
            )
            task.artifacts = [
                A2AArtifact(name=f"{skill_id}_result", parts=[A2APart(kind="data", data=result_data)])
            ]
        except Exception as exc:
            task.status = A2ATaskStatus(
                state="failed",
                message=A2AMessage(
                    role="agent",
                    parts=[A2APart(kind="text", text=str(exc))],
                ),
            )
            self._tasks[task.id] = task
            return JsonRpcResponse(
                id=rpc.id,
                result=task.model_dump(mode="json"),
            )

        self._tasks[task.id] = task
        return JsonRpcResponse(id=rpc.id, result=task.model_dump(mode="json"))


def mount_a2a_routes(app: FastAPI, server: A2AServer) -> None:
    """Mount A2A Agent Card discovery and JSON-RPC 2.0 endpoint on a FastAPI service."""

    @app.get("/.well-known/agent-card.json")
    async def get_agent_card() -> dict[str, Any]:
        return server.agent_card.model_dump(mode="json")

    @app.get("/.well-known/agent.json")
    async def get_agent_card_legacy() -> dict[str, Any]:
        return server.agent_card.model_dump(mode="json")

    @app.post("/a2a")
    async def handle_a2a_jsonrpc(request: Request) -> JSONResponse:
        body = await request.json()
        rpc = JsonRpcRequest.model_validate(body)
        resp = await server.handle_rpc(rpc)
        return JSONResponse(content=resp.model_dump(mode="json", exclude_none=True))


class A2AClient:
    """Calls a remote A2A agent over HTTP JSON-RPC 2.0 OR an in-process A2AServer."""

    def __init__(
        self,
        *,
        base_url: str = "",
        local_server: A2AServer | None = None,
        timeout_seconds: float = 2.0,
        auth_headers_provider: Callable[[str], dict[str, str]] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.local_server = local_server
        self.timeout_seconds = timeout_seconds
        self._auth_headers_provider = auth_headers_provider

    async def discover(self) -> AgentCard:
        if self.local_server is not None:
            return self.local_server.agent_card
        headers = self._headers()
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.get(f"{self.base_url}/.well-known/agent-card.json", headers=headers)
            resp.raise_for_status()
            return AgentCard.model_validate(resp.json())

    async def invoke_skill(
        self,
        *,
        skill: str,
        payload: dict[str, Any],
        metadata: dict[str, Any] | None = None,
        context_id: str | None = None,
    ) -> dict[str, Any]:
        req_meta = dict(metadata or {})
        req_meta["skill"] = skill
        if context_id:
            req_meta["context_id"] = context_id

        rpc = JsonRpcRequest(
            method="message/send",
            params={
                "message": {
                    "role": "user",
                    "contextId": context_id or str(uuid4()),
                    "parts": [{"kind": "data", "data": payload}],
                },
                "metadata": req_meta,
            },
        )
        if self.local_server is not None:
            rpc_resp = await self.local_server.handle_rpc(rpc)
        else:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                resp = await client.post(
                    f"{self.base_url}/a2a",
                    json=rpc.model_dump(mode="json"),
                    headers=self._headers(),
                )
                resp.raise_for_status()
                rpc_resp = JsonRpcResponse.model_validate(resp.json())

        if rpc_resp.error is not None:
            raise RuntimeError(f"A2A RPC error {rpc_resp.error.code}: {rpc_resp.error.message}")

        task = A2ATask.model_validate(rpc_resp.result)
        if task.status.state == "failed":
            err_text = (
                task.status.message.parts[0].text
                if task.status.message and task.status.message.parts and task.status.message.parts[0].text
                else "Remote A2A task failed"
            )
            raise RuntimeError(err_text)

        if task.artifacts and task.artifacts[0].parts and task.artifacts[0].parts[0].data is not None:
            return task.artifacts[0].parts[0].data
        return {}

    async def get_task(self, task_id: str) -> A2ATask:
        rpc = JsonRpcRequest(method="tasks/get", params={"id": task_id})
        if self.local_server is not None:
            rpc_resp = await self.local_server.handle_rpc(rpc)
        else:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                resp = await client.post(
                    f"{self.base_url}/a2a",
                    json=rpc.model_dump(mode="json"),
                    headers=self._headers(),
                )
                resp.raise_for_status()
                rpc_resp = JsonRpcResponse.model_validate(resp.json())
        if rpc_resp.error is not None:
            raise RuntimeError(f"A2A RPC error {rpc_resp.error.code}: {rpc_resp.error.message}")
        return A2ATask.model_validate(rpc_resp.result)

    def _headers(self) -> dict[str, str]:
        if self._auth_headers_provider and self.base_url:
            return self._auth_headers_provider(self.base_url)
        return {}
