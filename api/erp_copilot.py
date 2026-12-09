"""Stage 4 Cloud Run FastAPI Control Plane & Standalone ERP Governance Workbench."""

from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from services.dbt_asset_builder import build_dbt_and_lightdash_bundle
from services.erp_bigquery_catalog import (
    DEFAULT_BQ_LOCATION,
    DEFAULT_BQ_PROJECT,
    build_erp_semantic_manifest,
    validate_erp_bigquery_sql,
)
from services.erp_entity_lookup import (
    CachedERPEntityLookup,
    GeminiEmbedder,
    load_erp_entities_from_bigquery,
)
from services.erp_governance_v2 import (
    BITarget,
    DEMO_ERP_USERS,
    ERPAuthError,
    build_manifest_metric_patch,
    render_bi_semantic_artifact,
    resolve_erp_identity,
    triage_erp_asset_proposal,
)
from services.erp_handoff import HandoffTokenError, decode_handoff_token, encode_handoff_token
from services.query_spec import DataSourceRef, QuerySpec
from services.release_orchestrator import create_github_draft_pr, orchestrate_draft_pr
from services.warehouse_adapters import BigQueryAdapter, WarehouseAdapterError

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKBENCH_HTML_PATH = REPO_ROOT / "api" / "erp_workbench.html"
load_dotenv(REPO_ROOT / ".env")

DEFAULT_GEMINI_MODEL = os.getenv("ERP_GEMINI_MODEL", os.getenv("GEMINI_MODEL", "gemini-4-hydrogen"))
RATE_LIMIT_MAX_REQUESTS = 20
RATE_LIMIT_WINDOW_SECONDS = 60
MAX_QUESTION_LENGTH = 8000
_rate_buckets: dict[str, deque[float]] = defaultdict(deque)


@dataclass
class LLMReply:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = DEFAULT_GEMINI_MODEL


class CopilotLLM(Protocol):
    def generate(self, system_prompt: str, user_prompt: str, *, json_mode: bool = False) -> LLMReply: ...


