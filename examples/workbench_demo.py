"""AI Analytics Workbench & Data Governance Lab POC on Streamlit Cloud.

Analytics governance workflows in a dedicated Neon PostgreSQL demo environment:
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

WORKBENCH_TITLE = "AI Analytics Workbench & Data Governance Lab POC"
MAX_LLM_CALLS_PER_SESSION = 20
DEFAULT_GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-4-neon").strip() or "gemini-4-neon"
_ENV_FALLBACK_MODELS = tuple(
    m.strip() for m in os.getenv("GEMINI_FALLBACK_MODELS", "").split(",") if m.strip()
)
GEMINI_MODEL_OPTIONS = tuple(
    dict.fromkeys(
        (
            DEFAULT_GEMINI_MODEL,
            *(
                _ENV_FALLBACK_MODELS
                or (
                    "gemini-4-neon",
                    "gemini-4-helium",
                    "gemini-4-hydrogen",
                    "gemini-4-carbon",
                    "gemini-3.8-flash",
                    "gemini-3.7-flash",
                    "gemini-3.6-flash",
                    "gemini-3.5-flash",
                    "gemini-3.5-flash-lite",
                )
            ),
        )
    )
)


@st.cache_data(ttl=3600, show_spinner=False)
def _cached_available_gemini_models(api_key: str) -> tuple[str, ...]:
    try:
        from services.duckdb_executor import list_available_gemini_models
    except (ImportError, ValueError):
        from ..services.duckdb_executor import list_available_gemini_models
    discovered = list_available_gemini_models(api_key)
    env_override = tuple(
        dict.fromkeys(
            (DEFAULT_GEMINI_MODEL, *(_ENV_FALLBACK_MODELS or tuple(discovered)))
        )
    )
    if os.getenv("GEMINI_MODEL") or _ENV_FALLBACK_MODELS:
        return env_override
    return tuple(discovered) or GEMINI_MODEL_OPTIONS
ELEMENTARY_REPORT_PATH = ROOT / "examples" / "demo_artifacts" / "elementary_report.html"
DBT_DOCS_STATIC_PATH = ROOT / "examples" / "demo_artifacts" / "dbt_docs_static.html"
TIMELINE_SNAPSHOTS_PATH = ROOT / "examples" / "demo_artifacts" / "timeline_snapshots.json"
QUALITY_GATES_DIAGRAM_PATH = ROOT / "examples" / "demo_artifacts" / "workbench-quality-gates.html"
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
        "[What] This question maps directly to a certified metric already defined in the dbt semantic layer. "
        "[Why] Prevents duplicate metric definitions and divergent business logic by prioritizing the Single Source of Truth."
    ),
    "NEW_SEMANTIC_METRIC": (
        "[What] The underlying Gold table already exists, but this formula is not yet defined in the dbt semantic layer (a new metric is needed). "
        "[Why] Flags one-off AI formulas so they can be promoted into governed dbt / BI semantic definitions instead of becoming isolated ad-hoc SQL."
    ),
    "NEW_DBT_MODEL": (
        "[What] Existing Gold Marts do not match the required grain or aggregation structure, so a new dbt Gold model is needed. "
        "[Why] Avoids fragile, expensive ad-hoc joins in BI tools by materializing a contract-enforced, reusable dbt model."
    ),
    "TRANSFORMATION_GAP": (
        "[What] Raw source data exists, but required cleansing, point-in-time alignment, or derived transformation logic is missing. "
        "[Why] Centralizes business transformation rules in version-controlled dbt Silver/Gold layers rather than hardcoding patches in ad-hoc SQL."
    ),
    "SOURCE_GAP": (
        "[What] The warehouse currently has no source data for this business domain (e.g., external ad platforms or third-party tools). "
        "[Why] Forces structured abstention and routes to an allowlisted dlt ingestion proposal so the LLM never fabricates non-existent tables."
    ),
    "SEMANTIC_AMBIGUITY": (
        "[What] Business terms in the question (such as 'revenue') match multiple metric definitions and require stakeholder alignment. "
        "[Why] Clarifies intent up front instead of guessing, preventing numbers that conflict with finance reports."
    ),
    "ACCESS_BLOCKED": (
        "[What] The caller is not authorized to access this data domain. "
        "[Why] Enforces deterministic access-control checks before query execution so AI cannot bypass governance boundaries."
    ),
}

AST_TOOLTIPS: dict[str, str] = {
    "VALID": (
        "[What] SQL passed SQLGlot AST inspection: read-only, allowlisted tables only, no 1:N fanout, and within the structured query subset. "
        "[Why] Guarantees safety with deterministic parser rules rather than prompt-based hope, ensuring 100% auditable queries."
    ),
    "REQUIRES_AE_REVIEW": (
        "[What] SQL is a safe read-only sandbox query, but uses custom expressions (division, window functions, CTEs) or flagged risks requiring Analytics Engineer review. "
        "[Why] Never shows a false green badge—allows exploratory preview while requiring AE sign-off before promoting to dbt."
    ),
    "BLOCKED": (
        "[What] SQL violated deterministic safety rules (write statements, unapproved tables, or 1:N join fanout inflation) and was blocked. "
        "[Why] Stops destructive operations and silent miscalculations before the query ever touches the database."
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

        demo_mode = st.radio(
            "Demo Scenario Mode",
            options=[
                "🟢 After: Lakehouse Cockpit (Governed)",
                "🔴 Before: Ungoverned AI (Failure Demo)",
            ],
            index=0,
            key="demo_scenario_mode",
            help="Switch between Before (ungoverned black-box AI) and After (Lakehouse Cockpit full governance workflow).",
        )
        st.divider()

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
        available_models = _cached_available_gemini_models(api_key)
        current_model = st.session_state.get("selected_gemini_model", available_models[0])
        if current_model not in available_models:
            current_model = available_models[0]
        selected_model = st.selectbox(
            "Primary LLM Model (auto-failover on 503/429/404)",
            options=list(available_models),
            index=list(available_models).index(current_model),
            help="Discovered live from Gemini v1 ListModels API (cached 1h), ordered newest-first. Override via `GEMINI_MODEL` / `GEMINI_FALLBACK_MODELS` env vars.",
        )
        st.session_state["selected_gemini_model"] = selected_model
        failover_preview = " → ".join(available_models[:4])
        st.caption(
            f"Session LLM quota: **{st.session_state['llm_calls']} / {MAX_LLM_CALLS_PER_SESSION}** · "
            f"Failover: `{failover_preview}`"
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
            help="Reset Neon demo tables back to Day 0 baseline (120 customers, 520 orders, initial SCD2 snapshot) and clear audit/dirty rows.",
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
        "what": "Initialize the Jaffle Shop H1 2025 baseline (120 customers, 520 orders) and build Silver, initial SCD Type 2 snapshots, and Gold tables using real dbt Core.",
        "how": "Run `dbt snapshot` -> `dbt run` (candidate table) -> `dbt test --store-failures` -> publish `dbt_gold.fct_orders_dbt` and `mart_scd_comparison` only after all tests pass.",
        "why": "Every BI dashboard and AI query starts from a clean, contract-verified Single Source of Truth instead of scanning uncleaned raw tables.",
        "stakeholder": "Business and leadership start from numbers 100% verified for uniqueness, non-null constraints, and foreign-key integrity, with full version history.",
    },
    5: {
        "what": "Day 5 brings a normal batch of 25 new upstream orders (2025-07-01 to 2025-07-05) requiring a routine refresh of the production Gold table.",
        "how": "Execute real **Write-Audit-Publish (WAP)**: run `dbt run --select candidate_fct_orders`, then `dbt test --select candidate_fct_orders --store-failures` (`not_null`, `unique`, `relationships`, `dbt_utils.expression_is_true`), publishing `fct_orders_dbt` only when green.",
        "why": "Separating build from publish ensures only validated candidate tables can overwrite production, keeping corrupt rows out of BI.",
        "stakeholder": "Stakeholders open Power BI / Lightdash every morning to fresh numbers backed by automated quality gates—no manual reconciliation needed.",
    },
    10: {
        "what": "On Day 10, 15 high-potential `Standard` customers upgrade to `VIP` (some with region changes). Upstream ERP overwrites their current status and new post-upgrade orders arrive.",
        "how": "Run real **`dbt snapshot` (SCD Type 2, `strategy='timestamp'`)**: closes old rows with `dbt_valid_to = 2025-07-10`, inserts new `VIP` versions (`dbt_valid_to = NULL`), and rebuilds `mart_scd_comparison`.",
        "why": "A naive overwrite (SCD Type 1) would retroactively attribute `$7,474.50` of H1 2025 orders to `VIP`, silently distorting historical segment performance!",
        "stakeholder": "Finance, marketing, and leadership always see point-in-time historical truth when reviewing prior quarters—customer upgrades never rewrite past financial reports.",
    },
    15: {
        "what": "On Day 15, an upstream glitch injects 5 dirty rows (2 duplicate `order_id`s, 2 negative amounts, and 1 `NULL customer_id`).",
        "how": "Execute real **`dbt test --select candidate_fct_orders --store-failures`**: 3 dbt tests fail immediately, dbt writes offending rows into **`dbt_dev_dbt_test__audit.*`** quarantine tables, and skips publishing `fct_orders_dbt`—preserving production Gold at **Last-Known-Good (LKG)**!",
        "why": "Never silently mask duplicates with `ROW_NUMBER() = 1` or overwrite production with broken rows ('A transformation should not resolve an ambiguity it is not authorized to resolve').",
        "stakeholder": "1) Executive BI dashboards stay online with trusted LKG data instead of crashing or showing wrong numbers; 2) Analysts bring the exact `dbt_test__audit` failure rows to stakeholders to confirm whether negative amounts are a bug or a new refund rule.",
    },
    20: {
        "what": "On Day 20, a PR accidentally removes `WHERE status = 'Completed'` from `realized_revenue`, causing `Pending` and `Returned` orders to inflate realized revenue.",
        "how": "Compare columns, types, and revenue in `ci_pr` against the exact same orders. A dbt business-rule test checks per-order realized revenue; restoring the `Completed` guard allows a clean rerun.",
        "why": "Even when schema contracts pass 100%, KPI data diffing and row-level business-rule tests catch silent semantic drift.",
        "stakeholder": "Shows concrete dollar impact and failing dbt test evidence to reviewers; official KPI changes require explicit Data Owner sign-off.",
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
            "[Reset Baseline] Initialize a clean Day 0 baseline (120 customers, 520 orders, initial SCD2 snapshot).",
            reset_demo,
            "Running real `dbt build` (Day 0 baseline) on Neon (~10s)...",
        ),
        (
            "5",
            "✅ Day 5 Normal Refresh",
            "[Normal Refresh - Real dbt WAP] Load 25 new orders -> dbt build + test pass -> publish fct_orders_dbt.",
            run_day5_normal_refresh,
            "Running real `dbt build -s candidate_fct_orders --store-failures` on Neon (~10s)...",
        ),
        (
            "10",
            "🧬 Day 10 SCD Type 2",
            "[Customer Change - Real dbt snapshot] 15 Standard customers upgrade to VIP -> dbt snapshot (SCD Type 2) & rebuild mart_scd_comparison.",
            run_day10_scd_type2,
            "Running real `dbt snapshot` (SCD Type 2) & rebuilding `mart_scd_comparison` on Neon (~12s)...",
        ),
        (
            "15",
            "🛡️ Day 15 Dirty Data WAP",
            "[Dirty Data Gate - Real dbt --store-failures] Inject 5 dirty rows -> dbt test fails, stores failures in dbt_dev_dbt_test__audit, preserves LKG.",
            run_day15_dirty_data_wap,
            "Injecting dirty rows & running real `dbt build --store-failures` on Neon (~10s)...",
        ),
        (
            "20",
            "🚨 Day 20 Semantic Drift CI",
            "[CI Semantic Drift Gate] Remove Completed filter, compare schema, revenue delta, and dbt business rule, then repair and rerun.",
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
                help="Execute real dbt Core live against Neon PostgreSQL (~10s) to verify live execution beyond static snapshots.",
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
                    st.info(f"**📌 What Happened**\n\n{narr['what']}\n\n**🛠️ How dbt Solved It**\n\n{narr['how']}")
                with n2:
                    st.success(f"**🧠 Why This Architecture**\n\n{narr['why']}\n\n**💼 Stakeholder Impact**\n\n{narr['stakeholder']}")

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

    with st.container(border=True):
        dl_l, dl_r = st.columns([3.0, 1.0])
        dl_l.markdown("#### 🗺️ How Data Quality Gates Protect Business Revenue (Before → During → After)")
        dl_l.caption(
            "Plain-language walkthrough of **Before (Prevent)**, **During (Detect & Protect)**, and **After (Investigate & Recover)** "
            "across daily batch loads (Day 15) and formula changes (Day 20), observed by Elementary OSS."
        )
        playbook_rows = [
            {
                "Stage": "1. Before · Define Rules",
                "What Happens": "Turn business agreements ('1 unique key per order', 'only Completed orders count toward revenue') into automated checks.",
                "Tool Called": "dbt (Data Contracts + Business-Rule Tests)",
                "Plain-English Analogy": "Writing accounting rules directly into an automated ledger verifier.",
            },
            {
                "Stage": "2. During · Guard Formula Edits",
                "What Happens": "When engineers modify SQL, test the old vs. new formula on the exact same orders before merging.",
                "Tool Called": "GitHub CI + dbt Regression Tests",
                "Plain-English Analogy": "A dress rehearsal before launch—if revenue numbers drift, the change is blocked.",
            },
            {
                "Stage": "3. During · Guard Daily Batches",
                "What Happens": "Stage new batches first. If checks fail, pause publishing, keep the last trusted dashboard, and track staleness (>24h).",
                "Tool Called": "dbt Write-Audit-Publish (Staging Isolation)",
                "Plain-English Analogy": "Hold defective stock in QA; keep yesterday's verified goods on the shelf and flag the restock delay.",
            },
            {
                "Stage": "4. After · Retain Evidence",
                "What Happens": "Save the exact offending records and review test pass/fail history to pinpoint when and where things broke.",
                "Tool Called": "dbt Failure Quarantine + Elementary OSS",
                "Plain-English Analogy": "Printing the defective-item manifest alongside the full inspection logbook.",
            },
            {
                "Stage": "5. After · Align & Recover",
                "What Happens": "Show the real failed rows to the Data Owner ('dirty data or grain rule change?'), fix, and rerun the same tests.",
                "Tool Called": "Data Owner Sign-Off + dbt Rerun",
                "Plain-English Analogy": "Business owner confirms the root cause, then all checks re-verify green before restocking the shelf.",
            },
        ]
        st.dataframe(pd.DataFrame(playbook_rows), use_container_width=True, hide_index=True)
        if QUALITY_GATES_DIAGRAM_PATH.exists():
            diagram_html = QUALITY_GATES_DIAGRAM_PATH.read_text(encoding="utf-8")
            dl_r.download_button(
                "⬇️ Download HTML",
                data=diagram_html,
                file_name="workbench-quality-gates.html",
                mime="text/html",
                use_container_width=True,
            )
            components.html(diagram_html, height=720, scrolling=True)
        else:
            st.error(f"Missing workflow diagram artifact: {QUALITY_GATES_DIAGRAM_PATH}")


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
                'title="[What] Align business hypotheses with the AI consultant across turns and run 0-2 read-only Query Evidence checks on live Neon data. '
                '[Why] Grounds AI exploration in real warehouse evidence before converging on a candidate SQL or building a new dbt model." '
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
                help="Clear the current chat, candidate query (v1/v2), and Security Gate state to start a fresh analysis.",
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
            help="Send a single-grain exploratory business question to experience the full loop: AI Query Evidence -> Candidate SQL -> AST Security Gate -> dbt Contract & BI Semantic YAML.",
        ):
            preset_question = (
                "Across our customer tiers, which segment drives the most revenue, "
                "and does it come from bigger baskets or more frequent orders?"
            )

        last_user_q = ""
        for msg_idx, msg in enumerate(st.session_state["chat_messages"]):
            if msg["role"] == "user":
                last_user_q = str(msg.get("content") or "")
            with st.chat_message(msg["role"]):
                st.markdown(msg["content"])
                ev_list = msg.get("evidence") or []
                if ev_list:
                    primary_ev = next(
                        (e for e in ev_list if e.get("status") == "SUCCEEDED" and e.get("rows") and e.get("sql")),
                        None,
                    )
                    if primary_ev is not None:
                        _render_ba_verification_report(
                            db_url,
                            pd.DataFrame(primary_ev["rows"]),
                            override_sql=str(primary_ev["sql"]),
                            override_question=last_user_q or str(primary_ev.get("title") or "Exploratory analytics query"),
                            override_spec_hash=str(primary_ev.get("spec_hash") or "")[:12],
                            override_ast_status="VALID",
                            key_prefix=f"consult_{msg_idx}",
                        )
                    total_rows = sum(int(e.get("row_count", 0)) for e in ev_list)
                    with st.expander(
                        f"📊 Query Evidence ({len(ev_list)} read-only quer{'y' if len(ev_list) == 1 else 'ies'} · {total_rows} rows)",
                        expanded=False,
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
            help="Run the 2-step evidence consultation: the consultant proposes read-only SQL, queries Neon, and synthesizes hypotheses with Query Evidence.",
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
            help="Draft or iteratively refine candidate SQL (if v1 exists, your feedback upgrades it to v2 via previous_candidate) and detect semantic gaps.",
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
                    f'title="[What] Single-grain candidate SQL with plain-language summary, assumptions, and AST check (supports v1 -> v2). '
                    f'[Why] Aligns business logic and grain before running or materializing." '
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
                help="Keep refining in the input box above before sending to the Security Gate (clicking Refine Candidate advances to the next version).",
            ):
                st.info("Type your refinement in the input box above and click **Refine Candidate** to upgrade to the next version.")

            sent_label = "✅ Sent to Security Gate" if st.session_state["sent_to_gate"] else "Approve & Send to Security Gate →"
            if btn_r.button(
                sent_label,
                type="primary",
                use_container_width=True,
                disabled=not bool(cand.sql),
                help="Approve the candidate direction and send it to the SQLGlot AST Security Gate below for deterministic validation and read-only execution.",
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
                    'title="[What] Classifies the query into 1 of 7 governance states using the dbt Catalog and SQL AST. '
                    '[Why] Routes to metric reuse, dbt/BI promotion, or dlt ingestion instead of ad-hoc SQL sprawl." '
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
                help="[Mandatory 1-click safety flow] Runs SQLGlot AST validation (blocks writes, unapproved tables, 1:N fanout, average-of-averages) -> binds spec_hash -> executes in a READ ONLY Neon sandbox.",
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
                help=f"Bounded auto-repair (max 2 attempts): when SQL validation or execution fails, calls {DEFAULT_GEMINI_MODEL} to fix and re-verify via AST gate and Neon EXPLAIN with a SQL diff.",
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

        # Live Preview + BA Verification Report + 1-Click Promote to Build!
        preview_df = st.session_state.get("last_preview_df")
        if isinstance(preview_df, pd.DataFrame) and not preview_df.empty:
            _render_ba_verification_report(db_url, preview_df)
            with st.container(border=True):
                pl, pr = st.columns([2.5, 1.5])
                pl.caption(f"Provenance: `neon_postgres_readonly` (postgres) · **{len(preview_df)} rows**")
                if pr.button(
                    "🚀 Promote to Build →",
                    type="primary",
                    use_container_width=True,
                    help="Carry the validated QuerySpec, spec_hash, and preview directly into 3️⃣ Build to promote it into a governed dbt Gold asset.",
                ):
                    st.session_state["active_tab"] = NAV_TABS[2]
                    st.rerun()
                st.dataframe(preview_df, use_container_width=True, hide_index=True)

    # ── Step 4: Live Catalog Explorer + Official dbt Docs Lineage ──────────────
    with st.container(border=True):
        cat_l, cat_r = st.columns([2.5, 1.5])
        cat_l.markdown(
            '<div class="erp-card-title" '
            'title="[What] Browse and search governed dbt Gold tables, columns, and certified metrics, and open official dbt Docs for the full lineage DAG. '
            '[Why] Grounds both users and AI in the same dbt Metadata Catalog (Single Source of Truth) without reinventing lineage tooling." '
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
            help="Generate dbt Gold SQL (with {{ ref(...) }}), an enforced Data Contract (schema.yml), and Lightdash Semantic YAML, then run isolated contract validation.",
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
                    'title="[What] Translates sandbox-validated SQL into a standard dbt Gold model by stripping exploratory ORDER BY/LIMIT and rewriting upstream tables to {{ ref(...) }}. '
                    '[Why] Converts one-off exploration into a version-controlled, lineage-tracked dbt asset managed in manifest.json after merge." '
                    'style="cursor:help;">dbt Model (.sql) '
                    '<span style="color:#64748b;font-size:0.85rem;">ⓘ</span></div>',
                    unsafe_allow_html=True,
                )
                st.code(bundle.dbt_sql, language="sql")
        with col2:
            with st.container(border=True):
                st.markdown(
                    '<div class="erp-card-title" '
                    'title="[What] Generates a dbt schema.yml with contract.enforced: true, locking column data types, primary-key not_null/unique tests, and spec_hash traceability. '
                    '[Why] Enforces database-level schema contracts at build time so breaking types or nulls never reach downstream BI." '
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
            f"This control plane is BI-agnostic (Power BI `.tmdl`, Looker `.lkml`, Tableau, Lightdash), shown here with **Lightdash** as an example. · {ld_status['message']}"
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
                'title="[What] Generates BI-agnostic semantic YAML from the validated dbt Gold model (e.g. Lightdash dimensions and additive metrics). '
                '[Why] Decouples data contracts (schema.yml) from BI presentation so swapping Power BI (.tmdl) or Looker (.lkml) never rewrites governance." '
                'style="cursor:help;">Generated Lightdash Semantic YAML '
                '<span style="color:#64748b;font-size:0.85rem;">ⓘ</span></div>',
                unsafe_allow_html=True,
            )
            st.caption(
                "BI-agnostic decoupled semantic output, shown here with Lightdash as an example (Power BI `.tmdl` or Looker `.lkml` supported; "
                "asset metadata is governed in dbt `manifest.json` after PR merge)."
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
                help="Bundle all three artifacts into a single Draft PR (opens a real GitHub Draft PR when GITHUB_TOKEN and AE_GITHUB_REPO are configured; otherwise renders a complete DRY_RUN_BUNDLE preview).",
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
                help="Verify the connector against the allowlist; generates a declarative dlt Python scaffold and Bronze contract if approved, or fails loud if disallowed.",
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


BEFORE_UNGOVERNED_SQL = """
    SELECT
        COALESCE(c.customer_tier, 'Unknown') AS segment,
        COUNT(o.order_id) AS order_count,
        ROUND(SUM(o.order_total)::numeric, 2) AS total_revenue,
        ROUND(AVG(o.order_total)::numeric, 2) AS avg_basket_size
    FROM raw.raw_orders o
    LEFT JOIN raw.raw_customers c ON o.customer_id = c.customer_id
    GROUP BY 1
    ORDER BY total_revenue DESC
