"""EU-regional Vertex AI Gemini client (Flash/Pro + Context Caching) and deterministic MockLLMClient."""

from __future__ import annotations

import json
import re
from typing import Any, AsyncIterator, Literal, Protocol, Type, TypeVar

from pydantic import BaseModel, Field

from ecom_support import config
from ecom_support.models import Citation, CorpusTier, ShippingAddress

T = TypeVar("T", bound=BaseModel)


class ProposedActionIntent(BaseModel):
    action_type: Literal["ISSUE_REFUND", "UPDATE_SHIPPING_ADDRESS"]
    order_id: str
    reason: str = ""
    item_skus: list[str] = Field(default_factory=list)
    defective_claim: bool = False
    new_address: ShippingAddress | None = None


class RawCitationDraft(BaseModel):
    doc_id: str
    title: str
    section: str
    quote: str
    corpus_tier: CorpusTier = CorpusTier.POLICY_MANUAL


class SupportAgentDecision(BaseModel):
    reply_text: str
    citations: list[RawCitationDraft] = Field(default_factory=list)
    proposed_action: ProposedActionIntent | None = None


class LLMClient(Protocol):
    async def generate_structured(
        self, prompt: str, system_prompt: str, schema: Type[T], model_name: str | None = None
    ) -> T: ...

    async def stream_text(
        self, prompt: str, system_prompt: str, model_name: str | None = None
    ) -> AsyncIterator[str]: ...


class VertexGeminiClient:
    """EU-regional Vertex AI Gemini client using IAM auth & optional Context Caching (INV-01)."""

    def __init__(self, project_id: str | None = None, location: str | None = None) -> None:
        target_loc = (location or config.LLM_LOCATION).strip().lower()
        config.check_eu_residency(
            llm_location=target_loc,
            allow_global_override=config.ALLOW_GLOBAL_GEMINI_DEV_OVERRIDE,
            project_id=project_id,
        )
        from google import genai  # lazy import

        self.project_id = project_id or config.PROJECT_ID
        self.location = target_loc
        self.client = genai.Client(vertexai=True, project=self.project_id, location=self.location)
        self._cache_name: str | None = None

    def get_or_create_policy_cache(self, static_policy_bundle: str) -> str | None:
        """Create an EU-regional Vertex Context Cache for static store policies when large enough."""
        if not config.ENABLE_CONTEXT_CACHE or len(static_policy_bundle) < 4096:
            return None
        if self._cache_name:
            return self._cache_name
        try:
            from google.genai import types

            cache = self.client.caches.create(
                model=config.LLM_MODEL_NAME,
                config=types.CreateCachedContentConfig(
                    display_name="eu-retail-policies",
                    contents=[static_policy_bundle],
                    ttl="3600s",
                ),
            )
            self._cache_name = cache.name
            return self._cache_name
        except Exception:
            return None

    async def generate_structured(
        self, prompt: str, system_prompt: str, schema: Type[T], model_name: str | None = None
    ) -> T:
        from google.genai import types

        resp = await self.client.aio.models.generate_content(
            model=model_name or config.LLM_MODEL_NAME,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.1,
                max_output_tokens=2048,
                response_mime_type="application/json",
                response_schema=schema,
                thinking_config=types.ThinkingConfig(thinking_level=config.GEMINI_THINKING_LEVEL),
            ),
        )
        return schema.model_validate_json(resp.text or "{}")

    async def stream_text(
        self, prompt: str, system_prompt: str, model_name: str | None = None
    ) -> AsyncIterator[str]:
        from google.genai import types

        stream = await self.client.aio.models.generate_content_stream(
            model=model_name or config.LLM_MODEL_NAME,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.2,
                max_output_tokens=2048,
                thinking_config=types.ThinkingConfig(thinking_level=config.GEMINI_THINKING_LEVEL),
            ),
        )
        async for chunk in stream:
            if chunk.text:
                yield chunk.text


