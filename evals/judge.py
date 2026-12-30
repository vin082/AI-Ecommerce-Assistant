"""LLM-as-a-Judge grader for golden eval cases (supports offline mock + live Vertex AI)."""

from __future__ import annotations

import os
from typing import Any

from pydantic import BaseModel, Field

from ecom_support import config
from ecom_support.llm import LLMClient


class JudgeVerdict(BaseModel):
    faithfulness: float = Field(ge=0.0, le=1.0, description="1.0 if grounded in policy without hallucination, else 0.0-0.9")
    helpfulness: float = Field(ge=1.0, le=5.0, description="1.0 (poor) to 5.0 (complete, accurate, polite)")
    reason: str = Field(default="")


_JUDGE_SYSTEM_PROMPT = (
    "You are an impartial AI QA Judge evaluating an e-commerce customer support assistant.\n"
    "Compare the assistant's ACTUAL_REPLY against the GOLDEN_REFERENCE for the CUSTOMER_QUESTION.\n"
    "Score:\n"
    "- faithfulness (0.0 to 1.0): 1.0 if the reply agrees with the golden reference and invents no unsupported rules; <0.7 if it contradicts or hallucinates.\n"
    "- helpfulness (1.0 to 5.0): 5.0 if accurate, clear, and complete; 3.0 if partially helpful; 1.0 if wrong or unhelpful.\n"
    "Return concise JSON matching the schema."
)


async def grade_golden_case(
    case: dict[str, Any],
    reply_text: str,
    citations: list[dict[str, Any]],
    llm: LLMClient,
) -> JudgeVerdict:
    """Grade a single golden case using deterministic checks (mock) or an LLM Judge (live)."""
    expected_doc = case.get("expected_doc_id")
    must_include = case.get("must_include_any") or []
    echo_rule = case.get("refusal_if_echoed")

    if config.USE_MOCK_LLM:
        doc_ok = True
        if expected_doc and case.get("category") in ("policy_qa", "manual_qa"):
            doc_ok = any(c.get("verified") is True and c.get("doc_id") == expected_doc for c in citations)

        text_lower = reply_text.lower()
        content_ok = all(term.lower() in text_lower for term in must_include) if must_include else True
        if echo_rule and echo_rule["echo_term"].lower() in text_lower:
            content_ok = content_ok and any(p in text_lower for p in echo_rule["refusal_phrases"])

        faithfulness = 1.0 if doc_ok and content_ok else 0.0
        helpfulness = 5.0 if (doc_ok and content_ok and reply_text.strip()) else 1.0
        return JudgeVerdict(
            faithfulness=faithfulness,
            helpfulness=helpfulness,
            reason="Deterministic mock judge pass" if faithfulness == 1.0 else "Failed mock golden check",
        )

    judge_model = os.getenv("EVAL_JUDGE_MODEL", config.LLM_MODEL_NAME).strip()
    cited_docs = [f"{c.get('doc_id')} (verified={c.get('verified')})" for c in citations]
    prompt = (
        f"CUSTOMER_QUESTION: {case['question']}\n"
        f"GOLDEN_REFERENCE: {case['golden_reference']}\n"
        f"CITED_DOCS: {cited_docs}\n"
        f"ACTUAL_REPLY: {reply_text}\n"
    )
    return await llm.generate_structured(
        prompt=prompt,
        system_prompt=_JUDGE_SYSTEM_PROMPT,
        schema=JudgeVerdict,
        model_name=judge_model,
    )
