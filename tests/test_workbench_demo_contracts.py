"""Contract & regression tests for examples/workbench_demo.py.

Prevents silent/runtime AttributeError mismatches between the Streamlit UI glue
layer and backend Pydantic/dataclass models (e.g., gap.rationale vs gap.reason,
prop.dlt_pipeline_code vs prop.dlt_scaffold_py).
"""

from __future__ import annotations

import ast
import dataclasses
import importlib.util
import inspect
from pathlib import Path
import typing

import streamlit as st

from services.consultant_service import (
    answer_consultant_turn,
    draft_candidate_query,
    propose_consultant_turn,
)
from services.dbt_asset_builder import build_dbt_and_lightdash_bundle
from services.dbt_catalog import DbtMetadataCatalog
from services.neon_demo_engine import (
    build_jaffle_catalog,
    execute_neon_readonly,
    fetch_demo_state,
    fetch_elementary_evidence,
    reset_demo,
    run_day5_normal_refresh,
    run_day10_scd_type2,
    run_day15_dirty_data_wap,
    run_day20_semantic_drift_ci,
)
from services.query_spec import QuerySpec
from services.release_orchestrator import orchestrate_draft_pr
from services.semantic_gap_detector import (
    GapClassification,
    GapDetectionResult,
    classify_sql_semantic_gap,
)
from services.source_ingestion import propose_source_ingestion
from services.sql_repair import repair_sql_bounded
from services.sql_validator import validate_and_reconcile_sql

ROOT = Path(__file__).resolve().parents[1]
WORKBENCH_PATH = ROOT / "examples" / "workbench_demo.py"


def _valid_attrs(cls: type) -> set[str]:
    attrs = set(dir(cls))
    if hasattr(cls, "model_fields"):
        attrs |= set(cls.model_fields.keys())
    if hasattr(cls, "model_computed_fields"):
        attrs |= set(cls.model_computed_fields.keys())
    if dataclasses.is_dataclass(cls):
        attrs |= {f.name for f in dataclasses.fields(cls)}
    return attrs


