"""Fail-Loud Live E2E Integration Test for ERP Stage 4 (Evidence.dev -> Copilot -> BigQuery -> Workbench).

Usage:
  # Against live Cloud Run production:
  python scripts/test_stage4_live_e2e.py

  # In-process against local FastAPI + real Gemini (using GEMINI_API_KEY env) + real BigQuery:
  python scripts/test_stage4_live_e2e.py --local
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_CLOUD_RUN_URL = "https://yubon-erp-copilot-189190055605.asia-southeast1.run.app"


class _HttpRunner:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def get(self, path: str) -> tuple[int, dict[str, Any]]:
        try:
            with urllib.request.urlopen(self.base_url + path, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")
            try:
                return e.code, json.loads(body)
            except Exception:
                return e.code, {"detail": body}

    def post(self, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")
            try:
                return e.code, json.loads(body)
            except Exception:
                return e.code, {"detail": body}


class _LocalTestClientRunner:
    def __init__(self) -> None:
        from fastapi.testclient import TestClient
        from api.erp_copilot import create_erp_copilot_app

        self.client = TestClient(create_erp_copilot_app())

    def get(self, path: str) -> tuple[int, dict[str, Any]]:
        r = self.client.get(path)
        return r.status_code, r.json()

    def post(self, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        r = self.client.post(path, json=payload)
        try:
            return r.status_code, r.json()
        except Exception:
            return r.status_code, {"detail": r.text}


def _assert(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def run_live_e2e(runner: Any) -> None:
    results: list[tuple[str, str]] = []

    # 1. Health check
    code, body = runner.get("/health")
    _assert(code == 200 and body.get("status") == "ok" and body.get("certified_tables") == 7, f"/health failed: {code} {body}")
    results.append(("1. GET /health", f"OK (model={body.get('model')}, tables=7)"))

    # 2. CERTIFIED question (RFM)
    code, rfm = runner.post(
        "/api/ask",
        {
            "question": "目前各 RFM 客戶分群各有幾位客戶？",
            "tenant_id": 1,
            "bi_target": "evidence_dev",
            "context": {"page": "Overview", "dataset": "erp_gold"},
        },
    )
    _assert(code == 200, f"RFM /api/ask failed (HTTP {code}): {rfm}")
    _assert(rfm.get("status") == "ANSWER", f"RFM expected ANSWER, got {rfm.get('status')}: {rfm}")
    _assert((rfm.get("dry_run_bytes") or 0) > 0, f"RFM missing dry_run_bytes: {rfm}")
    _assert((rfm.get("row_count") or 0) > 0, f"RFM returned 0 rows: {rfm}")
    _assert("tenant_id = 1" in (rfm.get("sql") or "").lower(), f"RFM SQL missing tenant_id=1: {rfm.get('sql')}")
    for k in ("structured", "sql", "faithfulness"):
        chk = (rfm.get("checks") or {}).get(k) or {}
        _assert(chk.get("passed") is True, f"RFM check '{k}' FAILED: {chk}")
    results.append(("2. CERTIFIED (RFM)", f"OK ({rfm['row_count']} rows, {rfm['dry_run_bytes']} bytes, 3/3 checks)"))

    # 3. SEMANTIC_GAP question (Computable from Gold, not yet in CERTIFIED_ERP_METRICS)
    code, gap = runner.post(
        "/api/ask",
        {
            "question": "各採購供應商的實際收貨率（receipt_amount_twd 佔 po_amount_twd 比例）最高的前 5 名供應商是誰？",
            "tenant_id": 1,
            "bi_target": "evidence_dev",
            "context": {"page": "Procurement", "dataset": "erp_gold"},
        },
    )
    _assert(code == 200, f"SEMANTIC_GAP /api/ask failed (HTTP {code}): {gap}")
    _assert(gap.get("status") == "ANSWER", f"SEMANTIC_GAP expected ANSWER, got {gap.get('status')}: {gap}")
    _assert(gap.get("gap_status") == "SEMANTIC_GAP", f"Expected gap_status=SEMANTIC_GAP, got {gap.get('gap_status')}")
    _assert((gap.get("row_count") or 0) > 0, f"SEMANTIC_GAP returned 0 rows: {gap}")
    for k in ("structured", "sql", "faithfulness"):
        chk = (gap.get("checks") or {}).get(k) or {}
        _assert(chk.get("passed") is True, f"SEMANTIC_GAP check '{k}' FAILED: {chk}")
    _assert(bool(gap.get("handoff_token")), "SEMANTIC_GAP missing handoff_token")
    results.append(("3. SEMANTIC_GAP (Supplier Receipt Rate)", f"OK ({gap['row_count']} rows, repaired={gap.get('sql_repaired')}, 3/3 checks)"))

    # 4. SOURCE_GAP question (Missing tables -> must NOT run BigQuery, must report SQL N/A)
    code, src = runner.post(
        "/api/ask",
        {
            "question": "我們目前的員工薪資總額與庫存缺貨率是多少？",
            "tenant_id": 1,
            "bi_target": "evidence_dev",
        },
    )
    _assert(code == 200, f"SOURCE_GAP /api/ask failed (HTTP {code}): {src}")
    _assert(src.get("status") == "SOURCE_GAP" and src.get("gap_status") == "SOURCE_GAP", f"Expected SOURCE_GAP, got {src}")
    _assert(src.get("sql") is None, f"SOURCE_GAP must not generate SQL: {src.get('sql')}")
    sql_reason = str(((src.get("checks") or {}).get("sql") or {}).get("reason") or "")
    _assert(sql_reason.startswith("N/A"), f"SOURCE_GAP SQL check must start with N/A, got {sql_reason!r}")
    results.append(("4. SOURCE_GAP (HR/Inventory)", "OK (blocked pre-BigQuery, SQL N/A)"))

    # 5. HMAC Handoff Decode + Tamper Rejection (400) + erp_token Tamper Rejection (401)
    token = gap["handoff_token"]
    code, dec = runner.post("/api/handoff/decode", {"token": token})
    _assert(code == 200 and dec.get("valid") is True, f"Valid handoff decode failed: {code} {dec}")
    code_bad, _ = runner.post("/api/handoff/decode", {"token": token + "tamper"})
    _assert(code_bad == 400, f"Tampered handoff must return HTTP 400, got {code_bad}")
    code_401, _ = runner.post("/api/ask", {"question": "test", "erp_token": "forged.token"})
    _assert(code_401 == 401, f"Tampered erp_token must return HTTP 401, got {code_401}")
    results.append(("5. Security (HMAC Handoff & erp_token)", "OK (valid decode=200, tamper=400, forged SSO=401)"))

    # 6. 3-Way Triage & Draft PR Bundle (BigQuery native STRING/FLOAT64 + Evidence.dev + Manifest Patch)
    code, bundle = runner.post(
        "/api/workbench/propose-bundle",
        {
            "question": "在損益月表加上部門費用佔比欄位",
            "sql": "SELECT tenant_id, pl_row_key, signed_pl_amount FROM `yubon-erp.erp_gold.mart_executive_monthly_pl` WHERE tenant_id = 1",
            "model_name": "mart_executive_monthly_pl",
            "grain": ["tenant_id", "pl_row_key"],
            "demo_user_id": "u_sales_01",
            "bi_target": "evidence_dev",
        },
    )
    _assert(code == 200, f"propose-bundle failed (HTTP {code}): {bundle}")
    _assert(bundle["triage"]["action"] == "EXTEND_EXISTING_MODEL", f"Expected EXTEND_EXISTING_MODEL, got {bundle['triage']}")
    _assert(bundle["triage"]["model_owner"] == "finance-analytics@yubon.erp", f"Original owner not preserved: {bundle['triage']}")
    _assert(bundle["triage"]["requested_by_dept"] == "Sales", f"Requester dept mismatch: {bundle['triage']}")
    _assert("data_type: STRING" in bundle["schema_yaml"] and "data_type: varchar" not in bundle["schema_yaml"], f"BigQuery contract types wrong:\n{bundle['schema_yaml']}")
    _assert(bundle["bi_artifact"]["file_path"].endswith(".sql"), f"Expected Evidence.dev .sql source: {bundle['bi_artifact']}")
    _assert("services/erp_semantic_manifest.json" in bundle["draft_pr"]["files"], "Missing erp_semantic_manifest.json in Draft PR")
    results.append(("6. 3-Way Triage & BigQuery Contract Bundle", "OK (EXTEND_EXISTING_MODEL, owner preserved, STRING/INT64, Evidence .sql, manifest patch)"))

    # 7. Closed-Period Golden Numeric Accuracy (Frozen 2025 Full-Year Completed Net Sales)
    # Ground truth verified directly against yubon-erp.erp_gold.mart_sales_customer_performance:
    # SELECT SUM(net_sales_amount) WHERE tenant_id=1 AND is_completed=TRUE AND DATE(order_date) BETWEEN '2025-01-01' AND '2025-12-31' -> 10247923.0
    expected_2025_net_sales = 10247923.0
    code, golden = runner.post(
        "/api/ask",
        {
            "question": "2025 年全年（2025-01-01 到 2025-12-31）已完成訂單的淨銷售總額（net_sales_amount）是多少？",
            "tenant_id": 1,
            "bi_target": "evidence_dev",
        },
    )
    _assert(code == 200, f"Gate 7 /api/ask failed (HTTP {code}): {golden}")
    _assert(golden.get("status") == "ANSWER", f"Gate 7 expected status=ANSWER, got {golden}")
    _assert(golden.get("primary_value") is not None, f"Gate 7 missing primary_value: {golden}")
    actual_val = float(golden["primary_value"])
    _assert(
        abs(actual_val - expected_2025_net_sales) <= 0.05,
        f"Gate 7 numeric mismatch! expected={expected_2025_net_sales}, actual={actual_val}, sql={golden.get('sql')}",
    )
    g_checks = golden.get("checks") or {}
    for key in ("structured", "sql", "faithfulness"):
        _assert(g_checks.get(key, {}).get("passed") is True, f"Gate 7 check {key} failed: {g_checks}")
    results.append(("7. Closed-Period Golden Numeric (2025 Net Sales)", f"OK (value={actual_val:.2f} == {expected_2025_net_sales:.2f}, 3/3 checks)"))

    print("\n=== STAGE 4 LIVE E2E INTEGRATION REPORT ===")
    for name, status in results:
        print(f"  [PASS] {name}: {status}")
    print("ALL 7 LIVE E2E GATES PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="Fail-Loud Stage 4 Live E2E Integration Test")
    parser.add_argument("--url", default=DEFAULT_CLOUD_RUN_URL, help="Target Cloud Run base URL")
    parser.add_argument("--local", action="store_true", help="Run in-process against local FastAPI + real Gemini/BigQuery")
    args = parser.parse_args()

    runner = _LocalTestClientRunner() if args.local else _HttpRunner(args.url)
    try:
        run_live_e2e(runner)
    except Exception as exc:
        print(f"\n[FAIL-LOUD] Stage 4 Live E2E FAILED: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
