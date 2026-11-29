"""Exercise the Day 20 Workbench outcome through its existing scenario entry point."""

from unittest.mock import MagicMock

import pytest

from services import neon_demo_engine


@pytest.mark.parametrize(
    ("restore_rule", "candidate_revenue", "violations", "merge_allowed"),
    [(False, 125.0, 1, False), (False, 100.0, 1, False), (True, 100.0, 0, True)],
)
def test_day20_exposes_dbt_evidence_and_kpi_impact(
    monkeypatch, restore_rule, candidate_revenue, violations, merge_allowed
):
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    columns = [("order_id", "integer"), ("realized_revenue", "double precision")]
    cursor.fetchall.side_effect = [columns, columns]
    cursor.fetchone.return_value = (2, 100.0, 80.0, candidate_revenue, candidate_revenue - 20)
    dbt_result = {
        "test_or_model": "day20_realized_revenue_rule",
        "status": "pass" if merge_allowed else "fail",
        "passed": merge_allowed,
        "violations": violations,
    }
    run_dbt = MagicMock(return_value=(merge_allowed, [dbt_result]))
    monkeypatch.setattr(neon_demo_engine, "_connect", lambda _url: connection)
    monkeypatch.setattr(neon_demo_engine, "_invoke_dbt", run_dbt)

    result = neon_demo_engine.run_day20_semantic_drift_ci(restore_rule=restore_rule)

    assert result["merge_allowed"] is merge_allowed
    assert result["prod_revenue"] == 100.0
    assert result["pr_revenue"] == candidate_revenue
    assert result["delta_pct"] == candidate_revenue - 100.0
    assert result["ci_gates"][0]["status"] == "PASS"
    assert result["ci_gates"][2]["status"] == ("PASS" if merge_allowed else "FAIL")
    assert result["dbt_results"] == [dbt_result]
    assert run_dbt.call_args.kwargs["collect_elementary"] is True
