"""Contract-first Pydantic domain models aligned with SPEC-CON-005."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class CorpusTier(str, Enum):
    POLICY_MANUAL = "POLICY_MANUAL"
    HISTORICAL_TICKET = "HISTORICAL_TICKET"


class KnowledgeDocumentInput(BaseModel):
    doc_id: str
    title: str
    corpus_tier: CorpusTier
    country_code: str = "EU"
    sku: str | None = None
    version: int = 1
    effective_date: str = ""
    customer_scope_id: str | None = None
    content: str


class KnowledgeChunk(BaseModel):
    chunk_id: str = Field(default_factory=lambda: str(uuid4()))
    doc_id: str
    title: str
    section: str = "General"
    corpus_tier: CorpusTier
    country_code: str = "EU"
    sku: str | None = None
    version: int = 1
    active: bool = True
    customer_scope_id: str | None = None
    content: str
    embedding: list[float] = Field(default_factory=list)
    score: float = 0.0


class Citation(BaseModel):
    doc_id: str
    title: str
    section: str
    quote: str
    corpus_tier: CorpusTier
    verified: bool = False


class OrderStatus(str, Enum):
    PLACED = "PLACED"
    PROCESSING = "PROCESSING"
    SHIPPED = "SHIPPED"
    DELIVERED = "DELIVERED"
    REFUNDED = "REFUNDED"
    CANCELLED = "CANCELLED"


class OrderItem(BaseModel):
    sku: str
    name: str
    quantity: int = 1
    unit_price_eur: float
    category: str = "general"
    non_returnable: bool = False


class ShippingAddress(BaseModel):
    street: str
    city: str
    postal_code: str
    country_code: str


class Customer(BaseModel):
    customer_id: str
    full_name: str
    email: str
    country_code: str = "DE"
    refunds_last_30d: int = 0


class Order(BaseModel):
    order_id: str
    customer_id: str
    status: OrderStatus
    total_eur: float
    country_code: str
    shipping_address: ShippingAddress
    items: list[OrderItem] = Field(default_factory=list)
    placed_at: datetime
    delivered_at: datetime | None = None


class ActionType(str, Enum):
    ISSUE_REFUND = "ISSUE_REFUND"
    UPDATE_SHIPPING_ADDRESS = "UPDATE_SHIPPING_ADDRESS"


class ProposalStatus(str, Enum):
    PROPOSED = "PROPOSED"
    AUTO_EXECUTED = "AUTO_EXECUTED"
    PENDING_HUMAN_REVIEW = "PENDING_HUMAN_REVIEW"
    APPROVED_BY_HUMAN = "APPROVED_BY_HUMAN"
    REJECTED_BY_HUMAN = "REJECTED_BY_HUMAN"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


class PolicyCheckResult(BaseModel):
    eligible: bool
    denial_reason: str = ""
    policy_doc_id: str = "POL-RET-EU-001"
    policy_version: str = "2.0"
    computed_amount_eur: float = 0.0
    risk_flags: list[str] = Field(default_factory=list)


class ActionProposal(BaseModel):
    proposal_id: str = Field(default_factory=lambda: str(uuid4()))
    session_id: str
    customer_id: str
    order_id: str
    action_type: ActionType
    amount_eur: float = 0.0
    payload: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str
    policy_version: str = "2.0"
    cited_doc_ids: list[str] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)
    status: ProposalStatus = ProposalStatus.PROPOSED
    created_at: datetime = Field(default_factory=utc_now)
    expires_at: datetime


class HitlReviewTask(BaseModel):
    task_id: str = Field(default_factory=lambda: str(uuid4()))
    proposal_id: str
    session_id: str
    order_id: str
    customer_id: str
    amount_eur: float
    risk_flags: list[str] = Field(default_factory=list)
    status: Literal["PENDING_HUMAN_REVIEW", "APPROVED_BY_HUMAN", "REJECTED_BY_HUMAN"] = "PENDING_HUMAN_REVIEW"
    reviewer_email: str = ""
    decision_notes: str = ""
    created_at: datetime = Field(default_factory=utc_now)
    decided_at: datetime | None = None


class AuditEvent(BaseModel):
    event_id: str = Field(default_factory=lambda: str(uuid4()))
    session_id: str
    customer_id_hash: str
    order_id: str = ""
    action_type: str
    decision: str
    policy_version: str = "2.0"
    cited_doc_ids: list[str] = Field(default_factory=list)
    idempotency_key: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class GuardResult(BaseModel):
    allowed: bool = True
    injection_detected: bool = False
    reason: str = ""
    sanitized_text: str = ""


class DlpRedactionResult(BaseModel):
    scrubbed_text: str
    findings_count: int = 0
    info_types_found: list[str] = Field(default_factory=list)


class TurnTimings(BaseModel):
    guard_ms: int = 0
    retrieve_ms: int = 0
    llm_ms: int = 0
    tool_ms: int = 0
    total_ms: int = 0


class SupportTurnRecord(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    session_id: str
    turn_index: int
    speaker: Literal["customer", "assistant", "system"]
    message_text: str
    citations: list[Citation] = Field(default_factory=list)
    proposal_id: str | None = None
    timings: TurnTimings | None = None
    created_at: datetime = Field(default_factory=utc_now)


class CreateSessionRequest(BaseModel):
    customer_id: str = ""


class CustomerTurnRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


class ConfirmActionRequest(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=128)


class HitlDecisionRequest(BaseModel):
    decision: Literal["APPROVE", "REJECT"]
    notes: str = ""