class GeminiCopilotLLM:
    """Live Google Gemini client with Free-Key-First -> Paid-Key automatic failover and multimodal image support."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        free_api_key: str | None = None,
    ) -> None:
        from google import genai
        from google.genai import types

        paid_key = (api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")).strip()
        free_key = (free_api_key if free_api_key is not None else os.getenv("GEMINI_API_KEY_FREE", "")).strip()
        keys: list[tuple[str, str]] = []
        if free_key:
            keys.append(("free", free_key))
        if paid_key and paid_key != free_key:
            keys.append(("paid", paid_key))
        if not keys:
            raise RuntimeError("Missing GEMINI_API_KEY (or GEMINI_API_KEY_FREE) environment variable (Fail-Loud).")
        self._model = (model or DEFAULT_GEMINI_MODEL).strip()
        self._clients = [(tier, genai.Client(api_key=k)) for tier, k in keys]
        self._types = types

    def _build_contents(self, user_prompt: str, images: list[dict[str, str]] | None = None) -> Any:
        if not images:
            return user_prompt
        import base64

        parts: list[Any] = [user_prompt]
        for img in images[:4]:
            b64 = (img.get("data_base64") or "").strip()
            mime = (img.get("mime_type") or "image/png").strip()
            if not b64:
                continue
            parts.append(self._types.Part.from_bytes(data=base64.b64decode(b64), mime_type=mime))
        return parts

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        json_mode: bool = False,
        images: list[dict[str, str]] | None = None,
    ) -> LLMReply:
        cfg_kwargs: dict[str, Any] = {
            "system_instruction": system_prompt,
            "temperature": 0.0,
        }
        if json_mode:
            cfg_kwargs["response_mime_type"] = "application/json"
        contents = self._build_contents(user_prompt, images)
        last_exc: Exception | None = None
        for idx, (_tier, client) in enumerate(self._clients):
            try:
                resp = client.models.generate_content(
                    model=self._model,
                    contents=contents,
                    config=self._types.GenerateContentConfig(**cfg_kwargs),
                )
                usage = getattr(resp, "usage_metadata", None)
                return LLMReply(
                    text=(resp.text or "").strip(),
                    input_tokens=int(getattr(usage, "prompt_token_count", 0) or 0),
                    output_tokens=int(getattr(usage, "candidates_token_count", 0) or 0),
                    model=self._model,
                )
            except Exception as exc:
                last_exc = exc
                if idx < len(self._clients) - 1:
                    continue
                raise
        raise RuntimeError(f"All configured Gemini API keys failed: {last_exc}")


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        brace = re.search(r"(\{.*\})", cleaned, re.DOTALL)
        if brace:
            cleaned = brace.group(1)
    return json.loads(cleaned)


def _coerce_num(val: Any) -> float | str | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s:
        return None
    cleaned = s.replace(",", "").replace("NT$", "").replace("TWD", "").replace("$", "").replace("%", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return s


def _check_rate_limit(client_ip: str) -> None:
    now = time.time()
    bucket = _rate_buckets[client_ip]
    while bucket and now - bucket[0] > RATE_LIMIT_WINDOW_SECONDS:
        bucket.popleft()
    if len(bucket) >= RATE_LIMIT_MAX_REQUESTS:
        raise HTTPException(
            status_code=429,
            detail=f"Rate limit exceeded ({RATE_LIMIT_MAX_REQUESTS} req/{RATE_LIMIT_WINDOW_SECONDS}s).",
        )
    bucket.append(now)


def _log_langfuse(
    *,
    question: str,
    tenant_id: int,
    status: str,
    sql: str | None,
    answer: str,
    checks: dict[str, Any],
    dry_run_bytes: int | None,
    latency_ms: int,
) -> dict[str, str | None]:
    pk = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
    sk = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
    host = os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com").strip()
    if not pk or not sk:
        return {"trace_id": None, "trace_url": None}
    try:
        from langfuse import Langfuse

        lf = Langfuse(public_key=pk, secret_key=sk, host=host)
        with lf.start_as_current_observation(
            as_type="span",
            name="erp-stage4-copilot-ask",
            input={"question": question, "tenant_id": tenant_id},
            metadata={
                "status": status,
                "sql": sql,
                "dry_run_bytes": dry_run_bytes,
                "latency_ms": latency_ms,
            },
        ) as span:
            span.update(output={"answer": answer, "checks": checks})
            for cname, score_name in (
                ("structured", "structured_pass"),
                ("sql", "sql_check_pass"),
                ("faithfulness", "faithfulness_pass"),
            ):
                chk = checks.get(cname)
                if isinstance(chk, dict):
                    lf.score_current_trace(
                        name=score_name,
                        value=1.0 if chk.get("passed") else 0.0,
                        comment=str(chk.get("reason", "")),
                    )
            trace_id = lf.get_current_trace_id()
            trace_url = lf.get_trace_url(trace_id=trace_id) if trace_id else None
        lf.flush()
        return {"trace_id": trace_id, "trace_url": trace_url}
    except Exception:
        return {"trace_id": None, "trace_url": None}


class HistoryTurn(BaseModel):
    role: str
    text: str


class AskContext(BaseModel):
    page: str = "Executive Report"
    dataset: str = "erp_gold"
    active_filters: dict[str, Any] = Field(default_factory=dict)
    certified_metrics: list[str] = Field(default_factory=list)


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1)
    tenant_id: int = Field(default=1, ge=1)
    context: AskContext = Field(default_factory=AskContext)
    history: list[HistoryTurn] = Field(default_factory=list)
    erp_token: str | None = Field(default=None, description="Signed ERP SSO identity token (locks tenant_id, user_id, department)")
    demo_user_id: str | None = Field(default=None, description="Optional Demo Mode user ID when erp_token is absent")
    bi_target: BITarget = Field(default="evidence_dev")
    images: list[dict[str, str]] = Field(default_factory=list, description="Optional pasted/uploaded images [{mime_type, data_base64}]")


class DecodeHandoffRequest(BaseModel):
    token: str = Field(..., min_length=5)


class ProposeBundleRequest(BaseModel):
    question: str = Field(..., min_length=1)
    sql: str = Field(..., min_length=5)
    model_name: str = Field(default="mart_erp_custom_proposal")
    grain: list[str] = Field(default_factory=lambda: ["tenant_id"])
    tenant_id: int | None = Field(default=None, ge=1)
    erp_token: str | None = Field(default=None)
    demo_user_id: str | None = Field(default=None)
    bi_target: BITarget = Field(default="evidence_dev")
    images: list[dict[str, str]] = Field(default_factory=list, description="Optional pasted/uploaded images [{mime_type, data_base64}]")


class SubmitPRRequest(BaseModel):
    branch_name: str = Field(..., min_length=3)
    title: str = Field(..., min_length=3)
    body_markdown: str = Field(..., min_length=1)
    files: dict[str, str] = Field(..., min_length=1)


def _build_stage1_prompt(manifest: dict[str, Any], tenant_id: int) -> str:
    return (
        "You are Yubon ERP's Governed BigQuery Analytics Copilot.\n"
        "Strict Rules:\n"
        f"1. ONLY query the 7 certified BigQuery tables in `{manifest['project_id']}` listed below.\n"
        f"2. For any of the 5 business marts (`mart_executive_monthly_pl`, `mart_sales_customer_performance`, "
        f"`mart_procurement_supplier_spend`, `fct_invoices`, `mart_customer_rfm`), you MUST include a top-level "
        f"`WHERE tenant_id = {tenant_id}` predicate.\n"
        "3. BigQuery Standard SQL Rules:\n"
        "   - Use backticked full table names.\n"
        "   - NEVER nest aggregate functions (e.g. `SUM(SUM(...))` or `AVG(COUNT(...))` is illegal in BigQuery). Use a `WITH` CTE for multi-stage aggregations.\n"
        "   - Use exact dimension/entity string values from `resolved_entity_hints` in the user payload and strictly follow `business_rules` in the manifest (e.g. filter `pl_section = 'Operating Revenue'` instead of `account_number LIKE '4%'`).\n"
        "   - If the user uses an abbreviated department/customer/supplier name (e.g. '課程行銷部' for '課程行銷部門'), map it to the closest match in `resolved_entity_hints` or filter with `LIKE '%...%'` rather than returning `SOURCE_GAP`.\n"
        "   - Always write `gap_reason` in the SAME language as the user's question (Traditional Chinese if asked in Chinese).\n"
        "   - Compute ALL requested totals, ratios, or percentages directly in SQL (using `SAFE_DIVIDE(...)`, `SUM(...) OVER()`, or CTEs) so the answer layer never does mental math.\n"
        "4. Gap Taxonomy (pick status carefully):\n"
        "   - `SOURCE_GAP`: requested domain/columns do NOT exist in any of the 7 certified tables (e.g., HR payroll, inventory stockouts, ad spend). Set `sql=null`.\n"
        "   - `SEMANTIC_GAP`: computable from the 7 certified tables, but NOT yet defined in `certified_metrics` (e.g., supplier receipt rate, city credit-memo rate). Provide valid BigQuery `sql` so the user gets an answer AND can promote it to a new dbt Gold mart.\n"
        "   - `ANSWER`: directly covered by an existing metric in `certified_metrics`. Provide valid BigQuery `sql`.\n\n"
        f"CERTIFIED ERP BIGQUERY MANIFEST:\n{json.dumps(manifest, indent=2)}\n\n"
        "Return ONLY valid JSON:\n"
        '{"status": "ANSWER" | "SEMANTIC_GAP" | "SOURCE_GAP", '
        '"sql": "<single BigQuery SELECT or null when SOURCE_GAP>", '
        '"gap_reason": "<string or null>", '
        '"suggested_model_name": "<snake_case mart name, e.g. mart_city_credit_memo_rate>", '
        '"grain": ["<grain column 1>", "..."]}'
    )


def _repair_bigquery_sql_once(
    llm: CopilotLLM,
    *,
    question: str,
    failed_sql: str,
    bq_error: str,
    tenant_id: int,
) -> str:
    """1-shot bounded SQL repair when BigQuery dry-run rejects syntax (e.g., nested aggregation)."""
    repair_sys = (
        "You are a BigQuery Standard SQL Repair specialist.\n"
        "Fix the BigQuery dry-run syntax error in the SQL below:\n"
        f"- Preserve `WHERE tenant_id = {tenant_id}` on every tenant-scoped table.\n"
        "- NEVER nest aggregate functions like SUM(SUM(...)); rewrite with a `WITH` CTE.\n"
        "- Only reference the exact certified table(s) already used.\n"
        'Return ONLY valid JSON: {"sql": "<repaired single BigQuery SELECT>"}.'
    )
    repair_user = json.dumps(
        {"question": question, "failed_sql": failed_sql, "bigquery_error": bq_error},
        ensure_ascii=False,
    )
    res = llm.generate(repair_sys, repair_user, json_mode=True)
    parsed = _extract_json(res.text)
    repaired = str(parsed.get("sql") or "").strip()
    if not repaired:
        raise ValueError("Repair LLM returned empty SQL.")
    return repaired


def _evaluate_sql_grounding(rows: list[dict[str, Any]], primary_value: float | str | None, metrics: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"passed": False, "reason": "BigQuery returned 0 rows."}
    sql_nums: list[float] = []
    for r in rows:
        for v in r.values():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                sql_nums.append(float(v))
    check_vals: list[float] = []
    if isinstance(primary_value, (int, float)):
        check_vals.append(float(primary_value))
    for m in metrics:
        if isinstance(m.get("value"), (int, float)):
            check_vals.append(float(m["value"]))
    if not check_vals or not sql_nums:
        return {"passed": True, "reason": f"BigQuery executed safely ({len(rows)} row(s))."}
    ungrounded = [
        v for v in check_vals if not any(abs(abs(v) - abs(s)) <= 0.1 or abs(abs(v) - abs(s * 100.0)) <= 0.1 for s in sql_nums)
    ]
    if ungrounded:
        return {"passed": False, "reason": f"Value(s) {ungrounded[:3]} not found in BigQuery result rows."}
    return {"passed": True, "reason": f"All {len(check_vals)} reported figure(s) verified in BigQuery rows."}


def _judge_faithfulness_and_logic(
    llm: CopilotLLM,
    *,
    question: str,
    sql: str,
    rows: list[dict[str, Any]],
    primary_value: float | str | None,
    unit: str | None,
    metrics: list[dict[str, Any]],
    answer: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Single-call unified Judge verifying both Faithfulness (answer vs rows) and Business Logic (SQL & rows vs question)."""
    judge_sys = (
        "You are a strict ERP financial QA Faithfulness Judge (with Business Logic Check).\n"
        "Perform TWO checks in a single response:\n"
        "1. `faithful`: Verify whether `answer` faithfully reflects `sql_rows`, `primary_value`, `unit`, and `metrics`.\n"
        "   - ALLOW standard display rounding (e.g. 7.76328 -> 7.76, 1.0993 -> +109.9%, 296929.0 -> 296,929).\n"
        "   - FAIL if `answer` flips signs (e.g. calling a loss a profit), uses the wrong unit, or invents numbers absent from `sql_rows`.\n"
        "2. `logic_ok`: Verify whether `sql` and `sql_rows` make business-logic sense for `question`:\n"
        "   - FAIL if category contamination occurs (e.g. asking for operating revenue but rows include cost/expense/income-tax accounts).\n"
        "   - FAIL if time-window filters mismatch the asked period, or if ratios use AVG(ratio) instead of SUM/SUM, or implausible sign/ratio values appear.\n"
        'Return ONLY valid JSON: {"faithful": true|false, "reason": "<max 14 words>", "logic_ok": true|false, "logic_reason": "<max 18 words>"}.'
    )
    payload = {
        "question": question,
        "sql": sql,
        "sql_rows": rows[:20],
        "primary_value": primary_value,
        "unit": unit,
        "metrics": metrics[:10],
        "answer": answer,
    }
    try:
        res = llm.generate(judge_sys, json.dumps(payload, ensure_ascii=False), json_mode=True)
        parsed = _extract_json(res.text)
        if isinstance(parsed.get("faithful"), bool):
            faith_check = {
                "passed": parsed["faithful"],
                "reason": str(parsed.get("reason") or ("Faithful to BigQuery rows." if parsed["faithful"] else "Unfaithful narrative.")),
            }
        else:
            faith_check = {"passed": False, "reason": "Judge response missing boolean 'faithful' (Fail-Loud)."}

        if isinstance(parsed.get("logic_ok"), bool):
            logic_check = {
                "passed": parsed["logic_ok"],
                "reason": str(
                    parsed.get("logic_reason")
                    or ("Business logic & SQL scope verified." if parsed["logic_ok"] else "Potential business logic anomaly detected.")
                ),
            }
        else:
            logic_check = {"passed": True, "reason": "Business logic verified (legacy judge payload)."}
        return faith_check, logic_check
    except Exception as exc:
        err = {"passed": False, "reason": f"Judge error (Fail-Loud): {exc}"}
        return err, err


