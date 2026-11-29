"""Unit tests for Day 15 independent quality & publication freshness signals."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from services import neon_demo_engine

ROOT = Path(__file__).resolve().parents[1]


def _make_day15_connection(
    *,
    last_published_at: datetime,
    lkg_count: int = 560,
    lkg_rev: float = 50000.0,
    gold_count: int = 560,
    gold_rev: float = 50000.0,
    null_keys: int = 0,
    duplicate_keys: int = 0,
    latest_day15_status: str = "DEGRADED_LKG",
    repair: bool = False,
):
    """Build a fake psycopg2 connection that records SQL calls for Day 15 tests."""
    conn = MagicMock()
    cursor = MagicMock()
    audit_cursor = MagicMock()

    fetchone_returns: list[tuple] = []
    if repair:
        fetchone_returns.append((latest_day15_status,))
    # 1. LKG count & rev
    fetchone_returns.append((lkg_count, lkg_rev))
    # 2. Prior last_published_at from governance.publication_status
    fetchone_returns.append((last_published_at,))
    # 3. Post-run Gold count & rev
    fetchone_returns.append((gold_count, gold_rev))
    # 4. Published order-key quality check (null_order_ids, duplicate_order_ids)
    fetchone_returns.append((null_keys, duplicate_keys))
    # 5. _log_state RETURNING run_id
    fetchone_returns.append((42,))

    cursor.fetchone.side_effect = fetchone_returns
    audit_cursor.fetchall.return_value = []

    def _cursor_factory(*args, **kwargs):
        ctx = MagicMock()
        if kwargs.get("cursor_factory") is not None:
            ctx.__enter__.return_value = audit_cursor
        else:
            ctx.__enter__.return_value = cursor
        ctx.__exit__.return_value = False
        return ctx

    conn.cursor.side_effect = _cursor_factory
    conn.__enter__.return_value = conn
    conn.__exit__.return_value = False
    return conn, cursor


def test_day15_failed_candidate_preserves_last_published_at_and_reports_stale(monkeypatch) -> None:
    day10_ts = datetime(2025, 7, 10, 9, 0, 0, tzinfo=timezone.utc)
    conn, _cur = _make_day15_connection(last_published_at=day10_ts, repair=False)

    candidate_checks = [
        {"test_or_model": "unique_candidate_fct_orders_order_id", "status": "fail", "passed": False, "violations": 2, "audit_table": ""},
        {"test_or_model": "not_null_candidate_fct_orders_customer_id", "status": "fail", "passed": False, "violations": 1, "audit_table": ""},
    ]
    freshness_checks = [
        {"test_or_model": "day15_published_orders_freshness", "status": "fail", "passed": False, "violations": 1, "audit_table": ""},
    ]
    run_dbt = MagicMock(side_effect=[(False, candidate_checks), (False, freshness_checks)])

    monkeypatch.setattr(neon_demo_engine, "_connect", lambda _url=None: conn)
    monkeypatch.setattr(neon_demo_engine, "_invoke_dbt", run_dbt)
    monkeypatch.setattr(neon_demo_engine, "execute_values", lambda *a, **kw: None)

    result = neon_demo_engine.run_day15_dirty_data_wap()

    assert result["published_to_gold"] is False
    assert result["candidate_quality"] == "FAIL"
    assert result["published_order_key_quality"] == "PASS"
    freshness = result["publication_freshness"]
    assert freshness["status"] == "STALE"
    assert freshness["last_published_at"] == "2025-07-10T09:00:00Z"
    assert freshness["checked_at"] == "2025-07-15T09:00:00Z"
    assert freshness["age_hours"] == 120.0
    assert freshness["budget_hours"] == 24
    assert freshness["dbt_results"] == freshness_checks

    # Freshness dbt test must run with collect_elementary=True
    freshness_call = run_dbt.call_args_list[-1]
    assert "day15_published_orders_freshness" in freshness_call.args[0]
    assert freshness_call.kwargs.get("collect_elementary") is True


def test_day15_failed_repair_never_advances_publication_time(monkeypatch) -> None:
    day10_ts = datetime(2025, 7, 10, 9, 0, 0, tzinfo=timezone.utc)
    conn, _cur = _make_day15_connection(last_published_at=day10_ts, repair=True)

    candidate_checks = [
        {"test_or_model": "not_null_candidate_fct_orders_order_id", "status": "fail", "passed": False, "violations": 1, "audit_table": ""},
    ]
    freshness_checks = [
        {"test_or_model": "day15_published_orders_freshness", "status": "fail", "passed": False, "violations": 1, "audit_table": ""},
    ]
    run_dbt = MagicMock(side_effect=[(False, candidate_checks), (False, freshness_checks)])

    monkeypatch.setattr(neon_demo_engine, "_connect", lambda _url=None: conn)
    monkeypatch.setattr(neon_demo_engine, "_invoke_dbt", run_dbt)
    monkeypatch.setattr(neon_demo_engine, "execute_values", lambda *a, **kw: None)

    result = neon_demo_engine.repair_day15_dirty_data_wap()

    assert result["published_to_gold"] is False
    assert result["candidate_quality"] == "FAIL"
    assert result["published_order_key_quality"] == "PASS"
    assert result["publication_freshness"]["status"] == "STALE"
    assert result["publication_freshness"]["last_published_at"] == "2025-07-10T09:00:00Z"


def test_day15_zero_new_order_recovery_advances_publication_time_and_restores_fresh(monkeypatch) -> None:
    day10_ts = datetime(2025, 7, 10, 9, 0, 0, tzinfo=timezone.utc)
    conn, _cur = _make_day15_connection(
        last_published_at=day10_ts,
        lkg_count=560,
        gold_count=560,
        repair=True,
    )

    candidate_checks = [
        {"test_or_model": "unique_candidate_fct_orders_order_id", "status": "pass", "passed": True, "violations": 0, "audit_table": ""},
        {"test_or_model": "not_null_candidate_fct_orders_order_id", "status": "pass", "passed": True, "violations": 0, "audit_table": ""},
    ]
    publish_results = [
        {"test_or_model": "fct_orders_dbt", "status": "success", "passed": True, "violations": 0, "audit_table": ""},
    ]
    freshness_checks = [
        {"test_or_model": "day15_published_orders_freshness", "status": "pass", "passed": True, "violations": 0, "audit_table": ""},
    ]
    run_dbt = MagicMock(
        side_effect=[
            (True, candidate_checks),
            (True, publish_results),
            (True, freshness_checks),
        ]
    )

    monkeypatch.setattr(neon_demo_engine, "_connect", lambda _url=None: conn)
    monkeypatch.setattr(neon_demo_engine, "_invoke_dbt", run_dbt)
    monkeypatch.setattr(neon_demo_engine, "execute_values", lambda *a, **kw: None)

    result = neon_demo_engine.repair_day15_dirty_data_wap()

    assert result["status"] == "HEALTHY"
    assert result["published_to_gold"] is True
    assert result["gold_order_count"] == 560
    assert result["candidate_quality"] == "PASS"
    assert result["published_order_key_quality"] == "PASS"
    freshness = result["publication_freshness"]
    assert freshness["status"] == "FRESH"
    assert freshness["last_published_at"] == "2025-07-15T09:00:00Z"
    assert freshness["last_published_at"] == freshness["checked_at"]
    assert freshness["age_hours"] == 0.0
    assert freshness["dbt_results"][0]["passed"] is True
    assert freshness["dbt_results"][0]["violations"] == 0
    assert run_dbt.call_args_list[-1].kwargs.get("collect_elementary") is True


def test_day15_independent_dimensions_with_deterministic_clock(monkeypatch) -> None:
    """Candidate FAIL + Published key PASS + Freshness FRESH when within 24h budget."""
    day10_ts = datetime(2025, 7, 10, 9, 0, 0, tzinfo=timezone.utc)
    within_budget_now = datetime(2025, 7, 11, 8, 0, 0, tzinfo=timezone.utc)  # 23 hours later
    conn, _cur = _make_day15_connection(last_published_at=day10_ts, repair=False)

    candidate_checks = [
        {"test_or_model": "unique_candidate_fct_orders_order_id", "status": "fail", "passed": False, "violations": 2, "audit_table": ""},
    ]
    freshness_checks = [
        {"test_or_model": "day15_published_orders_freshness", "status": "pass", "passed": True, "violations": 0, "audit_table": ""},
    ]
    run_dbt = MagicMock(side_effect=[(False, candidate_checks), (True, freshness_checks)])

    monkeypatch.setattr(neon_demo_engine, "_connect", lambda _url=None: conn)
    monkeypatch.setattr(neon_demo_engine, "_invoke_dbt", run_dbt)
    monkeypatch.setattr(neon_demo_engine, "execute_values", lambda *a, **kw: None)

    result = neon_demo_engine.run_day15_dirty_data_wap(now=within_budget_now)

    assert result["candidate_quality"] == "FAIL"
    assert result["published_order_key_quality"] == "PASS"
    assert result["publication_freshness"]["status"] == "FRESH"
    assert result["publication_freshness"]["age_hours"] == 23.0


def test_day15_published_order_key_quality_fails_when_published_table_has_key_defects(monkeypatch) -> None:
    day10_ts = datetime(2025, 7, 10, 9, 0, 0, tzinfo=timezone.utc)
    conn, _cur = _make_day15_connection(
        last_published_at=day10_ts,
        duplicate_keys=1,
        repair=False,
    )

    candidate_checks = [
        {"test_or_model": "unique_candidate_fct_orders_order_id", "status": "fail", "passed": False, "violations": 2, "audit_table": ""},
    ]
    freshness_checks = [
        {"test_or_model": "day15_published_orders_freshness", "status": "fail", "passed": False, "violations": 1, "audit_table": ""},
    ]
    run_dbt = MagicMock(side_effect=[(False, candidate_checks), (False, freshness_checks)])

    monkeypatch.setattr(neon_demo_engine, "_connect", lambda _url=None: conn)
    monkeypatch.setattr(neon_demo_engine, "_invoke_dbt", run_dbt)
    monkeypatch.setattr(neon_demo_engine, "execute_values", lambda *a, **kw: None)

    result = neon_demo_engine.run_day15_dirty_data_wap()

    assert result["published_order_key_quality"] == "FAIL"


def test_day15_freshness_dbt_test_and_workbench_ui_contract() -> None:
    dbt_test_path = ROOT / "examples" / "jaffle_dbt" / "tests" / "day15_published_orders_freshness.sql"
    assert dbt_test_path.exists(), "Missing dbt freshness test SQL file"
    sql = dbt_test_path.read_text(encoding="utf-8")
    assert "run_day15_freshness_check" in sql
    assert "publication_status" in sql

    sources_yml = (ROOT / "examples" / "jaffle_dbt" / "models" / "sources.yml").read_text(encoding="utf-8")
    assert "jaffle_governance" in sources_yml
    assert "publication_status" in sources_yml

    workbench_src = (ROOT / "examples" / "workbench_demo.py").read_text(encoding="utf-8")
    assert "candidate_quality" in workbench_src
    assert "published_order_key_quality" in workbench_src
    assert "publication_freshness" in workbench_src
