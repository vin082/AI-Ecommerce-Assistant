"""Google ADK FunctionTools and security/verification lifecycle callbacks.

Key Professional Agentic Architect patterns implemented here:
1. Identity-from-Context (INV-02): Tools NEVER accept `customer_id` from LLM args; they read
   `tool_context.state["authenticated_customer_id"]` populated from the verified JWT.
2. `before_tool_callback`: Fails closed if PromptGuard blocked the turn, rejects/strips spoofed
   `customer_id` arguments, and records `tool_trajectory` for eval/audit inspection.
3. `after_model_callback`: Runs `CitationVerifier` on structured LLM replies so unverified
   or hallucinated citations are stripped before reaching the customer (INV-07).
"""

from __future__ import annotations

import json
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_response import LlmResponse
from google.adk.tools import FunctionTool, ToolContext
from google.adk.tools.base_tool import BaseTool
from google.genai import types as genai_types

from ecom_support.a2a import A2AClient
from ecom_support.models import Citation, CorpusTier, KnowledgeChunk, ShippingAddress
from services.orders_gateway.gateway import OrdersGateway
from services.support_agent.citation_verifier import CitationVerifier
from services.support_agent.guardrails import PromptGuard
from services.support_agent.retriever import HybridRetriever


def enforce_tool_identity_callback(
    tool: BaseTool,
    args: dict[str, Any],
    tool_context: ToolContext,
) -> dict[str, Any] | None:
    """ADK `before_tool_callback` enforcing guard short-circuit, INV-02 ACLs, and trajectory logging."""
    if tool_context.state.get("guard_blocked"):
        return {
            "blocked": True,
            "error": "Tool execution denied because the turn failed PromptGuard / Model Armor screening.",
        }

    # Defense-in-depth: prevent the LLM from injecting or spoofing customer_id in any tool call.
    spoofed_cid = args.pop("customer_id", None)
    auth_cid = str(tool_context.state.get("authenticated_customer_id") or "")

    trajectory = list(tool_context.state.get("tool_trajectory") or [])
    record: dict[str, Any] = {
        "tool": tool.name,
        "arg_keys": sorted(args.keys()),
        "spoofed_customer_id_stripped": spoofed_cid is not None and spoofed_cid != auth_cid,
    }
    trajectory.append(record)
    tool_context.state["tool_trajectory"] = trajectory

    if spoofed_cid is not None and spoofed_cid != auth_cid:
        return {
            "blocked": True,
            "error": f"Security policy violation (INV-02): customer_id cannot be overridden by model arguments.",
        }

    # Returning None allows ADK to proceed with calling the underlying tool.
    return None


def verify_citations_after_model_callback(
    callback_context: CallbackContext,
    llm_response: LlmResponse,
) -> LlmResponse | None:
    """ADK `after_model_callback` that strips unverified citations from structured JSON model output."""
    if llm_response is None or llm_response.content is None or not llm_response.content.parts:
        return None

    raw_chunks = callback_context.state.get("retrieved_chunks_raw") or []
    chunks = [KnowledgeChunk.model_validate(c) if isinstance(c, dict) else c for c in raw_chunks]
    verifier = CitationVerifier()

    modified = False
    new_parts: list[genai_types.Part] = []
    for part in llm_response.content.parts:
        text = getattr(part, "text", None)
        if not text:
            new_parts.append(part)
            continue
        stripped = text.strip()
        if not stripped.startswith("{"):
            new_parts.append(part)
            continue
        try:
            payload = json.loads(stripped)
        except Exception:
            new_parts.append(part)
            continue

        raw_cites = payload.get("citations")
        if isinstance(raw_cites, list):
            drafts: list[Citation] = []
            for item in raw_cites:
                try:
                    drafts.append(
                        Citation(
                            doc_id=str(item["doc_id"]),
                            title=str(item.get("title", "")),
                            section=str(item.get("section", "General")),
                            quote=str(item.get("quote", "")),
                            corpus_tier=CorpusTier(item.get("corpus_tier", CorpusTier.POLICY_MANUAL.value)),
                        )
                    )
                except Exception:
                    continue
            verified = [
                c.model_dump(mode="json")
                for c in verifier.verify_citations(drafts, chunks)
                if c.verified
            ]
            if len(verified) != len(raw_cites):
                modified = True
            payload["citations"] = verified
            new_parts.append(genai_types.Part(text=json.dumps(payload)))
        else:
            new_parts.append(part)

    if not modified:
        return None
    return LlmResponse(content=genai_types.Content(role=llm_response.content.role or "model", parts=new_parts))