def test_workbench_demo_static_model_attribute_contracts() -> None:
    """AST-verify that every backend model attribute accessed in workbench_demo.py exists."""
    ret = lambda fn: typing.get_type_hints(fn)["return"]
    call_returns: dict[str, type] = {
        "classify_sql_semantic_gap": ret(classify_sql_semantic_gap),
        "draft_candidate_query": ret(draft_candidate_query),
        "validate_and_reconcile_sql": ret(validate_and_reconcile_sql),
        "propose_consultant_turn": ret(propose_consultant_turn),
        "answer_consultant_turn": ret(answer_consultant_turn),
        "build_dbt_and_lightdash_bundle": ret(build_dbt_and_lightdash_bundle),
        "orchestrate_draft_pr": ret(orchestrate_draft_pr),
        "propose_source_ingestion": ret(propose_source_ingestion),
        "repair_sql_bounded": ret(repair_sql_bounded),
        "build_jaffle_catalog": DbtMetadataCatalog,
        "QuerySpec": QuerySpec,
    }

    tree = ast.parse(WORKBENCH_PATH.read_text(encoding="utf-8"))

    # Pass 1: discover st.session_state[key] -> model class from assignments
    ss_types: dict[str, type] = {}
    for fn_node in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
        env: dict[str, type] = {}
        for n in ast.walk(fn_node):
            if not isinstance(n, ast.Assign):
                continue
            if isinstance(n.value, ast.Call):
                fname = (
                    n.value.func.id
                    if isinstance(n.value.func, ast.Name)
                    else (n.value.func.attr if isinstance(n.value.func, ast.Attribute) else None)
                )
                if fname in call_returns:
                    for t in n.targets:
                        if isinstance(t, ast.Name):
                            env[t.id] = call_returns[fname]
                        elif (
                            isinstance(t, ast.Subscript)
                            and isinstance(t.slice, ast.Constant)
                            and isinstance(t.slice.value, str)
                        ):
                            ss_types[t.slice.value] = call_returns[fname]
            elif isinstance(n.value, ast.Name) and n.value.id in env:
                for t in n.targets:
                    if (
                        isinstance(t, ast.Subscript)
                        and isinstance(t.slice, ast.Constant)
                        and isinstance(t.slice.value, str)
                    ):
                        ss_types[t.slice.value] = env[n.value.id]
            elif (
                isinstance(n.value, ast.Attribute)
                and isinstance(n.value.value, ast.Name)
                and n.value.value.id in env
            ):
                parent_cls = env[n.value.value.id]
                th = typing.get_type_hints(parent_cls) if hasattr(parent_cls, "__annotations__") else {}
                f_type = th.get(n.value.attr)
                if f_type is not None:
                    args = [a for a in typing.get_args(f_type) if a is not type(None)]
                    real_cls = args[0] if args else f_type
                    if isinstance(real_cls, type):
                        for t in n.targets:
                            if (
                                isinstance(t, ast.Subscript)
                                and isinstance(t.slice, ast.Constant)
                                and isinstance(t.slice.value, str)
                            ):
                                ss_types[t.slice.value] = real_cls

    # Pass 2: verify every attribute access on tracked model variables inside every function
    mismatches: list[str] = []
    for fn_node in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
        env = {}
        if fn_node.name == "_record_gap_event":
            env["gap"] = GapDetectionResult
        for n in ast.walk(fn_node):
            if not isinstance(n, ast.Assign):
                continue
            inferred: type | None = None
            val = n.value
            if isinstance(val, ast.Call):
                fname = (
                    val.func.id
                    if isinstance(val.func, ast.Name)
                    else (val.func.attr if isinstance(val.func, ast.Attribute) else None)
                )
                if fname in call_returns:
                    inferred = call_returns[fname]
                elif (
                    fname == "get"
                    and val.args
                    and isinstance(val.args[0], ast.Constant)
                    and val.args[0].value in ss_types
                ):
                    inferred = ss_types[val.args[0].value]
            elif (
                isinstance(val, ast.Subscript)
                and isinstance(val.slice, ast.Constant)
                and val.slice.value in ss_types
            ):
                inferred = ss_types[val.slice.value]
            if inferred is not None:
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        env[t.id] = inferred

        for n in ast.walk(fn_node):
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in env:
                cls = env[n.value.id]
                if n.attr not in _valid_attrs(cls):
                    mismatches.append(
                        f"{fn_node.name}() L{n.lineno}: {n.value.id}.{n.attr} does not exist on {cls.__name__}"
                    )

    assert not mismatches, "Contract mismatches in examples/workbench_demo.py:\n  - " + "\n  - ".join(
        sorted(mismatches)
    )


