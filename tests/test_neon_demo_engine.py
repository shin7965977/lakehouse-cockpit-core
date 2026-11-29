"""Unit & integration tests for the Neon Data Governance & SCD Type 2 Demo Engine."""

from __future__ import annotations

import os

from contextlib import closing

import psycopg2
import pytest

from services.neon_demo_engine import (
    JAFFLE_ONE_TO_MANY_JOINS,
    _generate_baseline_data,
    build_jaffle_catalog,
    execute_neon_readonly,
    fetch_demo_state,
    repair_day15_dirty_data_wap,
    reset_demo,
    run_day5_normal_refresh,
    run_day10_scd_type2,
    run_day15_dirty_data_wap,
    run_day20_semantic_drift_ci,
)
from services.query_spec import DataSourceRef, QuerySpec
from services.sql_validator import validate_and_reconcile_sql

def test_baseline_seed_is_deterministic_and_complete() -> None:
    seed_a = _generate_baseline_data()
    seed_b = _generate_baseline_data()
    assert len(seed_a["products"]) == 12
    assert len(seed_a["customers"]) == 120
    assert len(seed_a["orders"]) == 520
    assert seed_a["orders"] == seed_b["orders"]


def test_jaffle_catalog_and_fanout_gate_block_1_to_n_join() -> None:
    catalog = build_jaffle_catalog()
    rel_names = {r.name for r in catalog.relations}
    assert "fct_orders" in rel_names
    assert "dim_customers_scd2" in rel_names

    fanout_sql = (
        "SELECT o.customer_id, SUM(o.order_total) AS bad_rev "
        "FROM fct_orders o JOIN fct_order_items i ON o.order_id = i.order_id "
        "GROUP BY o.customer_id"
    )
    spec = QuerySpec(
        spec_id="qs_test_fanout",
        data_sources=[DataSourceRef(relation="fct_orders")],
        dialect="postgres",
    )
    res = validate_and_reconcile_sql(
        fanout_sql,
        spec,
        allowed_relations=rel_names,
        server_tenant_id=None,
        one_to_many_joins=JAFFLE_ONE_TO_MANY_JOINS,
    )
    assert res.status == "BLOCKED"
    assert "JOIN_FANOUT_RISK" in res.reason_codes


