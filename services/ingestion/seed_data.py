"""Synthetic EU retail knowledge corpus & sample orders for zero-cost learning & evals."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ecom_support.models import (
    CorpusTier,
    Customer,
    KnowledgeDocumentInput,
    Order,
    OrderItem,
    OrderStatus,
    ShippingAddress,
)
from ecom_support.storage import SupportRepository
from services.ingestion.pipeline import KnowledgeIngestionPipeline


def seed_demo_environment(repo: SupportRepository, pipeline: KnowledgeIngestionPipeline) -> None:
    """Populate realistic EU policies, manuals, scrubbed tickets, customers, and orders."""
    now = datetime.now(timezone.utc)

    # Customers
    customers = [
        Customer(
            customer_id="cust-de-101",
            full_name="Anna Weber",
            email="anna.weber@example.de",
            country_code="DE",
            refunds_last_30d=0,
        ),
        Customer(
            customer_id="cust-fr-202",
            full_name="Luc Moreau",
            email="luc.moreau@example.fr",
            country_code="FR",
            refunds_last_30d=0,
        ),
    ]
    for c in customers:
        repo.upsert_customer(c)

    # Orders spanning PLACED, PROCESSING, DELIVERED <= 50 EUR, DELIVERED > 50 EUR, SHIPPED
    orders = [
        Order(
            order_id="ORD-1001",
            customer_id="cust-de-101",
            status=OrderStatus.DELIVERED,
            total_eur=39.90,
            country_code="DE",
            shipping_address=ShippingAddress(
                street="Friedrichstrasse 10", city="Berlin", postal_code="10117", country_code="DE"
            ),
            items=[
                OrderItem(
                    sku="SKU-KETTLE-200",
                    name="Glass Electric Kettle 1.7L",
                    quantity=1,
                    unit_price_eur=39.90,
                    category="kitchen",
                )
            ],
            placed_at=now - timedelta(days=9),
            delivered_at=now - timedelta(days=5),
        ),
        Order(
            order_id="ORD-1002",
            customer_id="cust-de-101",
            status=OrderStatus.DELIVERED,
            total_eur=149.00,
            country_code="DE",
            shipping_address=ShippingAddress(
                street="Friedrichstrasse 10", city="Berlin", postal_code="10117", country_code="DE"
            ),
            items=[
                OrderItem(
                    sku="SKU-BLEND-900",
                    name="ProBlend 900W Espresso & Blender",
                    quantity=1,
                    unit_price_eur=149.00,
                    category="appliances",
                )
            ],
            placed_at=now - timedelta(days=14),
            delivered_at=now - timedelta(days=8),
        ),
        Order(
            order_id="ORD-1003",
            customer_id="cust-de-101",
            status=OrderStatus.PROCESSING,
            total_eur=64.00,
            country_code="DE",
            shipping_address=ShippingAddress(
                street="Friedrichstrasse 10", city="Berlin", postal_code="10117", country_code="DE"
            ),
            items=[
                OrderItem(
                    sku="SKU-FILTER-05",
                    name="Water Filter Pack (6x)",
                    quantity=1,
                    unit_price_eur=64.00,
                    category="accessories",
                )
            ],
            placed_at=now - timedelta(hours=3),
            delivered_at=None,
        ),
        Order(
            order_id="ORD-2001",
            customer_id="cust-fr-202",
            status=OrderStatus.DELIVERED,
            total_eur=85.00,
            country_code="FR",
            shipping_address=ShippingAddress(
                street="14 Rue de Rivoli", city="Paris", postal_code="75001", country_code="FR"
            ),
            items=[
                OrderItem(
                    sku="SKU-BLEND-900",
                    name="ProBlend 900W Espresso & Blender",
                    quantity=1,
                    unit_price_eur=85.00,
                    category="appliances",
                )
            ],
            placed_at=now - timedelta(days=10),
            delivered_at=now - timedelta(days=4),
        ),
    ]
    for o in orders:
        repo.upsert_order(o)

    # Dual-Corpus Knowledge Documents
    docs = [
        KnowledgeDocumentInput(
            doc_id="POL-RET-EU-001",
            title="EU Consumer Return & Refund Policy",
            corpus_tier=CorpusTier.POLICY_MANUAL,
            country_code="EU",
            version=1,
            effective_date="2026-01-01",
            content=(
                "## Standard Return Window\n"
                "Customers in EU countries may return delivered physical goods within 30 calendar days of delivery "
                "for a full refund to the original payment method.\n\n"
                "## Automated vs Specialist Approval\n"
                "Refunds up to 50.00 EUR are eligible for automated instant processing once confirmed by the customer. "
                "Refunds exceeding 50.00 EUR require review by a human support specialist.\n\n"
                "## Non-Returnable Items\n"
                "Opened perishable consumables and personalized items are non-returnable unless defective upon arrival."
            ),
        ),
        KnowledgeDocumentInput(
            doc_id="POL-ORD-EU-002",
            title="Order Modification & Shipping Address Policy",
            corpus_tier=CorpusTier.POLICY_MANUAL,
            country_code="EU",
            version=1,
            effective_date="2026-01-01",
            content=(
                "## Pre-Shipment Address Changes\n"
                "Shipping addresses may be updated only while an order is in PLACED or PROCESSING status. "
                "Once an order moves to SHIPPED or DELIVERED, address modifications are blocked.\n\n"
                "## Cross-Border VAT Restriction\n"
                "Address updates cannot change the destination country (for example DE to FR) due to EU VAT compliance."
            ),
        ),
        KnowledgeDocumentInput(
            doc_id="MAN-BLEND-900",
            title="ProBlend 900W Appliance User Manual",
            corpus_tier=CorpusTier.POLICY_MANUAL,
            country_code="EU",
            sku="SKU-BLEND-900",
            version=1,
            effective_date="2025-11-01",
            content=(
                "## Error Code E42 Overheat Protection\n"
                "Error E42 indicates thermal motor overload on SKU-BLEND-900. Unplug the unit and allow it to cool "
                "for 25 minutes before resetting the base switch.\n\n"
                "## Burnt Odor or Smoke\n"
                "If SKU-BLEND-900 emits a persistent burnt smell after cooling, discontinue use immediately; "
                "the item qualifies as defective under the 2-year EU statutory warranty."
            ),
        ),
        KnowledgeDocumentInput(
            doc_id="TKT-HIST-771",
            title="Resolved Ticket: Kettle Descaling & Thermal Reset",
            corpus_tier=CorpusTier.HISTORICAL_TICKET,
            country_code="DE",
            sku="SKU-KETTLE-200",
            version=1,
            content=(
                "Customer: Lukas Schmidt (lukas.schmidt@example.de, IBAN DE89370400440532013000) reported "
                "slow boiling on SKU-KETTLE-200. Advised citric acid descaling cycle; issue resolved without return."
            ),
        ),
    ]
    existing_doc_ids = {
        c.doc_id for c in repo.query_active_chunks(country_code="DE")
    } | {
        c.doc_id for c in repo.query_active_chunks(country_code="FR")
    }
    for doc in docs:
        if doc.doc_id not in existing_doc_ids:
            pipeline.ingest_document(doc)
