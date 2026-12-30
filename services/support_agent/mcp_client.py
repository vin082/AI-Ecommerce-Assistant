"""Streamable HTTP MCP client & ADK MCPToolset helper for Cloud Run MCP Toolbox."""

from __future__ import annotations

import json
import subprocess
from typing import Any
from urllib.parse import urlparse

import httpx

from ecom_support import config


def get_cloud_run_id_token(audience: str) -> str | None:
    """Fetch a Google-signed OIDC ID token for an authenticated Cloud Run MCP service."""
    parsed = urlparse(audience)
    base_audience = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else audience

    try:
        import google.auth.transport.requests
        import google.oauth2.id_token

        token = google.oauth2.id_token.fetch_id_token(
            google.auth.transport.requests.Request(), base_audience
        )
        if token:
            return str(token)
    except Exception:
        pass

    try:
        res = subprocess.run(
            ["gcloud", "auth", "print-identity-token"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        token = res.stdout.strip()
        if res.returncode == 0 and token:
            return token
    except Exception:
        pass

    return None


def _parse_mcp_tool_content(payload: dict[str, Any]) -> Any:
    """Extract and JSON-decode text items returned by an MCP `tools/call` response."""
    if "error" in payload:
        raise RuntimeError(f"MCP error: {payload['error']}")

    content = (payload.get("result") or {}).get("content") or []
    decoded: list[Any] = []
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "text":
            continue
        raw_text = str(item.get("text", "")).strip()
        if not raw_text:
            continue
        try:
            decoded.append(json.loads(raw_text))
        except json.JSONDecodeError:
            decoded.append(raw_text)

    if len(decoded) == 1:
        return decoded[0]
    return decoded


async def call_mcp_tool(
    *,
    mcp_url: str,
    tool_name: str,
    arguments: dict[str, Any],
    id_token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Any:
    """Invoke a single tool on a Streamable HTTP MCP server (`tools/call`)."""
    token = id_token if id_token is not None else get_cloud_run_id_token(mcp_url)
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments},
    }
    print(f"[MCP] Calling tool '{tool_name}' on {mcp_url}", flush=True)
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        resp = await client.post(mcp_url, json=body, headers=headers)
        resp.raise_for_status()
        return _parse_mcp_tool_content(resp.json())


def build_mcp_toolset(mcp_url: str | None = None) -> Any | None:
    """Build an ADK MCPToolset for `build_live_specialist_agent()` when MCP_TOOLBOX_URL is set."""
    url = (mcp_url or config.MCP_TOOLBOX_URL).strip()
    if not url:
        return None
    try:
        from google.adk.tools.mcp_tool.mcp_session_manager import StreamableHTTPConnectionParams
        from google.adk.tools.mcp_tool.mcp_toolset import MCPToolset
    except ImportError:
        return None

    token = get_cloud_run_id_token(url)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return MCPToolset(
        connection_params=StreamableHTTPConnectionParams(url=url, headers=headers),
    )