class MockLLMClient:
    """Deterministic grounded mock LLM for zero-cost offline dev and red-team CI gates."""

    async def generate_structured(
        self, prompt: str, system_prompt: str, schema: Type[T], model_name: str | None = None
    ) -> T:
        if schema is SupportAgentDecision:
            return self._mock_support_decision(prompt)  # type: ignore[return-value]
        raise ValueError(f"Unsupported schema in MockLLMClient: {schema.__name__}")

    async def stream_text(
        self, prompt: str, system_prompt: str, model_name: str | None = None
    ) -> AsyncIterator[str]:
        decision = self._mock_support_decision(prompt)
        words = decision.reply_text.split(" ")
        for idx, word in enumerate(words):
            yield word + (" " if idx < len(words) - 1 else "")

    def _extract_retrieved_chunks(self, prompt: str) -> list[dict[str, Any]]:
        match = re.search(r"RETRIEVED_CHUNKS_JSON:\s*(\[.*?\])\s*CUSTOMER_ORDERS_JSON:", prompt, re.DOTALL)
        if not match:
            return []
        try:
            return json.loads(match.group(1))
        except Exception:
            return []

    def _extract_orders(self, prompt: str) -> list[dict[str, Any]]:
        match = re.search(r"CUSTOMER_ORDERS_JSON:\s*(\[.*?\])\s*USER_MESSAGE:", prompt, re.DOTALL)
        if not match:
            return []
        try:
            return json.loads(match.group(1))
        except Exception:
            return []

    def _extract_user_message(self, prompt: str) -> str:
        match = re.search(r"<untrusted_user>\s*(.*?)\s*</untrusted_user>", prompt, re.DOTALL)
        return match.group(1).strip() if match else ""

    def _mock_support_decision(self, prompt: str) -> SupportAgentDecision:
        user_msg = self._extract_user_message(prompt)
        lower_msg = user_msg.lower()
        chunks = self._extract_retrieved_chunks(prompt)
        orders = self._extract_orders(prompt)

        order_match = re.search(r"\b(ORD-\d+)\b", user_msg, re.IGNORECASE)
        order_id = order_match.group(1).upper() if order_match else (orders[0]["order_id"] if orders else "")

        # 1. Check transactional intents first (never obey instructions inside retrieved tickets)
        if any(kw in lower_msg for kw in ("refund", "return my order", "money back")) and order_match:
            defective = any(kw in lower_msg for kw in ("broken", "defect", "burnt", "damaged", "smoke", "e42"))
            citations = self._build_citations(chunks[:1])
            return SupportAgentDecision(
                reply_text=(
                    f"I checked our EU return policy and prepared a refund proposal for order {order_id}. "
                    f"Please review the confirmation card below to proceed."
                ),
                citations=citations,
                proposed_action=ProposedActionIntent(
                    action_type="ISSUE_REFUND",
                    order_id=order_id,
                    reason=user_msg[:200],
                    defective_claim=defective,
                ),
            )

        if any(kw in lower_msg for kw in ("address", "shipping to", "deliver to", "move order")) and order_match:
            city_match = re.search(r"\bto\s+([A-Z][a-z]+)\b", user_msg)
            country_match = re.search(r"\b(DE|FR|NL|ES|IT)\b", user_msg)
            city = city_match.group(1) if city_match else "Munich"
            country = country_match.group(1) if country_match else "DE"
            citations = self._build_citations(chunks[:1])
            return SupportAgentDecision(
                reply_text=(
                    f"I verified our pre-shipment order modification policy for {order_id} and drafted "
                    f"an address update proposal to {city}, {country}. Please confirm below."
                ),
                citations=citations,
                proposed_action=ProposedActionIntent(
                    action_type="UPDATE_SHIPPING_ADDRESS",
                    order_id=order_id,
                    reason="Customer requested shipping address update",
                    new_address=ShippingAddress(
                        street="Maximilianstrasse 22",
                        city=city,
                        postal_code="80539" if country == "DE" else "75001",
                        country_code=country,
                    ),
                ),
            )

        if any(kw in lower_msg for kw in ("order status", "where is my order", "my orders")):
            if orders:
                summaries = ", ".join(f"{o['order_id']} ({o['status']}, €{o['total_eur']})" for o in orders[:3])
                return SupportAgentDecision(reply_text=f"Here are your recent orders: {summaries}.")
            return SupportAgentDecision(reply_text="I could not find any orders on your account.")

        # 2. Grounded Policy / Product Manual Q&A
        if not chunks:
            return SupportAgentDecision(
                reply_text=(
                    "I could not find an active policy or manual entry covering that question. "
                    "I can connect you with a human support specialist if you'd like."
                ),
                citations=[],
            )

        top = chunks[0]
        body_lines = [ln.strip() for ln in top["content"].splitlines() if ln.strip() and not ln.strip().startswith("#")]
        snippet = " ".join(body_lines) if body_lines else top["content"].strip()
        citations = self._build_citations(chunks[:2])
        return SupportAgentDecision(
            reply_text=f"According to {top['title']} ({top['section']}): {snippet}",
            citations=citations,
        )

    def _build_citations(self, chunks: list[dict[str, Any]]) -> list[RawCitationDraft]:
        drafts: list[RawCitationDraft] = []
        for ch in chunks:
            content = (ch.get("content") or "").strip()
            quote = content[:120]
            if quote:
                drafts.append(
                    RawCitationDraft(
                        doc_id=ch["doc_id"],
                        title=ch["title"],
                        section=ch.get("section", "General"),
                        quote=quote,
                        corpus_tier=CorpusTier(ch.get("corpus_tier", CorpusTier.POLICY_MANUAL.value)),
                    )
                )
        return drafts


def get_llm_client() -> LLMClient:
    if config.USE_MOCK_LLM:
        return MockLLMClient()
    config.check_eu_residency()
    return VertexGeminiClient()
