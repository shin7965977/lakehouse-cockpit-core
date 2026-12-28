"""Unit and regression tests for services/verification_report.py."""

from __future__ import annotations

import json

import pandas as pd

from services.verification_report import (
    RevenueReconciliation,
    TierReconciliationRow,
    build_verification_report,
)

DAY0_GOLD_SQL = """
SELECT customer_tier, total_revenue, total_orders, avg_order_value
FROM dbt_gold.mart_customer_value
ORDER BY total_revenue DESC
"""


def _day0_reconciliation(
    *,
    duplicate_order_ids: int = 0,
    negative_amounts: int = 0,
    null_customer_ids: int = 0,
    scd2_multi_version_customers: int = 0,
    baseline_gap: float = 0.0,
) -> RevenueReconciliation:
    rows = [
        TierReconciliationRow(segment="VIP", order_count=149, raw_total=36056.0, excluded_amount=8042.0, verified_revenue=28014.0, avg_basket=188.01),
        TierReconciliationRow(segment="Standard", order_count=236, raw_total=16355.5, excluded_amount=3014.5, verified_revenue=13341.0, avg_basket=56.53),
        TierReconciliationRow(segment="Silver", order_count=135, raw_total=6710.5, excluded_amount=1111.5, verified_revenue=5599.0, avg_basket=41.47),
    ]
    return RevenueReconciliation(
        available=True,
        rows=rows,
        raw_total=59122.0,
        verified_total=46954.0,
        excluded_amount_total=12168.0,
        excluded_pct_prevented=25.9,
        duplicate_order_ids=duplicate_order_ids,
        negative_amounts=negative_amounts,
        null_customer_ids=null_customer_ids,
        scd2_multi_version_customers=scd2_multi_version_customers,
        baseline_gap=baseline_gap,
    )


def _day0_preview_df() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"customer_tier": "VIP", "total_revenue": 28014.0, "total_orders": 149, "avg_order_value": 188.01},
            {"customer_tier": "Standard", "total_revenue": 13341.0, "total_orders": 236, "avg_order_value": 56.53},
            {"customer_tier": "Silver", "total_revenue": 5599.0, "total_orders": 135, "avg_order_value": 41.47},
        ]
    )


def test_ready_for_decision_with_day0_reconciliation() -> None:
    report = build_verification_report(
        question="Across our customer tiers, which segment drives the most revenue?",
        sql=DAY0_GOLD_SQL,
        preview_df=_day0_preview_df(),
        ast_valid=True,
        ast_status="VALID",
        spec_hash="9f4a21c8e7b0",
        reconciliation=_day0_reconciliation(),
    )
    assert report.status == "READY_FOR_DECISION"
    assert report.excluded_amount_total == 12168.0
    assert report.baseline_gap == 0.0
    assert "VIP" in report.key_finding_summary


def test_review_recommended_when_scd2_upgrades_present() -> None:
    report = build_verification_report(
        question="Revenue by customer tier",
        sql=DAY0_GOLD_SQL,
        preview_df=_day0_preview_df(),
        ast_valid=True,
        reconciliation=_day0_reconciliation(scd2_multi_version_customers=15),
    )
    assert report.status == "REVIEW_RECOMMENDED"
    assert len(report.alternative_interpretations) == 1
    assert "15 customer(s)" in report.alternative_interpretations[0]


def test_review_recommended_when_reconciliation_not_applicable() -> None:
    report = build_verification_report(
        question="List top products",
        sql="SELECT product_name, category FROM dbt_gold.dim_products LIMIT 10",
        preview_df=pd.DataFrame([{"product_name": "Espresso", "category": "Coffee"}]),
        ast_valid=True,
        reconciliation=None,
    )
    assert report.status == "REVIEW_RECOMMENDED"
    assert report.reconciliation_available is False


def test_blocked_on_ast_failure_zero_rows_or_dirty_data() -> None:
    bad_ast = build_verification_report(
        question="Drop table",
        sql="DROP TABLE raw.raw_orders",
        preview_df=_day0_preview_df(),
        ast_valid=False,
        ast_status="BLOCKED",
    )
    assert bad_ast.status == "BLOCKED_DO_NOT_USE"

    empty = build_verification_report(
        question="Empty query",
        sql=DAY0_GOLD_SQL,
        preview_df=pd.DataFrame(),
        ast_valid=True,
    )
    assert empty.status == "BLOCKED_DO_NOT_USE"

    dirty = build_verification_report(
        question="Dirty day 15",
        sql=DAY0_GOLD_SQL,
        preview_df=_day0_preview_df(),
        ast_valid=True,
        reconciliation=_day0_reconciliation(duplicate_order_ids=2, negative_amounts=2, null_customer_ids=1),
    )
    assert dirty.status == "BLOCKED_DO_NOT_USE"


