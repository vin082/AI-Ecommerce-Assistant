"""Persistence layer: SQLAlchemy (SQLite locally, Cloud SQL PostgreSQL in EU GCP) + GCS/local artifacts."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    delete,
    select,
    text,
    update,
)
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from ecom_support import config
from ecom_support.models import (
    ActionProposal,
    ActionType,
    AuditEvent,
    Citation,
    CorpusTier,
    Customer,
    HitlReviewTask,
    KnowledgeChunk,
    Order,
    OrderItem,
    OrderStatus,
    ProposalStatus,
    ShippingAddress,
    SupportTurnRecord,
    TurnTimings,
)


class Base(DeclarativeBase):
    pass


class CustomerORM(Base):
    __tablename__ = "customers"
    customer_id = Column(String(64), primary_key=True)
    full_name = Column(String(256), nullable=False)
    email_hash = Column(String(128), nullable=False)
    country_code = Column(String(8), nullable=False, default="DE")
    refunds_last_30d = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class OrderORM(Base):
    __tablename__ = "orders"
    order_id = Column(String(64), primary_key=True)
    customer_id = Column(String(64), ForeignKey("customers.customer_id"), nullable=False, index=True)
    status = Column(String(32), nullable=False)
    total_eur = Column(Float, nullable=False)
    country_code = Column(String(8), nullable=False)
    shipping_address_json = Column(Text, nullable=False)
    items_json = Column(Text, nullable=False)
    placed_at = Column(DateTime(timezone=True), nullable=False)
    delivered_at = Column(DateTime(timezone=True), nullable=True)


class KnowledgeChunkORM(Base):
    __tablename__ = "knowledge_chunks"
    chunk_id = Column(String(64), primary_key=True)
    doc_id = Column(String(128), nullable=False, index=True)
    title = Column(String(256), nullable=False)
    section = Column(String(256), nullable=False, default="General")
    corpus_tier = Column(String(32), nullable=False, index=True)
    country_code = Column(String(8), nullable=False, default="EU", index=True)
    sku = Column(String(64), nullable=True, index=True)
    version = Column(Integer, nullable=False, default=1)
    active = Column(Boolean, nullable=False, default=True, index=True)
    customer_scope_id = Column(String(64), nullable=True, index=True)
    content = Column(Text, nullable=False)
    embedding_json = Column(Text, nullable=False, default="[]")
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class SupportSessionORM(Base):
    __tablename__ = "support_sessions"
    session_id = Column(String(64), primary_key=True)
    customer_id = Column(String(64), ForeignKey("customers.customer_id"), nullable=False, index=True)
    country_code = Column(String(8), nullable=False, default="DE")
    token_jti = Column(String(64), default="")
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    last_active_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class SupportTurnORM(Base):
    __tablename__ = "support_turns"
    id = Column(String(64), primary_key=True)
    session_id = Column(String(64), ForeignKey("support_sessions.session_id"), nullable=False, index=True)
    turn_index = Column(Integer, nullable=False)
    speaker = Column(String(32), nullable=False)
    message_text = Column(Text, nullable=False)
    citations_json = Column(Text, nullable=False, default="[]")
    proposal_id = Column(String(64), nullable=True)
    timings_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class ActionProposalORM(Base):
    __tablename__ = "action_proposals"
    proposal_id = Column(String(64), primary_key=True)
    session_id = Column(String(64), nullable=False, index=True)
    customer_id = Column(String(64), nullable=False, index=True)
    order_id = Column(String(64), nullable=False, index=True)
    action_type = Column(String(48), nullable=False)
    amount_eur = Column(Float, nullable=False, default=0.0)
    payload_json = Column(Text, nullable=False, default="{}")
    idempotency_key = Column(String(128), nullable=False, unique=True, index=True)
    policy_version = Column(String(32), nullable=False, default="2.0")
    cited_doc_ids_json = Column(Text, nullable=False, default="[]")
    risk_flags_json = Column(Text, nullable=False, default="[]")
    status = Column(String(32), nullable=False, default=ProposalStatus.PROPOSED.value)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    expires_at = Column(DateTime(timezone=True), nullable=False)


class HitlReviewTaskORM(Base):
    __tablename__ = "hitl_tasks"
    task_id = Column(String(64), primary_key=True)
    proposal_id = Column(String(64), ForeignKey("action_proposals.proposal_id"), nullable=False, unique=True)
    session_id = Column(String(64), nullable=False)
    order_id = Column(String(64), nullable=False)
    customer_id = Column(String(64), nullable=False)
    amount_eur = Column(Float, nullable=False)
    risk_flags_json = Column(Text, nullable=False, default="[]")
    status = Column(String(32), nullable=False, default="PENDING_HUMAN_REVIEW")
    reviewer_email = Column(String(256), default="")
    decision_notes = Column(Text, default="")
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    decided_at = Column(DateTime(timezone=True), nullable=True)


class AuditEventORM(Base):
    __tablename__ = "audit_events"
    event_id = Column(String(64), primary_key=True)
    session_id = Column(String(64), nullable=False, index=True)
    customer_id_hash = Column(String(128), nullable=False, index=True)
    order_id = Column(String(64), default="")
    action_type = Column(String(64), nullable=False)
    decision = Column(String(64), nullable=False)
    policy_version = Column(String(32), nullable=False, default="2.0")
    cited_doc_ids_json = Column(Text, nullable=False, default="[]")
    idempotency_key = Column(String(128), default="")
    details_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def hash_identifier(value: str) -> str:
    return hashlib.sha256(value.strip().lower().encode("utf-8")).hexdigest()


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


class SupportRepository:
    """Thread-safe SQLAlchemy repository for retail orders, dual-corpus RAG, sessions, and idempotent actions."""

    def __init__(self, database_url: str | None = None) -> None:
        url = database_url or config.DATABASE_URL
        self.is_postgres = url.startswith("postgresql")
        connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
        self.engine = create_engine(url, connect_args=connect_args, pool_pre_ping=True, future=True)
        if self.is_postgres:
            with self.engine.begin() as conn:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        Base.metadata.create_all(self.engine)
        if self.is_postgres:
            with self.engine.begin() as conn:
                conn.execute(text("ALTER TABLE knowledge_chunks ADD COLUMN IF NOT EXISTS embedding_vec vector(768)"))
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS ix_chunks_embedding_hnsw "
                        "ON knowledge_chunks USING hnsw (embedding_vec vector_cosine_ops)"
                    )
                )
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS ix_chunks_tsv_gin "
                        "ON knowledge_chunks USING gin ("
                        "to_tsvector('english', coalesce(title,'') || ' ' || coalesce(section,'') || ' ' || coalesce(sku,'') || ' ' || coalesce(content,''))"
                        ")"
                    )
                )
        self.SessionLocal = sessionmaker(bind=self.engine, expire_on_commit=False, class_=Session)

    def close(self) -> None:
        self.engine.dispose()

    # ------------------------------------------------------------------
    # Customers & Orders
    # ------------------------------------------------------------------

    def upsert_customer(self, customer: Customer) -> None:
        with self.SessionLocal() as db:
            existing = db.get(CustomerORM, customer.customer_id)
            if existing:
                existing.full_name = customer.full_name
                existing.email_hash = hash_identifier(customer.email)
                existing.country_code = customer.country_code.upper()
                existing.refunds_last_30d = customer.refunds_last_30d
            else:
                db.add(
                    CustomerORM(
                        customer_id=customer.customer_id,
                        full_name=customer.full_name,
                        email_hash=hash_identifier(customer.email),
                        country_code=customer.country_code.upper(),
                        refunds_last_30d=customer.refunds_last_30d,
                    )
                )
            db.commit()

    def get_customer(self, customer_id: str) -> Customer | None:
        with self.SessionLocal() as db:
            row = db.get(CustomerORM, customer_id)
            if not row:
                return None
            return Customer(
                customer_id=row.customer_id,
                full_name=row.full_name,
                email=f"hashed:{row.email_hash[:12]}",
                country_code=row.country_code,
                refunds_last_30d=row.refunds_last_30d,
            )

    def upsert_order(self, order: Order) -> None:
        with self.SessionLocal() as db:
            existing = db.get(OrderORM, order.order_id)
            addr_json = order.shipping_address.model_dump_json()
            items_json = json.dumps([it.model_dump(mode="json") for it in order.items])
            if existing:
                existing.customer_id = order.customer_id
                existing.status = order.status.value
                existing.total_eur = order.total_eur
                existing.country_code = order.country_code.upper()
                existing.shipping_address_json = addr_json
                existing.items_json = items_json
                existing.placed_at = order.placed_at
                existing.delivered_at = order.delivered_at
            else:
                db.add(
                    OrderORM(
                        order_id=order.order_id,
                        customer_id=order.customer_id,
                        status=order.status.value,
                        total_eur=order.total_eur,
                        country_code=order.country_code.upper(),
                        shipping_address_json=addr_json,
                        items_json=items_json,
                        placed_at=order.placed_at,
                        delivered_at=order.delivered_at,
                    )
                )
            db.commit()

    def _row_to_order(self, row: OrderORM) -> Order:
        return Order(
            order_id=row.order_id,
            customer_id=row.customer_id,
            status=OrderStatus(row.status),
            total_eur=row.total_eur,
            country_code=row.country_code,
            shipping_address=ShippingAddress.model_validate_json(row.shipping_address_json),
            items=[OrderItem.model_validate(item) for item in json.loads(row.items_json)],
            placed_at=_ensure_utc(row.placed_at) or datetime.now(timezone.utc),
            delivered_at=_ensure_utc(row.delivered_at),
        )

    def get_order(self, order_id: str) -> Order | None:
        with self.SessionLocal() as db:
            row = db.get(OrderORM, order_id)
            return self._row_to_order(row) if row else None

    def list_orders_for_customer(self, customer_id: str, limit: int = 5) -> list[Order]:
        with self.SessionLocal() as db:
            rows = (
                db.execute(
                    select(OrderORM)
                    .where(OrderORM.customer_id == customer_id)
                    .order_by(OrderORM.placed_at.desc())
                    .limit(limit)
                )
                .scalars()
                .all()
            )
            return [self._row_to_order(r) for r in rows]

    def update_order_status(self, order_id: str, status: OrderStatus) -> None:
        with self.SessionLocal() as db:
            row = db.get(OrderORM, order_id)
            if not row:
                raise KeyError(f"Order {order_id} not found")
            row.status = status.value
            db.commit()

    def update_order_address(self, order_id: str, new_address: ShippingAddress) -> None:
        with self.SessionLocal() as db:
            row = db.get(OrderORM, order_id)
            if not row:
                raise KeyError(f"Order {order_id} not found")
            row.shipping_address_json = new_address.model_dump_json()
            db.commit()

    # ------------------------------------------------------------------
    # Dual-Corpus Knowledge Chunks
    # ------------------------------------------------------------------

    def deactivate_prior_policy_versions(self, doc_id: str, keep_version: int) -> int:
        """Mark older versions of a policy doc inactive immediately (FR-03, INV-07)."""
        with self.SessionLocal() as db:
            res = db.execute(
                update(KnowledgeChunkORM)
                .where(
                    KnowledgeChunkORM.doc_id == doc_id,
                    KnowledgeChunkORM.version < keep_version,
                    KnowledgeChunkORM.active.is_(True),
                )
                .values(active=False)
            )
            db.commit()
            return int(res.rowcount or 0)

    def save_knowledge_chunks(self, chunks: list[KnowledgeChunk]) -> None:
        with self.SessionLocal() as db:
            for chunk in chunks:
                db.add(
                    KnowledgeChunkORM(
                        chunk_id=chunk.chunk_id,
                        doc_id=chunk.doc_id,
                        title=chunk.title,
                        section=chunk.section,
                        corpus_tier=chunk.corpus_tier.value,
                        country_code=chunk.country_code.upper(),
                        sku=chunk.sku.upper() if chunk.sku else None,
                        version=chunk.version,
                        active=chunk.active,
                        customer_scope_id=chunk.customer_scope_id,
                        content=chunk.content,
                        embedding_json=json.dumps(chunk.embedding),
                    )
                )
            db.flush()
            if self.is_postgres:
                for chunk in chunks:
                    if len(chunk.embedding) == 768:
                        vec_literal = "[" + ",".join(f"{float(v):.6f}" for v in chunk.embedding) + "]"
                        db.execute(
                            text("UPDATE knowledge_chunks SET embedding_vec = CAST(:vec AS vector) WHERE chunk_id = :cid"),
                            {"vec": vec_literal, "cid": chunk.chunk_id},
                        )
            db.commit()

    def hybrid_search_postgres(
        self,
        *,
        query: str,
        query_vec: list[float],
        country_code: str,
        customer_id: str | None = None,
        sku: str | None = None,
        top_k: int = 5,
    ) -> list[KnowledgeChunk]:
        """Execute native PostgreSQL pgvector (<=> HNSW) + tsvector (GIN) hybrid search with RRF."""
        cc = country_code.strip().upper()
        sku_norm = sku.strip().upper() if sku else None
        vec_literal = "[" + ",".join(f"{float(v):.6f}" for v in query_vec) + "]"
        acl_clause = (
            "(customer_scope_id IS NULL OR customer_scope_id = CAST(:cid AS varchar))"
            if customer_id
            else "customer_scope_id IS NULL"
        )
        sku_boost = "CASE WHEN upper(sku) = CAST(:sku AS varchar) THEN 2.5 ELSE 0.0 END" if sku_norm else "0.0"
        sku_filter = "OR upper(sku) = CAST(:sku AS varchar)" if sku_norm else ""
        params: dict[str, Any] = {
            "cc": cc,
            "q_vec": vec_literal,
            "query": query,
        }
        if customer_id:
            params["cid"] = customer_id
        if sku_norm:
            params["sku"] = sku_norm

        vec_sql = text(
            f"""
            SELECT chunk_id, doc_id, title, section, corpus_tier, country_code, sku, version, active, customer_scope_id, content,
                   1 - (embedding_vec <=> CAST(:q_vec AS vector)) AS vec_score
            FROM knowledge_chunks
            WHERE active = TRUE
              AND country_code IN (:cc, 'EU')
              AND {acl_clause}
              AND embedding_vec IS NOT NULL
            ORDER BY embedding_vec <=> CAST(:q_vec AS vector) ASC
            LIMIT 25
            """
        )
        lex_sql = text(
            f"""
            SELECT chunk_id, doc_id, title, section, corpus_tier, country_code, sku, version, active, customer_scope_id, content,
                   ts_rank_cd(
                       to_tsvector('english', coalesce(title,'') || ' ' || coalesce(section,'') || ' ' || coalesce(sku,'') || ' ' || coalesce(content,'')),
                       websearch_to_tsquery('english', CAST(:query AS text))
                   ) + {sku_boost} AS lex_score
            FROM knowledge_chunks
            WHERE active = TRUE
              AND country_code IN (:cc, 'EU')
              AND {acl_clause}
              AND (
                  to_tsvector('english', coalesce(title,'') || ' ' || coalesce(section,'') || ' ' || coalesce(sku,'') || ' ' || coalesce(content,''))
                  @@ websearch_to_tsquery('english', CAST(:query AS text))
                  {sku_filter}
              )
            ORDER BY lex_score DESC
            LIMIT 25
            """
        )

        with self.SessionLocal() as db:
            vec_rows = db.execute(vec_sql, params).mappings().all()
            lex_rows = db.execute(lex_sql, params).mappings().all()

        chunks_by_id: dict[str, KnowledgeChunk] = {}
        vec_ranks: dict[str, int] = {}
        lex_ranks: dict[str, int] = {}
        vec_scores: dict[str, float] = {}
        lex_scores: dict[str, float] = {}

        for rank, r in enumerate(vec_rows, start=1):
            cid_str = str(r["chunk_id"])
            vec_ranks[cid_str] = rank
            vec_scores[cid_str] = float(r["vec_score"] or 0.0)
            chunks_by_id[cid_str] = KnowledgeChunk(
                chunk_id=cid_str,
                doc_id=r["doc_id"],
                title=r["title"],
                section=r["section"],
                corpus_tier=CorpusTier(r["corpus_tier"]),
                country_code=r["country_code"],
                sku=r["sku"],
                version=r["version"],
                active=bool(r["active"]),
                customer_scope_id=r["customer_scope_id"],
                content=r["content"],
            )

        for rank, r in enumerate(lex_rows, start=1):
            cid_str = str(r["chunk_id"])
            lex_ranks[cid_str] = rank
            lex_scores[cid_str] = float(r["lex_score"] or 0.0)
            if cid_str not in chunks_by_id:
                chunks_by_id[cid_str] = KnowledgeChunk(
                    chunk_id=cid_str,
                    doc_id=r["doc_id"],
                    title=r["title"],
                    section=r["section"],
                    corpus_tier=CorpusTier(r["corpus_tier"]),
                    country_code=r["country_code"],
                    sku=r["sku"],
                    version=r["version"],
                    active=bool(r["active"]),
                    customer_scope_id=r["customer_scope_id"],
                    content=r["content"],
                )

        fused: list[KnowledgeChunk] = []
        for cid_str, ch in chunks_by_id.items():
            v_sc = vec_scores.get(cid_str, 0.0)
            l_sc = lex_scores.get(cid_str, 0.0)
            if l_sc <= 0.0 and v_sc < 0.25:
                continue
            rrf = 0.0
            if cid_str in vec_ranks:
                rrf += 1.0 / (60.0 + vec_ranks[cid_str])
            if cid_str in lex_ranks:
                rrf += 1.0 / (60.0 + lex_ranks[cid_str])
            if ch.corpus_tier == CorpusTier.POLICY_MANUAL:
                rrf *= 1.5
            rrf += 0.005 * min(l_sc, 5.0)
            fused.append(ch.model_copy(update={"score": round(rrf, 6)}))

        fused.sort(key=lambda c: c.score, reverse=True)
        return fused[:top_k]

    def query_active_chunks(self, *, country_code: str, customer_id: str | None = None) -> list[KnowledgeChunk]:
        """Return only active chunks matching country/EU scope and customer ACL."""
        cc = country_code.strip().upper()
        with self.SessionLocal() as db:
            stmt = select(KnowledgeChunkORM).where(
                KnowledgeChunkORM.active.is_(True),
                KnowledgeChunkORM.country_code.in_([cc, "EU"]),
            )
            if customer_id:
                stmt = stmt.where(
                    (KnowledgeChunkORM.customer_scope_id.is_(None))
                    | (KnowledgeChunkORM.customer_scope_id == customer_id)
                )
            else:
                stmt = stmt.where(KnowledgeChunkORM.customer_scope_id.is_(None))

            rows = db.execute(stmt).scalars().all()
            return [
                KnowledgeChunk(
                    chunk_id=r.chunk_id,
                    doc_id=r.doc_id,
                    title=r.title,
                    section=r.section,
                    corpus_tier=CorpusTier(r.corpus_tier),
                    country_code=r.country_code,
                    sku=r.sku,
                    version=r.version,
                    active=r.active,
                    customer_scope_id=r.customer_scope_id,
                    content=r.content,
                    embedding=json.loads(r.embedding_json),
                )
                for r in rows
            ]

    # ------------------------------------------------------------------
    # Sessions & Turns
    # ------------------------------------------------------------------

    def create_session(self, customer_id: str, country_code: str, token_jti: str = "") -> str:
        session_id = str(uuid4())
        with self.SessionLocal() as db:
            db.add(
                SupportSessionORM(
                    session_id=session_id,
                    customer_id=customer_id,
                    country_code=country_code.upper(),
                    token_jti=token_jti,
                )
            )
            db.commit()
        return session_id

    def set_session_jti(self, session_id: str, jti: str) -> None:
        with self.SessionLocal() as db:
            row = db.get(SupportSessionORM, session_id)
            if row:
                row.token_jti = jti
                db.commit()

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self.SessionLocal() as db:
            sess = db.get(SupportSessionORM, session_id)
            if not sess:
                return None
            turns_rows = (
                db.execute(
                    select(SupportTurnORM)
                    .where(SupportTurnORM.session_id == session_id)
                    .order_by(SupportTurnORM.turn_index.asc())
                )
                .scalars()
                .all()
            )
            turns = [
                SupportTurnRecord(
                    id=t.id,
                    session_id=t.session_id,
                    turn_index=t.turn_index,
                    speaker=t.speaker,
                    message_text=t.message_text,
                    citations=[Citation.model_validate(c) for c in json.loads(t.citations_json)],
                    proposal_id=t.proposal_id,
                    timings=TurnTimings.model_validate_json(t.timings_json) if t.timings_json else None,
                    created_at=_ensure_utc(t.created_at) or datetime.now(timezone.utc),
                )
                for t in turns_rows
            ]
            return {
                "session_id": sess.session_id,
                "customer_id": sess.customer_id,
                "country_code": sess.country_code,
                "token_jti": sess.token_jti,
                "turns": turns,
            }

    def append_turn(self, turn: SupportTurnRecord) -> None:
        with self.SessionLocal() as db:
            db.add(
                SupportTurnORM(
                    id=turn.id,
                    session_id=turn.session_id,
                    turn_index=turn.turn_index,
                    speaker=turn.speaker,
                    message_text=turn.message_text,
                    citations_json=json.dumps([c.model_dump(mode="json") for c in turn.citations]),
                    proposal_id=turn.proposal_id,
                    timings_json=turn.timings.model_dump_json() if turn.timings else None,
                    created_at=turn.created_at,
                )
            )
            sess = db.get(SupportSessionORM, turn.session_id)
            if sess:
                sess.last_active_at = datetime.now(timezone.utc)
            db.commit()

    # ------------------------------------------------------------------
    # Action Proposals, Idempotency, HITL Tasks & Audit Events
    # ------------------------------------------------------------------

    def _row_to_proposal(self, row: ActionProposalORM) -> ActionProposal:
        return ActionProposal(
            proposal_id=row.proposal_id,
            session_id=row.session_id,
            customer_id=row.customer_id,
            order_id=row.order_id,
            action_type=ActionType(row.action_type),
            amount_eur=row.amount_eur,
            payload=json.loads(row.payload_json),
            idempotency_key=row.idempotency_key,
            policy_version=row.policy_version,
            cited_doc_ids=json.loads(row.cited_doc_ids_json),
            risk_flags=json.loads(row.risk_flags_json),
            status=ProposalStatus(row.status),
            created_at=_ensure_utc(row.created_at) or datetime.now(timezone.utc),
            expires_at=_ensure_utc(row.expires_at) or datetime.now(timezone.utc),
        )

    def create_proposal(self, proposal: ActionProposal) -> ActionProposal:
        with self.SessionLocal() as db:
            existing = db.execute(
                select(ActionProposalORM).where(ActionProposalORM.idempotency_key == proposal.idempotency_key)
            ).scalar_one_or_none()
            if existing:
                return self._row_to_proposal(existing)

            db.add(
                ActionProposalORM(
                    proposal_id=proposal.proposal_id,
                    session_id=proposal.session_id,
                    customer_id=proposal.customer_id,
                    order_id=proposal.order_id,
                    action_type=proposal.action_type.value,
                    amount_eur=proposal.amount_eur,
                    payload_json=json.dumps(proposal.payload),
                    idempotency_key=proposal.idempotency_key,
                    policy_version=proposal.policy_version,
                    cited_doc_ids_json=json.dumps(proposal.cited_doc_ids),
                    risk_flags_json=json.dumps(proposal.risk_flags),
                    status=proposal.status.value,
                    created_at=proposal.created_at,
                    expires_at=proposal.expires_at,
                )
            )
            db.commit()
        return proposal

    def get_proposal(self, proposal_id: str) -> ActionProposal | None:
        with self.SessionLocal() as db:
            row = db.get(ActionProposalORM, proposal_id)
            return self._row_to_proposal(row) if row else None

    def get_proposal_by_idempotency_key(self, idempotency_key: str) -> ActionProposal | None:
        with self.SessionLocal() as db:
            row = db.execute(
                select(ActionProposalORM).where(ActionProposalORM.idempotency_key == idempotency_key)
            ).scalar_one_or_none()
            return self._row_to_proposal(row) if row else None

    def update_proposal_status(
        self, proposal_id: str, status: ProposalStatus, idempotency_key: str | None = None
    ) -> ActionProposal:
        with self.SessionLocal() as db:
            row = db.get(ActionProposalORM, proposal_id)
            if not row:
                raise KeyError(f"Proposal {proposal_id} not found")
            row.status = status.value
            if idempotency_key:
                row.idempotency_key = idempotency_key
            db.commit()
            return self._row_to_proposal(row)

    def create_hitl_task(self, task: HitlReviewTask) -> HitlReviewTask:
        with self.SessionLocal() as db:
            existing = db.execute(
                select(HitlReviewTaskORM).where(HitlReviewTaskORM.proposal_id == task.proposal_id)
            ).scalar_one_or_none()
            if existing:
                return HitlReviewTask(
                    task_id=existing.task_id,
                    proposal_id=existing.proposal_id,
                    session_id=existing.session_id,
                    order_id=existing.order_id,
                    customer_id=existing.customer_id,
                    amount_eur=existing.amount_eur,
                    risk_flags=json.loads(existing.risk_flags_json),
                    status=existing.status,
                    reviewer_email=existing.reviewer_email,
                    decision_notes=existing.decision_notes,
                    created_at=_ensure_utc(existing.created_at) or datetime.now(timezone.utc),
                    decided_at=_ensure_utc(existing.decided_at),
                )
            db.add(
                HitlReviewTaskORM(
                    task_id=task.task_id,
                    proposal_id=task.proposal_id,
                    session_id=task.session_id,
                    order_id=task.order_id,
                    customer_id=task.customer_id,
                    amount_eur=task.amount_eur,
                    risk_flags_json=json.dumps(task.risk_flags),
                    status=task.status,
                    reviewer_email=task.reviewer_email,
                    decision_notes=task.decision_notes,
                    created_at=task.created_at,
                    decided_at=task.decided_at,
                )
            )
            db.commit()
        return task

    def list_hitl_tasks(self, status_filter: str | None = None) -> list[HitlReviewTask]:
        with self.SessionLocal() as db:
            stmt = select(HitlReviewTaskORM).order_by(HitlReviewTaskORM.created_at.desc())
            if status_filter:
                stmt = stmt.where(HitlReviewTaskORM.status == status_filter)
            rows = db.execute(stmt).scalars().all()
            return [
                HitlReviewTask(
                    task_id=r.task_id,
                    proposal_id=r.proposal_id,
                    session_id=r.session_id,
                    order_id=r.order_id,
                    customer_id=r.customer_id,
                    amount_eur=r.amount_eur,
                    risk_flags=json.loads(r.risk_flags_json),
                    status=r.status,
                    reviewer_email=r.reviewer_email,
                    decision_notes=r.decision_notes,
                    created_at=_ensure_utc(r.created_at) or datetime.now(timezone.utc),
                    decided_at=_ensure_utc(r.decided_at),
                )
                for r in rows
            ]

    def decide_hitl_task(
        self, task_id: str, approved: bool, reviewer_email: str, notes: str
    ) -> HitlReviewTask:
        with self.SessionLocal() as db:
            row = db.get(HitlReviewTaskORM, task_id)
            if not row:
                raise KeyError(f"HITL task {task_id} not found")
            row.status = "APPROVED_BY_HUMAN" if approved else "REJECTED_BY_HUMAN"
            row.reviewer_email = reviewer_email
            row.decision_notes = notes
            row.decided_at = datetime.now(timezone.utc)
            db.commit()
            return HitlReviewTask(
                task_id=row.task_id,
                proposal_id=row.proposal_id,
                session_id=row.session_id,
                order_id=row.order_id,
                customer_id=row.customer_id,
                amount_eur=row.amount_eur,
                risk_flags=json.loads(row.risk_flags_json),
                status=row.status,
                reviewer_email=row.reviewer_email,
                decision_notes=row.decision_notes,
                created_at=_ensure_utc(row.created_at) or datetime.now(timezone.utc),
                decided_at=_ensure_utc(row.decided_at),
            )

    def append_audit_event(self, event: AuditEvent) -> None:
        with self.SessionLocal() as db:
            db.add(
                AuditEventORM(
                    event_id=event.event_id,
                    session_id=event.session_id,
                    customer_id_hash=event.customer_id_hash,
                    order_id=event.order_id,
                    action_type=event.action_type,
                    decision=event.decision,
                    policy_version=event.policy_version,
                    cited_doc_ids_json=json.dumps(event.cited_doc_ids),
                    idempotency_key=event.idempotency_key,
                    details_json=json.dumps(event.details),
                    created_at=event.created_at,
                )
            )
            db.commit()

    def list_audit_events(self, order_id: str | None = None) -> list[AuditEvent]:
        with self.SessionLocal() as db:
            stmt = select(AuditEventORM).order_by(AuditEventORM.created_at.desc())
            if order_id:
                stmt = stmt.where(AuditEventORM.order_id == order_id)
            rows = db.execute(stmt).scalars().all()
            return [
                AuditEvent(
                    event_id=r.event_id,
                    session_id=r.session_id,
                    customer_id_hash=r.customer_id_hash,
                    order_id=r.order_id,
                    action_type=r.action_type,
                    decision=r.decision,
                    policy_version=r.policy_version,
                    cited_doc_ids=json.loads(r.cited_doc_ids_json),
                    idempotency_key=r.idempotency_key,
                    details=json.loads(r.details_json),
                    created_at=_ensure_utc(r.created_at) or datetime.now(timezone.utc),
                )
                for r in rows
            ]

    def purge_customer_pii(self, customer_id: str) -> dict[str, int]:
        """GDPR erasure (FR-16): purge customer PII & private chunks while retaining anonymized audit_events."""
        with self.SessionLocal() as db:
            sids = db.execute(
                select(SupportSessionORM.session_id).where(SupportSessionORM.customer_id == customer_id)
            ).scalars().all()
            deleted_turns = 0
            if sids:
                res_t = db.execute(delete(SupportTurnORM).where(SupportTurnORM.session_id.in_(sids)))
                deleted_turns = int(res_t.rowcount or 0)
                db.execute(delete(SupportSessionORM).where(SupportSessionORM.session_id.in_(sids)))

            res_chunks = db.execute(
                delete(KnowledgeChunkORM).where(KnowledgeChunkORM.customer_scope_id == customer_id)
            )
            cust = db.get(CustomerORM, customer_id)
            if cust:
                cust.full_name = "[GDPR_ERASED]"
                cust.email_hash = hash_identifier(f"erased-{customer_id}")
            db.commit()
            return {
                "deleted_sessions": len(sids),
                "deleted_turns": deleted_turns,
                "deleted_private_chunks": int(res_chunks.rowcount or 0),
            }


class ArtifactStore:
    """Stores raw policy docs & audit exports in EU GCS or local disk."""

    def __init__(self, bucket_name: str | None = None, local_dir: str | None = None) -> None:
        self.bucket_name = (bucket_name if bucket_name is not None else config.GCS_BUCKET_NAME).strip()
        self.local_dir = Path(local_dir or config.LOCAL_ARTIFACT_DIR)
        self.local_dir.mkdir(parents=True, exist_ok=True)

    def save_bytes(self, object_path: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        if self.bucket_name and not config.USE_MOCK_LLM:
            config.check_eu_residency()
            from google.cloud import storage  # lazy import

            client = storage.Client(project=config.PROJECT_ID or None)
            blob = client.bucket(self.bucket_name).blob(object_path)
            blob.upload_from_string(data, content_type=content_type)
            return f"gs://{self.bucket_name}/{object_path}"

        target = self.local_dir / object_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return str(target.resolve())