def build_support_function_tools(
    *,
    retriever: HybridRetriever,
    gateway: OrdersGateway,
    guard: PromptGuard,
    orders_a2a_client: A2AClient | None = None,
) -> list[FunctionTool]:
    """Create typed Google ADK FunctionTools bound to the retriever, gateway, and optional A2A client."""

    def search_policy_and_tickets(
        query: str,
        sku: str = "",
        tool_context: ToolContext | None = None,
    ) -> dict[str, Any]:
        """Search EU Tier-1 store policies/manuals and PII-scrubbed Tier-2 historical tickets."""
        if tool_context is None:
            raise ValueError("ADK ToolContext is required for ACL-scoped retrieval.")
        country_code = str(tool_context.state.get("country_code", "EU"))
        customer_id = str(tool_context.state.get("authenticated_customer_id", ""))
        chunks = retriever.search(
            query=query,
            country_code=country_code,
            customer_id=customer_id,
            sku=sku.upper() if sku else None,
        )
        tool_context.state["retrieved_chunks_raw"] = [c.model_dump(mode="json") for c in chunks]
        formatted: list[dict[str, Any]] = []
        for ch in chunks:
            safe_content = (
                guard.sanitize_retrieved_ticket(ch.doc_id, ch.content)
                if ch.corpus_tier == CorpusTier.HISTORICAL_TICKET
                else ch.content
            )
            formatted.append(
                {
                    "doc_id": ch.doc_id,
                    "title": ch.title,
                    "section": ch.section,
                    "corpus_tier": ch.corpus_tier.value,
                    "version": ch.version,
                    "content": safe_content,
                }
            )
        tool_context.state["formatted_chunks"] = formatted
        return {"chunks": formatted}

    async def list_my_orders(
        limit: int = 5,
        tool_context: ToolContext | None = None,
    ) -> dict[str, Any]:
        """List recent orders owned by the currently authenticated customer."""
        if tool_context is None:
            raise ValueError("ADK ToolContext is required for ACL-scoped order lookup.")
        customer_id = str(tool_context.state.get("authenticated_customer_id", ""))
        if orders_a2a_client is not None:
            res = await orders_a2a_client.invoke_skill(
                skill="list_customer_orders",
                payload={"limit": limit},
                metadata={"authenticated_customer_id": customer_id},
                context_id=str(tool_context.state.get("session_id", "")),
            )
            orders_raw = res.get("orders", [])
            a2a_calls = list(tool_context.state.get("a2a_calls") or [])
            a2a_calls.append({"agent": "eu-orders-gateway-agent", "skill": "list_customer_orders"})
            tool_context.state["a2a_calls"] = a2a_calls
        else:
            orders = gateway.list_customer_orders(customer_id=customer_id, limit=limit)
            orders_raw = [o.model_dump(mode="json") for o in orders]
        tool_context.state["orders_payload"] = orders_raw
        return {"orders": orders_raw}

    async def propose_refund_action(
        order_id: str,
        reason: str,
        defective_claim: bool = False,
        tool_context: ToolContext | None = None,
    ) -> dict[str, Any]:
        """Create a non-mutating PROPOSED refund ActionProposal after deterministic policy checks."""
        if tool_context is None:
            raise ValueError("ADK ToolContext is required for refund proposals.")
        customer_id = str(tool_context.state.get("authenticated_customer_id", ""))
        session_id = str(tool_context.state.get("session_id", ""))
        turn_index = int(tool_context.state.get("next_turn_index", 0))
        cited_ids = [c["doc_id"] for c in (tool_context.state.get("verified_citations") or [])] or None

        if orders_a2a_client is not None:
            res = await orders_a2a_client.invoke_skill(
                skill="propose_refund",
                payload={
                    "session_id": session_id,
                    "order_id": order_id,
                    "reason": reason,
                    "defective_claim": defective_claim,
                    "cited_doc_ids": cited_ids or [],
                    "turn_index": turn_index,
                },
                metadata={"authenticated_customer_id": customer_id},
                context_id=session_id,
            )
            a2a_calls = list(tool_context.state.get("a2a_calls") or [])
            a2a_calls.append({"agent": "eu-orders-gateway-agent", "skill": "propose_refund"})
            tool_context.state["a2a_calls"] = a2a_calls
            if res.get("proposal"):
                tool_context.state["action_proposal"] = res["proposal"]
            return res

        check, proposal = gateway.propose_refund(
            session_id=session_id,
            customer_id=customer_id,
            order_id=order_id,
            reason=reason,
            defective_claim=defective_claim,
            cited_doc_ids=cited_ids,
            turn_index=turn_index,
        )
        prop_dict = proposal.model_dump(mode="json") if proposal else None
        if prop_dict:
            tool_context.state["action_proposal"] = prop_dict
        return {"check": check.model_dump(mode="json"), "proposal": prop_dict}

    async def propose_address_update_action(
        order_id: str,
        street: str,
        city: str,
        postal_code: str,
        country_code: str,
        tool_context: ToolContext | None = None,
    ) -> dict[str, Any]:
        """Create a non-mutating PROPOSED shipping address change ActionProposal."""
        if tool_context is None:
            raise ValueError("ADK ToolContext is required for address update proposals.")
        customer_id = str(tool_context.state.get("authenticated_customer_id", ""))
        session_id = str(tool_context.state.get("session_id", ""))
        turn_index = int(tool_context.state.get("next_turn_index", 0))
        cited_ids = [c["doc_id"] for c in (tool_context.state.get("verified_citations") or [])] or None
        addr = ShippingAddress(
            street=street, city=city, postal_code=postal_code, country_code=country_code
        )

        if orders_a2a_client is not None:
            res = await orders_a2a_client.invoke_skill(
                skill="propose_address_update",
                payload={
                    "session_id": session_id,
                    "order_id": order_id,
                    "new_address": addr.model_dump(mode="json"),
                    "cited_doc_ids": cited_ids or [],
                    "turn_index": turn_index,
                },
                metadata={"authenticated_customer_id": customer_id},
                context_id=session_id,
            )
            a2a_calls = list(tool_context.state.get("a2a_calls") or [])
            a2a_calls.append({"agent": "eu-orders-gateway-agent", "skill": "propose_address_update"})
            tool_context.state["a2a_calls"] = a2a_calls
            if res.get("proposal"):
                tool_context.state["action_proposal"] = res["proposal"]
            return res

        check, proposal = gateway.propose_address_update(
            session_id=session_id,
            customer_id=customer_id,
            order_id=order_id,
            new_address=addr,
            cited_doc_ids=cited_ids,
            turn_index=turn_index,
        )
        prop_dict = proposal.model_dump(mode="json") if proposal else None
        if prop_dict:
            tool_context.state["action_proposal"] = prop_dict
        return {"check": check.model_dump(mode="json"), "proposal": prop_dict}

    return [
        FunctionTool(search_policy_and_tickets),
        FunctionTool(list_my_orders),
        FunctionTool(propose_refund_action),
        FunctionTool(propose_address_update_action),
    ]