def test_review_recommended_when_requires_ae_review() -> None:
    report = build_verification_report(
        question="Across our customer tiers, which segment drives the most revenue?",
        sql=DAY0_GOLD_SQL,
        preview_df=_day0_preview_df(),
        ast_valid=True,
        ast_status="REQUIRES_AE_REVIEW",
        reconciliation=_day0_reconciliation(),
    )
    assert report.status == "REVIEW_RECOMMENDED"
    assert "Analytics Engineer review" in report.status_reason


def test_exports_and_html_xss_escaping() -> None:
    report = build_verification_report(
        question="<script>alert(1)</script> Revenue by tier?",
        sql=DAY0_GOLD_SQL,
        preview_df=_day0_preview_df(),
        ast_valid=True,
        spec_hash="abc123",
        reconciliation=_day0_reconciliation(),
    )
    parsed = json.loads(report.to_json())
    assert parsed["status"] == "READY_FOR_DECISION"
    assert parsed["spec_hash"] == "abc123"

    md = report.to_markdown()
    assert "$46,954.00" in md
    assert "Technical Audit Details" in md

    html_out = report.to_html()
    assert "<script>alert(1)</script>" not in html_out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_out
    assert "-$12,168.00" in html_out


def test_avg_basket_uses_completed_order_count_and_scd2_shift_is_shown() -> None:
    """Regression: avg_basket must divide verified_revenue by completed_order_count, and SCD2 shift $ must be surfaced."""
    import duckdb
    from services.verification_report import fetch_revenue_reconciliation

    con = duckdb.connect(":memory:")
    con.execute("CREATE SCHEMA raw; CREATE SCHEMA dbt_snapshots;")
    con.execute(
        """
        CREATE TABLE raw.raw_customers (
            customer_id INTEGER, customer_name VARCHAR, customer_tier VARCHAR, region VARCHAR, updated_at DATE
        );
        CREATE TABLE raw.raw_orders (
            order_id INTEGER, customer_id INTEGER, order_date DATE, status VARCHAR, order_total NUMERIC(12, 2), cost_total NUMERIC(12, 2)
        );
        CREATE TABLE dbt_snapshots.snap_customers_dbt (
            customer_id INTEGER, customer_tier VARCHAR, dbt_valid_from DATE, dbt_valid_to DATE
        );
        INSERT INTO raw.raw_customers VALUES (1, 'Alice', 'VIP', 'North', DATE '2025-01-10');
        INSERT INTO raw.raw_orders VALUES
            (101, 1, DATE '2025-01-02', 'Completed', 200.00, 100.00),
            (102, 1, DATE '2025-01-05', 'Returned', 100.00, 50.00),
            (103, 1, DATE '2025-01-12', 'Completed', 300.00, 120.00);
        INSERT INTO dbt_snapshots.snap_customers_dbt VALUES
            (1, 'Standard', DATE '2025-01-01', DATE '2025-01-10'),
            (1, 'VIP', DATE '2025-01-10', NULL);
        """
    )

    def _exec(sql: str, max_rows: int = 20, db_url: str = "") -> pd.DataFrame:
        return con.execute(sql).df()

    rec = fetch_revenue_reconciliation(DAY0_GOLD_SQL, db_url="duckdb://memory", execute_fn=_exec)
    assert rec is not None and rec.available
    vip = rec.rows[0]
    assert vip.order_count == 3
    assert vip.completed_order_count == 2
    assert vip.verified_revenue == 500.0
    assert vip.avg_basket == 250.0  # 500 / 2 completed orders, NOT 500 / 3 = 166.67
    assert rec.scd2_vip_revenue_shift == 200.0

    report = build_verification_report(
        question="Revenue by customer tier",
        sql=DAY0_GOLD_SQL,
        preview_df=pd.DataFrame([{"customer_tier": "VIP", "total_revenue": 500.0, "total_orders": 3}]),
        ast_valid=True,
        business_rule_summary="Completed Orders Only: counts only Completed orders.",
        assumptions=["Long technical assumption with NULLIF(SUM(order_count), 0)"],
        reconciliation=rec,
    )
    assert "NULLIF" not in report.business_rule_summary
    assert report.technical_assumptions == ["Long technical assumption with NULLIF(SUM(order_count), 0)"]
    assert "2 completed orders (3 total)" in report.key_finding_summary
    assert any("$200.00" in note for note in report.alternative_interpretations)


def test_consultant_pydantic_schemas_enforce_strict_bounds() -> None:
    """Pydantic JSON Schemas for Consultation & Candidate SQL must enforce length/item caps."""
    import pytest
    from pydantic import ValidationError
    from services.consultant_service import _LlmCandidateSqlPayload, _LlmConsultantAnswerPayload

    with pytest.raises(ValidationError):
        _LlmConsultantAnswerPayload(executive_summary="x" * 241)

    with pytest.raises(ValidationError):
        _LlmCandidateSqlPayload(business_rule_summary="x" * 181, assumptions=["a", "b", "c", "d"])

