"""Standalone Public Streamlit Demo: AI Analytics Workbench & Data Governance Lab (Neon PostgreSQL).

Full ERP-parity workflow in a single-company public Streamlit Cloud app:
  1. Governance Timeline (Day 0/5/10/15/20 on Live Neon: WAP, SCD Type 2, Quarantine/LKG, CI Semantic Drift)
  2. Explore & Security Gate (2-step Query Evidence, v1->v2 Candidate Refinement, SQLGlot AST Gate,
     Bounded Auto-Repair + SQL Diff, Live Catalog Search, 1-click Promote to Build)
  3. Build (dbt Gold SQL + Enforced Data Contract + Isolated Validation)
  4. Lightdash BI (Dedicated tab reading Lightdash Cloud Secrets or STAGING_LOCAL_ONLY manifest)
  5. Review & Release (Draft PR Bundle Orchestrator, Promotion Candidates, dlt Missing-Source Proposal)
  6. Elementary, dbt Docs & Live dbt Table Explorer (Neon)

Run locally:
    streamlit run examples/workbench_demo.py
"""

from __future__ import annotations

import html
import json
import os
from pathlib import Path
import sys
from typing import Any
import uuid

from dotenv import load_dotenv
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")

from integrations.lightdash_adapter import LightdashAdapter
from services.consultant_service import (
    ConsultantQueryOutcome,
    EvidenceQuerySummary,
    PreviousCandidateDraft,
    answer_consultant_turn,
    draft_candidate_query,
    propose_consultant_turn,
)
from services.dbt_asset_builder import build_dbt_and_lightdash_bundle
from services.duckdb_executor import generate_gemini_structured, generate_gemini_text
from services.intent_clarifier import ClarificationTurn
from services.langfuse_tracer import (
    get_langfuse_status,
    record_trace_score,
    sync_langfuse_env,
    trace_span,
    trace_turn,
)
from services.neon_demo_engine import (
    JAFFLE_ONE_TO_MANY_JOINS,
    build_jaffle_catalog,
    execute_neon_readonly,
    fetch_demo_state,
    fetch_elementary_evidence,
    repair_day15_dirty_data_wap,
    reset_demo,
    run_day5_normal_refresh,
    run_day10_scd_type2,
    run_day15_dirty_data_wap,
    run_day20_semantic_drift_ci,
)
from services.query_spec import DataSourceRef, OutputSpec, QuerySpec
from services.release_orchestrator import orchestrate_draft_pr
from services.semantic_gap_detector import GapDetectionResult, classify_sql_semantic_gap
from services.source_ingestion import APPROVED_CONNECTOR_REGISTRY, propose_source_ingestion
from services.sql_repair import repair_sql_bounded
from services.sql_validator import validate_and_reconcile_sql
from services.warehouse_adapters import ExecutionResult, WarehouseAdapter, WarehouseAdapterError

MAX_LLM_CALLS_PER_SESSION = 20
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
GEMINI_MODEL_OPTIONS = (
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
)
ELEMENTARY_REPORT_PATH = ROOT / "examples" / "demo_artifacts" / "elementary_report.html"
DBT_DOCS_STATIC_PATH = ROOT / "examples" / "demo_artifacts" / "dbt_docs_static.html"
TIMELINE_SNAPSHOTS_PATH = ROOT / "examples" / "demo_artifacts" / "timeline_snapshots.json"
GH_PAGES_BASE = "https://shin7965977.github.io/lakehouse-cockpit-core"
ELEMENTARY_PAGES_URL = f"{GH_PAGES_BASE}/elementary_report.html"
DBT_DOCS_PAGES_URL = f"{GH_PAGES_BASE}/dbt_docs_static.html"

NAV_TABS = [
    "1️⃣ Governance Timeline",
    "2️⃣ Explore & Security Gate",
    "3️⃣ Build (dbt + Contract)",
    "4️⃣ Lightdash BI",
    "5️⃣ Review & Release",
    "6️⃣ Elementary, dbt Docs & Tables",
]


ERP_THEME_CSS = """
<style>
.stApp {
    background-color: #f8fafc;
}
div.stButton > button[kind="primary"] {
    background-color: #2563eb !important;
    border-color: #2563eb !important;
    color: #ffffff !important;
    font-weight: 600 !important;
    border-radius: 8px !important;
}
div.stButton > button[kind="primary"]:hover {
    background-color: #1d4ed8 !important;
    border-color: #1d4ed8 !important;
}
div.stButton > button[kind="secondary"] {
    background-color: #ffffff !important;
    border: 1px solid #cbd5e1 !important;
    color: #1e293b !important;
    font-weight: 500 !important;
    border-radius: 8px !important;
}
div.stButton > button[kind="secondary"]:hover {
    border-color: #2563eb !important;
    color: #1d4ed8 !important;
    background-color: #eff6ff !important;
}
.erp-pill-row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    justify-content: flex-end;
}
.erp-pill {
    display: inline-block;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.03em;
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
.pill-amber { background: #fef3c7; color: #92400e; border: 1px solid #fcd34d; }
.pill-green { background: #dcfce7; color: #166534; border: 1px solid #86efac; }
.pill-blue  { background: #dbeafe; color: #1e40af; border: 1px solid #93c5fd; }
.pill-red   { background: #fee2e2; color: #991b1b; border: 1px solid #fca5a5; }
.pill-slate { background: #f1f5f9; color: #334155; border: 1px solid #cbd5e1; }
.erp-assumption-box {
    background: #fefce8;
    border: 1px solid #fde047;
    border-radius: 8px;
    padding: 10px 14px;
    font-size: 13px;
    color: #713f12;
    margin: 8px 0 12px 0;
}
.erp-card-title {
    font-size: 15px;
    font-weight: 700;
    color: #0f172a;
    margin-bottom: 2px;
}
.erp-card-sub {
    font-size: 12px;
    color: #64748b;
    margin-bottom: 8px;
}
.erp-passed-banner {
    background: #ecfdf5;
    border: 1px solid #6ee7b7;
    border-radius: 8px;
    padding: 12px 16px;
    color: #065f46;
    font-size: 13px;
    margin: 10px 0;
}
</style>
"""


class _NeonReadOnlyAdapter:
    """Lightweight WarehouseAdapter backed by Neon READ ONLY transactions for bounded SQL Auto-Repair."""

    dialect = "postgres"

    def __init__(self, db_url: str) -> None:
        self.db_url = db_url

    def capabilities(self) -> dict[str, Any]:
        return {"dialect": "postgres", "read_only": True, "provider": "neon"}

    def explain(self, sql: str) -> str:
        try:
            df = execute_neon_readonly(f"EXPLAIN {sql}", max_rows=20, db_url=self.db_url)
            return "\n".join(str(v) for v in df.iloc[:, 0].tolist()) if not df.empty else "EXPLAIN OK"
        except Exception as exc:
            raise WarehouseAdapterError("EXPLAIN_FAILED", str(exc)) from exc

    def execute_readonly(self, sql: str, max_rows: int = 50) -> ExecutionResult:
        try:
            df = execute_neon_readonly(sql, max_rows=max_rows, db_url=self.db_url)
            return ExecutionResult(
                dialect="postgres",
                row_count=len(df),
                columns=list(df.columns),
                rows=json.loads(df.to_json(orient="records", date_format="iso")),
                source_label="neon_postgres_readonly",
            )
        except Exception as exc:
            raise WarehouseAdapterError("EXECUTION_FAILED", str(exc)) from exc


GAP_TOOLTIPS: dict[str, str] = {
    "REUSE_EXISTING": (
        "【做什麼】此問題已對應到 dbt 語意層既有的認證指標，可直接重用。"
        "【為什麼這麼做】避免團隊重複造指標與口徑分歧，讓 AI 探索優先復用公司單一真相來源（Single Source of Truth）。"
    ),
    "NEW_SEMANTIC_METRIC": (
        "【做什麼】底層 Gold 資料表已齊備，但這個計算公式尚未定義在 dbt 語意層中（需新增正式指標）。"
        "【為什麼這麼做】作為治理控制平面，先把一次性 AI 公式標記出來，引導後續 Promote 進 dbt / Lightdash 語意層，避免指標散落成孤島。"
    ),
    "NEW_DBT_MODEL": (
        "【做什麼】現有 Gold Mart 無法直接滿足所需顆粒度（Grain）或彙總結構，需新建一張 dbt Gold Model。"
        "【為什麼這麼做】避免每次查詢都在 BI 端做昂貴或易錯的臨時 Join，透過 dbt 正式建表並加上 Data Contract 才安全可復用。"
    ),
    "TRANSFORMATION_GAP": (
        "【做什麼】原始資料存在，但缺少必要的清洗、時點對齊或衍生轉換邏輯。"
        "【為什麼這麼做】將商業轉換規則收斂進版本控管的 dbt Silver/Gold 層，而不是把複雜補丁寫死在 ad-hoc SQL 裡。"
    ),
    "SOURCE_GAP": (
        "【做什麼】企業資料倉儲目前完全沒有此業務領域的來源資料（例如外部廣告或第三方平台）。"
        "【為什麼這麼做】強制 AI 誠實拒答（Structured Abstention）並轉入 dlt 白名單接入提案，杜絕 LLM 捏造不存在的表與欄位。"
    ),
    "SEMANTIC_AMBIGUITY": (
        "【做什麼】問題中的商業名詞（如『營收』）對應到多個不同口徑的指標，需先與業務對齊。"
        "【為什麼這麼做】寧可先澄清也不盲猜口徑，防止 AI 吐出與財務報表對不上的數字。"
    ),
    "ACCESS_BLOCKED": (
        "【做什麼】呼叫端未獲授權存取此資料域。"
        "【為什麼這麼做】在進入查詢前先執行確定性權限攔截，確保企業資料治理邊界不被 AI 繞過。"
    ),
}

AST_TOOLTIPS: dict[str, str] = {
    "VALID": (
        "【做什麼】SQL 已通過 SQLGlot 語法樹（AST）解析，符合唯讀、白名單、無 1:N Fanout 且屬於標準結構化查詢。"
        "【為什麼這麼做】用確定性程式規則而非 Prompt 祈禱來保證安全，確保進入執行階段的 SQL 100% 可稽核。"
    ),
    "REQUIRES_AE_REVIEW": (
        "【做什麼】SQL 本身是合法安全的唯讀查詢（可直接在沙盒執行），但含進階自訂公式（除法、Window Function、CTE）或風險提示，需 Analytics Engineer 審核。"
        "【為什麼這麼做】控制平面不亂亮假綠燈——允許探索看數，但提醒在正式 Promote 進 dbt 前必須由 AE 覆核商業公式。"
    ),
    "BLOCKED": (
        "【做什麼】SQL 違反確定性安全規則（寫入語法、未授權表、或 1:N Join Fanout 金額膨脹風險），已強制攔截禁止執行。"
        "【為什麼這麼做】在查詢碰到資料庫之前就擋掉破壞性操作與靜默算錯帳的風險，守住企業資料可信度。"
    ),
}


def _format_sql_pretty(sql: str, dialect: str = "postgres") -> str:
    """Pretty-print SQL across multiple indented lines via sqlglot (graceful fallback on non-SQL/Jinja)."""
    clean = (sql or "").strip()
    if not clean:
        return ""
    try:
        import sqlglot

        formatted = sqlglot.transpile(clean, read=dialect, write=dialect, pretty=True)
        return formatted[0] if formatted else clean
    except Exception:
        return clean


def _pill(text: str, variant: str = "slate", tooltip: str = "") -> str:
    if tooltip:
        return (
            f'<span class="erp-pill pill-{variant}" title="{html.escape(tooltip)}" '
            f'style="cursor:help;">{html.escape(text)}</span>'
        )
    return f'<span class="erp-pill pill-{variant}">{html.escape(text)}</span>'


def _resolve_secret(key: str) -> str:
    try:
        if key in st.secrets:
            return str(st.secrets[key]).strip()
    except Exception:
        pass
    return (os.getenv(key) or "").strip()


