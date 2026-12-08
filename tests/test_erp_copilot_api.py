"""Ticket 02 & 03 Tests: FastAPI ERP Copilot Control Plane, HMAC Handoff, 3-Layer Eval & Workbench UI."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from api.erp_copilot import LLMReply, _rate_buckets, create_erp_copilot_app
from services.erp_handoff import decode_handoff_token, encode_handoff_token
from services.warehouse_adapters import BigQueryAdapter


class _FakeBQJob:
    def __init__(self, *, bytes_processed: int = 2048, rows: list[dict[str, Any]] | None = None) -> None:
        self.total_bytes_processed = bytes_processed
        self._rows = rows or []

    def result(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeBQClient:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or [{"department_name": "R&D", "net_profit": 420000.0}]

    def query(self, sql: str, job_config: Any = None, location: str | None = None) -> _FakeBQJob:
        is_dry = bool(job_config.get("dry_run")) if isinstance(job_config, dict) else False
        return _FakeBQJob(bytes_processed=3072, rows=[] if is_dry else self.rows)


class _StubCopilotLLM:
    def __init__(self, *, mode: str = "answer") -> None:
        self.mode = mode

    def generate(self, system_prompt: str, user_prompt: str, *, json_mode: bool = False) -> LLMReply:
        if "Faithfulness Judge" in system_prompt:
            return LLMReply(text=json.dumps({"faithful": True, "reason": "Matches BigQuery rows."}))
        if "Universal Metric Envelope" in system_prompt:
            return LLMReply(
                text=json.dumps(
                    {
                        "primary_value": 420000.0,
                        "unit": "TWD",
                        "metrics": [{"label": "R&D Net Profit", "value": 420000.0, "unit": "TWD"}],
                        "answer": "R&D 部門 11 月淨利為 NT$420,000。",
                    }
                )
            )
        if self.mode == "semantic_gap":
            return LLMReply(
                text=json.dumps(
                    {
                        "status": "SEMANTIC_GAP",
                        "sql": None,
                        "gap_reason": "HR payroll headcount is not in the 7 certified ERP Gold tables.",
                        "suggested_model_name": "mart_hr_payroll_cost",
                        "grain": ["tenant_id", "department_name"],
                    }
                )
            )
        return LLMReply(
            text=json.dumps(
                {
                    "status": "ANSWER",
                    "sql": "SELECT department_name, SUM(signed_pl_amount) AS net_profit FROM `yubon-erp.erp_gold.mart_executive_monthly_pl` WHERE tenant_id = 1 GROUP BY 1",
                    "gap_reason": None,
                    "suggested_model_name": "mart_dept_net_profit",
                    "grain": ["tenant_id", "department_name"],
                }
            )
        )


def test_erp_copilot_health_workbench_ui_and_cors() -> None:
    app = create_erp_copilot_app(
        llm_client=_StubCopilotLLM(),
        bq_adapter=BigQueryAdapter(client=_FakeBQClient()),
        handoff_secret="test-secret-key",
    )
    client = TestClient(app)

    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["certified_tables"] == 7

    r_ui = client.get("/")
    assert r_ui.status_code == 200
    assert "Yubon ERP — AI Governance Workbench" in r_ui.text
    assert "/api/handoff/decode" in r_ui.text
    assert "/api/workbench/propose-bundle" in r_ui.text

    # CORS allows Evidence.dev production origin
    r_cors = client.options(
        "/api/ask",
        headers={
            "Origin": "https://yubon-erp-evidence-bi.vercel.app",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert r_cors.headers.get("access-control-allow-origin") == "https://yubon-erp-evidence-bi.vercel.app"


def test_erp_copilot_ask_three_layer_checks_handoff_and_propose_bundle(monkeypatch) -> None:
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    _rate_buckets.clear()

    app = create_erp_copilot_app(
        llm_client=_StubCopilotLLM(mode="answer"),
        bq_adapter=BigQueryAdapter(client=_FakeBQClient()),
        handoff_secret="test-secret-key",
    )
    client = TestClient(app)

    r_ask = client.post(
        "/api/ask",
        json={
            "question": "R&D 部門 11 月淨利是多少？",
            "tenant_id": 1,
            "context": {"page": "Finance", "dataset": "erp_gold", "active_filters": {"dept": "R&D"}},
            "history": [{"role": "user", "text": "看 11 月財報"}],
        },
    )
    assert r_ask.status_code == 200
    body = r_ask.json()
    assert body["status"] == "ANSWER"
    assert body["dry_run_bytes"] == 3072
    assert body["checks"]["structured"]["passed"] is True
    assert body["checks"]["sql"]["passed"] is True
    assert body["checks"]["faithfulness"]["passed"] is True
    assert body["handoff_token"]
    assert "/?handoff=" in body["workbench_url"]

    # Decode valid HMAC handoff token
    r_dec = client.post("/api/handoff/decode", json={"token": body["handoff_token"]})
    assert r_dec.status_code == 200
    assert r_dec.json()["handoff"]["question"] == "R&D 部門 11 月淨利是多少？"

    # Tampered token -> Fail-Loud HTTP 400
    r_bad = client.post("/api/handoff/decode", json={"token": body["handoff_token"] + "tamper"})
    assert r_bad.status_code == 400

    # Propose governed dbt Gold + schema.yml + Draft PR bundle
    r_bundle = client.post(
        "/api/workbench/propose-bundle",
        json={
            "question": "R&D 部門 11 月淨利是多少？",
            "sql": body["sql"],
            "model_name": "mart_dept_net_profit",
            "grain": ["tenant_id", "department_name"],
            "tenant_id": 1,
        },
    )
    assert r_bundle.status_code == 200
    b_data = r_bundle.json()
    assert "ref('mart_executive_monthly_pl')" in b_data["dbt_sql"]
    assert "enforced: true" in b_data["schema_yaml"].lower()
    assert b_data["draft_pr"]["requires_human_approval"] is True


def test_erp_copilot_semantic_gap_returns_handoff_without_running_bigquery(monkeypatch) -> None:
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    _rate_buckets.clear()

    app = create_erp_copilot_app(
        llm_client=_StubCopilotLLM(mode="semantic_gap"),
        bq_adapter=BigQueryAdapter(client=_FakeBQClient()),
        handoff_secret="test-secret-key",
    )
    client = TestClient(app)

    r_gap = client.post("/api/ask", json={"question": "What is our HR payroll headcount?", "tenant_id": 1})
    assert r_gap.status_code == 200
    data = r_gap.json()
    assert data["status"] == "SEMANTIC_GAP"
    assert data["sql"] is None
    assert data["handoff_token"]
    decoded = decode_handoff_token(data["handoff_token"], secret="test-secret-key")
    assert decoded["gap_status"] == "SEMANTIC_GAP"
    assert decoded["suggested_model_name"] == "mart_hr_payroll_cost"