"""


def _render_before_blackbox_demo(db_url: str) -> None:
    """Minimalist ungoverned AI black-box mode for Before vs After GTM demos."""
    st.warning(
        "⚠️ **Simulated Ungoverned AI (Before)**: Looks smooth and confident, "
        "but has no security gate, no data contracts, and no audit trail."
    )
    default_prompt = (
        "Across our customer tiers, which segment drives the most revenue, "
        "and does it come from bigger baskets or more frequent orders?"
    )
    if st.button("💡 Load Classic Comparison Prompt", key="before_fill_classic_prompt"):
        st.session_state["before_prompt_input"] = default_prompt

    prompt = st.text_area(
        "Ask AI anything about your business data:",
        value=st.session_state.get("before_prompt_input", default_prompt),
        height=80,
        key="before_prompt_input",
    )
    if st.button("Ask AI", type="primary", key="before_ask_ai_btn"):
        st.session_state["before_submitted_prompt"] = prompt.strip()

    submitted = st.session_state.get("before_submitted_prompt", "").strip()
    if not submitted:
        return

    is_classic = (
        "customer tiers" in submitted.lower()
        or "revenue" in submitted.lower()
        or submitted == default_prompt
    )
    if not is_classic:
        st.info(
            "ℹ️ The Before scenario focuses on the classic comparison prompt. "
            "Click **💡 Load Classic Comparison Prompt** above to demonstrate the silent failure."
        )
        return

    try:
        df = execute_neon_readonly(BEFORE_UNGOVERNED_SQL, max_rows=20, db_url=db_url)
    except Exception as exc:
        st.error(f"**Database Query Error**: {exc}")
        return

    st.success("✅ Analysis Complete")
    if not df.empty:
        df["total_revenue"] = df["total_revenue"].astype(float)
        df["avg_basket_size"] = df["avg_basket_size"].astype(float)
        top_row = df.iloc[0]
        st.markdown(
            f"**{top_row['segment']}** drives the highest revenue at "
            f"**${float(top_row['total_revenue']):,.2f}** across **{int(top_row['order_count'])}** orders "
            f"(average basket size **${float(top_row['avg_basket_size']):,.2f}**)."
        )
        st.bar_chart(df.set_index("segment")[["total_revenue"]])
        st.dataframe(df, use_container_width=True, hide_index=True)

    with st.expander("🔍 Reveal Hidden Errors (Presenter Notes)", expanded=False):
        st.markdown(
            """
            This answer looks clean and even shows a green status, but it hides **3 critical failures**:
            1. **Broken Historical Attribution (SCD Type 2)**: It joins against the *latest* customer tier, attributing historical `Standard`-era orders from the 15 upgraded customers to `VIP`—artificially inflating `VIP` revenue.
            2. **Unfiltered Dirty Data**: Day 15's duplicate `order_id`s, negative amounts, and `NULL customer_id` rows were silently included in the totals with zero warnings.
            3. **Black-Box Without Audit Trail**: No source tables, no SQL, and no contract checks are shown—executives have no way to verify where these numbers came from.

            👉 **Now switch the sidebar back to `🟢 After: Lakehouse Cockpit (Governed)` and ask the same question.**
            """
        )


def _render_ba_verification_report(
    db_url: str,
    preview_df: pd.DataFrame,
    *,
    override_sql: str | None = None,
    override_question: str | None = None,
    override_spec_hash: str | None = None,
    override_ast_status: str | None = None,
    key_prefix: str = "gate",
) -> None:
    """Render the BA-first Verification Report card with static HTML/JSON exports."""
    try:
        from services.verification_report import (
            build_verification_report,
            fetch_revenue_reconciliation,
        )
    except (ImportError, ValueError):
        from ..services.verification_report import (
            build_verification_report,
            fetch_revenue_reconciliation,
        )

    spec = st.session_state.get("active_spec")
    val = st.session_state.get("last_validation")
    sql = str(
        override_sql
        if override_sql is not None
        else (
            (getattr(val, "executable_sql", "") if val is not None else "")
            or st.session_state.get("editor_sql")
            or (spec.compile_sql() if (spec is not None and hasattr(spec, "compile_sql")) else "")
        )
    )
    question = str(
        override_question
        if override_question is not None
        else (
            st.session_state.get("last_user_question")
            or (getattr(spec, "question", "") if spec is not None else "")
            or "Exploratory analytics query"
        )
    )
    spec_hash = (
        override_spec_hash
        if override_spec_hash is not None
        else (spec.compute_spec_hash()[:12] if (spec is not None and hasattr(spec, "compute_spec_hash")) else "")
    )
    ast_status = (
        override_ast_status
        if override_ast_status is not None
        else (getattr(val, "status", "VALID") if val is not None else "UNKNOWN")
    )
    ast_valid = ast_status != "BLOCKED"
    fanout_risk = (
        "NONE"
        if override_ast_status is not None
        else (
            "DETECTED"
            if (val is not None and any("FANOUT" in str(c) for c in getattr(val, "reason_codes", [])))
            else "NONE"
        )
    )
    assumptions = None if override_sql is not None else (list(getattr(spec, "assumptions", []) or []) if spec is not None else None)

    cache_store = st.session_state.setdefault("vr_reconciliation_cache", {})
    cache_key = f"{key_prefix}:{spec_hash}:{len(preview_df)}:{hash(sql)}"
    if cache_key not in cache_store:
        cache_store[cache_key] = fetch_revenue_reconciliation(
            sql=sql,
            db_url=db_url,
            execute_fn=execute_neon_readonly,
            preview_df=preview_df,
        )

    cand_draft = None if override_sql is not None else st.session_state.get("candidate_draft")
    ba_rule_summary = str(getattr(cand_draft, "business_rule_summary", "") or "").strip() if cand_draft is not None else ""

    report = build_verification_report(
        question=question,
        sql=sql,
        preview_df=preview_df,
        ast_valid=ast_valid,
        ast_status=ast_status,
        spec_hash=spec_hash,
        fanout_risk=fanout_risk,
        source_label="neon_postgres_readonly",
        read_only_verified=True,
        business_rule_summary=ba_rule_summary,
        assumptions=assumptions,
        reconciliation=cache_store.get(cache_key),
    )

    with st.container(border=True):
        hdr_l, hdr_r1, hdr_r2 = st.columns([3.0, 1.0, 1.0])
        hdr_l.markdown("#### Verification Report (BA View)")
        hdr_r1.download_button(
            "Download HTML",
            data=report.to_html(),
            file_name=f"verification_report_{key_prefix}.html",
            mime="text/html",
            use_container_width=True,
            key=f"vr_dl_html_{key_prefix}",
        )
        hdr_r2.download_button(
            "Download JSON",
            data=report.to_json(),
            file_name=f"verification_report_{key_prefix}.json",
            mime="application/json",
            use_container_width=True,
            key=f"vr_dl_json_{key_prefix}",
        )

        banner_text = f"**{report.status_title}** — {report.status_reason}"
        if report.status == "READY_FOR_DECISION":
            st.success(f"🟢 {banner_text}")
        elif report.status == "REVIEW_RECOMMENDED":
            st.warning(f"🟡 {banner_text}")
        else:
            st.error(f"🔴 {banner_text}")

        c1, c2, c3 = st.columns(3)
        c1.markdown(f"**Data Source Chosen**\n\n{report.data_source_summary}")
        c2.markdown(f"**Business Rule Applied**\n\n{report.business_rule_summary}")
        c3.markdown(f"**Key Finding**\n\n{report.key_finding_summary}")

        if report.alternative_interpretations:
            st.info(
                "**Other Possible Interpretations:** "
                + " ".join(report.alternative_interpretations)
            )

        status_colors = {"PASS": "#059669", "WARN": "#b45309", "FAIL": "#dc2626", "NA": "#64748b"}
        chk_cols = st.columns(max(1, len(report.checks)))
        for col, chk in zip(chk_cols, report.checks):
            clr = status_colors.get(chk.status, "#64748b")
            col.markdown(
                f'<div style="border:1px solid #e2e8f0;border-radius:10px;padding:12px;background:#fcfdff;">'
                f'<div style="font-size:12px;color:#64748b;font-weight:600;">{html.escape(chk.label)}</div>'
                f'<div style="font-size:22px;font-weight:800;color:#0f172a;margin:4px 0 2px;">{html.escape(chk.value)}</div>'
                f'<div style="font-size:12px;color:{clr};font-weight:600;">{html.escape(chk.detail or chk.status)}</div>'
                f'</div>',
                unsafe_allow_html=True,
            )

        if report.reconciliation_available and report.reconciliation_rows:
            rec_display = pd.DataFrame(
                [
                    {
                        "Customer Tier": r.segment,
                        "All Orders": r.order_count,
                        "Completed Orders": r.completed_order_count,
                        "Raw Total (Before)": f"${r.raw_total:,.2f}",
                        "Excluded (Pending/Returned)": f"-${abs(r.excluded_amount):,.2f}",
                        "Verified Revenue (After)": f"${r.verified_revenue:,.2f}",
                        "Avg Basket (Completed)": f"${r.avg_basket:,.2f}",
                    }
                    for r in report.reconciliation_rows
                ]
            )
            st.dataframe(rec_display, use_container_width=True, hide_index=True)

        with st.expander("🔧 Technical Audit Details (for Analytics Engineers)", expanded=False):
            st.caption(
                f"AST: `{report.ast_status}` · Read-Only: `{'YES' if report.read_only_verified else 'NO'}` · "
                f"1:N Join Fanout: `{report.fanout_risk}` · Source: `{report.source_label}` · "
                f"spec_hash: `{report.spec_hash or 'none'}`"
            )
            if report.technical_assumptions:
                st.markdown("**Technical Assumptions:**")
                for a in report.technical_assumptions:
                    st.markdown(f"- {a}")
            st.code(report.sql.strip(), language="sql")


def main() -> None:
    st.set_page_config(
        page_title=WORKBENCH_TITLE,
        page_icon="🏛️",
        layout="wide",
    )
    st.markdown(ERP_THEME_CSS, unsafe_allow_html=True)
    st.title(f"🏛️ {WORKBENCH_TITLE}")
    st.info(
        "Proof of concept (POC) for demonstration and evaluation only. "
        "This app runs in a dedicated demo environment. Production use is out of scope."
    )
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
    if st.session_state.get("demo_scenario_mode", "").startswith("🔴 Before"):
        _render_before_blackbox_demo(db_url)
        return

    catalog = _cached_jaffle_catalog()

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
