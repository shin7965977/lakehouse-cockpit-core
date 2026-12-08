"""Stage 4 v2 Tests: Signed erp_token SSO, 3-Way Asset Triage, BI-Agnostic Adapters & Manifest Patch."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from api.erp_copilot import LLMReply, _rate_buckets, create_erp_copilot_app
from services.erp_governance_v2 import (
    DEMO_ERP_USERS,
    encode_erp_identity_token,
    triage_erp_asset_proposal,
)
from services.warehouse_adapters import BigQueryAdapter


class _FakeBQJob:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.total_bytes_processed = 1024
        self._rows = rows or [{"customer_city": "Taipei", "rate_pct": 5.5}]

    def result(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeBQClient:
    def query(self, sql: str, job_config: Any = None, location: str | None = None) -> _FakeBQJob:
        is_dry = bool(job_config.get("dry_run")) if isinstance(job_config, dict) else False
        return _FakeBQJob(rows=[] if is_dry else [{"customer_city": "Taipei", "rate_pct": 5.5}])


class _StubLLM:
    def generate(self, system_prompt: str, user_prompt: str, *, json_mode: bool = False) -> LLMReply:
        if "Faithfulness Judge" in system_prompt:
            return LLMReply(text=json.dumps({"faithful": True, "reason": "Faithful."}))
        if "Universal Metric Envelope" in system_prompt:
            return LLMReply(
                text=json.dumps(
                    {
                        "primary_value": 5.5,
                        "unit": "%",
                        "metrics": [{"label": "Taipei", "value": 5.5, "unit": "%"}],
                        "answer": "Taipei 退貨折讓率為 5.5%。",
                    }
                )
            )
        return LLMReply(
            text=json.dumps(
                {
                    "status": "SEMANTIC_GAP",
                    "sql": "SELECT customer_city, 5.5 AS rate_pct FROM `yubon-erp.erp_gold.mart_sales_customer_performance` WHERE tenant_id = 7 GROUP BY 1",
                    "gap_reason": "Uncertified metric",
                    "suggested_model_name": "mart_city_cm_rate",
                    "grain": ["tenant_id", "customer_city"],
                }
            )
        )


def test_erp_token_locks_tenant_and_department_and_rejects_tampered_tokens(monkeypatch) -> None:
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    _rate_buckets.clear()

    sso_token = encode_erp_identity_token(
        user_id="u_sales_99",
        tenant_id=7,
        department="Sales",
        role="Sales Director",
        secret="sso-secret",
    )
    app = create_erp_copilot_app(
        llm_client=_StubLLM(),
        bq_adapter=BigQueryAdapter(client=_FakeBQClient()),
        handoff_secret="sso-secret",
    )
    client = TestClient(app)

    # Even if request body tries to spoof tenant_id=1, verified erp_token forces tenant_id=7 & dept=Sales!
    r_ok = client.post(
        "/api/ask",
        json={
            "question": "各城市退貨折讓率？",
            "tenant_id": 1,
            "erp_token": sso_token,
            "bi_target": "evidence_dev",
        },
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["identity"]["tenant_id"] == 7
    assert body["identity"]["user_id"] == "u_sales_99"
    assert body["identity"]["department"] == "Sales"
    assert body["identity"]["auth_mode"] == "erp_sso_token"

    # Tampered erp_token -> Fail-Loud HTTP 401
    r_bad = client.post(
        "/api/ask",
        json={"question": "test", "erp_token": sso_token + "tampered"},
    )
    assert r_bad.status_code == 401


def test_three_way_asset_triage_preserves_original_owner_on_cross_dept_extend() -> None:
    sales_user = DEMO_ERP_USERS["u_sales_01"]  # Sales dept

    # 1. Same grain as mart_executive_monthly_pl (owned by finance-analytics) -> EXTEND_EXISTING_MODEL
    d_ext = triage_erp_asset_proposal(
        sql="SELECT tenant_id, pl_row_key, signed_pl_amount FROM `yubon-erp.erp_gold.mart_executive_monthly_pl` WHERE tenant_id = 1",
        referenced_tables=["erp_gold.mart_executive_monthly_pl"],
        proposed_grain=["tenant_id", "pl_row_key"],
        identity=sales_user,
    )
    assert d_ext.action == "EXTEND_EXISTING_MODEL"
    assert d_ext.model_owner == "finance-analytics@yubon.erp"  # Original owner preserved!
    assert d_ext.requested_by_dept == "Sales"
    assert "dept:Sales" in d_ext.stakeholders

    # 2. Pure aggregate formula with no GROUP BY / CTE -> ADD_SEMANTIC_METRIC_ONLY
    d_metric = triage_erp_asset_proposal(
        sql="SELECT SAFE_DIVIDE(SUM(credit_memo_amount), SUM(gross_sales_amount)) AS cm_rate FROM `yubon-erp.erp_gold.mart_sales_customer_performance` WHERE tenant_id = 1",
        referenced_tables=["erp_gold.mart_sales_customer_performance"],
        proposed_grain=["tenant_id"],
        identity=sales_user,
    )
    assert d_metric.action == "ADD_SEMANTIC_METRIC_ONLY"

    # 3. New aggregated grain -> NEW_GOLD_MODEL
    d_new = triage_erp_asset_proposal(
        sql="SELECT customer_city, SUM(net_sales_amount) AS net_sales FROM `yubon-erp.erp_gold.mart_sales_customer_performance` WHERE tenant_id = 1 GROUP BY 1",
        referenced_tables=["erp_gold.mart_sales_customer_performance"],
        proposed_grain=["tenant_id", "customer_city"],
        identity=sales_user,
    )
    assert d_new.action == "NEW_GOLD_MODEL"


def test_propose_bundle_supports_all_bi_targets_and_includes_manifest_patch() -> None:
    app = create_erp_copilot_app(
        llm_client=_StubLLM(),
        bq_adapter=BigQueryAdapter(client=_FakeBQClient()),
        handoff_secret="sso-secret",
    )
    client = TestClient(app)

    for bi_target, expected_ext in (
        ("evidence_dev", ".sql"),
        ("lightdash", ".yml"),
        ("looker", ".view.lkml"),
        ("power_bi", ".tmdl"),
    ):
        r = client.post(
            "/api/workbench/propose-bundle",
            json={
                "question": "各城市退貨折讓率",
                "sql": "SELECT customer_city, SUM(net_sales_amount) AS net_sales FROM `yubon-erp.erp_gold.mart_sales_customer_performance` WHERE tenant_id = 1 GROUP BY 1",
                "model_name": "mart_city_cm_rate",
                "grain": ["tenant_id", "customer_city"],
                "demo_user_id": "u_sales_01",
                "bi_target": bi_target,
            },
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["triage"]["action"] == "NEW_GOLD_MODEL"
        assert data["bi_artifact"]["bi_target"] == bi_target
        assert data["bi_artifact"]["file_path"].endswith(expected_ext)
        assert data["manifest_patch"]["target_file"] == "services/erp_semantic_manifest.json"
        assert "services/erp_semantic_manifest.json" in data["draft_pr"]["files"]
        # Regression: BigQuery enforced Data Contract must use native STRING/FLOAT64, never varchar/double
        assert "data_type: STRING" in data["schema_yaml"]
        assert "data_type: FLOAT64" in data["schema_yaml"]
        assert "data_type: varchar" not in data["schema_yaml"]
        assert "data_type: double" not in data["schema_yaml"]


def test_submit_pr_fails_loud_without_token_and_creates_draft_pr_with_mock(monkeypatch) -> None:
    app = create_erp_copilot_app(
        llm_client=_StubLLM(),
        bq_adapter=BigQueryAdapter(client=_FakeBQClient()),
        handoff_secret="sso-secret",
    )
    client = TestClient(app)

    payload = {
        "branch_name": "ae/propose-mart_city_cm_rate-abc123",
        "title": "[Draft][AE Workbench] Propose governed asset: mart_city_cm_rate",
        "body_markdown": "Draft PR body",
        "files": {
            "dataops/dbt_bigquery/models/gold/mart_city_cm_rate.sql": "SELECT 1",
        },
        "demo_user_id": "u_sales_01",
    }

    # 1. Fail-Loud 503 when GITHUB_TOKEN is missing
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("AE_GITHUB_REPO", raising=False)
    r_fail = client.post("/api/workbench/submit-pr", json=payload)
    assert r_fail.status_code == 503, r_fail.text
    assert "GITHUB_TOKEN" in r_fail.text

    # 2. Happy path with mocked GitHub API returning real Draft PR metadata
    import api.erp_copilot as copilot_mod
    from types import SimpleNamespace

    monkeypatch.setattr(
        copilot_mod,
        "create_github_draft_pr",
        lambda **kwargs: SimpleNamespace(
            model_dump=lambda: {
                "status": "DRAFT_PR_CREATED",
                "pr_number": 999,
                "pr_url": "https://github.com/and3330/Gong-Si-ERP-CMQi-Ye-Xi-Tong/pull/999",
                "branch_name": kwargs["branch_name"],
                "repo": "and3330/Gong-Si-ERP-CMQi-Ye-Xi-Tong",
                "files_committed": list(kwargs["files"].keys()),
            }
        ),
    )
    r_ok = client.post("/api/workbench/submit-pr", json=payload)
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    assert body["status"] == "DRAFT_PR_CREATED"
    assert body["pr_number"] == 999
    assert body["pr_url"].endswith("/pull/999")


def test_propose_bundle_strips_adhoc_filters_projects_tenant_id_and_uses_bi_agnostic_pr_body() -> None:
    app = create_erp_copilot_app(
        llm_client=_StubLLM(),
        bq_adapter=BigQueryAdapter(client=_FakeBQClient()),
        handoff_secret="sso-secret",
    )
    client = TestClient(app)

    r = client.post(
        "/api/workbench/propose-bundle",
        json={
            "question": "請計算各供應商的收貨完成率",
            "sql": (
                "SELECT supplier_id, supplier_name, SUM(po_amount_twd) AS total_po_amount_twd, "
                "SAFE_DIVIDE(SUM(receipt_amount_twd), SUM(po_amount_twd)) AS receipt_completion_rate "
                "FROM `yubon-erp.erp_gold.mart_procurement_supplier_spend` "
                "WHERE tenant_id = 1 AND month_start_date BETWEEN DATE '2021-08-31' AND DATE '2026-11-30' "
                "GROUP BY supplier_id, supplier_name HAVING SUM(po_amount_twd) > 0 ORDER BY receipt_completion_rate DESC LIMIT 5"
            ),
            "model_name": "mart_procurement_supplier_receipt_rate",
            "grain": ["tenant_id", "supplier_id"],
            "demo_user_id": "u_fin_01",
            "bi_target": "evidence_dev",
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()

    # 1. PR body must be BI-agnostic (no Lightdash wording for evidence_dev)
    pr_body = data["draft_pr"]["body_markdown"]
    assert "## BI Target Impact" in pr_body
    assert "Target BI System: `evidence_dev`" in pr_body
    assert "Lightdash" not in pr_body

    # 2. dbt Gold SQL must project & group by tenant_id, and strip hardcoded tenant_id = 1 / BETWEEN date window
    dbt_sql = data["dbt_sql"]
    assert "tenant_id" in dbt_sql
    assert "tenant_id = 1" not in dbt_sql
    assert "BETWEEN" not in dbt_sql.upper()
    assert "LIMIT" not in dbt_sql.upper()

    # 3. BigQuery contract must infer INT64 for *_id columns (tenant_id, supplier_id)
    schema_yaml = data["schema_yaml"]
    assert "name: supplier_id\n    data_type: INT64" in schema_yaml
    assert "name: tenant_id\n    data_type: INT64" in schema_yaml
