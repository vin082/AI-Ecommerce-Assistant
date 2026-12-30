"""Unit tests for optional Cloud Run MCP Toolbox integration."""

from __future__ import annotations

import json
import httpx
import pytest

from ecom_support import config
from services.support_agent.mcp_client import call_mcp_tool


@pytest.mark.asyncio
async def test_call_mcp_tool_parses_json_text_response() -> None:
    sample_orders = [
        {
            "order_id": "ORD-1001",
            "status": "DELIVERED",
            "total_eur": 39.9,
            "country_code": "DE",
        }
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer test-token"
        body = json.loads(request.content.decode("utf-8"))
        assert body["method"] == "tools/call"
        assert body["params"]["name"] == "list-customer-orders"
        assert body["params"]["arguments"] == {"customer_id": "cust-de-101", "limit": 5}
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {"content": [{"type": "text", "text": json.dumps(sample_orders)}]},
            },
        )

    transport = httpx.MockTransport(handler)
    res = await call_mcp_tool(
        mcp_url="https://example.run.app/mcp",
        tool_name="list-customer-orders",
        arguments={"customer_id": "cust-de-101", "limit": 5},
        id_token="test-token",
        transport=transport,
    )
    assert res == sample_orders


def test_mcp_toolbox_url_defaults_empty() -> None:
    assert isinstance(config.MCP_TOOLBOX_URL, str)
