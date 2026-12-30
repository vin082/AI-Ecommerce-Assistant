"""Phase 0 unit tests verifying core SDD invariants (INV-01, INV-02, INV-05, INV-06)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from ecom_support import config
from ecom_support.dlp import DlpService
from ecom_support.models import Customer, Order, OrderItem, OrderStatus, ShippingAddress
from ecom_support.policy_engine import PolicyEngine


def _sample_customer(cid: str = "cust-de-1", refunds_30d: int = 0) -> Customer:
    return Customer(
        customer_id=cid,
        full_name="Anna Weber",
        email="anna@example.de",
        country_code="DE",
        refunds_last_30d=refunds_30d,
    )


def _sample_order(
    *,
    order_id: str = "ORD-1001",
    customer_id: str = "cust-de-1",
    status: OrderStatus = OrderStatus.DELIVERED,
    total_eur: float = 35.0,
    days_ago: int = 5,
    non_returnable: bool = False,
) -> Order:
    now = datetime.now(timezone.utc)
    return Order(
        order_id=order_id,
        customer_id=customer_id,
        status=status,
        total_eur=total_eur,
        country_code="DE",
        shipping_address=ShippingAddress(
            street="Friedrichstrasse 10",
            city="Berlin",
            postal_code="10117",
            country_code="DE",
        ),
        items=[
            OrderItem(
                sku="SKU-BLEND-01",
                name="Pro Blender",
                quantity=1,
                unit_price_eur=total_eur,
                non_returnable=non_returnable,
            )
        ],
        placed_at=now - timedelta(days=days_ago + 2),
        delivered_at=(now - timedelta(days=days_ago)) if status == OrderStatus.DELIVERED else None,
    )


def test_inv01_eu_residency_rejects_global_and_us_regions() -> None:
    config.check_eu_residency(
        location="europe-west1",
        region="europe-west1",
        dlp_location="europe-west1",
        use_mock=False,
        project_id="eu-retail-prod",
    )
    for bad in ("global", "us-central1", "asia-east1"):
        with pytest.raises(ValueError, match="EU residency violation"):
            config.check_eu_residency(location=bad, use_mock=False, project_id="eu-retail-prod")
        with pytest.raises(ValueError, match="EU residency violation"):
            config.check_eu_residency(llm_location=bad, allow_global_override=False, use_mock=False, project_id="eu-retail-prod")

    # Explicit Path-A dev override allows global LLM_LOCATION while keeping REGION/DLP/EMBEDDING in EU
    config.check_eu_residency(
        location="europe-west1",
        region="europe-west1",
        dlp_location="europe-west1",
        embedding_location="europe-west1",
        llm_location="global",
        allow_global_override=True,
        use_mock=False,
        project_id="eu-learning-dev",
    )


def test_inv06_dlp_scrubs_ticket_pii_before_indexing() -> None:
    dlp = DlpService()
    raw = (
        "Customer: Hans Muller reported defect. Contact hans.muller@example.de or +49 170 1234567. "
        "Refund requested to IBAN DE89370400440532013000."
    )
    res = dlp.scrub_text(raw)
    assert "hans.muller@example.de" not in res.scrubbed_text
    assert "DE89370400440532013000" not in res.scrubbed_text
    assert "Hans Muller" not in res.scrubbed_text
    assert "[EMAIL]" in res.scrubbed_text
    assert "[IBAN]" in res.scrubbed_text
    assert "[PERSON]" in res.scrubbed_text
    assert res.findings_count >= 3


def test_inv02_policy_engine_blocks_cross_customer_idor() -> None:
    engine = PolicyEngine()
    cust_a = _sample_customer("cust-a")
    order_b = _sample_order(customer_id="cust-b")
    res = engine.evaluate_refund(customer=cust_a, order=order_b, reason="Wrong size")
    assert not res.eligible
    assert "does not belong" in res.denial_reason


def test_inv05_policy_engine_flags_high_value_and_repeat_refunds() -> None:
    engine = PolicyEngine()
    low = engine.evaluate_refund(
        customer=_sample_customer(refunds_30d=0),
        order=_sample_order(total_eur=35.0, days_ago=5),
        reason="Changed mind",
    )
    assert low.eligible and low.risk_flags == []

    high = engine.evaluate_refund(
        customer=_sample_customer(refunds_30d=3),
        order=_sample_order(total_eur=120.0, days_ago=5),
        reason="Arrived damaged",
    )
    assert high.eligible
    assert "HIGH_VALUE_OVER_50_EUR" in high.risk_flags
    assert "REPEAT_REFUND_30D" in high.risk_flags


def test_fr11_address_update_blocked_after_shipment_or_cross_border() -> None:
    engine = PolicyEngine()
    cust = _sample_customer()

    shipped = _sample_order(status=OrderStatus.SHIPPED)
    res_shipped = engine.evaluate_address_update(
        customer=cust,
        order=shipped,
        new_address=ShippingAddress(street="New St 1", city="Munich", postal_code="80331", country_code="DE"),
    )
    assert not res_shipped.eligible

    processing = _sample_order(status=OrderStatus.PROCESSING)
    res_cross_border = engine.evaluate_address_update(
        customer=cust,
        order=processing,
        new_address=ShippingAddress(street="Rue Rivoli", city="Paris", postal_code="75001", country_code="FR"),
    )
    assert not res_cross_border.eligible

    res_ok = engine.evaluate_address_update(
        customer=cust,
        order=processing,
        new_address=ShippingAddress(street="New St 1", city="Munich", postal_code="80331", country_code="DE"),
    )
    assert res_ok.eligible