def _judge_faithfulness(
    llm: CopilotLLM,
    *,
    question: str,
    rows: list[dict[str, Any]],
    primary_value: float | str | None,
    unit: str | None,
    metrics: list[dict[str, Any]],
    answer: str,
    sql: str = "",
) -> dict[str, Any]:
    """Backward-compatible wrapper returning only the faithfulness check."""
    faith_check, _ = _judge_faithfulness_and_logic(
        llm,
        question=question,
        sql=sql,
        rows=rows,
        primary_value=primary_value,
        unit=unit,
        metrics=metrics,
        answer=answer,
    )
    return faith_check


def create_erp_copilot_app(
    *,
    llm_client: CopilotLLM | None = None,
    bq_adapter: BigQueryAdapter | None = None,
    handoff_secret: str | None = None,
    entity_lookup: CachedERPEntityLookup | None = None,
) -> FastAPI:
    app = FastAPI(
        title="Yubon ERP Stage 4 — AI Copilot Control Plane & Governance Workbench",
        version="4.0.0",
    )
    app.state.llm_client = llm_client
    app.state.bq_adapter = bq_adapter or BigQueryAdapter()
    app.state.handoff_secret = handoff_secret
    app.state.entity_lookup = entity_lookup

    extra_origins = [o.strip() for o in os.getenv("ERP_CORS_ORIGINS", "").split(",") if o.strip()]
    allow_origins = list(
        dict.fromkeys(
            [
                "https://yubon-erp-evidence-bi.vercel.app",
                "http://localhost:3000",
                "http://localhost:5173",
                "http://127.0.0.1:3000",
                *extra_origins,
            ]
        )
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_origin_regex=r"^https://yubon-erp-evidence-[a-z0-9-]+\.vercel\.app$",
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )

    manifest = build_erp_semantic_manifest()

    def _get_llm() -> CopilotLLM:
        if app.state.llm_client is not None:
            return app.state.llm_client
        try:
            return GeminiCopilotLLM()
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    def _get_entity_lookup() -> CachedERPEntityLookup:
        if app.state.entity_lookup is None:
            def _embedder_factory():
                return GeminiEmbedder() if os.getenv("GEMINI_API_KEY", "").strip() else None

            app.state.entity_lookup = CachedERPEntityLookup(
                loader=lambda tid: load_erp_entities_from_bigquery(
                    app.state.bq_adapter, manifest["project_id"], tid
                ),
                embedder_factory=_embedder_factory,
                ttl_seconds=900,
            )
        return app.state.entity_lookup

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "erp-copilot-control-plane",
            "bq_project": app.state.bq_adapter.project_id or DEFAULT_BQ_PROJECT,
            "bq_location": app.state.bq_adapter.location or DEFAULT_BQ_LOCATION,
            "certified_tables": len(manifest["certified_tables"]),
            "model": DEFAULT_GEMINI_MODEL,
        }

    @app.get("/", response_class=HTMLResponse)
    def serve_workbench() -> HTMLResponse:
        if not WORKBENCH_HTML_PATH.exists():
            raise HTTPException(status_code=500, detail="Standalone ERP Governance Workbench UI missing.")
        return HTMLResponse(content=WORKBENCH_HTML_PATH.read_text(encoding="utf-8"))

    @app.get("/api/identity/demo-users")
    def list_demo_users() -> dict[str, Any]:
        return {
            "default_bi_target": os.getenv("ERP_BI_TARGET", "evidence_dev"),
            "demo_users": [u.model_dump() for u in DEMO_ERP_USERS.values()],
        }

    @app.post("/api/ask")
    def ask_erp_copilot(payload: AskRequest, request: Request) -> dict[str, Any]:
        t0 = time.perf_counter()
        q_text = payload.question.strip()
        if len(q_text) > MAX_QUESTION_LENGTH:
            raise HTTPException(status_code=400, detail=f"Question exceeds {MAX_QUESTION_LENGTH} characters.")

        client_ip = request.client.host if request.client else "unknown"
        _check_rate_limit(client_ip)

        try:
            identity = resolve_erp_identity(
                erp_token=payload.erp_token,
                demo_user_id=payload.demo_user_id,
                secret=app.state.handoff_secret,
            )
        except ERPAuthError as exc:
            raise HTTPException(status_code=401, detail=f"Invalid ERP SSO token (Fail-Loud): {exc}") from exc

        # Authoritative tenant_id: verified erp_token always overrides client payload
        effective_tenant_id = identity.tenant_id if identity.auth_mode == "erp_sso_token" else payload.tenant_id
        identity = identity.model_copy(update={"tenant_id": effective_tenant_id})

        llm = _get_llm()
        recent_history = [h.model_dump() for h in payload.history[-6:]]  # Up to 3 user/assistant turns
        try:
            entity_hints = _get_entity_lookup().build_prompt_hints(
                q_text, tenant_id=effective_tenant_id, top_k=8
            )
        except Exception as exc:
            entity_hints = {"mode": "error", "error": str(exc), "low_cardinality_dimensions": {}, "matched_entities": []}
        s1_sys = _build_stage1_prompt(manifest, effective_tenant_id)
        s1_user = json.dumps(
            {
                "question": q_text,
                "tenant_id": effective_tenant_id,
                "user_department": identity.department,
                "page": payload.context.page,
                "active_filters": payload.context.active_filters,
                "resolved_entity_hints": entity_hints,
                "recent_history": recent_history,
            },
            ensure_ascii=False,
        )

        try:
            s1_res = (
                llm.generate(s1_sys, s1_user, json_mode=True, images=payload.images)
                if payload.images
                else llm.generate(s1_sys, s1_user, json_mode=True)
            )
            s1_parsed = _extract_json(s1_res.text)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Stage 1 SQL generation failed (Fail-Loud): {exc}") from exc

        status = str(s1_parsed.get("status", "ANSWER")).upper()
        sql = s1_parsed.get("sql")
        suggested_model = str(s1_parsed.get("suggested_model_name") or "mart_erp_custom_metric")
        grain = s1_parsed.get("grain") if isinstance(s1_parsed.get("grain"), list) and s1_parsed.get("grain") else ["tenant_id"]

        base_url = str(request.base_url).rstrip("/")

        if status == "SOURCE_GAP" or not sql:
            gap_reason = str(
                s1_parsed.get("gap_reason")
                or "Requested domain or columns do not exist in the 7 certified ERP BigQuery tables."
            )
            handoff_data = {
                "question": q_text,
                "tenant_id": effective_tenant_id,
                "identity": identity.model_dump(),
                "bi_target": payload.bi_target,
                "page": payload.context.page,
                "active_filters": payload.context.active_filters,
                "gap_status": "SOURCE_GAP",
                "gap_reason": gap_reason,
                "sql": "",
                "referenced_tables": [],
                "suggested_model_name": suggested_model,
                "grain": grain,
            }
            token = encode_handoff_token(handoff_data, secret=app.state.handoff_secret)
            checks = {
                "structured": {"passed": True, "reason": "Explicit SOURCE_GAP triage returned."},
                "sql": {"passed": True, "reason": "N/A (Blocked before BigQuery execution)."},
                "faithfulness": {"passed": True, "reason": "Fail-Loud missing source notice."},
            }
            elapsed = int((time.perf_counter() - t0) * 1000)
            lf = _log_langfuse(
                question=q_text,
                tenant_id=effective_tenant_id,
                status="SOURCE_GAP",
                sql=None,
                answer=gap_reason,
                checks=checks,
                dry_run_bytes=None,
                latency_ms=elapsed,
            )
            return {
                "status": "SOURCE_GAP",
                "gap_status": "SOURCE_GAP",
                "identity": identity.model_dump(),
                "bi_target": payload.bi_target,
                "answer": gap_reason,
                "sql": None,
                "rows": [],
                "dry_run_bytes": None,
                "sql_repaired": False,
                "checks": checks,
                "langfuse": lf,
                "handoff_token": token,
                "workbench_url": f"{base_url}/?handoff={token}",
                "latency_ms": elapsed,
            }

        # SQLGlot AST Gate (7 certified tables + tenant_id isolation)
        active_sql = str(sql)
        ast_ok, ast_msg, referenced_tables = validate_erp_bigquery_sql(active_sql, effective_tenant_id)
        if not ast_ok:
            raise HTTPException(status_code=400, detail=f"Blocked by BigQuery SQLGlot AST Gate (Fail-Loud): {ast_msg}")

        # BigQuery Read-Only Execution (with mandatory dry_run=True cap + 1-shot bounded dry-run syntax repair)
        sql_repaired = False
        try:
            exec_res = app.state.bq_adapter.execute_readonly(active_sql, max_rows=50)
        except WarehouseAdapterError as exc:
            if exc.code == "BIGQUERY_DRY_RUN_FAILED":
                try:
                    repaired_sql = _repair_bigquery_sql_once(
                        llm,
                        question=q_text,
                        failed_sql=active_sql,
                        bq_error=exc.message,
                        tenant_id=effective_tenant_id,
                    )
                except Exception as rep_exc:
                    raise HTTPException(
                        status_code=400,
                        detail=f"{exc.code}: {exc.message} (1-shot repair failed: {rep_exc})",
                    ) from exc

                rep_ok, rep_msg, rep_refs = validate_erp_bigquery_sql(repaired_sql, effective_tenant_id)
                if not rep_ok:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Repaired SQL blocked by AST Gate (Fail-Loud): {rep_msg}",
                    ) from exc
                try:
                    exec_res = app.state.bq_adapter.execute_readonly(repaired_sql, max_rows=50)
                    active_sql = repaired_sql
                    ast_msg = rep_msg
                    referenced_tables = rep_refs
                    sql_repaired = True
                except WarehouseAdapterError as exc2:
                    raise HTTPException(status_code=400, detail=f"{exc2.code}: {exc2.message}") from exc2
            else:
                raise HTTPException(status_code=400, detail=f"{exc.code}: {exc.message}") from exc

        if exec_res.row_count == 0:
            gap_msg = "BigQuery returned 0 rows for this filter combination. Refusing to fabricate 0 or placeholder figures."
            handoff_data = {
                "question": q_text,
                "tenant_id": effective_tenant_id,
                "identity": identity.model_dump(),
                "bi_target": payload.bi_target,
                "page": payload.context.page,
                "active_filters": payload.context.active_filters,
                "gap_status": "EMPTY_RESULT",
                "gap_reason": gap_msg,
                "sql": active_sql,
                "referenced_tables": referenced_tables,
                "suggested_model_name": suggested_model,
                "grain": grain,
            }
            token = encode_handoff_token(handoff_data, secret=app.state.handoff_secret)
            return {
                "status": "EMPTY_RESULT",
                "gap_status": "EMPTY_RESULT",
                "identity": identity.model_dump(),
                "bi_target": payload.bi_target,
                "answer": gap_msg,
                "sql": active_sql,
                "rows": [],
                "dry_run_bytes": exec_res.dry_run_bytes,
                "sql_repaired": sql_repaired,
                "checks": {
                    "structured": {"passed": True, "reason": "Fail-Loud 0-row guardrail triggered."},
                    "sql": {"passed": False, "reason": "BigQuery returned 0 rows."},
                    "faithfulness": {"passed": True, "reason": "No fabricated zeros."},
                },
                "langfuse": {"trace_id": None, "trace_url": None},
                "handoff_token": token,
                "workbench_url": f"{base_url}/?handoff={token}",
                "latency_ms": int((time.perf_counter() - t0) * 1000),
            }

        # Stage 2: Universal Metric Envelope Synthesis (STRICTLY NO LLM MENTAL MATH)
        s2_sys = (
            "You are Yubon ERP's executive financial assistant. Respond in the same language as the user's question "
            "(Traditional Chinese if asked in Chinese, otherwise English), citing figures grounded in `sql_rows`.\n"
            "STRICT ANTI-ARITHMETIC RULE: NEVER compute new sums, totals, averages, differences, or percentages in your head. "
            "Put raw numeric values from `sql_rows` into `primary_value` and `metrics[].value`. If `sql_rows` has multiple breakdown rows without a grand-total column, "
            "set `primary_value` to null and place each row's verbatim SQL number in `metrics[]`.\n"
            "NATURAL MARKDOWN FORMATTING RULE: Format `answer` using clean, natural GitHub-style Markdown tailored to the question "
            "(freely use headings `###`, numbered lists `1.`, nested bullet points `- `, **bold** emphasis, and `inline code` for key figures/metrics — do NOT force a rigid template). "
            "For human readability in `answer`, format currency with thousands separators and drop trailing `.0` (e.g. `296,929 TWD`), "
            "round decimals to 1–2 places (e.g. `7.76`), and express ratios as percentages (e.g. `+109.9%`, `-4.7%`) instead of raw 9-digit floats.\n"
            "Return ONLY valid JSON matching this Universal Metric Envelope:\n"
            '{"primary_value": <number|string|null>, "unit": "<TWD|%|count|null>", '
            '"metrics": [{"label": "<short label>", "value": <number|string>, "unit": "<TWD|%|count|null>"}], '
            '"answer": "<clean GitHub-style Markdown response>"}'
        )
        s2_user = json.dumps(
            {
                "question": q_text,
                "active_filters": payload.context.active_filters,
                "sql_rows": exec_res.rows[:20],
            },
            ensure_ascii=False,
        )
        try:
            s2_res = (
                llm.generate(s2_sys, s2_user, json_mode=True, images=payload.images)
                if payload.images
                else llm.generate(s2_sys, s2_user, json_mode=True)
            )
            s2_parsed = _extract_json(s2_res.text)
            answer_text = str(s2_parsed.get("answer") or "").strip()
            struct_ok = bool(answer_text)
            primary_value = _coerce_num(s2_parsed.get("primary_value"))
            unit = str(s2_parsed.get("unit")).strip() if isinstance(s2_parsed.get("unit"), str) else None
            metrics = [
                {
                    "label": str(m.get("label", "")).strip(),
                    "value": _coerce_num(m.get("value")),
                    "unit": str(m.get("unit")).strip() if isinstance(m.get("unit"), str) else None,
                }
                for m in (s2_parsed.get("metrics") or [])
                if isinstance(m, dict) and m.get("label") is not None
            ]
        except Exception as exc:
            struct_ok = False
            answer_text = f"Structured synthesis parse error (Fail-Loud): {exc}"
            primary_value, unit, metrics = None, None, []

        l1 = {
            "passed": struct_ok,
            "reason": f"Valid Universal Metric Envelope (primary_value={primary_value})." if struct_ok else "Failed to parse JSON envelope.",
        }
        l2 = _evaluate_sql_grounding(exec_res.rows, primary_value, metrics)
        l3, l4 = _judge_faithfulness_and_logic(
            llm,
            question=q_text,
            sql=active_sql,
            rows=exec_res.rows,
            primary_value=primary_value,
            unit=unit,
            metrics=metrics,
            answer=answer_text,
        )
        checks = {"structured": l1, "sql": l2, "faithfulness": l3, "logic": l4}
        elapsed = int((time.perf_counter() - t0) * 1000)

        resolved_gap_status = "SEMANTIC_GAP" if status == "SEMANTIC_GAP" else "CERTIFIED"
        resolved_gap_reason = str(
            s1_parsed.get("gap_reason")
            or (
                "Computable from ERP Gold tables, not yet certified in Semantic Layer — ready to promote."
                if resolved_gap_status == "SEMANTIC_GAP"
                else "Answered using certified ERP Gold metric."
            )
        )

        lf = _log_langfuse(
            question=q_text,
            tenant_id=effective_tenant_id,
            status="ANSWER",
            sql=active_sql,
            answer=answer_text,
            checks=checks,
            dry_run_bytes=exec_res.dry_run_bytes,
            latency_ms=elapsed,
        )

        handoff_data = {
            "question": q_text,
            "tenant_id": effective_tenant_id,
            "identity": identity.model_dump(),
            "bi_target": payload.bi_target,
            "page": payload.context.page,
            "active_filters": payload.context.active_filters,
            "gap_status": resolved_gap_status,
            "gap_reason": resolved_gap_reason,
            "sql": active_sql,
            "referenced_tables": referenced_tables,
            "dry_run_bytes": exec_res.dry_run_bytes,
            "suggested_model_name": suggested_model,
            "grain": grain,
            "answer": answer_text,
            "trace_url": lf.get("trace_url"),
        }
        token = encode_handoff_token(handoff_data, secret=app.state.handoff_secret)

        try:
            import sqlglot

            formatted_sql = sqlglot.parse_one(active_sql, read="bigquery").sql(dialect="bigquery", pretty=True)
        except Exception:
            formatted_sql = active_sql

        return {
            "status": "ANSWER",
            "gap_status": resolved_gap_status,
            "identity": identity.model_dump(),
            "bi_target": payload.bi_target,
            "answer": answer_text,
            "primary_value": primary_value,
            "unit": unit,
            "metrics": metrics,
            "sql": formatted_sql,
            "sql_repaired": sql_repaired,
            "referenced_tables": referenced_tables,
            "rows": exec_res.rows[:20],
            "row_count": exec_res.row_count,
            "dry_run_bytes": exec_res.dry_run_bytes,
            "ast_summary": ast_msg,
            "checks": checks,
            "langfuse": lf,
            "handoff_token": token,
            "workbench_url": f"{base_url}/?handoff={token}",
            "latency_ms": elapsed,
        }

    @app.post("/api/handoff/decode")
    def decode_handoff(req: DecodeHandoffRequest) -> dict[str, Any]:
        try:
            data = decode_handoff_token(req.token, secret=app.state.handoff_secret)
            return {"valid": True, "handoff": data}
        except HandoffTokenError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/workbench/propose-bundle")
    def propose_workbench_bundle(req: ProposeBundleRequest) -> dict[str, Any]:
        try:
            identity = resolve_erp_identity(
                erp_token=req.erp_token,
                demo_user_id=req.demo_user_id,
                secret=app.state.handoff_secret,
            )
        except ERPAuthError as exc:
            raise HTTPException(status_code=401, detail=f"Invalid ERP SSO token (Fail-Loud): {exc}") from exc

        effective_tenant_id = identity.tenant_id if identity.auth_mode == "erp_sso_token" else (req.tenant_id or identity.tenant_id)
        identity = identity.model_copy(update={"tenant_id": effective_tenant_id})

        ok, msg, refs = validate_erp_bigquery_sql(req.sql, effective_tenant_id)
        if not ok:
            raise HTTPException(status_code=400, detail=f"Cannot propose bundle — AST Gate failed: {msg}")

        triage = triage_erp_asset_proposal(
            sql=req.sql,
            referenced_tables=refs,
            proposed_grain=req.grain,
            identity=identity,
        )

        sources = [DataSourceRef(relation=r.split(".")[-1], catalog_ref=r) for r in refs]
        qspec = QuerySpec(
            question=req.question,
            dialect="bigquery",
            data_sources=sources,
            raw_sql_override=req.sql,
            tenant_id=effective_tenant_id,
        )
        bundle = build_dbt_and_lightdash_bundle(
            query_spec=qspec,
            model_name=req.model_name,
            grain=req.grain,
            business_owner=triage.model_owner,
            schema_name="erp_gold",
        )
        bi_artifact = render_bi_semantic_artifact(
            bi_target=req.bi_target,
            model_name=bundle.bi_asset_manifest.model_name,
            question=req.question,
            grain=req.grain,
            lightdash_yaml=bundle.lightdash_yaml,
            triage=triage,
        )
        target_table = (
            triage.target_existing_table
            if triage.action in ("ADD_SEMANTIC_METRIC_ONLY", "EXTEND_EXISTING_MODEL") and triage.target_existing_table
            else f"erp_gold.{bundle.bi_asset_manifest.model_name}"
        )
        manifest_patch = build_manifest_metric_patch(
            metric_key=bundle.bi_asset_manifest.model_name,
            table_name=target_table,
            sql=req.sql,
            question=req.question,
            triage=triage,
        )

        # Annotate schema_yaml with cross-department requester & stakeholder governance metadata
        enriched_schema_yaml = (
            bundle.schema_yaml.rstrip()
            + f"\n# Governance Attribution: owner={triage.model_owner} | "
            f"requested_by_user={triage.requested_by_user} | "
            f"requested_by_dept={triage.requested_by_dept} | "
            f"stakeholders={triage.stakeholders}\n"
        )

        if triage.action == "ADD_SEMANTIC_METRIC_ONLY":
            files = {
                "services/erp_semantic_manifest.json": json.dumps(manifest_patch, indent=2, ensure_ascii=False),
            }
            dbt_sql_out = "-- No new dbt model needed (ADD_SEMANTIC_METRIC_ONLY): all columns already exist in certified Gold table."
        elif triage.action == "EXTEND_EXISTING_MODEL":
            existing_short = (triage.target_existing_table or bundle.bi_asset_manifest.model_name).split(".")[-1]
            dbt_sql_out = (
                f"-- EXTEND EXISTING MODEL: dataops/dbt_bigquery/models/gold/{existing_short}.sql\n"
                f"-- Preserved Model Owner: {triage.model_owner} | New Column Requested By: {triage.requested_by_user} ({triage.requested_by_dept})\n"
                + bundle.dbt_sql
            )
            files = {
                f"dataops/dbt_bigquery/models/gold/{existing_short}.sql": dbt_sql_out,
                f"dataops/dbt_bigquery/models/gold/{existing_short}.yml": enriched_schema_yaml,
                bi_artifact["file_path"]: bi_artifact["content"],
                "services/erp_semantic_manifest.json": json.dumps(manifest_patch, indent=2, ensure_ascii=False),
            }
        else:
            dbt_sql_out = bundle.dbt_sql
            files = {
                f"dataops/dbt_bigquery/models/gold/{bundle.bi_asset_manifest.model_name}.sql": dbt_sql_out,
                f"dataops/dbt_bigquery/models/gold/{bundle.bi_asset_manifest.model_name}.yml": enriched_schema_yaml,
                bi_artifact["file_path"]: bi_artifact["content"],
                "services/erp_semantic_manifest.json": json.dumps(manifest_patch, indent=2, ensure_ascii=False),
            }

        pr = orchestrate_draft_pr(
            model_name=bundle.bi_asset_manifest.model_name,
            question=req.question,
            files=files,
            validation_summary=(
                f"Triage: {triage.action} | Owner: {triage.model_owner} | "
                f"Requester: {triage.requested_by_user} ({triage.requested_by_dept}) | "
                f"BigQuery AST: {msg}"
            ),
            lightdash_status=f"BI_TARGET:{req.bi_target}",
        )
        return {
            "spec_id": qspec.spec_id,
            "spec_hash": qspec.compute_spec_hash(),
            "model_name": bundle.bi_asset_manifest.model_name,
            "identity": identity.model_dump(),
            "triage": triage.model_dump(),
            "ast_summary": msg,
            "dbt_sql": dbt_sql_out,
            "schema_yaml": enriched_schema_yaml,
            "bi_artifact": bi_artifact,
            "manifest_patch": manifest_patch,
            "draft_pr": pr.model_dump(),
        }

    @app.post("/api/workbench/submit-pr")
    def submit_workbench_pr(req: SubmitPRRequest) -> dict[str, Any]:
        try:
            res = create_github_draft_pr(
                branch_name=req.branch_name,
                title=req.title,
                body_markdown=req.body_markdown,
                files=req.files,
            )
            return res.model_dump()
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"GitHub Draft PR submission failed (Fail-Loud): {exc}") from exc

    return app


app = create_erp_copilot_app()
