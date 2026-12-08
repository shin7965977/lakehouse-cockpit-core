"""One-Command Live E2E Integration Test for ERP Stage 4 (Cloud Run + BigQuery + Gemini + Langfuse).

Usage:
    python scripts/test_stage4_live_e2e.py
    python scripts/test_stage4_live_e2e.py --base-url https://yubon-erp-copilot-189190055605.asia-southeast1.run.app
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

DEFAULT_URL = os.getenv(
    "ERP_COPILOT_URL",
    "https://yubon-erp-copilot-189190055605.asia-southeast1.run.app",
)


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: int = 45,
) -> tuple[int, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "ignore")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "ignore")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw


def run_suite(base_url: str) -> int:
    base = base_url.rstrip("/")
    results: list[tuple[str, bool, str]] = []

    def record(name: str, ok: bool, detail: str) -> None:
        results.append((name, ok, detail))
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {name}: {detail}")

    # 1. Health & Workbench UI
    code_h, body_h = _http_json(f"{base}/health")
    code_ui, _ = _http_json(f"{base}/")
    ok_1 = code_h == 200 and isinstance(body_h, dict) and body_h.get("certified_tables") == 7 and code_ui == 200
    record("1. Health & Workbench UI", ok_1, f"health={code_h}, tables={body_h.get('certified_tables') if isinstance(body_h, dict) else None}, ui={code_ui}")

    # 2. CERTIFIED Query (RFM Breakdown)
    code_2, r2 = _http_json(
        f"{base}/api/ask",
        method="POST",
        payload={
            "question": "目前各 RFM 客戶分群各有幾位客戶？",
            "tenant_id": 1,
            "bi_target": "evidence_dev",
            "context": {"page": "Overview", "dataset": "erp_gold"},
        },
    )
    chk2 = (r2 or {}).get("checks") if isinstance(r2, dict) else {}
    ok_2 = (
        code_2 == 200
        and r2.get("status") == "ANSWER"
        and r2.get("gap_status") == "CERTIFIED"
        and (r2.get("dry_run_bytes") or 0) > 0
        and (r2.get("row_count") or 0) > 0
        and "tenant_id" in str(r2.get("sql") or "").lower()
        and all(bool((chk2.get(k) or {}).get("passed")) for k in ("structured", "sql", "faithfulness"))
    )
    record("2. CERTIFIED Query (RFM)", ok_2, f"http={code_2}, gap={r2.get('gap_status') if isinstance(r2, dict) else r2}, rows={r2.get('row_count') if isinstance(r2, dict) else 0}")

    # 3. SEMANTIC_GAP Query (Supplier Receipt Rate — computable, uncertified, promotable)
    code_3, r3 = _http_json(
        f"{base}/api/ask",
        method="POST",
        payload={
            "question": "各採購供應商的實際收貨率（receipt_amount_twd 佔 po_amount_twd 比例）最高的前 5 名供應商是誰？",
            "tenant_id": 1,
            "bi_target": "evidence_dev",
            "context": {"page": "Procurement", "dataset": "erp_gold"},
        },
    )
    chk3 = (r3 or {}).get("checks") if isinstance(r3, dict) else {}
    ok_3 = (
        code_3 == 200
        and r3.get("status") == "ANSWER"
        and r3.get("gap_status") == "SEMANTIC_GAP"
        and bool(r3.get("handoff_token"))
        and all(bool((chk3.get(k) or {}).get("passed")) for k in ("structured", "sql", "faithfulness"))
    )
    record("3. SEMANTIC_GAP Query (Supplier Receipt Rate)", ok_3, f"http={code_3}, gap={r3.get('gap_status') if isinstance(r3, dict) else r3}, repaired={r3.get('sql_repaired') if isinstance(r3, dict) else None}")

    # 4. SOURCE_GAP Query (Missing HR Payroll & Stockouts -> no SQL, SQL N/A)
    code_4, r4 = _http_json(
        f"{base}/api/ask",
        method="POST",
        payload={
            "question": "我們目前的員工薪資總額與庫存缺貨率是多少？",
            "tenant_id": 1,
            "bi_target": "evidence_dev",
        },
    )
    sql_reason_4 = str(((r4 or {}).get("checks") or {}).get("sql", {}).get("reason", "")) if isinstance(r4, dict) else ""
    ok_4 = code_4 == 200 and r4.get("status") == "SOURCE_GAP" and r4.get("sql") is None and sql_reason_4.startswith("N/A")
    record("4. SOURCE_GAP Query (Missing Data)", ok_4, f"http={code_4}, status={r4.get('status') if isinstance(r4, dict) else r4}, sql_check='{sql_reason_4}'")

    # 5. HMAC Handoff Decode (Valid + Tampered 400)
    token = (r3.get("handoff_token") if isinstance(r3, dict) else None) or (r2.get("handoff_token") if isinstance(r2, dict) else "")
    code_5a, r5a = _http_json(f"{base}/api/handoff/decode", method="POST", payload={"token": token})
    code_5b, _ = _http_json(f"{base}/api/handoff/decode", method="POST", payload={"token": f"{token}tampered"})
    ok_5 = code_5a == 200 and bool(r5a.get("valid")) and code_5b == 400
    record("5. HMAC Handoff Decode & Tamper Block", ok_5, f"valid_http={code_5a}, tampered_http={code_5b}")

    # 6. Signed erp_token SSO Tamper Block (HTTP 401)
    code_6, _ = _http_json(
        f"{base}/api/ask",
        method="POST",
        payload={"question": "test", "erp_token": "fake_body.fake_sig"},
    )
    ok_6 = code_6 == 401
    record("6. Signed erp_token SSO Tamper Block", ok_6, f"tampered_sso_http={code_6}")

    # 7. Workbench 3-Way Triage + BigQuery STRING/FLOAT64 Contract + BI Artifact + Manifest Patch
    code_7, r7 = _http_json(
        f"{base}/api/workbench/propose-bundle",
        method="POST",
        payload={
            "question": "在損益月表新增部門費用佔比欄位",
            "sql": "SELECT tenant_id, pl_row_key, signed_pl_amount FROM `yubon-erp.erp_gold.mart_executive_monthly_pl` WHERE tenant_id = 1",
            "model_name": "mart_executive_monthly_pl",
            "grain": ["tenant_id", "pl_row_key"],
            "demo_user_id": "u_sales_01",
            "bi_target": "evidence_dev",
        },
    )
    schema_yml = str(r7.get("schema_yaml", "")) if isinstance(r7, dict) else ""
    ok_7 = (
        code_7 == 200
        and r7.get("triage", {}).get("action") == "EXTEND_EXISTING_MODEL"
        and r7.get("triage", {}).get("model_owner") == "finance-analytics@yubon.erp"
        and r7.get("triage", {}).get("requested_by_dept") == "Sales"
        and "varchar" not in schema_yml.lower()
        and "double" not in schema_yml.lower()
        and ("STRING" in schema_yml or "FLOAT64" in schema_yml)
        and "services/erp_semantic_manifest.json" in (r7.get("draft_pr", {}).get("files") or {})
    )
    record("7. Workbench Triage, BigQuery Types & Manifest Patch", ok_7, f"http={code_7}, triage={r7.get('triage', {}).get('action') if isinstance(r7, dict) else r7}")

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\nSummary: {passed}/{len(results)} LIVE E2E checks passed against {base}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Live E2E Integration Test for ERP Stage 4")
    parser.add_argument("--base-url", default=DEFAULT_URL)
    args = parser.parse_args()
    sys.exit(run_suite(args.base_url))
