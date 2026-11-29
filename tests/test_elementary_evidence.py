"""Unit & contract tests for Ticket 04: Elementary OSS evidence for Day 15 and Day 20 gates."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from unittest.mock import MagicMock

import pytest

from services import neon_demo_engine

ROOT = Path(__file__).resolve().parents[1]


def _make_day15_connection(
    *,
    last_published_at: datetime,
    repair: bool = False,
):
    conn = MagicMock()
    cursor = MagicMock()
    audit_cursor = MagicMock()

    fetchone_returns: list[tuple] = []
    if repair:
        fetchone_returns.append(("DEGRADED_LKG",))
    fetchone_returns.extend(
        [
            (560, 50000.0),
            (last_published_at,),
            (560, 50000.0),
            (0, 0),
            (77,),
        ]
    )
    cursor.fetchone.side_effect = fetchone_returns
    audit_cursor.fetchall.return_value = []

    def _cursor_factory(*args, **kwargs):
        ctx = MagicMock()
        ctx.__enter__.return_value = audit_cursor if kwargs.get("cursor_factory") is not None else cursor
        ctx.__exit__.return_value = False
        return ctx

    conn.cursor.side_effect = _cursor_factory
    conn.__enter__.return_value = conn
    conn.__exit__.return_value = False
    return conn


def test_day15_candidate_quality_and_freshness_both_collect_elementary_on_fail_and_recovery(
    monkeypatch,
) -> None:
    """Both Day 15 candidate quality tests and freshness test must upload results to Elementary on fail and recovery."""
    day10_ts = datetime(2025, 7, 10, 9, 0, 0, tzinfo=timezone.utc)

    # Failing run
    conn_fail = _make_day15_connection(last_published_at=day10_ts, repair=False)
    fail_dbt = MagicMock(
        side_effect=[
            (
                False,
                [
                    {
                        "test_or_model": "unique_candidate_fct_orders_order_id",
                        "status": "fail",
                        "passed": False,
                        "violations": 2,
                        "audit_table": "",
                    },
                    {
                        "test_or_model": "not_null_candidate_fct_orders_order_id",
                        "status": "fail",
                        "passed": False,
                        "violations": 1,
                        "audit_table": "",
                    },
                ],
            ),
            (
                False,
                [
                    {
                        "test_or_model": "day15_published_orders_freshness",
                        "status": "fail",
                        "passed": False,
                        "violations": 1,
                        "audit_table": "",
                    }
                ],
            ),
        ]
    )
    monkeypatch.setattr(neon_demo_engine, "_connect", lambda _url=None: conn_fail)
    monkeypatch.setattr(neon_demo_engine, "_invoke_dbt", fail_dbt)
    monkeypatch.setattr(neon_demo_engine, "execute_values", lambda *a, **kw: None)

    neon_demo_engine.run_day15_dirty_data_wap()
    assert fail_dbt.call_args_list[0].kwargs.get("collect_elementary") is True
    assert fail_dbt.call_args_list[1].kwargs.get("collect_elementary") is True

    # Recovery run
    conn_recover = _make_day15_connection(last_published_at=day10_ts, repair=True)
    recover_dbt = MagicMock(
        side_effect=[
            (
                True,
                [
                    {
                        "test_or_model": "unique_candidate_fct_orders_order_id",
                        "status": "pass",
                        "passed": True,
                        "violations": 0,
                        "audit_table": "",
                    },
                    {
                        "test_or_model": "not_null_candidate_fct_orders_order_id",
                        "status": "pass",
                        "passed": True,
                        "violations": 0,
                        "audit_table": "",
                    },
                ],
            ),
            (
                True,
                [
                    {
                        "test_or_model": "fct_orders_dbt",
                        "status": "success",
                        "passed": True,
                        "violations": 0,
                        "audit_table": "",
                    }
                ],
            ),
            (
                True,
                [
                    {
                        "test_or_model": "day15_published_orders_freshness",
                        "status": "pass",
                        "passed": True,
                        "violations": 0,
                        "audit_table": "",
                    }
                ],
            ),
        ]
    )
    monkeypatch.setattr(neon_demo_engine, "_connect", lambda _url=None: conn_recover)
    monkeypatch.setattr(neon_demo_engine, "_invoke_dbt", recover_dbt)

    neon_demo_engine.repair_day15_dirty_data_wap()
    assert recover_dbt.call_args_list[0].kwargs.get("collect_elementary") is True
    assert recover_dbt.call_args_list[-1].kwargs.get("collect_elementary") is True


def test_summarize_elementary_gate_evidence_verifies_fail_then_pass_for_both_gates() -> None:
    """Stored Elementary history with fail -> pass for Day 15 quality, Day 15 freshness, and Day 20 revenue rule verifies all gates."""
    rows = [
        # Day 15 candidate quality: fail at T1, pass at T2
        {
            "test_unique_id": "test.jaffle_governance_demo.unique_candidate_fct_orders_order_id.abc",
            "table_name": "candidate_fct_orders",
            "column_name": "order_id",
            "status": "fail",
            "detected_at": "2025-07-15T09:00:00Z",
            "invocation_id": "inv-1",
            "failures": 2,
        },
        {
            "test_unique_id": "test.jaffle_governance_demo.not_null_candidate_fct_orders_order_id.def",
            "table_name": "candidate_fct_orders",
            "column_name": "order_id",
            "status": "fail",
            "detected_at": "2025-07-15T09:00:01Z",
            "invocation_id": "inv-1",
            "failures": 1,
        },
        {
            "test_unique_id": "test.jaffle_governance_demo.unique_candidate_fct_orders_order_id.abc",
            "table_name": "candidate_fct_orders",
            "column_name": "order_id",
            "status": "pass",
            "detected_at": "2025-07-15T09:05:00Z",
            "invocation_id": "inv-2",
            "failures": 0,
        },
        {
            "test_unique_id": "test.jaffle_governance_demo.not_null_candidate_fct_orders_order_id.def",
            "table_name": "candidate_fct_orders",
            "column_name": "order_id",
            "status": "pass",
            "detected_at": "2025-07-15T09:05:01Z",
            "invocation_id": "inv-2",
            "failures": 0,
        },
        # Day 15 freshness: fail at T1, pass at T2
        {
            "test_unique_id": "test.jaffle_governance_demo.day15_published_orders_freshness.111",
            "table_name": "publication_status",
            "column_name": None,
            "status": "fail",
            "detected_at": "2025-07-15T09:00:05Z",
            "invocation_id": "inv-1b",
            "failures": 1,
        },
        {
            "test_unique_id": "test.jaffle_governance_demo.day15_published_orders_freshness.111",
            "table_name": "publication_status",
            "column_name": None,
            "status": "pass",
            "detected_at": "2025-07-15T09:05:05Z",
            "invocation_id": "inv-2b",
            "failures": 0,
        },
        # Day 20 revenue rule: fail at T3, pass at T4
        {
            "test_unique_id": "test.jaffle_governance_demo.day20_realized_revenue_rule.222",
            "table_name": "fct_orders_pr",
            "column_name": None,
            "status": "fail",
            "detected_at": "2025-07-20T09:00:00Z",
            "invocation_id": "inv-3",
            "failures": 120,
        },
        {
            "test_unique_id": "test.jaffle_governance_demo.day20_realized_revenue_rule.222",
            "table_name": "fct_orders_pr",
            "column_name": None,
            "status": "pass",
            "detected_at": "2025-07-20T09:05:00Z",
            "invocation_id": "inv-4",
            "failures": 0,
        },
    ]
    snap_meta = {
        "generated_at_utc": "2025-07-01T00:00:00+00:00",
        "source": "real_dbt_core_neon_postgresql",
        "days": {"0": {}, "15": {}, "20": {}},
    }

    summary = neon_demo_engine.summarize_elementary_gate_evidence(rows, snapshot_metadata=snap_meta)

    assert summary["all_gates_verified"] is True
    for key in ("day15_quality", "day15_freshness", "day20_revenue_rule"):
        gate = summary["gates"][key]
        assert gate["has_failure"] is True
        assert gate["has_pass"] is True
        assert gate["failure_and_recovery_verified"] is True
        assert gate["latest_status"] == "pass"

    # Explicit separation between live Elementary executions and frozen snapshots
    assert summary["live_executions"]["origin"] == "LIVE_ELEMENTARY_EXECUTIONS"
    assert summary["live_executions"]["is_frozen"] is False
    assert summary["live_executions"]["total_rows"] == len(rows)
    assert summary["live_executions"]["latest_detected_at"] == "2025-07-20T09:05:00Z"

    assert summary["frozen_snapshot"]["origin"] == "FROZEN_TIMELINE_SNAPSHOT"
    assert summary["frozen_snapshot"]["is_frozen"] is True
    assert summary["frozen_snapshot"]["available"] is True
    assert summary["frozen_snapshot"]["generated_at_utc"] == "2025-07-01T00:00:00+00:00"


def test_summarize_elementary_gate_evidence_rejects_regression_without_recovery() -> None:
    """A pass followed by a failure (latest is fail) must NOT be marked failure_and_recovery_verified."""
    rows = [
        {
            "test_unique_id": "test.jaffle_governance_demo.day20_realized_revenue_rule.222",
            "table_name": "fct_orders_pr",
            "column_name": None,
            "status": "pass",
            "detected_at": "2025-07-20T09:00:00Z",
            "invocation_id": "inv-1",
            "failures": 0,
        },
        {
            "test_unique_id": "test.jaffle_governance_demo.day20_realized_revenue_rule.222",
            "table_name": "fct_orders_pr",
            "column_name": None,
            "status": "fail",
            "detected_at": "2025-07-20T09:10:00Z",
            "invocation_id": "inv-2",
            "failures": 120,
        },
    ]

    summary = neon_demo_engine.summarize_elementary_gate_evidence(rows)

    day20 = summary["gates"]["day20_revenue_rule"]
    assert day20["has_failure"] is True
    assert day20["has_pass"] is True
    assert day20["latest_status"] == "fail"
    assert day20["failure_and_recovery_verified"] is False
    assert summary["all_gates_verified"] is False


def test_fetch_elementary_evidence_queries_readonly_and_separates_frozen_snapshot(
    monkeypatch, tmp_path
) -> None:
    """fetch_elementary_evidence must read dbt_dev_elementary.elementary_test_results read-only and separate snapshot metadata."""
    snap_file = tmp_path / "timeline_snapshots.json"
    snap_file.write_text(
        '{"generated_at_utc": "2025-06-15T12:00:00+00:00", "source": "real_dbt_core_neon_postgresql", "days": {"15": {}}}',
        encoding="utf-8",
    )

    conn = MagicMock()
    cur = MagicMock()
    cur.fetchall.return_value = [
        {
            "test_unique_id": "test.jaffle_governance_demo.day15_published_orders_freshness.111",
            "table_name": "publication_status",
            "column_name": None,
            "status": "fail",
            "detected_at": datetime(2025, 7, 15, 9, 0, tzinfo=timezone.utc),
            "invocation_id": "inv-a",
            "failures": 1,
        },
        {
            "test_unique_id": "test.jaffle_governance_demo.day15_published_orders_freshness.111",
            "table_name": "publication_status",
            "column_name": None,
            "status": "pass",
            "detected_at": datetime(2025, 7, 15, 9, 5, tzinfo=timezone.utc),
            "invocation_id": "inv-b",
            "failures": 0,
        },
    ]
    conn.cursor.return_value.__enter__.return_value = cur
    conn.__enter__.return_value = conn
    conn.__exit__.return_value = False
    monkeypatch.setattr(neon_demo_engine, "_connect", lambda _url=None: conn)

    evidence = neon_demo_engine.fetch_elementary_evidence(snapshot_path=snap_file)

    executed_sql = " ".join(str(call.args[0]) for call in cur.execute.call_args_list)
    assert "SET TRANSACTION READ ONLY" in executed_sql
    assert "dbt_dev_elementary.elementary_test_results" in executed_sql
    assert evidence["gates"]["day15_freshness"]["failure_and_recovery_verified"] is True
    assert evidence["live_executions"]["is_frozen"] is False
    assert evidence["frozen_snapshot"]["is_frozen"] is True
    assert evidence["frozen_snapshot"]["generated_at_utc"] == "2025-06-15T12:00:00+00:00"


def test_generate_elementary_report_preserves_existing_runs_without_rebuilding(
    monkeypatch, tmp_path
) -> None:
    """Default report generation must register test definitions and render without overwriting stored failing runs via dbt build."""
    out_html = tmp_path / "elementary_report.html"
    commands: list[list[str]] = []

    def _fake_run(cmd, *, cwd=None, env=None, check=False, capture_output=False, text=False):
        commands.append(list(cmd))
        if cmd[0] == "edr":
            out_html.write_text("<html>elementary report</html>", encoding="utf-8")
        res = MagicMock()
        res.returncode = 0
        res.stdout = "ok"
        res.stderr = ""
        return res

    monkeypatch.setattr(neon_demo_engine.subprocess, "run", _fake_run)

    result = neon_demo_engine.generate_elementary_report(
        db_url="postgresql://user:pass@localhost:5432/disposable_db",
        output_path=out_html,
    )

    catalog, report = commands
    assert catalog[3:5] == ["run-operation", "elementary.upload_dbt_tests"]
    assert json.loads(catalog[-1]) == {
        "run_day15_freshness_check": True,
        "run_day20_checks": True,
    }
    assert report[:2] == ["edr", "report"]
    assert result["preserved_existing_runs"] is True
    assert result["preserved_failing_run"] is False
    assert result["dbt_exit_code"] is None
    assert result["edr_exit_code"] == 0
    assert result["evidence_origin"] == "LIVE_ELEMENTARY_REPORT"
    assert Path(result["report_path"]) == out_html
    assert out_html.exists()


def test_generate_elementary_report_preserves_intentionally_failing_dbt_run_as_evidence(
    monkeypatch, tmp_path
) -> None:
    """When an intentional dbt test fails (exit=1), report generation must NOT abort and must still run edr report."""
    out_html = tmp_path / "elementary_report.html"
    commands: list[list[str]] = []

    def _fake_run(cmd, *, cwd=None, env=None, check=False, capture_output=False, text=False):
        commands.append(list(cmd))
        res = MagicMock()
        if "test" in cmd:
            res.returncode = 1  # Intentional dbt test failure
            res.stdout = "1 of 1 FAIL day20_realized_revenue_rule"
            res.stderr = ""
        else:
            if cmd[0] == "edr":
                out_html.write_text("<html>elementary report with failure</html>", encoding="utf-8")
            res.returncode = 0
            res.stdout = "edr report generated"
            res.stderr = ""
        return res

    monkeypatch.setattr(neon_demo_engine.subprocess, "run", _fake_run)

    result = neon_demo_engine.generate_elementary_report(
        db_url="postgresql://user:pass@localhost:5432/disposable_db",
        output_path=out_html,
        dbt_args=["test", "--select", "day20_realized_revenue_rule", "--vars", '{"run_day20_checks": true}'],
        allow_dbt_test_failure=True,
    )

    assert len(commands) == 3
    assert "test" in commands[0]
    assert "elementary.upload_dbt_tests" in commands[1]
    assert commands[2][0] == "edr"
    assert result["dbt_exit_code"] == 1
    assert result["edr_exit_code"] == 0
    assert result["preserved_failing_run"] is True
    assert out_html.exists()


def test_generate_elementary_report_fails_loud_when_edr_report_fails(
    monkeypatch, tmp_path
) -> None:
    """If edr report exits non-zero, generate_elementary_report must raise RuntimeError."""
    out_html = tmp_path / "elementary_report.html"

    def _fake_run(cmd, *, cwd=None, env=None, check=False, capture_output=False, text=False):
        res = MagicMock()
        res.returncode = 2 if cmd[0] == "edr" else 0
        res.stdout = ""
        res.stderr = "edr connection error"
        return res

    monkeypatch.setattr(neon_demo_engine.subprocess, "run", _fake_run)

    with pytest.raises(RuntimeError, match="edr report failed"):
        neon_demo_engine.generate_elementary_report(
            db_url="postgresql://user:pass@localhost:5432/disposable_db",
            output_path=out_html,
        )


def test_workbench_observability_separates_frozen_snapshots_from_live_elementary_executions() -> None:
    """Tab 6 Observability UI must surface live Elementary gate evidence separately from frozen snapshots."""
    src = (ROOT / "examples" / "workbench_demo.py").read_text(encoding="utf-8")
    assert "fetch_elementary_evidence" in src
    assert "day15_quality" in src
    assert "day15_freshness" in src
    assert "day20_revenue_rule" in src
    assert "live_executions" in src
    assert "frozen_snapshot" in src
    assert "Frozen Historical" in src or "frozen historical" in src


def _resolve_disposable_db_url(env: dict[str, str] | None = None) -> str | None:
    """Return DISPOSABLE_NEON_DATABASE_URL only when explicitly configured and distinct from DATABASE_URL."""
    mapping = os.environ if env is None else env
    disposable = (mapping.get("DISPOSABLE_NEON_DATABASE_URL") or "").strip()
    shared = (mapping.get("DATABASE_URL") or mapping.get("NEON_DATABASE_URL") or "").strip()
    if not disposable:
        return None
    if shared and disposable == shared:
        return None
    return disposable


def test_disposable_db_guard_refuses_shared_or_unset_database_url() -> None:
    """Live DB integration tests must never mutate a shared/production DATABASE_URL."""
    assert _resolve_disposable_db_url({}) is None
    assert _resolve_disposable_db_url({"DATABASE_URL": "postgresql://prod/neondb"}) is None
    assert (
        _resolve_disposable_db_url(
            {
                "DATABASE_URL": "postgresql://prod/neondb",
                "DISPOSABLE_NEON_DATABASE_URL": "postgresql://prod/neondb",
            }
        )
        is None
    )
    assert (
        _resolve_disposable_db_url(
            {
                "DATABASE_URL": "postgresql://prod/neondb",
                "DISPOSABLE_NEON_DATABASE_URL": "postgresql://scratch/disposable_ci",
            }
        )
        == "postgresql://scratch/disposable_ci"
    )


@pytest.mark.skipif(
    _resolve_disposable_db_url() is None,
    reason="DISPOSABLE_NEON_DATABASE_URL not configured (never mutate shared DATABASE_URL)",
)
def test_live_disposable_db_elementary_fail_and_recovery_evidence(tmp_path) -> None:
    """Optional integration test against an explicit disposable Neon database."""
    disposable_url = _resolve_disposable_db_url()
    assert disposable_url is not None

    neon_demo_engine.reset_demo(disposable_url)
    neon_demo_engine.run_day5_normal_refresh(disposable_url)
    neon_demo_engine.run_day10_scd_type2(disposable_url)

    # Day 15 fail -> recover
    neon_demo_engine.run_day15_dirty_data_wap(disposable_url)
    neon_demo_engine.repair_day15_dirty_data_wap(disposable_url)

    # Day 20 fail -> recover
    neon_demo_engine.run_day20_semantic_drift_ci(disposable_url, restore_rule=False)
    neon_demo_engine.run_day20_semantic_drift_ci(disposable_url, restore_rule=True)

    evidence = neon_demo_engine.fetch_elementary_evidence(disposable_url)
    assert evidence["all_gates_verified"] is True
    for gate_key in ("day15_quality", "day15_freshness", "day20_revenue_rule"):
        assert evidence["gates"][gate_key]["failure_and_recovery_verified"] is True

    report_meta = neon_demo_engine.generate_elementary_report(
        disposable_url,
        output_path=tmp_path / "disposable_elementary_report.html",
    )
    assert report_meta["edr_exit_code"] == 0
    html = Path(report_meta["report_path"]).read_text(encoding="utf-8")
    embedded_data = re.search(r"window\.elementaryData\s*=\s*JSON\.parse\(atob\('([^']+)'\)\)", html)
    assert embedded_data is not None
    report = json.loads(base64.b64decode(embedded_data.group(1)))
    report_results = json.dumps(report["test_results"])
    for test_name in (
        "unique_candidate_fct_orders_order_id",
        "day15_published_orders_freshness",
        "day20_realized_revenue_rule",
    ):
        assert test_name in report_results


def test_summarize_elementary_gate_evidence_rejects_single_failing_invocation_mixed_results() -> None:
    """A single failing Day 15 invocation with mixed fail (unique) + pass (not_null) must NOT false-positive."""
    failing_invocation = [
        {
            "test_unique_id": "test.jaffle_governance_demo.unique_candidate_fct_orders_order_id.111",
            "table_name": "candidate_fct_orders",
            "column_name": "order_id",
            "status": "fail",
            "detected_at": "2025-07-15T09:00:00Z",
            "invocation_id": "inv-fail",
            "failures": 3,
        },
        {
            "test_unique_id": "test.jaffle_governance_demo.not_null_candidate_fct_orders_order_id.222",
            "table_name": "candidate_fct_orders",
            "column_name": "order_id",
            "status": "pass",
            "detected_at": "2025-07-15T09:00:02Z",
            "invocation_id": "inv-fail",
            "failures": 0,
        },
    ]

    summary_fail_only = neon_demo_engine.summarize_elementary_gate_evidence(failing_invocation)
    q_gate = summary_fail_only["gates"]["day15_quality"]
    assert q_gate["failure_and_recovery_verified"] is False
    assert q_gate["latest_status"] == "fail"

    recovery_invocation = [
        {
            "test_unique_id": "test.jaffle_governance_demo.unique_candidate_fct_orders_order_id.111",
            "table_name": "candidate_fct_orders",
            "column_name": "order_id",
            "status": "pass",
            "detected_at": "2025-07-15T09:05:00Z",
            "invocation_id": "inv-recover",
            "failures": 0,
        },
        {
            "test_unique_id": "test.jaffle_governance_demo.not_null_candidate_fct_orders_order_id.222",
            "table_name": "candidate_fct_orders",
            "column_name": "order_id",
            "status": "pass",
            "detected_at": "2025-07-15T09:05:01Z",
            "invocation_id": "inv-recover",
            "failures": 0,
        },
    ]
    summary_recovered = neon_demo_engine.summarize_elementary_gate_evidence(
        failing_invocation + recovery_invocation
    )
    assert summary_recovered["gates"]["day15_quality"]["failure_and_recovery_verified"] is True
    assert summary_recovered["gates"]["day15_quality"]["latest_status"] == "pass"


def test_load_frozen_snapshot_metadata_fails_loud_on_malformed_json(tmp_path) -> None:
    """Malformed timeline_snapshots.json must raise ValueError instead of returning None silently."""
    bad_file = tmp_path / "timeline_snapshots.json"
    bad_file.write_text("{not valid json", encoding="utf-8")

    with pytest.raises(ValueError, match="Failed to parse frozen snapshot metadata"):
        neon_demo_engine._load_frozen_snapshot_metadata(bad_file)


def test_normalize_elementary_timestamp_fails_loud_on_unparseable_string() -> None:
    """Unparseable Elementary detected_at strings must raise ValueError instead of coercing to datetime.min."""
    with pytest.raises(ValueError, match="Unparseable Elementary detected_at timestamp"):
        neon_demo_engine._normalize_elementary_timestamp("not-a-timestamp")