def test_live_neon_day0_to_day20_lifecycle_and_reset() -> None:
    disposable_url = (os.getenv("DISPOSABLE_NEON_DATABASE_URL") or "").strip()
    shared_urls = {os.getenv(name, "").strip() for name in ("DATABASE_URL", "NEON_DATABASE_URL")}
    if not disposable_url or disposable_url in shared_urls:
        pytest.skip("DISPOSABLE_NEON_DATABASE_URL must be configured separately from shared databases.")

    r0 = reset_demo(disposable_url)
    assert r0["status"] == "HEALTHY"
    assert r0["orders"] == 520

    r5 = run_day5_normal_refresh(disposable_url)
    assert r5["published_to_gold"] is True
    assert r5["gold_order_count"] == 545

    r10 = run_day10_scd_type2(disposable_url)
    assert r10["upgraded_customers"] == 15
    assert r10["total_snapshot_rows"] == 135
    state10 = fetch_demo_state(disposable_url)
    distortions = {row["customer_tier"]: row["historical_distortion"] for row in state10["scd_comparison"]}
    assert distortions["VIP"] > 0  # Naive SCD1 inflates historical VIP revenue
    assert distortions["Standard"] < 0  # Naive SCD1 deflates historical Standard revenue

    r15 = run_day15_dirty_data_wap(disposable_url)
    assert r15["published_to_gold"] is False
    assert r15["lkg_preserved"] is True
    assert r15["failed_check_count"] >= 3
    assert r15["lkg_order_count"] == 560
    assert r15["gold_order_count"] == 560
    assert r15["gold_realized_revenue"] == r15["lkg_realized_revenue"]
    assert r15["candidate_quality"] == "FAIL"
    assert r15["published_order_key_quality"] == "PASS"
    freshness = r15["publication_freshness"]
    assert freshness["status"] == "STALE"
    assert freshness["last_published_at"] == r10["published_demo_at"]
    assert freshness["budget_hours"] == 24
    assert freshness["dbt_results"][0]["test_or_model"] == "day15_published_orders_freshness"
    assert freshness["dbt_results"][0]["violations"] == 1
    state15 = fetch_demo_state(disposable_url)
    assert state15["quarantine_count"] >= 5  # Populated dynamically by real `dbt test --store-failures`!

    r20 = run_day20_semantic_drift_ci(disposable_url)
    assert r20["merge_allowed"] is False
    assert r20["delta_pct"] > 5.0
    assert r20["ci_gates"][0]["status"] == "PASS"  # Schema Contract passes
    assert r20["ci_gates"][1]["status"] == "BLOCKED"  # CI Data Diff catches drift
    assert r20["ci_gates"][2]["status"] == "FAIL"
    assert r20["dbt_results"][0]["test_or_model"] == "day20_realized_revenue_rule"
    assert r20["dbt_results"][0]["violations"] > 0

    repaired = run_day20_semantic_drift_ci(disposable_url, restore_rule=True)
    assert repaired["status"] == "CI_CHECKS_PASSED"
    assert repaired["merge_allowed"] is True
    assert repaired["prod_revenue"] == r20["prod_revenue"] == repaired["pr_revenue"]
    assert repaired["row_count"] == r20["row_count"]
    assert repaired["delta_pct"] == 0
    assert repaired["dbt_results"][0]["passed"] is True
    assert repaired["dbt_results"][0]["violations"] == 0

    df = execute_neon_readonly("SELECT COUNT(*) AS cnt FROM fct_orders", db_url=disposable_url)
    assert int(df.iloc[0]["cnt"]) == 560  # Production still intact at LKG

    # Simulate an unrelated upstream error that the fixture repair must preserve.
    with closing(psycopg2.connect(disposable_url)) as conn:
        with conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO raw.raw_orders VALUES (NULL, 1, '2025-07-16', 'Completed', 10.00, 2.00)"
            )
        blocked_repair = repair_day15_dirty_data_wap(disposable_url)
        assert blocked_repair["published_to_gold"] is False
        assert blocked_repair["gold_order_count"] == 560
        assert blocked_repair["publication_freshness"]["last_published_at"] == freshness["last_published_at"]
        assert any(
            "not_null_candidate_fct_orders_order_id" in row["dbt_audit_table"]
            for row in blocked_repair["failure_rows"]
        )
        with conn, conn.cursor() as cur:
            cur.execute("DELETE FROM raw.raw_orders WHERE order_id IS NULL AND order_date = '2025-07-16'")

    recovered = repair_day15_dirty_data_wap(disposable_url)
    assert recovered["status"] == "HEALTHY"
    assert recovered["published_to_gold"] is True
    assert recovered["gold_order_count"] == 560
    assert recovered["gold_realized_revenue"] == r15["gold_realized_revenue"]
    assert recovered["candidate_quality"] == "PASS"
    assert recovered["published_order_key_quality"] == "PASS"
    new_freshness = recovered["publication_freshness"]
    assert new_freshness["status"] == "FRESH"
    assert new_freshness["last_published_at"] > freshness["last_published_at"]
    assert new_freshness["last_published_at"] == new_freshness["checked_at"]
    assert new_freshness["dbt_results"][0]["passed"] is True
    state_recovered = fetch_demo_state(disposable_url)
    evidence = state_recovered["day15_failure_evidence"]
    assert evidence["run_id"] == r15["run_id"]
    assert evidence["rows"] == state15["quarantine_rows"]
    assert not any(
        "candidate_fct_orders" in row["dbt_audit_table"] for row in state_recovered["quarantine_rows"]
    )

    # Leave Neon clean at Day 0
    r_final = reset_demo(disposable_url)
    assert r_final["orders"] == 520