def _init_session_state() -> None:
    defaults: dict[str, Any] = {
        "active_tab": NAV_TABS[0],
        "llm_calls": 0,
        "chat_messages": [],
        "evidence_history": [],
        "candidate_bundle": None,
        "sent_to_gate": False,
        "editor_sql": "",
        "active_spec": None,
        "last_validation": None,
        "last_repair": None,
        "last_exec_error": "",
        "last_preview_df": None,
        "last_gap": None,
        "gap_events": [],
        "build_bundle": None,
        "build_validation_checks": None,
        "draft_pr_result": None,
        "ingestion_proposal": None,
        "last_timeline_result": None,
        "timeline_view_day": "10",
        "timeline_view_mode": "SNAPSHOT",
        "timeline_live_state": None,
        "trace_session_id": f"wb_{uuid.uuid4().hex[:10]}",
        "selected_gemini_model": DEFAULT_GEMINI_MODEL,
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


def _make_text_llm_callable(api_key: str):
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is required for bounded SQL auto-repair. "
            "Configure GEMINI_API_KEY in Streamlit Secrets or enter one in the sidebar."
        )
    if st.session_state["llm_calls"] >= MAX_LLM_CALLS_PER_SESSION:
        raise RuntimeError(
            f"Demo rate limit reached ({MAX_LLM_CALLS_PER_SESSION} LLM calls per session). "
            "Refresh the page to start a new session."
        )

    def _call_text(prompt: str) -> str:
        st.session_state["llm_calls"] += 1
        return generate_gemini_text(
            prompt=prompt,
            api_key=api_key,
            model=st.session_state.get("selected_gemini_model", DEFAULT_GEMINI_MODEL),
        )

    return _call_text


def _make_structured_llm_callable(api_key: str):
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is required for AI consultation and SQL drafting. "
            "Configure GEMINI_API_KEY in Streamlit Secrets or enter one in the sidebar."
        )
    if st.session_state["llm_calls"] >= MAX_LLM_CALLS_PER_SESSION:
        raise RuntimeError(
            f"Demo rate limit reached ({MAX_LLM_CALLS_PER_SESSION} LLM calls per session). "
            "Refresh the page to start a new session."
        )

    def _call_structured(prompt: str, schema_cls: type[Any]) -> Any:
        st.session_state["llm_calls"] += 1
        return generate_gemini_structured(
            prompt=prompt,
            response_model=schema_cls,
            api_key=api_key,
            model=st.session_state.get("selected_gemini_model", DEFAULT_GEMINI_MODEL),
        )

    return _call_structured


