"""Ticket 01 Tests: Read-Only BigQueryAdapter (Dry-Run Cap) & ERP Gold SQLGlot AST Gate."""

from __future__ import annotations

from typing import Any

import pytest

from services.erp_bigquery_catalog import (
    CERTIFIED_ERP_TABLES,
    validate_erp_bigquery_sql,
)
from services.warehouse_adapters import BigQueryAdapter, WarehouseAdapterError


class _FakeBQJob:
    def __init__(self, *, bytes_processed: int = 1024, rows: list[dict[str, Any]] | None = None) -> None:
        self.total_bytes_processed = bytes_processed
        self._rows = rows or []

    def result(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeBQClient:
    def __init__(self, *, bytes_processed: int = 2048, rows: list[dict[str, Any]] | None = None) -> None:
        self.bytes_processed = bytes_processed
        self.rows = rows or [{"department_name": "R&D", "net_profit": 420000.0}]
        self.calls: list[dict[str, Any]] = []

    def query(self, sql: str, job_config: Any = None, location: str | None = None) -> _FakeBQJob:
        self.calls.append({"sql": sql, "job_config": job_config, "location": location})
        is_dry = bool(job_config.get("dry_run")) if isinstance(job_config, dict) else bool(getattr(job_config, "dry_run", False))
        return _FakeBQJob(bytes_processed=self.bytes_processed, rows=[] if is_dry else self.rows)


def test_bigquery_adapter_enforces_dry_run_before_execution_and_blocks_cap_overrun() -> None:
    fake = _FakeBQClient(bytes_processed=4096)
    adapter = BigQueryAdapter(project_id="yubon-erp", location="asia-southeast1", max_bytes_billed=10_000, client=fake)

    res = adapter.execute_readonly(
        "SELECT department_name, SUM(signed_pl_amount) AS net_profit FROM `yubon-erp.erp_gold.mart_executive_monthly_pl` WHERE tenant_id = 1 GROUP BY 1",
        max_rows=50,
    )
    assert res.dialect == "bigquery"
    assert res.dry_run_bytes == 4096
    assert res.row_count == 1
    assert res.rows[0]["department_name"] == "R&D"
    # Verify dry_run=True ran first, followed by dry_run=False wrapped in LIMIT
    assert len(fake.calls) == 2
    assert fake.calls[0]["job_config"]["dry_run"] is True
    assert fake.calls[1]["job_config"]["dry_run"] is False
    assert "LIMIT 50" in fake.calls[1]["sql"]

    # Exceeding max_bytes_billed MUST raise DRY_RUN_LIMIT_EXCEEDED without executing
    huge_client = _FakeBQClient(bytes_processed=500_000_000)
    capped_adapter = BigQueryAdapter(max_bytes_billed=100_000, client=huge_client)
    with pytest.raises(WarehouseAdapterError) as exc_info:
        capped_adapter.execute_readonly("SELECT * FROM `yubon-erp.erp_gold.fct_invoices` WHERE tenant_id = 1")
    assert exc_info.value.code == "DRY_RUN_LIMIT_EXCEEDED"
    assert len(huge_client.calls) == 1  # Never ran dry_run=False!


def test_erp_sqlglot_ast_allows_7_certified_tables_and_enforces_tenant_isolation() -> None:
    assert len(CERTIFIED_ERP_TABLES) == 7

    # 1. Valid tenant-scoped Gold query
    ok, msg, refs = validate_erp_bigquery_sql(
        "SELECT department_name, SUM(signed_pl_amount) AS net_pl "
        "FROM `yubon-erp.erp_gold.mart_executive_monthly_pl` "
        "WHERE tenant_id = 1 AND year_month = '2026-11' GROUP BY 1",
        tenant_id=1,
    )
    assert ok is True, msg
    assert refs == ["erp_gold.mart_executive_monthly_pl"]

    # 2. Platform DataOps metadata tables do NOT require tenant_id
    ok_meta, msg_meta, refs_meta = validate_erp_bigquery_sql(
        "SELECT table_name, sync_status FROM `yubon-erp.erp_gold.mart_data_freshness`",
        tenant_id=1,
    )
    assert ok_meta is True, msg_meta
    assert refs_meta == ["erp_gold.mart_data_freshness"]

    ok_elem, _, refs_elem = validate_erp_bigquery_sql(
        "SELECT test_name, status FROM `yubon-erp.erp_elementary.elementary_test_results` WHERE status = 'fail'",
        tenant_id=1,
    )
    assert ok_elem is True
    assert refs_elem == ["erp_elementary.elementary_test_results"]

    # 3. Missing tenant_id on business mart -> BLOCKED
    ok_missing, msg_missing, _ = validate_erp_bigquery_sql(
        "SELECT SUM(net_sales_amount) FROM `yubon-erp.erp_gold.mart_sales_customer_performance`",
        tenant_id=1,
    )
    assert ok_missing is False
    assert "tenant_id" in msg_missing

    # 4. Wrong tenant_id or OR bypass -> BLOCKED
    ok_wrong, _, _ = validate_erp_bigquery_sql(
        "SELECT SUM(outstanding_amount) FROM `yubon-erp.erp_gold.fct_invoices` WHERE tenant_id = 2",
        tenant_id=1,
    )
    assert ok_wrong is False

    ok_or, _, _ = validate_erp_bigquery_sql(
        "SELECT SUM(outstanding_amount) FROM `yubon-erp.erp_gold.fct_invoices` WHERE tenant_id = 1 OR 1 = 1",
        tenant_id=1,
    )
    assert ok_or is False

    # 5. Unauthorized / raw table, DDL/DML, multi-statement -> BLOCKED
    ok_raw, msg_raw, _ = validate_erp_bigquery_sql(
        "SELECT * FROM `yubon-erp.erp_bronze.raw_users` WHERE tenant_id = 1",
        tenant_id=1,
    )
    assert ok_raw is False
    assert "outside the 7 certified" in msg_raw

    ok_drop, _, _ = validate_erp_bigquery_sql(
        "DROP TABLE `yubon-erp.erp_gold.fct_invoices`",
        tenant_id=1,
    )
    assert ok_drop is False

    ok_multi, _, _ = validate_erp_bigquery_sql(
        "SELECT 1 FROM `yubon-erp.erp_gold.mart_data_freshness`; SELECT 2 FROM `yubon-erp.erp_gold.mart_data_freshness`",
        tenant_id=1,
    )
    assert ok_multi is False