def _load_workbench_module():
    spec = importlib.util.spec_from_file_location("workbench_demo_mod", WORKBENCH_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_record_gap_event_with_real_gap_detection_result(monkeypatch) -> None:
    """Regression test: _record_gap_event must read GapDetectionResult.reason without AttributeError."""
    mod = _load_workbench_module()
    fake_state: dict[str, object] = {"gap_events": []}
    monkeypatch.setattr(st, "session_state", fake_state)

    gap = GapDetectionResult(
        classification=GapClassification.NEW_SEMANTIC_METRIC,
        question="Is revenue driven by AOV or volume?",
        reason="Candidate SQL computes tier_avg_aov not yet certified in dbt semantic layer.",
        candidate_relations=["mart_customer_value"],
    )
    mod._record_gap_event(gap.question, gap)

    events = fake_state["gap_events"]
    assert isinstance(events, list) and len(events) == 1
    assert events[0]["classification"] == "NEW_SEMANTIC_METRIC"
    assert events[0]["rationale"] == gap.reason
    assert events[0]["candidate_relations"] == ["mart_customer_value"]


def test_propose_source_ingestion_exposes_dlt_scaffold_py() -> None:
    """Regression test: allowlisted SourceIngestionProposal exposes dlt_scaffold_py (not dlt_pipeline_code)."""
    prop = propose_source_ingestion(
        source_type="approved_local_csv",
        source_locator="data/marketing_campaigns_2025.csv",
        target_bronze_table="bronze_marketing_campaigns",
    )
    assert prop.status == "PROPOSED"
    assert prop.dlt_scaffold_py
    assert "@dlt.resource" in prop.dlt_scaffold_py


def test_sql_validator_flags_average_of_averages_risk() -> None:
    """Regression test: AVG(average_order_value) must NOT pass as VALID; must flag AVERAGE_OF_AVERAGES_RISK."""
    bad_sql = (
        'SELECT "mart_customer_value"."customer_name", "mart_customer_value"."customer_tier", '
        'SUM("mart_customer_value"."total_revenue") AS "total_revenue", '
        'AVG("mart_customer_value"."average_order_value") AS "aov", '
        'MAX("mart_customer_value"."max_order_amount") AS "max_order_size", '
        'SUM("mart_customer_value"."order_count") AS "order_count" '
        'FROM "mart_customer_value" '
        'GROUP BY "mart_customer_value"."customer_name", "mart_customer_value"."customer_tier" '
        'ORDER BY "total_revenue" DESC LIMIT 20'
    )
    base_spec = QuerySpec(
        spec_id="qs_test_avg_of_avg",
        question="Is our revenue mainly driven by high AOV from a few key customers?",
        dialect="postgres",
        raw_sql_override=bad_sql,
    )
    res = validate_and_reconcile_sql(
        bad_sql,
        base_spec,
        allowed_relations={"mart_customer_value"},
    )
    assert res.status == "REQUIRES_AE_REVIEW"
    assert "AVERAGE_OF_AVERAGES_RISK" in res.reason_codes


def test_dbt_asset_builder_strips_outer_order_by_and_limit_keeps_window() -> None:
    """Regression test: dbt Gold SQL must strip outer ORDER BY and LIMIT while preserving window OVER (ORDER BY)."""
    sql_with_order_limit = (
        'SELECT "customer_id", "customer_name", "total_revenue", '
        'SUM("total_revenue") OVER (ORDER BY "total_revenue" DESC) AS "running_rev" '
        'FROM "mart_customer_value" '
        'ORDER BY "total_revenue" DESC LIMIT 20'
    )
    spec = QuerySpec(
        spec_id="qs_test_order_strip",
        question="Customer revenue share",
        dialect="postgres",
        raw_sql_override=sql_with_order_limit,
    )
    bundle = build_dbt_and_lightdash_bundle(
        query_spec=spec,
        model_name="mart_customer_revenue_share",
        grain=["customer_id"],
    )
    body_after_config = bundle.dbt_sql.split("}}", 1)[-1]
    assert "LIMIT 20" not in body_after_config.upper()
    assert "OVER (ORDER BY" in body_after_config.upper()
    # Ensure no trailing outer ORDER BY remains outside OVER(...)
    tail_after_from = body_after_config.upper().split("FROM", 1)[-1]
    assert "ORDER BY" not in tail_after_from


def test_workbench_demo_tab2_cards_have_hover_tooltips() -> None:
    """Ensure key Tab 2 workflow headers provide hover tooltips (HTML title attribute)."""
    src = WORKBENCH_PATH.read_text(encoding="utf-8")
    for heading in (
        ">1. Business Consultation & Intent Framing",
        ">Candidate Governed Query",
        ">Semantic Gap Classification",
    ):
        idx = src.find(heading)
        assert idx != -1, f"Card heading '{heading}' not found in workbench_demo.py"
        window = src[max(0, idx - 320) : idx + 120]
        assert "title=" in window, f"Card heading '{heading}' is missing a hover tooltip (title=...)"


def test_workbench_demo_service_call_signatures() -> None:
    """AST-verify that every backend service call in workbench_demo.py binds cleanly to its real signature."""
    fns = {
        "answer_consultant_turn": answer_consultant_turn,
        "draft_candidate_query": draft_candidate_query,
        "propose_consultant_turn": propose_consultant_turn,
        "build_dbt_and_lightdash_bundle": build_dbt_and_lightdash_bundle,
        "build_jaffle_catalog": build_jaffle_catalog,
        "execute_neon_readonly": execute_neon_readonly,
        "fetch_demo_state": fetch_demo_state,
        "fetch_elementary_evidence": fetch_elementary_evidence,
        "reset_demo": reset_demo,
        "run_day5_normal_refresh": run_day5_normal_refresh,
        "run_day10_scd_type2": run_day10_scd_type2,
        "run_day15_dirty_data_wap": run_day15_dirty_data_wap,
        "run_day20_semantic_drift_ci": run_day20_semantic_drift_ci,
        "orchestrate_draft_pr": orchestrate_draft_pr,
        "classify_sql_semantic_gap": classify_sql_semantic_gap,
        "propose_source_ingestion": propose_source_ingestion,
        "repair_sql_bounded": repair_sql_bounded,
        "validate_and_reconcile_sql": validate_and_reconcile_sql,
    }
    tree = ast.parse(WORKBENCH_PATH.read_text(encoding="utf-8"))
    mismatches: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fname = node.func.id if isinstance(node.func, ast.Name) else None
        if fname not in fns:
            continue
        if any(isinstance(a, ast.Starred) for a in node.args) or any(k.arg is None for k in node.keywords):
            continue
        sig = inspect.signature(fns[fname])
        pos_args = [object() for _ in node.args]
        kw_args = {kw.arg: object() for kw in node.keywords if kw.arg is not None}
        try:
            sig.bind(*pos_args, **kw_args)
        except TypeError as exc:
            mismatches.append(f"L{node.lineno}: {fname}(...) -> {exc}")

    assert not mismatches, "Service call signature mismatches in examples/workbench_demo.py:\n  - " + "\n  - ".join(
        sorted(mismatches)
    )


def test_prebuilt_timeline_snapshots_artifact_integrity() -> None:
    """Verify pre-built real-dbt snapshots JSON exists and covers Day 0/5/10/15/20 with authentic dbt outputs."""
    import json

    snap_path = ROOT / "examples" / "demo_artifacts" / "timeline_snapshots.json"
    assert snap_path.exists(), "Pre-built timeline_snapshots.json is missing."
    payload = json.loads(snap_path.read_text(encoding="utf-8"))
    days = payload.get("days", {})
    for d in ("0", "5", "10", "15", "20"):
        assert d in days, f"Missing Day {d} in timeline_snapshots.json"
        assert days[d]["initialized"] is True

    # Day 10 must capture real dbt snapshot SCD Type 2 distortion
    day10 = days["10"]
    assert day10["snapshot_versions"] >= 135
    assert any(abs(float(r.get("historical_distortion", 0))) > 0 for r in day10["scd_comparison"])

    # Day 15 must capture real dbt --store-failures quarantine rows and preserve LKG Gold orders
    day15 = days["15"]
    assert day15["quarantine_count"] >= 5
    assert len(day15["quarantine_rows"]) >= 5
    assert day15["gold_order_count"] == day10["gold_order_count"]

    # Day 20 must capture CI PR BLOCKED status
    day20 = days["20"]
    assert day20["latest_run"]["status"] == "PR_BLOCKED"


def test_dbt_asset_builder_complex_sql_extracts_refs_all_columns_and_measures() -> None:
    """TDD regression: complex SQL (raw_sql_override with OVER() & division) must still emit
    {{ ref(...) }}, upstream_models, all 8 enforced schema.yml columns, Lightdash measures, and tenant_policy.
    """
    import yaml

    complex_sql = (
        'SELECT "customer_tier", '
        'COUNT("customer_id") AS "total_customers", '
        'SUM("total_revenue") AS "total_revenue", '
        'ROUND(CAST(SUM("total_revenue") * 100.0 / NULLIF(SUM(SUM("total_revenue")) OVER (), 0) AS DECIMAL), 2) AS "revenue_share_pct", '
        'SUM("order_count") AS "total_orders", '
        'ROUND(CAST(SUM("order_count") AS DECIMAL) / NULLIF(COUNT("customer_id"), 0), 2) AS "orders_per_customer", '
        'ROUND(CAST(SUM("total_revenue") AS DECIMAL) / NULLIF(SUM("order_count"), 0), 2) AS "average_basket_size", '
        'SUM("total_gross_profit") AS "total_gross_profit" '
        'FROM "mart_customer_value" '
        'GROUP BY "customer_tier" '
        'ORDER BY "total_revenue" DESC'
    )
    spec = QuerySpec(
        spec_id="qs_complex_window_test",
        question="Across our customer tiers, which segment drives the most revenue?",
        dialect="postgres",
        raw_sql_override=complex_sql,
    )
    col_types = {
        "customer_tier": "varchar",
        "total_customers": "integer",
        "total_revenue": "double precision",
        "revenue_share_pct": "double precision",
        "total_orders": "integer",
        "orders_per_customer": "double precision",
        "average_basket_size": "double precision",
        "total_gross_profit": "double precision",
    }
    bundle = build_dbt_and_lightdash_bundle(
        query_spec=spec,
        model_name="mart_customer_value_promoted",
        grain=["customer_tier"],
        column_types=col_types,
        tenant_policy="single_company_public_demo",
    )

    assert "{{ ref('mart_customer_value') }}" in bundle.dbt_sql
    assert "ORDER BY" not in bundle.dbt_sql.upper().split("FROM", 1)[-1]
    assert bundle.bi_asset_manifest.upstream_models == ["mart_customer_value"]
    assert bundle.bi_asset_manifest.tenant_policy == "single_company_public_demo"
    assert bundle.bi_asset_manifest.dimensions == ["customer_tier"]

    expected_measures = [
        "total_customers",
        "total_revenue",
        "revenue_share_pct",
        "total_orders",
        "orders_per_customer",
        "average_basket_size",
        "total_gross_profit",
    ]
    assert bundle.bi_asset_manifest.measures == expected_measures

    schema_doc = yaml.safe_load(bundle.schema_yaml)
    schema_cols = [c["name"] for c in schema_doc["models"][0]["columns"]]
    assert schema_cols == ["customer_tier", *expected_measures]

    ld_doc = yaml.safe_load(bundle.lightdash_yaml)
    ld_cols = {c["name"]: c["meta"] for c in ld_doc["models"][0]["columns"]}
    assert set(ld_cols.keys()) == set(["customer_tier", *expected_measures])
    for m in expected_measures:
        assert "metrics" in ld_cols[m], f"Lightdash YAML missing metrics for measure '{m}'"


def test_infer_sql_column_types_handles_postgres_decimal_objects() -> None:
    """TDD regression: psycopg2 returns SUM(int) & ROUND(numeric) as decimal.Decimal (object dtype);
    must infer 'numeric' instead of falling back to 'varchar'.
    """
    from decimal import Decimal
    import pandas as pd

    mod = _load_workbench_module()
    df = pd.DataFrame(
        {
            "customer_tier": ["VIP", "Silver"],
            "customer_count": [27, 28],
            "total_revenue": [37363.5, 5691.0],
            "total_orders": [Decimal("271"), Decimal("142")],
            "orders_per_customer": [Decimal("10.04"), Decimal("5.07")],
            "is_active": [True, False],
        }
    )
    inferred = mod._infer_sql_column_types(df)
    assert inferred["customer_tier"] == "varchar"
    assert inferred["customer_count"] == "integer"
    assert inferred["total_revenue"] == "double precision"
    assert inferred["total_orders"] == "numeric"
    assert inferred["orders_per_customer"] == "numeric"
    assert inferred["is_active"] == "boolean"


def test_dbt_asset_builder_propagates_lightdash_status() -> None:
    """TDD regression: BIAssetManifest.lightdash_status must honor passed live lightdash_status."""
    spec = QuerySpec(
        spec_id="qs_ld_status",
        question="Tier revenue",
        dialect="postgres",
        raw_sql_override='SELECT "customer_tier", SUM("total_revenue") AS "total_revenue" FROM "mart_customer_value" GROUP BY "customer_tier"',
    )
    bundle = build_dbt_and_lightdash_bundle(
        query_spec=spec,
        model_name="mart_tier_rev",
        grain=["customer_tier"],
        lightdash_status="DEPLOYED",
        tenant_policy="single_company_public_demo",
    )
    assert bundle.bi_asset_manifest.lightdash_status == "DEPLOYED"


def test_draft_candidate_query_prompt_includes_postgres_round_numeric_rule() -> None:
    """TDD regression: draft_candidate_query prompt must instruct PostgreSQL ROUND(CAST(expr AS NUMERIC), 2)."""
    from services.intent_clarifier import ClarificationTurn

    captured_prompts: list[str] = []

    def _capture_llm(prompt: str, schema_cls):
        captured_prompts.append(prompt)
        return schema_cls(
            can_answer=True,
            title="Test",
            sql='SELECT "customer_tier", SUM("total_revenue") AS "total_revenue" FROM "mart_customer_value" GROUP BY "customer_tier"',
            plain_language_explanation="Test",
            assumptions=[],
            group_by=["customer_tier"],
        )

    draft_candidate_query(
        history=[ClarificationTurn(role="user", content="Compare revenue by customer tier")],
        catalog=build_jaffle_catalog(),
        dialect="postgres",
        structured_llm_fn=_capture_llm,
    )
    assert captured_prompts
    assert "ROUND(CAST(" in captured_prompts[0]
    assert "NUMERIC" in captured_prompts[0]


def test_gemini_503_cascades_down_fallback_chain(monkeypatch) -> None:
    """TDD regression: 503/429 on gemini-3.8-flash must cascade 3.8 -> 3.7 -> 3.6 instead of retrying the same overloaded model."""
    from services import duckdb_executor

    attempted: list[str] = []

    class _FakeResp:
        text = "OK_FROM_3_6"
        usage_metadata = None

    class _FakeModels:
        def generate_content(self, *, model: str, contents: str, **kwargs):
            attempted.append(model)
            if model == "gemini-3.8-flash":
                raise RuntimeError("503 UNAVAILABLE: This model is currently experiencing high demand.")
            if model == "gemini-3.7-flash":
                raise RuntimeError("429 RESOURCE_EXHAUSTED: quota spike")
            return _FakeResp()

    class _FakeClient:
        def __init__(self, api_key: str):
            self.models = _FakeModels()

    import google.genai as genai_mod

    monkeypatch.setattr(genai_mod, "Client", _FakeClient)
    out = duckdb_executor.generate_gemini_text(
        api_key="test-key",
        prompt="hello",
        model="gemini-3.8-flash",
        retry_base_delay_s=0.0,
    )
    assert out == "OK_FROM_3_6"
    assert attempted == ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash"]


def test_gemini_non_transient_error_fails_loud_immediately(monkeypatch) -> None:
    """TDD regression: non-503/429 errors (e.g., invalid API key) must Fail-Loud on the first model without cascading."""
    import pytest
    from services import duckdb_executor

    attempted: list[str] = []

    class _FakeModels:
        def generate_content(self, *, model: str, contents: str, **kwargs):
            attempted.append(model)
            raise RuntimeError("401 UNAUTHENTICATED: API key not valid")

    class _FakeClient:
        def __init__(self, api_key: str):
            self.models = _FakeModels()

    import google.genai as genai_mod

    monkeypatch.setattr(genai_mod, "Client", _FakeClient)
    with pytest.raises(RuntimeError, match="401 UNAUTHENTICATED"):
        duckdb_executor.generate_gemini_text(
            api_key="bad-key",
            prompt="hello",
            model="gemini-3.8-flash",
            retry_base_delay_s=0.0,
        )
    assert attempted == ["gemini-3.8-flash"]


def test_workbench_demo_governance_ux_tooltips_gate_catalog_and_no_manifest() -> None:
    """TDD contract:
    1. GAP_TOOLTIPS & AST_TOOLTIPS cover all states with [What] + [Why].
    2. Tab 3/4 artifact headers (dbt Model, Enforced Data Contract, Generated Lightdash Semantic YAML) have hover tooltips.
    3. Security Gate merges Validate + Confirm + Execute into one mandatory primary button.
    4. Catalog includes a Gold Model selector + direct dbt Docs Lineage link.
    5. Custom BI Asset Manifest UI block is removed.
    6. Tab 1 embeds the standalone two-lane quality gates HTML diagram.
    """
    mod = _load_workbench_module()
    assert hasattr(mod, "GAP_TOOLTIPS") and hasattr(mod, "AST_TOOLTIPS")
    for k in ("REUSE_EXISTING", "NEW_SEMANTIC_METRIC", "NEW_DBT_MODEL", "SOURCE_GAP"):
        assert k in mod.GAP_TOOLTIPS and "[Why]" in mod.GAP_TOOLTIPS[k]
    for k in ("VALID", "REQUIRES_AE_REVIEW", "BLOCKED"):
        assert k in mod.AST_TOOLTIPS and "[Why]" in mod.AST_TOOLTIPS[k]

    src = WORKBENCH_PATH.read_text(encoding="utf-8")
    for heading in (
        ">dbt Model (.sql)",
        ">Enforced Data Contract (schema.yml)",
        ">Generated Lightdash Semantic YAML",
    ):
        idx = src.find(heading)
        assert idx != -1, f"Missing heading '{heading}'"
        window = src[max(0, idx - 420) : idx + 120]
        assert "title=" in window and "[Why]" in window, f"Heading '{heading}' missing What/Why hover tooltip"

    assert "Validate, Confirm & Execute (Read-Only)" in src
    assert "✅ Confirm spec_hash" not in src
    assert "Open Lineage DAG in Official dbt Docs" in src
    assert "BI Asset Manifest" not in src
    assert "QUALITY_GATES_DIAGRAM_PATH" in src
    assert "workbench-quality-gates.html" in src


def test_lightdash_yaml_uses_sum_for_preaggregated_count_and_pretty_prints_dbt_sql() -> None:
    """TDD regression:
    1. In a pre-aggregated Gold Mart, COUNT(customer_id) AS total_customers must roll up with Lightdash type='sum' (not 'count').
    2. dbt Model (.sql) must be pretty-printed across multiple lines via sqlglot pretty=True.
    """
    import yaml

    sql = (
        'SELECT "customer_tier", COUNT("customer_id") AS "total_customers", '
        'SUM("total_revenue") AS "total_revenue" '
        'FROM "mart_customer_value" GROUP BY "customer_tier"'
    )
    spec = QuerySpec(spec_id="qs_ld_sum_pretty", question="Tier summary", dialect="postgres", raw_sql_override=sql)
    bundle = build_dbt_and_lightdash_bundle(
        query_spec=spec,
        model_name="mart_tier_summary",
        grain=["customer_tier"],
        tenant_policy="single_company_public_demo",
    )
    ld_doc = yaml.safe_load(bundle.lightdash_yaml)
    ld_cols = {c["name"]: c["meta"] for c in ld_doc["models"][0]["columns"]}
    assert ld_cols["total_customers"]["metrics"]["total_customers_metric"]["type"] == "sum"

    sql_body = bundle.dbt_sql.split("}}", 1)[-1].strip()
    assert len(sql_body.splitlines()) >= 4, f"Expected pretty-printed multi-line SQL, got:\n{sql_body}"


def test_workbench_demo_single_preset_pretty_formatter_and_bi_agnostic_copy() -> None:
    """TDD contract: single unified preset button, _format_sql_pretty helper, and BI-agnostic Lightdash copy."""
    mod = _load_workbench_module()
    assert hasattr(mod, "_format_sql_pretty")
    pretty = mod._format_sql_pretty(
        'SELECT "customer_tier", SUM("total_revenue") AS "total_revenue" FROM "mart_customer_value" GROUP BY "customer_tier"'
    )
    assert len(pretty.splitlines()) >= 4

    src = WORKBENCH_PATH.read_text(encoding="utf-8")
    assert "Preset 1:" not in src and "Preset 2:" not in src and "Preset 3:" not in src
    assert "Across our customer tiers, which segment drives the most revenue, and does it come from bigger baskets or more frequent orders?" in src
    assert "with **Lightdash** as an example" in src