@st.cache_data(show_spinner=False)
def _load_timeline_snapshots() -> dict[str, Any]:
    if not TIMELINE_SNAPSHOTS_PATH.exists():
        return {}
    try:
        return json.loads(TIMELINE_SNAPSHOTS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


@st.cache_data(show_spinner=False)
def _cached_jaffle_catalog():
    return build_jaffle_catalog()


def _ensure_neon_initialized(db_url: str) -> dict[str, Any]:
    state = fetch_demo_state(db_url)
    if not state.get("initialized"):
        reset_demo(db_url)
        state = fetch_demo_state(db_url)
    return state


def _resolve_active_timeline_state(db_url: str) -> dict[str, Any]:
    """Return instant pre-built real-dbt snapshot or session-cached live Neon state (zero DB hit on tab switch)."""
    if (
        st.session_state.get("timeline_view_mode") == "LIVE"
        and st.session_state.get("timeline_live_state") is not None
    ):
        return st.session_state["timeline_live_state"]

    snaps = _load_timeline_snapshots()
    days_map = snaps.get("days") if isinstance(snaps, dict) else None
    if isinstance(days_map, dict) and days_map:
        day_key = str(st.session_state.get("timeline_view_day") or snaps.get("default_day") or "10")
        if day_key not in days_map:
            day_key = next(iter(days_map.keys()))
            st.session_state["timeline_view_day"] = day_key
        return days_map[day_key]

    if st.session_state.get("timeline_live_state") is None:
        st.session_state["timeline_live_state"] = _ensure_neon_initialized(db_url)
        st.session_state["timeline_view_mode"] = "LIVE"
    return st.session_state["timeline_live_state"]


@st.cache_data(ttl=120, show_spinner=False)
def _cached_lightdash_status(lightdash_url: str, api_key: str, project_uuid: str) -> dict[str, Any]:
    adapter = LightdashAdapter(
        lightdash_url=lightdash_url,
        api_key=api_key,
        project_uuid=project_uuid,
    )
    return adapter.check_status()


def _get_lightdash_status() -> dict[str, Any]:
    return _cached_lightdash_status(
        _resolve_secret("LIGHTDASH_URL"),
        _resolve_secret("LIGHTDASH_API_KEY"),
        _resolve_secret("LIGHTDASH_PROJECT_UUID"),
    )


@st.cache_data(ttl=120, show_spinner=False)
def _cached_langfuse_status(pub_key_present: bool, base_url: str) -> dict[str, Any]:
    _ = (pub_key_present, base_url)
    return get_langfuse_status()


def _infer_sql_column_types(df: pd.DataFrame) -> dict[str, str]:
    """Infer PostgreSQL / dbt contract column types from a pandas DataFrame (including psycopg2 Decimal objects)."""
    from datetime import date, datetime
    from decimal import Decimal

    inferred: dict[str, str] = {}
    for col in df.columns:
        dtype_str = str(df[col].dtype).lower()
        if "bool" in dtype_str:
            inferred[col] = "boolean"
        elif "int" in dtype_str:
            inferred[col] = "integer"
        elif "float" in dtype_str or "double" in dtype_str:
            inferred[col] = "double precision"
        elif "datetime" in dtype_str:
            inferred[col] = "timestamp"
        else:
            non_null = df[col].dropna()
            sample = non_null.iloc[0] if len(non_null) > 0 else None
            if isinstance(sample, Decimal):
                inferred[col] = "numeric"
            elif isinstance(sample, bool):
                inferred[col] = "boolean"
            elif isinstance(sample, int):
                inferred[col] = "integer"
            elif isinstance(sample, float):
                inferred[col] = "double precision"
            elif isinstance(sample, datetime):
                inferred[col] = "timestamp"
            elif isinstance(sample, date):
                inferred[col] = "date"
            else:
                inferred[col] = "varchar"
    return inferred


def _record_gap_event(question: str, gap: GapDetectionResult | None) -> None:
    if gap is None:
        return
    cls_val = gap.classification.value
    if cls_val in ("NEW_SEMANTIC_METRIC", "NEW_DBT_MODEL", "TRANSFORMATION_GAP", "SOURCE_GAP"):
        st.session_state["gap_events"].append(
            {
                "question": question,
                "classification": cls_val,
                "candidate_relations": list(gap.candidate_relations or []),
                "rationale": gap.reason,
            }
        )


def _render_sidebar(db_url: str, state: dict[str, Any]) -> str:
    with st.sidebar:
        st.markdown("## 🏛️ AI Analytics Workbench")
        st.caption("Single-Company Jaffle Shop · Neon PostgreSQL · dbt + Elementary")

        server_key = _resolve_secret("GEMINI_API_KEY")
        if server_key:
            st.success("🔐 Gemini AI: Connected (Server Secret)")
            api_key = server_key
        else:
            api_key = st.text_input(
                "Gemini API Key (for Tab 2 AI Chat)",
                value="",
                type="password",
                help="Optional for deterministic Labs (Tab 1, AST Gate, Tab 3-6). Required for live AI chat in Tab 2.",
            )
        selected_model = st.selectbox(
            "Primary LLM Model (auto-failover on 503/429)",
            options=list(GEMINI_MODEL_OPTIONS),
            index=list(GEMINI_MODEL_OPTIONS).index(
                st.session_state.get("selected_gemini_model", DEFAULT_GEMINI_MODEL)
            ),
            help="優先使用所選模型；若遇 Google 503/429 尖峰限流，自動依序降級嘗試 3.8 → 3.7 → 3.6 → 3.5 → 3.5-flash-lite（全數紀錄於 Langfuse）。",
        )
        st.session_state["selected_gemini_model"] = selected_model
        st.caption(
            f"Session LLM quota: **{st.session_state['llm_calls']} / {MAX_LLM_CALLS_PER_SESSION}** · "
            f"Failover: `3.8 → 3.7 → 3.6 → 3.5 → lite`"
        )
        lf_st = _cached_langfuse_status(
            bool(_resolve_secret("LANGFUSE_PUBLIC_KEY")),
            _resolve_secret("LANGFUSE_BASE_URL") or _resolve_secret("LANGFUSE_HOST"),
        )
        if lf_st["status"] == "CONNECTED":
            st.caption(f"🟢 **Langfuse Tracing**: Connected ([Open Cloud ↗]({lf_st['base_url']}))")
        elif lf_st["status"] == "DEGRADED":
            st.caption(f"🟡 **Langfuse Tracing**: Degraded ({lf_st['message']})")
        else:
            st.caption("⚪ **Langfuse Tracing**: Not Configured")

        st.divider()
        latest = state.get("latest_run") or {}
        status = latest.get("status", "HEALTHY")
        status_badge = {
            "HEALTHY": "🟢 HEALTHY",
            "DEGRADED_LKG": "🟡 DEGRADED (LKG Preserved)",
            "PR_BLOCKED": "🔴 CI PR BLOCKED",
        }.get(status, f"⚪ {status}")

        st.markdown(f"**Warehouse Status:** {status_badge}")
        c1, c2 = st.columns(2)
        c1.metric("Gold Orders", f"{state['gold_order_count']:,}")
        c2.metric("SCD2 Versions", f"{state['snapshot_versions']:,}")
        c3, c4 = st.columns(2)
        c3.metric("Realized Rev", f"${state['gold_realized_revenue']:,.0f}")
        c4.metric("Quarantined", f"{state['quarantine_count']}")

        st.divider()
        if st.button(
            "🔄 Reset Live Neon (Day 0)",
            use_container_width=True,
            help="清空並還原 Neon 雲端測試表回 Day 0 初始狀態（120 位客戶、520 筆訂單、初始 SCD2 快照），清除隔離表與髒資料。",
        ):
            with st.spinner("Resetting Neon schemas to clean Day 0 baseline..."):
                res = reset_demo(db_url)
                st.session_state["last_timeline_result"] = res
                st.session_state["timeline_view_day"] = "0"
                st.session_state["timeline_view_mode"] = "LIVE"
                st.session_state["timeline_live_state"] = fetch_demo_state(db_url)
            st.success("Reset to Day 0 baseline!")
            st.rerun()

    return api_key.strip()


def _render_nav_bar() -> str:
    cols = st.columns(len(NAV_TABS))
    for idx, tab_name in enumerate(NAV_TABS):
        is_active = st.session_state["active_tab"] == tab_name
        if cols[idx].button(
            tab_name,
            key=f"nav_btn_{idx}",
            type="primary" if is_active else "secondary",
            use_container_width=True,
        ):
            st.session_state["active_tab"] = tab_name
            st.rerun()
    st.divider()
    return st.session_state["active_tab"]


SCENARIO_NARRATIVES: dict[int, dict[str, str]] = {
    0: {
        "what": "初始化 Jaffle Shop 2025 上半年（H1）基準資料（120 位客戶、520 筆訂單），並以真正的 dbt Core 建立 Silver、SCD Type 2 初始快照與 Gold 正式表。",
        "how": "依序執行 `dbt snapshot` → `dbt run`（建 candidate 表）→ `dbt test --store-failures` → 全部通過後才發布 `dbt_gold.fct_orders_dbt` 與 `mart_scd_comparison`。",
        "why": "所有商業報表與 AI 查詢都從乾淨、經過契約驗證的 Single Source of Truth 起步，避免直接掃描未清洗的原始表。",
        "stakeholder": "業務與管理層拿到的起始數字 100% 經過唯一性、非空與外鍵檢核，且後續所有變更都能追溯版本。",
    },
    5: {
        "what": "第 5 天上游正常湧入 25 筆新訂單（2025-07-01 ~ 07-05），需要例行更新正式 Gold 報表。",
        "how": "執行真實 **Write-Audit-Publish (WAP)**：先 `dbt run --select candidate_fct_orders` 建候選表，再跑 `dbt test --select candidate_fct_orders --store-failures`（`not_null`、`unique`、`relationships`、`dbt_utils.expression_is_true`），全綠後才發布到 `fct_orders_dbt`。",
        "why": "把「建表」跟「發布」拆開——只有驗證通過的候選表才允許覆蓋正式表，防止任何壞資料偷渡進 BI。",
        "stakeholder": "業務每天早上打開 Power BI / Lightdash 看到最新數字，同時獲得自動化品質保證，不需要人工對帳確認。",
    },
    10: {
        "what": "第 10 天有 15 位原本是 `Standard` 的高潛力客戶正式升級為 `VIP`（部分同時跨區異動），上游 ERP 直接覆蓋最新狀態，並產生升級後的新訂單。",
        "how": "執行真實 **`dbt snapshot`（SCD Type 2, `strategy='timestamp'`）**：自動把舊版本的 `dbt_valid_to` 填上 `2025-07-10` 關閉生效，再插入 `VIP` 新版本（`dbt_valid_to = NULL`），並重建 `mart_scd_comparison`。",
        "why": "如果只做覆蓋（SCD Type 1），2025 上半年那 15 位客戶買的 `$7,474.5` 會被「溯及既往」偷算到 VIP 頭上，導致歷史報表憑空失真！",
        "stakeholder": "財務、行銷與管理層在回顧去年或上季各客群業績時，數字永遠維持當時的歷史真相（Point-in-Time Accuracy），不會因為今天客戶升級就讓歷史財報對不上帳。",
    },
    15: {
        "what": "第 15 天上游系統異常，送進 5 筆髒資料（2 筆重複 `order_id`、2 筆負數金額、1 筆 `NULL customer_id`）。",
        "how": "執行真實 **`dbt test --select candidate_fct_orders --store-failures`**：3 項 dbt 測試立即 FAIL，dbt **自動把違規列寫進 `dbt_dev_dbt_test__audit.*` 隔離表**，並跳過 `fct_orders_dbt` 發布——正式 Gold 維持在 **Last-Known-Good（昨日最後可信版本）**！",
        "why": "絕不在 SQL 裡偷寫 `ROW_NUMBER() = 1` 硬吞或讓殘缺資料直接覆蓋正式表（\"A transformation should not resolve an ambiguity it is not authorized to resolve\"）。",
        "stakeholder": "1) 老闆的 BI 看板**不會突然炸掉或算錯帳**（維持可控的 LKG）；2) 分析師直接拿 `dbt_test__audit` 隔離清冊找業務確認「負數金額是上游 Bug 還是新上線的退款規則」，把商業決定權還給業務。",
    },
    20: {
        "what": "第 20 天有工程師開了一支 PR，無意間把 `realized_revenue` 的 `WHERE status = 'Completed'` 移除，導致未付款（`Pending`）與退貨（`Returned`）訂單全被算進實收營收。",
        "how": "在 `ci_pr` 以同一批訂單比對欄位、型別和營收。dbt 業務規則測試檢查每筆訂單的已實現營收。恢復 Completed 條件後可重跑驗證。",
        "why": "資料型別維持一致時，KPI 差額仍能顯示影響幅度。逐筆檢查營收規則能找出總額比對可能漏掉的錯誤。",
        "stakeholder": "用實算差額和失敗紀錄說明影響。正式 KPI 口徑變更需要經資料負責人審核。",
    },
}


def _render_tab1_timeline(db_url: str, state: dict[str, Any]) -> None:
    st.subheader("Interactive Real-dbt Governance & SCD Type 2 Lab (Neon PostgreSQL)")
    st.caption(
        "Click any Day below for **instant switching** across pre-built real dbt Core snapshots (zero multi-user collision), "
        "or click **▶ Live Re-run on Neon** to execute `dbt build` / `dbt snapshot` / `dbt test --store-failures` live against Neon."
    )

    day_specs = [
        (
            "0",
            "🔄 Day 0 Reset Baseline",
            "【重置基準】建立乾淨 Day 0 基線（120 位客戶、520 筆訂單、初始 SCD2 快照）。",
            reset_demo,
            "Running real `dbt build` (Day 0 baseline) on Neon (~10s)...",
        ),
        (
            "5",
            "✅ Day 5 Normal Refresh",
            "【正常刷新 · 真 dbt WAP】寫入 25 筆新訂單 → dbt build + test 全綠 → 發布 fct_orders_dbt。",
            run_day5_normal_refresh,
            "Running real `dbt build -s candidate_fct_orders --store-failures` on Neon (~10s)...",
        ),
        (
            "10",
            "🧬 Day 10 SCD Type 2",
            "【客戶異動 · 真 dbt snapshot】15 位 Standard 客戶升級 VIP → dbt snapshot（SCD Type 2）並重建 mart_scd_comparison。",
            run_day10_scd_type2,
            "Running real `dbt snapshot` (SCD Type 2) & rebuilding `mart_scd_comparison` on Neon (~12s)...",
        ),
        (
            "15",
            "🛡️ Day 15 Dirty Data WAP",
            "【髒資料攔截 · 真 dbt --store-failures】注入 5 筆壞資料 → dbt test 失敗自動寫入 dbt_dev_dbt_test__audit 隔離表 → 保留 LKG。",
            run_day15_dirty_data_wap,
            "Injecting dirty rows & running real `dbt build --store-failures` on Neon (~10s)...",
        ),
        (
            "20",
            "🚨 Day 20 Semantic Drift CI",
            "【CI 攔截語意飄移】移除 Completed 條件，核對 schema、營收差額與 dbt 業務規則，然後修正重跑。",
            run_day20_semantic_drift_ci,
            "Running the simulated CI checks and dbt revenue test on Neon...",
        ),
    ]
    day_spec_map = {d[0]: d for d in day_specs}
    current_day = str(st.session_state.get("timeline_view_day") or "10")
    if current_day not in day_spec_map:
        current_day = "10"

    with st.container(border=True):
        cols = st.columns(5)
        for idx, (d_key, d_label, d_help, _fn, _spin) in enumerate(day_specs):
            is_sel = current_day == d_key
            if cols[idx].button(
                d_label,
                key=f"timeline_day_btn_{d_key}",
                type="primary" if is_sel else "secondary",
                use_container_width=True,
                help=d_help,
            ):
                st.session_state["timeline_view_day"] = d_key
                st.session_state["timeline_view_mode"] = "SNAPSHOT"
                st.rerun()

        mode_l, mode_r = st.columns([2.6, 1.4])
        is_live = st.session_state.get("timeline_view_mode") == "LIVE"
        with mode_l:
            if is_live:
                st.markdown(
                    f'<div class="erp-pill-row" style="justify-content:flex-start;margin:6px 0 8px 0;">'
                    f'{_pill(f"🟢 Live Neon dbt Run Verified · Day {current_day}", "green")}'
                    f'</div>',
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    f'<div class="erp-pill-row" style="justify-content:flex-start;margin:6px 0 8px 0;">'
                    f'{_pill(f"⚡ Pre-built Real-dbt Snapshot · Day {current_day} (Instant View)", "blue")}'
                    f'</div>',
                    unsafe_allow_html=True,
                )
        with mode_r:
            _dk, _dl, _dh, live_fn, live_spinner = day_spec_map[current_day]
            if st.button(
                f"▶ Live Re-run Day {current_day} on Neon",
                key=f"live_rerun_day_{current_day}",
                use_container_width=True,
                help="真的現場對 Neon PostgreSQL 執行一次 dbt Core（約 10 秒），驗證非靜態假資料。",
            ):
                with st.spinner(live_spinner):
                    st.session_state["last_timeline_result"] = live_fn(db_url)
                    st.session_state["timeline_live_state"] = fetch_demo_state(db_url)
                    st.session_state["timeline_view_mode"] = "LIVE"
                st.rerun()

        latest = state.get("latest_run")
        if (
            is_live
            and current_day == "15"
            and latest
            and latest["run_day"] == 15
            and latest["status"] == "DEGRADED_LKG"
            and st.button("Repair Day 15 and rerun checks", key="repair_day15")
        ):
            with st.spinner("Correcting the demo fixture and rerunning candidate checks…"):
                st.session_state["last_timeline_result"] = repair_day15_dirty_data_wap(db_url)
                st.session_state["timeline_live_state"] = fetch_demo_state(db_url)
            st.rerun()

        if (
            is_live
            and current_day == "20"
            and latest
            and int(latest["run_day"]) == 20
            and latest["status"] == "PR_BLOCKED"
            and st.button("Restore Completed rule and rerun Day 20", key="repair_day20", use_container_width=True)
        ):
            with st.spinner("Rechecking the corrected candidate on the same orders..."):
                st.session_state["last_timeline_result"] = run_day20_semantic_drift_ci(db_url, restore_rule=True)
                st.session_state["timeline_live_state"] = fetch_demo_state(db_url)
            st.rerun()

        if latest:
            run_day = int(latest["run_day"])
            st_status = latest["status"]
            if st_status in ("HEALTHY", "CI_CHECKS_PASSED"):
                st.success(f"**Day {run_day} ({latest['sim_date']}) — {latest['event_type']}**: {latest['summary']}")
            elif st_status in ("DEGRADED_LKG", "DEGRADED_OBSERVABILITY"):
                st.warning(f"**Day {run_day} ({latest['sim_date']}) — {latest['event_type']}**: {latest['summary']}")
            else:
                st.error(f"**Day {run_day} ({latest['sim_date']}) — {latest['event_type']}**: {latest['summary']}")

            details = json.loads(latest["details_json"]) if isinstance(latest.get("details_json"), str) else {}

            # Business & Architecture Explanation Card
            narr = SCENARIO_NARRATIVES.get(run_day)
            if narr and latest["event_type"] not in ("DAY15_DIRTY_DATA_WAP_RECOVERED", "DAY20_SEMANTIC_DRIFT_REPAIR"):
                n1, n2 = st.columns(2)
                with n1:
                    st.info(f"**📌 發生了什麼事（What Happened）**\n\n{narr['what']}\n\n**🛠️ dbt 怎麼解決（How dbt Solved It）**\n\n{narr['how']}")
                with n2:
                    st.success(f"**🧠 為什麼這麼做（Why This Architecture）**\n\n{narr['why']}\n\n**💼 對 Stakeholder 的影響與好處**\n\n{narr['stakeholder']}")

            if details.get("dbt_commands"):
                st.code("\n".join(details["dbt_commands"]), language="bash")

            if "publication_freshness" in details:
                freshness = details["publication_freshness"]
                age_hours = freshness.get("age_hours")
                q1, q2, q3 = st.columns(3)
                q1.metric(
                    "Candidate Quality",
                    details.get("candidate_quality", "UNKNOWN"),
                )
                q2.metric(
                    "Published Order-Key Quality",
                    details.get("published_order_key_quality", "UNKNOWN"),
                )
                q3.metric(
                    "Publication Freshness",
                    freshness.get("status", "UNKNOWN"),
                    delta=(
                        f"{age_hours}h / {freshness['budget_hours']}h budget"
                        if age_hours is not None else None
                    ),
                    delta_color="normal" if freshness.get("status") == "FRESH" else "inverse",
                )
                st.caption(
                    f"Last successful publication: `{freshness.get('last_published_at') or 'No publication recorded'}` · "
                    f"Checked at (deterministic demo clock): `{freshness.get('checked_at')}`"
                )
                if freshness.get("error"):
                    st.error(f"Publication freshness check: {freshness['error']}")
                if freshness.get("dbt_results"):
                    st.markdown("#### dbt Publication Freshness Result (`day15_published_orders_freshness`)")
                    st.dataframe(pd.DataFrame(freshness["dbt_results"]), use_container_width=True, hide_index=True)

            if "wap_checks" in details:
                st.markdown("#### Real dbt Test Results (`dbt test --select candidate_fct_orders --store-failures`)")
                st.dataframe(pd.DataFrame(details["wap_checks"]), use_container_width=True, hide_index=True)

            if run_day == 15 and state.get("day15_failure_evidence"):
                evidence = state["day15_failure_evidence"]
                with st.expander(f"Previous Day 15 failure evidence · run #{evidence['run_id']}"):
                    st.dataframe(pd.DataFrame(evidence["rows"]), use_container_width=True, hide_index=True)

            if "ci_gates" in details:
                st.markdown("#### Simulated PR checks (`feat/update-revenue-filter`)")
                st.caption(f"Simulated PR change: {details.get('drifted_rule')}")
                st.dataframe(pd.DataFrame(details["ci_gates"]), use_container_width=True, hide_index=True)
                m1, m2, m3 = st.columns(3)
                m1.metric("Baseline Realized Revenue", f"${details['prod_revenue']:,.2f}")
                delta_pct = details["delta_pct"]
                m2.metric(
                    "PR Candidate Revenue",
                    f"${details['pr_revenue']:,.2f}",
                    delta=f"{delta_pct:+.2f}%" if delta_pct is not None else None,
                    delta_color="inverse",
                )
                m3.metric("Simulated CI", "PASS" if details.get("merge_allowed") else "BLOCKED")
                if details.get("dbt_results"):
                    st.markdown("#### dbt business rule results")
                    st.dataframe(pd.DataFrame(details["dbt_results"]), use_container_width=True, hide_index=True)

    col_l, col_r = st.columns(2)
    with col_l:
        with st.container(border=True):
            st.markdown("#### 🧬 SCD Type 1 vs. SCD Type 2 (`dbt_dev_dbt_gold.mart_scd_comparison`)")
            st.caption(
                "Materialized by real dbt Gold model `mart_scd_comparison.sql`. After **Day 10**, notice how naive SCD Type 1 "
                "retroactively distorts H1 2025 revenue, while **Point-in-Time SCD Type 2** preserves historical truth."
            )
            st.dataframe(pd.DataFrame(state["scd_comparison"]), use_container_width=True, hide_index=True)

    with col_r:
        with st.container(border=True):
            st.markdown("#### 📜 Real dbt Snapshot History (`dbt_snapshots.snap_customers_dbt`)")
            if state["scd_changed_rows"]:
                st.dataframe(pd.DataFrame(state["scd_changed_rows"]), use_container_width=True, hide_index=True)
            else:
                st.info("No multi-version customers yet. Click **🧬 Day 10 SCD Type 2** above to run real `dbt snapshot`.")

    with st.container(border=True):
        st.markdown("#### 🛡️ Native dbt `--store-failures` Quarantine (`dbt_dev_dbt_test__audit.*`)")
        if state["quarantine_rows"]:
            st.caption(
                "100% populated automatically by `dbt test --select candidate_fct_orders --store-failures` (zero hardcoded rows). "
                "Share these exact failing records with stakeholders before touching production SQL."
            )
            st.dataframe(pd.DataFrame(state["quarantine_rows"]), use_container_width=True, hide_index=True)
        else:
            st.info("No dbt test audit failures stored. Click **🛡️ Day 15 Dirty Data WAP** to trigger real `dbt test --store-failures`.")


def _render_tab2_explore(db_url: str, api_key: str, catalog) -> None:
    st.subheader("Explore → Candidate Governed Query (v1 → v2) → SQLGlot AST Security Gate")
    st.caption(
        "ERP-parity flow: Free Consultation (with Query Evidence) → Draft / Refine Candidate Query (v1 → v2) → "
        "Approve & Send to Security Gate → Validate / Auto-Repair / Confirm `spec_hash` → Execute Read-Only → 1-Click Promote to Build."
    )

    # ── Step 1: Consultation Card ──────────────────────────────────────────────
    with st.container(border=True):
        h_left, h_right = st.columns([3, 1])
        with h_left:
            st.markdown(
                '<div class="erp-card-title" '
                'title="【做什麼】與 AI 顧問進行多輪商業假設對齊，並先跑 0–2 條唯讀 Query Evidence 直接查證 Neon 真實數據。'
                '【為什麼這麼做】把 AI 探索接進治理閉環的第一步：先用真實資料驗證方向與口徑，再收斂成正式候選 SQL，避免一開始就盲目建表。" '
                'style="cursor:help;">1. Business Consultation & Intent Framing '
                '<span style="color:#64748b;font-size:0.85rem;">ⓘ</span></div>',
                unsafe_allow_html=True,
            )
            st.markdown(
                '<div class="erp-card-sub">Align on business hypotheses with live Neon Query Evidence before drafting governed SQL.</div>',
                unsafe_allow_html=True,
            )
        with h_right:
            if st.button(
                "✨ New Conversation",
                use_container_width=True,
                help="清空目前對話、候選查詢（v1/v2）與 Security Gate 狀態，開始全新分析。",
            ):
                st.session_state["chat_messages"] = []
                st.session_state["evidence_history"] = []
                st.session_state["candidate_bundle"] = None
                st.session_state["sent_to_gate"] = False
                st.session_state["editor_sql"] = ""
                st.session_state["active_spec"] = None
                st.session_state["last_validation"] = None
                st.session_state["last_repair"] = None
                st.session_state["last_exec_error"] = ""
                st.session_state["last_preview_df"] = None
                st.session_state["last_gap"] = None
                st.rerun()

        preset_question = None
        if st.button(
            "💡 Across our customer tiers, which segment drives the most revenue, and does it come from bigger baskets or more frequent orders?",
            use_container_width=True,
            help="一鍵送出單一 Grain 商業探索問題，體驗完整的『AI 證據查詢 → 候選 SQL 治理 → AST 安全閘門 → dbt Contract 與 BI 語意層』閉環。",
        ):
            preset_question = (
                "Across our customer tiers, which segment drives the most revenue, "
                "and does it come from bigger baskets or more frequent orders?"
            )

        for msg in st.session_state["chat_messages"]:
            with st.chat_message(msg["role"]):
                st.markdown(msg["content"])
                ev_list = msg.get("evidence") or []
                if ev_list:
                    total_rows = sum(int(e.get("row_count", 0)) for e in ev_list)
                    with st.expander(
                        f"📊 Query Evidence ({len(ev_list)} read-only quer{'y' if len(ev_list) == 1 else 'ies'} · {total_rows} rows)",
                        expanded=True,
                    ):
                        for ev in ev_list:
                            status_icon = "✅" if ev.get("status") == "SUCCEEDED" else "❌"
                            st.markdown(
                                f"{status_icon} **{ev.get('title', 'Read-only Evidence Query')}** "
                                f"(`{ev.get('row_count', 0)} rows` · `{str(ev.get('spec_hash', ''))[:8]}`)"
                            )
                            if ev.get("sql"):
                                st.code(_format_sql_pretty(ev["sql"]), language="sql")
                            if ev.get("error"):
                                st.error(ev["error"])
                            elif ev.get("rows"):
                                st.dataframe(pd.DataFrame(ev["rows"]), use_container_width=True, hide_index=True)

        existing_cand = st.session_state.get("candidate_bundle")
        input_label = (
            f"Refinement feedback for v{existing_cand.version} → v{existing_cand.version + 1} (or new question):"
            if existing_cand is not None
            else "Ask a business question:"
        )
        user_q = st.text_input(
            input_label,
            value=preset_question or "",
            placeholder=(
                "e.g., Group by region instead, or filter only Completed orders..."
                if existing_cand is not None
                else "e.g., Is our revenue driven by high average order value or broad order volume?"
            ),
        )

        a1, a2 = st.columns(2)
        if a1.button(
            "💬 Ask AI Consultant",
            type="primary",
            use_container_width=True,
            help="執行兩段式證據諮詢（與 ERP 相同）：顧問提議唯讀 SQL → 實查 Neon → 結合真實數據提出商業假設並顯示 Query Evidence。",
        ) or preset_question:
            q_text = (preset_question or user_q).strip()
            if not q_text:
                st.warning("Please enter a business question first.")
            else:
                try:
                    structured_fn = _make_structured_llm_callable(api_key)
                    prior_history = [
                        ClarificationTurn(role=m["role"], content=m["content"])
                        for m in st.session_state["chat_messages"]
                    ]
                    st.session_state["chat_messages"].append({"role": "user", "content": q_text})
                    allowed_rels = {r.name for r in catalog.relations}
                    sess_id = st.session_state["trace_session_id"]

                    with trace_turn(
                        name="workbench_consult_turn",
                        session_id=sess_id,
                        input_data={"question": q_text},
                        metadata={"model": DEFAULT_GEMINI_MODEL, "tab": "tab2_explore"},
                        tags=["tab2_consult", DEFAULT_GEMINI_MODEL],
                    ) as root_obs:
                        with st.spinner("Step 1/2: Proposing read-only evidence queries & querying Neon..."):
                            proposal = propose_consultant_turn(
                                message=q_text,
                                catalog=catalog,
                                history=prior_history,
                                dialect="postgres",
                                structured_llm_fn=structured_fn,
                            )

                        evidence_cards: list[dict[str, Any]] = []
                        outcomes: list[ConsultantQueryOutcome] = []

                        if proposal.needs_data and proposal.proposed_queries:
                            for pq in proposal.proposed_queries[:2]:
                                raw_sql = pq.compiled_sql or (pq.query_spec.compile_sql() if pq.query_spec else "")
                                with trace_span(
                                    name="ast_gate_evidence",
                                    as_type="guardrail",
                                    input_data={"sql": raw_sql},
                                ) as g_span:
                                    val_ev = validate_and_reconcile_sql(
                                        raw_sql,
                                        pq.query_spec or QuerySpec(spec_id="qs_ev", dialect="postgres"),
                                        allowed_relations=allowed_rels,
                                        server_tenant_id=None,
                                        one_to_many_joins=JAFFLE_ONE_TO_MANY_JOINS,
                                    )
                                    g_span.update(output={"status": val_ev.status, "reason_codes": val_ev.reason_codes})
                                if val_ev.status == "BLOCKED":
                                    outcome = ConsultantQueryOutcome(
                                        title=pq.title,
                                        sql=raw_sql,
                                        spec_hash=pq.spec_hash,
                                        status="FAILED",
                                        error=f"AST Gate Blocked: {'; '.join(val_ev.messages)}",
                                    )
                                else:
                                    try:
                                        exec_sql = val_ev.executable_sql or raw_sql
                                        with trace_span(
                                            name="neon_readonly_evidence",
                                            as_type="tool",
                                            input_data={"sql": exec_sql},
                                        ) as db_span:
                                            df_ev = execute_neon_readonly(exec_sql, max_rows=20, db_url=db_url)
                                            db_span.update(output={"row_count": len(df_ev), "columns": list(df_ev.columns)})
                                        rows_dict = json.loads(df_ev.to_json(orient="records", date_format="iso"))
                                        outcome = ConsultantQueryOutcome(
                                            title=pq.title,
                                            sql=exec_sql,
                                            spec_hash=pq.spec_hash,
                                            status="SUCCEEDED",
                                            row_count=len(df_ev),
                                            columns=list(df_ev.columns),
                                            rows=rows_dict,
                                        )
                                        st.session_state["evidence_history"].append(
                                            EvidenceQuerySummary(
                                                title=pq.title,
                                                sql=exec_sql,
                                                row_count=len(df_ev),
                                                columns=list(df_ev.columns),
                                            )
                                        )
                                    except Exception as q_exc:
                                        outcome = ConsultantQueryOutcome(
                                            title=pq.title,
                                            sql=raw_sql,
                                            spec_hash=pq.spec_hash,
                                            status="FAILED",
                                            error=str(q_exc),
                                        )
                                outcomes.append(outcome)
                                evidence_cards.append(outcome.model_dump())

                            with st.spinner("Step 2/2: Synthesizing data-backed hypotheses from Neon evidence..."):
                                ans = answer_consultant_turn(
                                    message=q_text,
                                    query_outcomes=outcomes,
                                    history=prior_history,
                                    structured_llm_fn=structured_fn,
                                )
                                reply_text = ans.reply
                        else:
                            reply_text = proposal.direct_reply or "Please specify which metric or dimension you want to explore."

                        root_obs.update(
                            output={
                                "evidence_query_count": len(outcomes),
                                "succeeded_queries": sum(1 for o in outcomes if o.status == "SUCCEEDED"),
                            }
                        )
                        record_trace_score(
                            name="consult_evidence_query_count",
                            value=len(outcomes),
                            data_type="NUMERIC",
                            comment=f"proposed_queries={len(proposal.proposed_queries)}",
                        )

                    st.session_state["chat_messages"].append(
                        {"role": "assistant", "content": reply_text, "evidence": evidence_cards}
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Fail-Loud Halt: {exc}")

        draft_btn_label = (
            f"📝 Refine Candidate (v{existing_cand.version} → v{existing_cand.version + 1})"
            if existing_cand is not None
            else "📝 Draft Governed Query"
        )
        if a2.button(
            draft_btn_label,
            use_container_width=True,
            help="起草或迭代微調候選 SQL（已有 v1 時輸入修改意見即可帶入 previous_candidate 升級成 v2），並自動偵測語意缺口。",
        ):
            if not st.session_state["chat_messages"] and not user_q.strip():
                st.warning("Ask a business question first before drafting a governed query.")
            else:
                try:
                    structured_fn = _make_structured_llm_callable(api_key)
                    clean_input = user_q.strip()
                    prev_draft: PreviousCandidateDraft | None = None
                    refinement = ""

                    if existing_cand is not None:
                        prev_draft = PreviousCandidateDraft(
                            version=existing_cand.version,
                            title=existing_cand.title,
                            sql=existing_cand.sql,
                            plain_language_explanation=existing_cand.plain_language_explanation,
                            assumptions=list(existing_cand.assumptions or []),
                            group_by=list(existing_cand.group_by or []),
                        )
                        refinement = clean_input or "Refine and improve clarity of the previous candidate query."
                        if clean_input:
                            st.session_state["chat_messages"].append({"role": "user", "content": clean_input})
                    elif not st.session_state["chat_messages"] and clean_input:
                        st.session_state["chat_messages"].append({"role": "user", "content": clean_input})

                    history = [
                        ClarificationTurn(role=m["role"], content=m["content"])
                        for m in st.session_state["chat_messages"]
                    ]
                    with trace_turn(
                        name="workbench_draft_candidate",
                        session_id=st.session_state["trace_session_id"],
                        input_data={"refinement": refinement, "version": (prev_draft.version + 1) if prev_draft else 1},
                        metadata={"model": DEFAULT_GEMINI_MODEL, "tab": "tab2_draft"},
                        tags=["tab2_draft", DEFAULT_GEMINI_MODEL],
                    ) as draft_obs:
                        with st.spinner("Synthesizing Candidate Governed Query & running AST check..."):
                            cand = draft_candidate_query(
                                history=history,
                                catalog=catalog,
                                evidence_queries=st.session_state.get("evidence_history") or None,
                                previous_candidate=prev_draft,
                                refinement_feedback=refinement,
                                dialect="postgres",
                                tenant_id=None,
                                structured_llm_fn=structured_fn,
                            )
                        st.session_state["candidate_bundle"] = cand
                        st.session_state["sent_to_gate"] = False
                        st.session_state["last_repair"] = None
                        st.session_state["last_exec_error"] = ""
                        if cand.sql:
                            st.session_state["editor_sql"] = _format_sql_pretty(cand.sql)

                        # Preserve original business question for downstream dbt description (avoid overwriting with refinement text)
                        original_q = next(
                            (m["content"] for m in st.session_state["chat_messages"] if m["role"] == "user"),
                            cand.title or "Governed analytical model",
                        )
                        base_spec = (cand.query_spec or QuerySpec(spec_id=f"qs_demo_v{cand.version}", dialect="postgres")).model_copy(
                            update={"question": original_q}
                        )
                        if cand.sql:
                            val = validate_and_reconcile_sql(
                                cand.sql,
                                base_spec,
                                allowed_relations={r.name for r in catalog.relations},
                                server_tenant_id=None,
                                one_to_many_joins=JAFFLE_ONE_TO_MANY_JOINS,
                            )
                            st.session_state["last_validation"] = val
                            st.session_state["active_spec"] = (val.reconciled_spec or base_spec).model_copy(
                                update={"question": original_q}
                            )
                        else:
                            val = cand.validation
                            st.session_state["last_validation"] = val
                            st.session_state["active_spec"] = base_spec
                        st.session_state["last_gap"] = cand.gap
                        _record_gap_event(original_q, cand.gap)
                        draft_obs.update(
                            output={
                                "sql": cand.sql,
                                "group_by": cand.group_by,
                                "gap": cand.gap.classification.value if cand.gap else None,
                                "ast_status": val.status if val else None,
                            }
                        )
                        if val is not None:
                            record_trace_score(
                                name="ast_gate_status",
                                value=val.status,
                                data_type="CATEGORICAL",
                                comment=",".join(val.reason_codes),
                            )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Fail-Loud Halt: {exc}")

    # ── Step 2: Candidate Governed Query Card (v1 / v2) ────────────────────────
    cand = st.session_state.get("candidate_bundle")
    val = st.session_state.get("last_validation")
    spec: QuerySpec | None = st.session_state.get("active_spec")
    gap = st.session_state.get("last_gap")

    if cand is not None:
        with st.container(border=True):
            top_l, top_r = st.columns([2.2, 1.8])
            with top_l:
                st.markdown(
                    f'<div class="erp-card-title" '
                    f'title="【做什麼】將前一步探索收斂為唯一 1 條單一 Grain（顆粒度）的候選 SQL，附上白話說明、前提假設與初步 AST 驗證（支援 v1 → v2 微調）。'
                    f'【為什麼這麼做】正式 dbt 資產必須有明確單一 Grain 與透明口徑，這個關卡讓業務與分析師在執行與建表前先對齊商業邏輯。" '
                    f'style="cursor:help;">Candidate Governed Query '
                    f'<span style="color:#64748b;font-size:0.85rem;">ⓘ</span> &nbsp;{_pill(f"v{cand.version}", "blue")}</div>'
                    f'<div class="erp-card-sub">{html.escape(cand.title or "Governed Analytical Candidate")}</div>',
                    unsafe_allow_html=True,
                )
            with top_r:
                gap_label = cand.gap.classification.value if cand.gap else "UNKNOWN"
                gap_variant = "green" if gap_label == "REUSE_EXISTING" else ("red" if gap_label in ("SOURCE_GAP", "ACCESS_BLOCKED") else "amber")
                ast_status = val.status if val else "PENDING"
                ast_variant = "green" if ast_status == "VALID" else ("red" if ast_status == "BLOCKED" else "amber")
                st.markdown(
                    f'<div class="erp-pill-row">'
                    f'{_pill(gap_label, gap_variant, tooltip=GAP_TOOLTIPS.get(gap_label, ""))}'
                    f'{_pill(f"AST: {ast_status}", ast_variant, tooltip=AST_TOOLTIPS.get(ast_status, ""))}'
                    f'</div>',
                    unsafe_allow_html=True,
                )

            if cand.plain_language_explanation:
                st.markdown(cand.plain_language_explanation)

            if cand.assumptions:
                assump_txt = "; ".join(cand.assumptions)
                st.markdown(
                    f'<div class="erp-assumption-box"><strong>Assumptions:</strong> {html.escape(assump_txt)}</div>',
                    unsafe_allow_html=True,
                )

            grain_lbl = ", ".join(cand.group_by) if cand.group_by else (
                ", ".join(spec.group_by) if (spec and spec.group_by) else "auto"
            )
            hash_short = spec.compute_spec_hash()[:10] if spec else "pending"
            with st.expander(f"View Candidate SQL (Grain: {grain_lbl}) · hash: {hash_short}", expanded=True):
                st.code(
                    _format_sql_pretty(cand.sql) if cand.sql else "-- No SQL generated (SOURCE_GAP / Abstention)",
                    language="sql",
                )

            btn_l, btn_r = st.columns(2)
            if btn_l.button(
                "Continue Free Consultation",
                use_container_width=True,
                help="先不送進 Security Gate，繼續在上方輸入框微調需求（按 Refine Candidate 會升級成下一版本）。",
            ):
                st.info("Type your refinement in the input box above and click **Refine Candidate** to upgrade to the next version.")

            sent_label = "✅ Sent to Security Gate" if st.session_state["sent_to_gate"] else "Approve & Send to Security Gate →"
            if btn_r.button(
                sent_label,
                type="primary",
                use_container_width=True,
                disabled=not bool(cand.sql),
                help="核准候選方向並送進下方 SQLGlot AST Security Gate 進行安全驗證與唯讀執行。",
            ):
                st.session_state["sent_to_gate"] = True
                st.rerun()

    # ── Step 3: Semantic Gap + Security Gate + Auto-Repair + SQL Diff ──────────
    if st.session_state["sent_to_gate"] or (val is not None and cand is None):
        if gap is not None:
            with st.container(border=True):
                gl, gr = st.columns([3, 1])
                gl.markdown(
                    '<div class="erp-card-title" '
                    'title="【做什麼】依據 dbt Metadata Catalog 與 SQL AST，自動將此查詢歸類為 7 種治理狀態之一（如重用既有指標、新增語意指標或缺少資料源）。'
                    '【為什麼這麼做】讓控制平面自動決定治理路徑：能重用就重用、缺指標就 Promote 進 dbt/Lightdash、缺資料源就開 dlt 提案，不讓野 SQL 失控蔓延。" '
                    'style="cursor:help;">Semantic Gap Classification '
                    '<span style="color:#64748b;font-size:0.85rem;">ⓘ</span></div>',
                    unsafe_allow_html=True,
                )
                gl.caption(gap.reason)
                g_val = gap.classification.value
                g_var = "green" if g_val == "REUSE_EXISTING" else ("red" if g_val in ("SOURCE_GAP", "ACCESS_BLOCKED") else "amber")
                gr.markdown(
                    f'<div class="erp-pill-row">{_pill(g_val, g_var, tooltip=GAP_TOOLTIPS.get(g_val, ""))}</div>',
                    unsafe_allow_html=True,
                )

        with st.container(border=True):
            sl, sr = st.columns([2.2, 1.8])
            sl.markdown(
                '<div class="erp-card-title">Advanced SQL Editor & Security Gate (AST / Fanout / Auto-Repair)</div>',
                unsafe_allow_html=True,
            )
            hash_short = spec.compute_spec_hash()[:12] if spec else "unverified"
            confirmed_pill = _pill("✅ Confirmed", "green") if (spec and spec.is_confirmation_valid()) else _pill("Unconfirmed", "slate")
            sr.markdown(
                f'<div class="erp-pill-row">{_pill(f"hash: {hash_short}", "blue")}{confirmed_pill}</div>',
                unsafe_allow_html=True,
            )

            sql_text = st.text_area(
                "Governed SQL (edit freely — any change invalidates spec_hash until re-validated & re-confirmed)",
                value=st.session_state["editor_sql"],
                height=120,
                label_visibility="collapsed",
            )
            st.session_state["editor_sql"] = sql_text

            g_main, g_repair = st.columns([2.2, 1.2])
            if g_main.button(
                "🛡️ Validate, Confirm & Execute (Read-Only)",
                type="primary",
                use_container_width=True,
                help="【強制單鍵安全流程】先跑 SQLGlot AST 安全驗證（擋寫入/未授權表/1:N Fanout/平均數的平均）→ 通過即自動簽核最新 spec_hash → 在 Neon READ ONLY 沙盒執行回傳真實預覽（無法繞過 AST 驗證）。",
            ):
                base_spec = st.session_state.get("active_spec") or QuerySpec(
                    spec_id="qs_manual_001",
                    question=st.session_state["chat_messages"][0]["content"]
                    if st.session_state["chat_messages"]
                    else "Manual governed query",
                    dialect="postgres",
                    output=OutputSpec(max_rows=50, certification="VALIDATED_EXPLORATORY"),
                )
                val = validate_and_reconcile_sql(
                    sql_text,
                    base_spec,
                    allowed_relations={r.name for r in catalog.relations},
                    server_tenant_id=None,
                    one_to_many_joins=JAFFLE_ONE_TO_MANY_JOINS,
                )
                st.session_state["last_validation"] = val
                st.session_state["last_gap"] = classify_sql_semantic_gap(
                    sql_text, catalog, question=base_spec.question, dialect="postgres"
                )
                if val.status == "BLOCKED":
                    st.session_state["active_spec"] = val.reconciled_spec or base_spec
                    st.session_state["last_preview_df"] = None
                    st.session_state["last_exec_error"] = "; ".join(val.messages)
                    st.error(f"Execution BLOCKED by AST Security Gate ({', '.join(val.reason_codes)}): {'; '.join(val.messages)}")
                else:
                    confirmed_spec = (val.reconciled_spec or base_spec).confirm_intent(confirmed_by="analytics_engineer")
                    st.session_state["active_spec"] = confirmed_spec
                    with trace_turn(
                        name="workbench_execute_neon_readonly",
                        session_id=st.session_state["trace_session_id"],
                        input_data={"sql": val.executable_sql or sql_text},
                        metadata={"model": st.session_state.get("selected_gemini_model", DEFAULT_GEMINI_MODEL), "tab": "tab2_execute"},
                        tags=["tab2_execute", "neon_readonly"],
                    ) as exec_obs:
                        try:
                            with st.spinner("AST Verified & Signed — Executing READ ONLY query against Neon PostgreSQL..."):
                                df = execute_neon_readonly(val.executable_sql or sql_text, max_rows=50, db_url=db_url)
                            exec_obs.update(output={"row_count": len(df), "columns": list(df.columns)})
                            record_trace_score(
                                name="sql_first_pass_ok",
                                value=1 if not df.empty else 0,
                                data_type="NUMERIC",
                                comment=f"rows={len(df)}",
                            )
                            if df.empty:
                                st.warning("Query returned 0 rows (Fail-Loud: no dummy rows substituted).")
                            else:
                                st.session_state["last_preview_df"] = df
                                st.session_state["last_exec_error"] = ""
                        except Exception as exc:
                            exec_obs.update(level="ERROR", status_message=str(exc))
                            record_trace_score(
                                name="sql_first_pass_ok",
                                value=0,
                                data_type="NUMERIC",
                                comment=str(exc)[:200],
                            )
                            st.session_state["last_exec_error"] = str(exc)
                            st.error(f"Neon Read-Only Execution Failed (try **🔧 Auto-Repair**): {exc}")

            if g_repair.button(
                "🔧 Auto-Repair (Bounded)",
                use_container_width=True,
                help=f"有界自動修復（最多 2 次嘗試）：當 SQL 驗證或執行報錯時，呼叫 {DEFAULT_GEMINI_MODEL} 修復並自動重過 AST 安全閘門與 Neon EXPLAIN，顯示修復前後 SQL Diff。",
            ):
                err_ctx = st.session_state.get("last_exec_error") or (
                    "; ".join(val.messages) if (val is not None and val.messages) else "Syntax or schema error in SQL"
                )
                try:
                    llm_text_fn = _make_text_llm_callable(api_key)
                    base_spec = st.session_state.get("active_spec") or QuerySpec(
                        spec_id="qs_repair_001", dialect="postgres"
                    )
                    schema_hint = "; ".join(
                        f"{r.name}({', '.join(c.name for c in r.columns)})" for r in catalog.relations
                    )
                    with trace_turn(
                        name="workbench_auto_repair",
                        session_id=st.session_state["trace_session_id"],
                        input_data={"broken_sql": sql_text, "error": err_ctx},
                        metadata={"model": st.session_state.get("selected_gemini_model", DEFAULT_GEMINI_MODEL), "tab": "tab2_repair"},
                        tags=["tab2_auto_repair", st.session_state.get("selected_gemini_model", DEFAULT_GEMINI_MODEL)],
                    ) as rep_obs:
                        with st.spinner("Running bounded SQL Auto-Repair (max 2 attempts) + Neon EXPLAIN..."):
                            rep = repair_sql_bounded(
                                sql_text,
                                err_ctx,
                                base_spec=base_spec,
                                allowed_relations={r.name for r in catalog.relations},
                                adapter=_NeonReadOnlyAdapter(db_url),
                                server_tenant_id=None,
                                one_to_many_joins=JAFFLE_ONE_TO_MANY_JOINS,
                                schema_hint=schema_hint,
                                llm_callable=llm_text_fn,
                                max_attempts=2,
                            )
                        rep_obs.update(output={"repaired": rep.repaired, "attempts": rep.attempts, "error_class": rep.error_class})
                        record_trace_score(
                            name="auto_repair_attempts",
                            value=rep.attempts,
                            data_type="NUMERIC",
                            comment=f"repaired={rep.repaired}",
                        )
                    st.session_state["last_repair"] = rep
                    if rep.repaired and rep.repaired_sql:
                        st.session_state["editor_sql"] = _format_sql_pretty(rep.repaired_sql)
                        st.session_state["active_spec"] = rep.reconciled_spec or base_spec
                        st.session_state["last_validation"] = validate_and_reconcile_sql(
                            rep.repaired_sql,
                            st.session_state["active_spec"],
                            allowed_relations={r.name for r in catalog.relations},
                            server_tenant_id=None,
                            one_to_many_joins=JAFFLE_ONE_TO_MANY_JOINS,
                        )
                        st.session_state["last_exec_error"] = ""
                    st.rerun()
                except Exception as exc:
                    st.error(f"Auto-Repair Fail-Loud Halt: {exc}")

            # Validation & Repair Status + SQL Diff
            val = st.session_state.get("last_validation")
            rep = st.session_state.get("last_repair")
            if rep is not None:
                if rep.repaired:
                    st.success(f"🔧 **Auto-Repair Succeeded** in {rep.attempts} attempt(s) — please re-confirm `spec_hash`.")
                    if rep.sql_diff:
                        st.code(rep.sql_diff, language="diff")
                else:
                    st.error(f"🔧 **Auto-Repair Stopped** ({', '.join(rep.failure_codes)}): {'; '.join(rep.messages)}")

            if val is not None:
                if val.status == "BLOCKED":
                    st.error(f"**Validation Status: BLOCKED (`{', '.join(val.reason_codes)}`)** — {'; '.join(val.messages)}")
                elif val.status == "REQUIRES_AE_REVIEW":
                    st.warning(f"**Validation Status: REQUIRES_AE_REVIEW (`{', '.join(val.reason_codes)}`)** — {'; '.join(val.messages)}")
                else:
                    st.success("**Validation Status: VALID** — Passed read-only, allowlist, and 1:N join fanout AST gates.")
                if val.sql_diff:
                    with st.expander("View SQL Diff (vs. prior QuerySpec)", expanded=True):
                        st.code(val.sql_diff, language="diff")

        # Live Preview + 1-Click Promote to Build!
        preview_df = st.session_state.get("last_preview_df")
        if isinstance(preview_df, pd.DataFrame) and not preview_df.empty:
            with st.container(border=True):
                pl, pr = st.columns([2.5, 1.5])
                pl.caption(f"Provenance: `neon_postgres_readonly` (postgres) · **{len(preview_df)} rows**")
                if pr.button(
                    "🚀 Promote to Build →",
                    type="primary",
                    use_container_width=True,
                    help="一鍵帶著已驗證的 QuerySpec、spec_hash 與預覽結果自動切換到 3️⃣ Build 頁籤升格成 dbt Gold 資產！",
                ):
                    st.session_state["active_tab"] = NAV_TABS[2]
                    st.rerun()
                st.dataframe(preview_df, use_container_width=True, hide_index=True)

    # ── Step 4: Live Catalog Explorer + Official dbt Docs Lineage ──────────────
    with st.container(border=True):
        cat_l, cat_r = st.columns([2.5, 1.5])
        cat_l.markdown(
            '<div class="erp-card-title" '
            'title="【做什麼】直接瀏覽與搜尋 dbt 已治理的 Gold 表、欄位與認證指標，並一鍵開啟官方 dbt Docs 檢視完整血緣 DAG。'
            '【為什麼這麼做】讓探索者與 AI 共用同一份 dbt Metadata Catalog（Single Source of Truth），不重造血緣圖工具，直接串接原生 dbt Docs。" '
            'style="cursor:help;">🔍 Live dbt Metadata Catalog & Lineage '
            '<span style="color:#64748b;font-size:0.85rem;">ⓘ</span></div>',
            unsafe_allow_html=True,
        )
        cat_r.link_button(
            "🗺️ Open Lineage DAG in Official dbt Docs ↗",
            DBT_DOCS_PAGES_URL,
            use_container_width=True,
        )

        f1, f2 = st.columns([1.4, 2.6])
        rel_options = [f"All Gold Models ({len(catalog.relations)})"] + [r.name for r in catalog.relations]
        selected_rel = f1.selectbox("Browse Governed Gold Model:", options=rel_options, key="catalog_model_select")
        search_q = f2.text_input(
            "Or filter certified metrics & tables by keyword:",
            value="",
            placeholder="e.g., revenue, customer_tier, gross_profit...",
            key="catalog_search_box",
        )

        if search_q.strip():
            search_res = catalog.search(search_q.strip())
            matched_metrics = search_res.metrics
            matched_rels = search_res.relations
        elif selected_rel != rel_options[0]:
            matched_rels = [r for r in catalog.relations if r.name == selected_rel]
            matched_metrics = [m for m in catalog.metrics if m.source_relation == selected_rel]
        else:
            matched_rels = list(catalog.relations)
            matched_metrics = list(catalog.metrics)

        mc1, mc2 = st.columns(2)
        with mc1:
            st.markdown(f"**Certified Metrics ({len(matched_metrics)})**")
            if matched_metrics:
                st.dataframe(
                    pd.DataFrame(
                        [
                            {"metric": m.name, "label": m.label, "table": m.source_relation, "agg": f"{m.measure_agg}({m.measure_expr})"}
                            for m in matched_metrics
                        ]
                    ),
                    use_container_width=True,
                    hide_index=True,
                )
            else:
                st.caption("No exact certified metric matched — candidate for `NEW_SEMANTIC_METRIC`.")
        with mc2:
            if len(matched_rels) == 1:
                r0 = matched_rels[0]
                st.markdown(f"**Schema Columns: `{r0.name}` ({len(r0.columns)} cols)**")
                st.caption(r0.description)
                st.dataframe(
                    pd.DataFrame(
                        [{"column": c.name, "type": c.data_type, "description": c.description} for c in r0.columns]
                    ),
                    use_container_width=True,
                    hide_index=True,
                )
            else:
                st.markdown(f"**Governed Gold Models ({len(matched_rels)})**")
                if matched_rels:
                    st.dataframe(
                        pd.DataFrame(
                            [
                                {"relation": r.name, "layer": r.layer, "columns": len(r.columns), "description": r.description}
                                for r in matched_rels
                            ]
                        ),
                        use_container_width=True,
                        hide_index=True,
                    )
                else:
                    st.caption("No matching table in governed catalog.")


def _render_tab3_build() -> None:
    spec: QuerySpec | None = st.session_state.get("active_spec")
    preview_df: pd.DataFrame | None = st.session_state.get("last_preview_df")
    cand = st.session_state.get("candidate_bundle")
    gap = st.session_state.get("last_gap")

    if spec is None or preview_df is None or preview_df.empty:
        st.info(
            "Complete **2️⃣ Explore & Security Gate** (Draft → Approve → Confirm `spec_hash` → Execute Read-Only → Promote to Build) "
            "first, then return here to synthesize dbt Gold SQL & Data Contracts."
        )
        if st.button("← Go to Explore & Security Gate", type="primary"):
            st.session_state["active_tab"] = NAV_TABS[1]
            st.rerun()
        return

    with st.container(border=True):
        ll, lr = st.columns([2, 2])
        title_txt = cand.title if (cand and cand.title) else (spec.question[:70] or "Governed Analytical Model")
        ll.markdown(
            f'<div class="erp-card-sub" style="text-transform:uppercase;letter-spacing:0.06em;">LINKED EXPLORE QUERY</div>'
            f'<div class="erp-card-title">{html.escape(title_txt)}</div>',
            unsafe_allow_html=True,
        )
        gap_txt = gap.classification.value if gap else "NEW_SEMANTIC_METRIC"
        lr.markdown(
            f'<div class="erp-pill-row">'
            f'{_pill(gap_txt, "slate")}'
            f'{_pill(f"hash: {spec.compute_spec_hash()[:12]}", "blue")}'
            f'{_pill(f"Sandbox Verified ({len(preview_df)} rows)", "green")}'
            f'</div>',
            unsafe_allow_html=True,
        )
        with st.expander("View Synced SQL from Explore", expanded=False):
            st.code(_format_sql_pretty(st.session_state.get("editor_sql") or spec.compile_sql()), language="sql")

    with st.container(border=True):
        st.markdown(
            '<div class="erp-card-title">Synthesize dbt Gold Model, Enforced Data Contract & Standalone Lightdash YAML</div>',
            unsafe_allow_html=True,
        )
        c1, c2 = st.columns(2)
        model_name = c1.text_input("Target Gold Model Name (auto-suggested from Explore)", value="mart_customer_value_promoted")
        default_grain = ", ".join(spec.group_by) if spec.group_by else str(preview_df.columns[0])
        grain_input = c2.text_input("Primary Key Grain (comma-separated, synced from Explore)", value=default_grain)

        if st.button(
            "Build dbt / Data Contract / Lightdash & Run Isolated Validation",
            type="primary",
            help="同步產出 dbt Gold SQL（自動轉 {{ ref(...) }}）、Enforced Data Contract (schema.yml)、Lightdash Semantic YAML，並執行隔離契約測試。",
        ):
            grain_cols = [g.strip() for g in grain_input.split(",") if g.strip()]
            if not grain_cols:
                st.error("Primary Key Grain cannot be empty.")
                return

            inferred_types = _infer_sql_column_types(preview_df)
            ld_status = _get_lightdash_status()

            bundle = build_dbt_and_lightdash_bundle(
                query_spec=spec,
                model_name=model_name,
                grain=grain_cols,
                column_types=inferred_types,
                business_owner="analytics-engineering@jaffle.shop",
                tenant_policy="single_company_public_demo",
                lightdash_status=ld_status["lightdash_status"],
            )

            missing_grain = [g for g in grain_cols if g not in preview_df.columns]
            if missing_grain:
                st.error(f"Grain column(s) {missing_grain} not found in output columns {list(preview_df.columns)}.")
                return

            null_violations = int(preview_df[grain_cols].isna().any(axis=1).sum())
            dup_violations = int(preview_df.duplicated(subset=grain_cols).sum())
            checks = [
                {
                    "check": "isolated_materialization",
                    "passed": len(preview_df) > 0,
                    "detail": f"Validated {len(preview_df)} row(s) in Neon PostgreSQL READ ONLY sandbox (zero writes).",
                },
                {
                    "check": "not_null_contract",
                    "passed": null_violations == 0,
                    "detail": f"All grain column(s) {grain_cols} passed not_null assertion across {len(preview_df)} row(s)."
                    if null_violations == 0
                    else f"{null_violations} null violation(s) found.",
                },
                {
                    "check": "grain_uniqueness",
                    "passed": dup_violations == 0,
                    "detail": f"Composite grain ({', '.join(grain_cols)}) is 100% unique across {len(preview_df)} row(s)."
                    if dup_violations == 0
                    else f"{dup_violations} duplicate key(s) found.",
                },
            ]
            st.session_state["build_bundle"] = bundle
            st.session_state["build_validation_checks"] = checks
            st.session_state["draft_pr_result"] = None

    bundle = st.session_state.get("build_bundle")
    checks = st.session_state.get("build_validation_checks")
    if bundle is not None and checks is not None:
        all_ok = all(c["passed"] for c in checks)
        if all_ok:
            lines_html = "".join(
                f"<div>✅ <strong>{html.escape(c['check'])}:</strong> {html.escape(c['detail'])}</div>"
                for c in checks
            )
            st.markdown(
                f'<div class="erp-passed-banner"><strong>Isolated Sandbox Validation: PASSED ({len(preview_df)} rows)</strong>'
                f"{lines_html}</div>",
                unsafe_allow_html=True,
            )
        else:
            st.error("❌ **Isolated Sandbox Validation: FAILED** — Fix grain/null violations before opening Draft PR.")

        col1, col2 = st.columns(2)
        with col1:
            with st.container(border=True):
                st.markdown(
                    '<div class="erp-card-title" '
                    'title="【做什麼】將通過沙盒驗證的探索 SQL 自動轉譯為標準 dbt Gold Model：剝除探索用 ORDER BY / LIMIT，並將上游表名改寫為 {{ ref(...) }}。'
                    '【為什麼這麼做】把一次性 AI 探索沉澱成可版本控管、具完整 DAG 血緣的正式資料資產，Merge 後直接納入 dbt 原生 manifest.json 管理。" '
                    'style="cursor:help;">dbt Model (.sql) '
                    '<span style="color:#64748b;font-size:0.85rem;">ⓘ</span></div>',
                    unsafe_allow_html=True,
                )
                st.code(bundle.dbt_sql, language="sql")
        with col2:
            with st.container(border=True):
                st.markdown(
                    '<div class="erp-card-title" '
                    'title="【做什麼】自動生成開啟 contract.enforced: true 的 dbt schema.yml，鎖定所有輸出欄位型別、主鍵 not_null/unique 測試與 spec_hash 追溯元資料。'
                    '【為什麼這麼做】作為治理控制平面的核心契約——強制資料庫在建表階段就擋下型別破壞與空值異常，不讓壞資料流入下游 BI。" '
                    'style="cursor:help;">Enforced Data Contract (schema.yml) '
                    '<span style="color:#64748b;font-size:0.85rem;">ⓘ</span></div>',
                    unsafe_allow_html=True,
                )
                st.code(bundle.schema_yaml, language="yaml")

        n1, n2 = st.columns(2)
        if n1.button("Inspect in 4️⃣ Lightdash BI →", use_container_width=True):
            st.session_state["active_tab"] = NAV_TABS[3]
            st.rerun()
        if n2.button("Submit Draft PR in 5️⃣ Review & Release →", type="primary", use_container_width=True):
            st.session_state["active_tab"] = NAV_TABS[4]
            st.rerun()


def _render_tab4_lightdash() -> None:
    ld_status = _get_lightdash_status()
    bundle = st.session_state.get("build_bundle")

    with st.container(border=True):
        hl, hr = st.columns([2.5, 1.5])
        hl.markdown(
            '<div class="erp-card-title">BI Semantic Layer Adapter (BI-Agnostic · Lightdash Example)</div>',
            unsafe_allow_html=True,
        )
        hl.caption(
            f"本控制平面可適配任何 BI 軟體（Power BI `.tmdl`、Looker `.lkml`、Tableau、Lightdash），此處以 **Lightdash** 為例示範即時串接。 · {ld_status['message']}"
        )

        status_label = ld_status["lightdash_status"]
        pill_var = "green" if ld_status.get("connected") else "amber"
        hr.markdown(f'<div class="erp-pill-row">{_pill(status_label, pill_var)}</div>', unsafe_allow_html=True)

        if ld_status.get("connected") and ld_status.get("explore_base_url"):
            st.link_button("Open Live Lightdash BI →", ld_status["explore_base_url"], type="primary")
        else:
            with st.expander("⚙️ How to connect Lightdash Cloud to this Streamlit Demo"):
                st.markdown(
                    "1. Create a **Lightdash Cloud** project connected to the same **Neon PostgreSQL** database and `examples/jaffle_dbt` repo.\n"
                    "2. Add these 3 keys to **Streamlit Cloud → Settings → Secrets**:\n"
                    "```toml\n"
                    'LIGHTDASH_URL = "https://app.lightdash.cloud"\n'
                    'LIGHTDASH_API_KEY = "ldpat_your_token"\n'
                    'LIGHTDASH_PROJECT_UUID = "your-project-uuid"\n'
                    "```\n"
                    "3. Refresh the app — the badge automatically switches to **`DEPLOYED`** and enables **`Open Live Lightdash BI →`**."
                )

    if bundle is not None:
        with st.container(border=True):
            st.markdown(
                '<div class="erp-card-title" '
                'title="【做什麼】依據驗證後的 dbt Gold Model，自動產出可適配任何 BI 軟體的語意層定義（此處以 Lightdash Semantic YAML 為例，自動定義 dimensions 與可加總的 metrics 聚合方式）。'
                '【為什麼這麼做】把『資料品質契約（schema.yml）』與『BI 展示語意層』徹底解耦——資產本身由 dbt 原生 manifest.json 管理（企業 Multi-BI 階段可對接 OpenMetadata / DataHub），換用 Power BI（.tmdl）或 Looker（.lkml）時只需切換下游輸出器，不需重寫治理層。" '
                'style="cursor:help;">Generated Lightdash Semantic YAML '
                '<span style="color:#64748b;font-size:0.85rem;">ⓘ</span></div>',
                unsafe_allow_html=True,
            )
            st.caption(
                "適配任何 BI 軟體的解耦語意輸出，此處以 Lightdash 為例（Power BI 可輸出 `.tmdl`、Looker 可輸出 `.lkml`；"
                "資產元資料於 PR Merge 後由 dbt 原生 `manifest.json` 統一管理）。"
            )
            st.code(bundle.lightdash_yaml, language="yaml")
    else:
        st.info("Build a model in **3️⃣ Build (dbt + Contract)** first to preview its generated Lightdash Semantic YAML.")


def _render_tab5_review_release() -> None:
    st.subheader("Review & Release: Draft PR Bundle · Semantic Promotions · dlt Source Ingestion")
    bundle = st.session_state.get("build_bundle")
    checks = st.session_state.get("build_validation_checks")
    ld_status = _get_lightdash_status()

    # ── 1. Draft PR Bundle Orchestrator ────────────────────────────────────────
    with st.container(border=True):
        st.markdown('<div class="erp-card-title">1. Governed Draft PR Bundle (Atomic Change)</div>', unsafe_allow_html=True)
        st.caption(
            "Bundles `dbt SQL`, `schema.yml` (Enforced Data Contract), and `lightdash.yml` into a single Draft PR "
            "for Analytics Engineer + Business Owner review. Never merges automatically."
        )
        if bundle is None:
            st.info("Build & validate a model in **3️⃣ Build (dbt + Contract)** first to generate a Draft PR Bundle.")
        else:
            m_name = bundle.contract.model_name
            if st.button(
                "📦 Generate / Submit Draft PR Bundle",
                type="primary",
                help="打包三份檔案成單一 Draft PR（若 Secrets 有設 GITHUB_TOKEN 與 AE_GITHUB_REPO 則實際開出 GitHub Draft PR，否則產生完整 DRY_RUN_BUNDLE 預覽）。",
            ):
                val_summary = "\n".join(
                    f"- {'PASS' if c['passed'] else 'FAIL'} `{c['check']}`: {c['detail']}" for c in (checks or [])
                )
                files_map = {
                    f"models/gold/{m_name}.sql": bundle.dbt_sql,
                    f"models/gold/{m_name}_schema.yml": bundle.schema_yaml,
                    f"models/gold/{m_name}_lightdash.yml": bundle.lightdash_yaml,
                }
                pr_res = orchestrate_draft_pr(
                    model_name=m_name,
                    question=bundle.contract.query_spec.question or m_name,
                    files=files_map,
                    validation_summary=val_summary or "Isolated Neon validation passed.",
                    lightdash_status=ld_status["lightdash_status"],
                    github_token=_resolve_secret("GITHUB_TOKEN"),
                    github_repo=_resolve_secret("AE_GITHUB_REPO"),
                )
                st.session_state["draft_pr_result"] = pr_res

            pr_res = st.session_state.get("draft_pr_result")
            if pr_res is not None:
                pill_v = "green" if pr_res.pr_mode == "DRAFT_PR_CREATED" else "amber"
                st.markdown(
                    f'{_pill(pr_res.pr_mode, pill_v)} &nbsp; **Branch:** `{pr_res.branch_name}` · **Title:** `{pr_res.title}`',
                    unsafe_allow_html=True,
                )
                if pr_res.pr_url:
                    st.link_button("Open Draft PR on GitHub →", pr_res.pr_url, type="primary")
                else:
                    st.caption(pr_res.message)
                with st.expander("Preview Draft PR Markdown Body", expanded=True):
                    st.markdown(pr_res.body_markdown)

    # ── 2. Semantic Promotion Candidates ───────────────────────────────────────
    col_p, col_i = st.columns(2)
    with col_p:
        with st.container(border=True):
            st.markdown('<div class="erp-card-title">2. Semantic Gap Backlog & Promotion Queue</div>', unsafe_allow_html=True)
            st.caption("Tracks unresolved `NEW_SEMANTIC_METRIC` / `SOURCE_GAP` queries from Explore into governed asset proposals.")
            gaps = st.session_state.get("gap_events") or []
            if gaps:
                st.dataframe(pd.DataFrame(gaps), use_container_width=True, hide_index=True)
            else:
                st.info("No semantic gap events recorded in this session yet. Draft a `NEW_SEMANTIC_METRIC` query in Tab 2 to populate.")

    # ── 3. Missing Source dlt Ingestion Proposal ───────────────────────────────
    with col_i:
        with st.container(border=True):
            st.markdown('<div class="erp-card-title">3. Missing Source `dlt` Ingestion Proposal</div>', unsafe_allow_html=True)
            st.caption("When Explore hits a `SOURCE_GAP`, propose an allowlisted `dlt` connector + Bronze schema contract instead of fabricating SQL.")
            src_type = st.selectbox(
                "Connector Type (try `unapproved_scraper` to test Fail-Loud block)",
                options=[*sorted(APPROVED_CONNECTOR_REGISTRY), "unapproved_scraper"],
            )
            src_locator = st.text_input("Source Locator", value="data/marketing_campaigns_2025.csv")
            target_tbl = st.text_input("Target Bronze Table", value="bronze_marketing_campaigns")
            if st.button(
                "🔌 Propose dlt Ingestion Contract",
                use_container_width=True,
                help="檢查連接器是否在白名單中；合法則生成宣告式 dlt Python scaffold 與 Bronze 資料契約，非法則 Fail-Loud 攔截。",
            ):
                prop = propose_source_ingestion(
                    source_type=src_type,
                    source_locator=src_locator,
                    target_bronze_table=target_tbl,
                )
                st.session_state["ingestion_proposal"] = prop

            prop = st.session_state.get("ingestion_proposal")
            if prop is not None:
                if prop.status == "BLOCKED":
                    st.error(f"🚫 **BLOCKED (`{', '.join(prop.reason_codes)}`)**: {'; '.join(prop.messages)}")
                else:
                    st.success(f"✅ **{prop.status}** — Target: `raw.{prop.target_bronze_table}`")
                    if prop.dlt_scaffold_py:
                        with st.expander("View Generated dlt Pipeline Scaffold"):
                            st.code(prop.dlt_scaffold_py, language="python")


def _render_tab6_observability(db_url: str, catalog) -> None:
    view_mode = st.radio(
        "Select Observability / Documentation Surface:",
        options=[
            "📊 Official Elementary Report UI",
            "🗺️ Official dbt Docs & Lineage DAG",
            "🗄️ Live dbt Table Explorer (Neon)",
        ],
        horizontal=True,
    )

    if view_mode.startswith("📊"):
        with st.container(border=True):
            st.markdown(
                '<div class="erp-card-title">Live Elementary Gate Evidence (Recent Neon Executions)</div>',
                unsafe_allow_html=True,
            )
            st.caption(
                "Observed read-only from `dbt_dev_elementary.elementary_test_results` independently of gate decisions. "
                "Distinct from frozen historical timeline snapshots (`timeline_snapshots.json`) and pre-built static reports."
            )
            try:
                evidence = fetch_elementary_evidence(db_url=db_url)
                live_meta = evidence["live_executions"]
                frozen_meta = evidence["frozen_snapshot"]
                p1, p2 = st.columns(2)
                with p1:
                    st.info(
                        f"**Live Executions (`{live_meta['origin']}`)** — "
                        f"Source: `{live_meta['source_table']}` · "
                        f"Rows observed: **{live_meta['total_rows']}** · "
                        f"Latest detected: `{live_meta['latest_detected_at'] or 'none'}`"
                    )
                with p2:
                    st.warning(
                        f"**Frozen Historical Snapshot (`{frozen_meta['origin']}`)** — "
                        f"Pre-built `timeline_snapshots.json` captured at "
                        f"`{frozen_meta['generated_at_utc'] or 'not present'}` (frozen artifact, not live test runs)."
                    )

                gates = evidence["gates"]
                g_cols = st.columns(3)
                for col, gate_key in zip(
                    g_cols, ("day15_quality", "day15_freshness", "day20_revenue_rule")
                ):
                    gate = gates[gate_key]
                    with col:
                        verified = gate["failure_and_recovery_verified"]
                        badge = "FAIL → PASS VERIFIED" if verified else "INCOMPLETE HISTORY"
                        st.markdown(f"**{gate['label']}**")
                        if verified:
                            st.success(f"{badge} · Latest: `{(gate['latest_status'] or 'none').upper()}`")
                        else:
                            st.warning(f"{badge} · Latest: `{(gate['latest_status'] or 'none').upper()}`")
                        st.caption(
                            f"Failures: {gate['failure_count']} | Passes: {gate['pass_count']} | "
                            f"First fail: `{gate['first_failure_at'] or '-'}` | "
                            f"Last pass: `{gate['last_recovery_at'] or '-'}`"
                        )

                with st.expander("🔍 Raw Live Neon Elementary Test Executions (`dbt_dev_elementary.elementary_test_results`)"):
                    recent_rows = evidence.get("recent_rows") or []
                    if recent_rows:
                        st.dataframe(pd.DataFrame(recent_rows), use_container_width=True, hide_index=True)
                    else:
                        st.info("No Elementary test execution rows recorded yet in `dbt_dev_elementary.elementary_test_results`.")
            except Exception as exc:
                st.error(f"Could not query live Elementary evidence (`dbt_dev_elementary`): {exc}")

        with st.container(border=True):
            hl, hr = st.columns([2.5, 1.5])
            hl.markdown('<div class="erp-card-title">Frozen Historical Artifact: Pre-Built Elementary Report UI (GitHub Pages)</div>', unsafe_allow_html=True)
            hl.caption(
                "Static `elementary_report.html` snapshot hosted on GitHub Pages (`gh-pages`). "
                "This is a frozen historical report artifact — compare against the Live Elementary Gate Evidence panel above for recent runs."
            )
            hr.link_button(
                "Open Official Elementary UI Fullscreen ↗",
                ELEMENTARY_PAGES_URL,
                type="primary",
                use_container_width=True,
            )
            components.iframe(ELEMENTARY_PAGES_URL, height=860, scrolling=True)

    elif view_mode.startswith("🗺️"):
        with st.container(border=True):
            dl, dr = st.columns([2.5, 1.5])
            dl.markdown('<div class="erp-card-title">Official dbt Docs & Interactive Lineage DAG (Generated from Neon)</div>', unsafe_allow_html=True)
            dl.caption("Click the teal Lineage icon at the bottom-right inside the dbt Docs frame to explore the full DAG.")
            dr.link_button(
                "Open Official dbt Docs Fullscreen ↗",
                DBT_DOCS_PAGES_URL,
                type="primary",
                use_container_width=True,
            )
            components.iframe(DBT_DOCS_PAGES_URL, height=860, scrolling=True)

    else:
        with st.container(border=True):
            st.markdown('<div class="erp-card-title">🗄️ Live dbt & Medallion Table Explorer (Neon PostgreSQL)</div>', unsafe_allow_html=True)
            st.caption("Inspect live schemas, row counts, column types, and top 25 rows directly from Neon.")
            try:
                tbls_df = execute_neon_readonly(
                    """
                    SELECT table_schema, table_name, table_type
                    FROM information_schema.tables
                    WHERE table_schema IN ('raw', 'snapshots', 'gold', 'dbt_dev_dbt_silver', 'dbt_dev_dbt_gold', 'dbt_snapshots', 'quarantine', 'ci_pr')
                    ORDER BY table_schema, table_name
                    """,
                    max_rows=100,
                    db_url=db_url,
                )
                if tbls_df.empty:
                    st.info("No tables found in Neon demo schemas.")
                else:
                    options = [f"{r['table_schema']}.{r['table_name']}" for _, r in tbls_df.iterrows()]
                    chosen = st.selectbox("Select Neon Table / View to inspect:", options=options)
                    schema_n, table_n = chosen.split(".", 1)
                    c_meta, c_prev = st.columns([1, 2])
                    with c_meta:
                        cols_df = execute_neon_readonly(
                            f"SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                            f"WHERE table_schema = '{schema_n}' AND table_name = '{table_n}' ORDER BY ordinal_position",
                            max_rows=100,
                            db_url=db_url,
                        )
                        st.markdown(f"**Schema (`{chosen}`)**")
                        st.dataframe(cols_df, use_container_width=True, hide_index=True)
                    with c_prev:
                        cnt_df = execute_neon_readonly(f'SELECT COUNT(*) AS row_count FROM "{schema_n}"."{table_n}"', max_rows=1, db_url=db_url)
                        row_cnt = int(cnt_df.iloc[0]["row_count"])
                        st.markdown(f"**Live Data Preview ({row_cnt:,} total rows · showing top 25)**")
                        data_df = execute_neon_readonly(f'SELECT * FROM "{schema_n}"."{table_n}" LIMIT 25', max_rows=25, db_url=db_url)
                        st.dataframe(data_df, use_container_width=True, hide_index=True)
            except Exception as exc:
                st.error(f"Table Explorer query failed: {exc}")


def main() -> None:
    st.set_page_config(
        page_title="AI Analytics Workbench & Data Governance Lab",
        page_icon="🏛️",
        layout="wide",
    )
    st.markdown(ERP_THEME_CSS, unsafe_allow_html=True)
    _init_session_state()
    sync_langfuse_env(_resolve_secret)

    db_url = _resolve_secret("DATABASE_URL") or _resolve_secret("NEON_DATABASE_URL")
    if not db_url:
        st.error(
            "**Fail-Loud Startup Error**: `DATABASE_URL` is not configured. "
            "Add `DATABASE_URL` to `.env` (local) or Streamlit Cloud Secrets."
        )
        st.stop()

    try:
        state = _resolve_active_timeline_state(db_url)
    except Exception as exc:
        st.error(f"**Neon PostgreSQL Connection Error**: {exc}")
        st.stop()

    api_key = _render_sidebar(db_url, state)
    catalog = _cached_jaffle_catalog()

    st.title("🏛️ AI Analytics Workbench & Data Governance Lab")
    st.caption(
        "Standardizing the workflow from ad-hoc exploration to governed dbt Data Contracts, "
        "SCD Type 2 snapshots, Write-Audit-Publish quality gates, CI Semantic Drift protection, and Draft PR release."
    )

    active = _render_nav_bar()
    if active == NAV_TABS[0]:
        _render_tab1_timeline(db_url, state)
    elif active == NAV_TABS[1]:
        _render_tab2_explore(db_url, api_key, catalog)
    elif active == NAV_TABS[2]:
        _render_tab3_build()
    elif active == NAV_TABS[3]:
        _render_tab4_lightdash()
    elif active == NAV_TABS[4]:
        _render_tab5_review_release()
    else:
        _render_tab6_observability(db_url, catalog)


if __name__ == "__main__":
    main()
