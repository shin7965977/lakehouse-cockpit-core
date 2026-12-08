"""Data Contract, Minimal dbt Model & Separate Lightdash Semantic Builder."""

from __future__ import annotations

import re
from typing import Literal

import sqlglot
from sqlglot import exp
import yaml
from pydantic import BaseModel, Field

try:
    from .query_spec import AnalyticsAssetContract, CertificationLabel, QuerySpec
except (ImportError, ValueError):
    try:
        from services.query_spec import AnalyticsAssetContract, CertificationLabel, QuerySpec
    except (ImportError, ValueError):
        from cockpit_core.services.query_spec import (
            AnalyticsAssetContract,
            CertificationLabel,
            QuerySpec,
        )

LightdashStatus = Literal["STAGING_LOCAL_ONLY", "DEPLOYED"]


class BIAssetManifest(BaseModel):
    asset_id: str
    asset_version: int = 1
    environment: str = "staging"
    model_name: str
    warehouse_relation: str
    grain: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    measures: list[str] = Field(default_factory=list)
    upstream_models: list[str] = Field(default_factory=list)
    lightdash_explore: str = ""
    lightdash_status: LightdashStatus = "STAGING_LOCAL_ONLY"
    certification_status: CertificationLabel = "PROPOSED_ASSET"
    owner: str = "analytics-engineering@company.com"
    tenant_policy: str = "server_session_tenant_id"


class DbtAndLightdashBundle(BaseModel):
    contract: AnalyticsAssetContract
    dbt_sql: str
    schema_yaml: str
    lightdash_yaml: str
    bi_asset_manifest: BIAssetManifest


def _sanitize_model_name(name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_]+", "_", (name or "mart_custom_asset").strip().lower()).strip("_")
    return clean or "mart_custom_asset"


def _lightdash_metric_type(agg_func: str) -> str:
    mapping = {
        "SUM": "sum",
        "AVG": "average",
        "COUNT": "count",
        "COUNT_DISTINCT": "count_distinct",
        "MIN": "min",
        "MAX": "max",
    }
    return mapping.get((agg_func or "SUM").upper(), "sum")


def _lightdash_dim_type(col_name: str, data_type: str) -> str:
    low_name = col_name.lower()
    low_type = (data_type or "").lower()
    if "date" in low_type or "timestamp" in low_type or low_name.endswith("_date"):
        return "date"
    if any(tok in low_type for tok in ("int", "double", "float", "numeric", "decimal")):
        return "number"
    return "string"


def _infer_measure_agg_from_expr(inner: exp.Expression, col_name: str) -> str:
    """Infer a sensible Lightdash aggregation type for an AST measure expression in a pre-aggregated Gold Mart."""
    if isinstance(inner, exp.Count):
        # In a pre-aggregated Gold Mart (e.g. COUNT(customer_id) AS total_customers),
        # downstream BI roll-ups must SUM the pre-counted integers rather than COUNTing rows.
        return "SUM"
    if isinstance(inner, exp.Avg):
        return "AVG"
    if isinstance(inner, exp.Min):
        return "MIN"
    if isinstance(inner, exp.Max):
        return "MAX"
    low = col_name.lower()
    if (
        inner.find(exp.Div) is not None
        or any(tok in low for tok in ("_pct", "_rate", "_ratio", "_avg", "average_", "_per_", "aov"))
    ):
        return "AVG"
    return "SUM"


def _extract_ast_tables_and_columns(
    parsed_ast: exp.Expression | None,
    grain: list[str],
    col_types: dict[str, str],
) -> tuple[list[str], list[str], dict[str, str]]:
    """Extract (upstream_tables, ast_dim_cols, ast_agg_map) from a SQLGlot AST."""
    if parsed_ast is None:
        return [], [], {}

    cte_names = {cte.alias.lower() for cte in parsed_ast.find_all(exp.CTE) if cte.alias}
    upstream_tables = list(
        dict.fromkeys(
            tbl.name
            for tbl in parsed_ast.find_all(exp.Table)
            if tbl.name and tbl.name.lower() not in cte_names
        )
    )

    select_node = parsed_ast if isinstance(parsed_ast, exp.Select) else parsed_ast.find(exp.Select)
    if select_node is None:
        return upstream_tables, [], {}

    grain_set = set(grain)
    ast_dims: list[str] = []
    ast_aggs: dict[str, str] = {}

    for expr in select_node.expressions:
        if isinstance(expr, exp.Star):
            continue
        if isinstance(expr, exp.Alias):
            out_name = (expr.alias or "").strip()
            inner = expr.this
        elif isinstance(expr, exp.Column):
            out_name = (expr.name or "").strip()
            inner = expr
        else:
            out_name = (expr.alias_or_name or "").strip()
            inner = expr

        if not out_name:
            continue

        if out_name in grain_set:
            if out_name not in ast_dims:
                ast_dims.append(out_name)
            continue

        is_computed_measure = (
            isinstance(inner, (exp.AggFunc, exp.Window, exp.Div, exp.Mul, exp.Add, exp.Sub))
            or inner.find(exp.AggFunc) is not None
            or inner.find(exp.Window) is not None
            or inner.find(exp.Div) is not None
        )
        if is_computed_measure:
            ast_aggs[out_name] = _infer_measure_agg_from_expr(inner, out_name)
        else:
            dtype = (col_types.get(out_name) or "").lower()
            if any(tok in dtype for tok in ("int", "double", "float", "numeric", "decimal")):
                ast_aggs[out_name] = _infer_measure_agg_from_expr(inner, out_name)
            elif out_name not in ast_dims:
                ast_dims.append(out_name)

    return upstream_tables, ast_dims, ast_aggs


def _strip_adhoc_where_predicates(select_node: exp.Select) -> None:
    """Remove single-tenant literal filters (tenant_id = 1) and hardcoded BETWEEN date windows from a Gold Mart."""
    where_node = select_node.args.get("where")
    if where_node is None or where_node.this is None:
        return

    def _split_and(node: exp.Expression) -> list[exp.Expression]:
        if isinstance(node, exp.And):
            return _split_and(node.this) + _split_and(node.expression)
        return [node]

    def _is_adhoc_predicate(pred: exp.Expression) -> bool:
        if isinstance(pred, exp.EQ):
            cols = [c.name.lower() for c in pred.find_all(exp.Column)]
            if cols == ["tenant_id"] and pred.find(exp.Literal) is not None:
                return True
        if isinstance(pred, exp.Between):
            cols = [c.name.lower() for c in pred.find_all(exp.Column)]
            if any("date" in c or "month" in c or "time" in c for c in cols):
                return True
        return False

    kept = [p for p in _split_and(where_node.this) if not _is_adhoc_predicate(p)]
    if not kept:
        select_node.set("where", None)
    else:
        combined = kept[0]
        for nxt in kept[1:]:
            combined = exp.and_(combined, nxt)
        where_node.set("this", combined)


def _ensure_tenant_id_projected(select_node: exp.Select, grain: list[str]) -> None:
    """Ensure multi-tenant Gold Marts project and group by tenant_id when tenant_id is part of the grain."""
    if "tenant_id" not in {g.lower() for g in grain}:
        return
    projected_names = {
        (e.alias_or_name or "").strip().lower()
        for e in select_node.expressions
        if not isinstance(e, exp.Star)
    }
    if "tenant_id" not in projected_names:
        select_node.set("expressions", [exp.column("tenant_id"), *select_node.expressions])
        group_node = select_node.args.get("group")
        if group_node is not None and group_node.expressions:
            group_names = {
                (g.alias_or_name or "").strip().lower()
                for g in group_node.expressions
                if isinstance(g, exp.Column)
            }
            if "tenant_id" not in group_names:
                # If GROUP BY uses positional integers (e.g. GROUP BY 1), shift them by +1
                new_group_exprs: list[exp.Expression] = [exp.column("tenant_id")]
                for g in group_node.expressions:
                    if isinstance(g, exp.Literal) and g.is_int:
                        new_group_exprs.append(exp.Literal.number(int(g.this) + 1))
                    else:
                        new_group_exprs.append(g)
                group_node.set("expressions", new_group_exprs)


def build_dbt_and_lightdash_bundle(
    *,
    query_spec: QuerySpec,
    model_name: str,
    grain: list[str],
    business_owner: str = "analytics-engineering@company.com",
    column_types: dict[str, str] | None = None,
    freshness_sla: str = "24h",
    schema_name: str = "gold",
    tenant_policy: str = "server_session_tenant_id",
    lightdash_status: LightdashStatus = "STAGING_LOCAL_ONLY",
) -> DbtAndLightdashBundle:
    """Synthesize minimal dbt SQL, enforced schema.yml, separate Lightdash YAML, and BI Asset Manifest."""
    safe_model = _sanitize_model_name(model_name)
    col_types = {k: v for k, v in (column_types or {}).items()}

    # 1. Parse SQL via SQLGlot AST, strip outer LIMIT and ORDER BY (preserving Window OVER (ORDER BY ...)),
    #    and extract upstream tables + output columns even when query_spec uses raw_sql_override.
    raw_sql = query_spec.compile_sql()
    cleaned_raw = raw_sql.strip().rstrip(";")
    sql_dialect = (
        query_spec.dialect
        if query_spec.dialect in ("postgres", "bigquery")
        else "duckdb"
    )
    parsed_ast: exp.Expression | None = None
    try:
        parsed_ast = sqlglot.parse_one(cleaned_raw, read=sql_dialect)
        if isinstance(parsed_ast, (exp.Select, exp.Union)):
            parsed_ast.set("limit", None)
            parsed_ast.set("order", None)
        if sql_dialect == "bigquery" and isinstance(parsed_ast, exp.Select):
            _strip_adhoc_where_predicates(parsed_ast)
            _ensure_tenant_id_projected(parsed_ast, grain)
        unbounded_sql = parsed_ast.sql(dialect=sql_dialect, pretty=True)
    except Exception:
        unbounded_sql = re.sub(r"\s+LIMIT\s+\d+\s*$", "", cleaned_raw, flags=re.IGNORECASE)

    ast_tables, ast_dims, ast_aggs = _extract_ast_tables_and_columns(parsed_ast, grain, col_types)

    upstream_relations = list(
        dict.fromkeys(
            [s.relation for s in query_spec.data_sources if s.relation]
            + [j.right_relation for j in query_spec.joins if j.right_relation]
            + ast_tables
        )
    )

    dbt_body = unbounded_sql
    for rel in upstream_relations:
        # Only replace table references in FROM/JOIN clauses so qualified column prefixes like
        # `"sales_orders"."id"` are preserved cleanly as valid SQL.
        dbt_body = re.sub(
            rf'(\b(?:FROM|JOIN)\s+)(?:`[^`]*\.?{re.escape(rel)}`|"{re.escape(rel)}"|\b(?:[a-zA-Z0-9_-]+\.)*{re.escape(rel)}\b)',
            rf"\1{{{{ ref('{rel}') }}}}",
            dbt_body,
            flags=re.IGNORECASE,
        )

    dbt_sql = (
        f"-- Governed dbt Gold Mart synthesized from {query_spec.spec_id} (spec_hash={query_spec.compute_spec_hash()[:12]})\n"
        f"{{{{ config(materialized='table') }}}}\n\n"
        f"{dbt_body}\n"
    )

    # 2. Collect output columns (dimensions + measures) from both structured QuerySpec and SQL AST
    dim_cols = list(dict.fromkeys(list(query_spec.projection) + list(grain) + ast_dims))
    agg_map: dict[str, str] = {}
    for agg in query_spec.aggregations:
        alias = agg.alias or f"{agg.func.lower()}_{agg.field.split('.')[-1]}"
        agg_map[alias] = agg.func
    for col, func in ast_aggs.items():
        if col not in agg_map and col not in dim_cols:
            agg_map[col] = func
    # Include any extra columns present in preview column_types that weren't captured above
    for col, dtype in col_types.items():
        if col not in dim_cols and col not in agg_map:
            low_t = (dtype or "").lower()
            if any(tok in low_t for tok in ("int", "double", "float", "numeric", "decimal")):
                agg_map[col] = "SUM"
            else:
                dim_cols.append(col)
    measure_cols = list(agg_map.keys())
    all_cols = list(dict.fromkeys(dim_cols + measure_cols))

    # 3. Enforced dbt Data Contract (schema.yml) — dialect-native types for BigQuery vs DuckDB/Postgres
    default_num_type = "FLOAT64" if sql_dialect == "bigquery" else "double"
    default_str_type = "STRING" if sql_dialect == "bigquery" else "varchar"
    schema_columns = []
    for col in all_cols:
        if col in col_types:
            dtype = col_types[col]
        elif sql_dialect == "bigquery" and (col.lower() == "tenant_id" or col.lower().endswith("_id")):
            dtype = "INT64"
        else:
            dtype = default_num_type if col in agg_map else default_str_type
        col_entry: dict[str, object] = {
            "name": col,
            "data_type": dtype,
            "constraints": [{"type": "not_null"}] if col in grain else [],
            "tests": ["not_null"] if col in grain else [],
        }
        schema_columns.append(col_entry)

    model_tests: list[object] = []
    if len(grain) == 1:
        for c in schema_columns:
            if c["name"] == grain[0]:
                c["tests"] = ["not_null", "unique"]
    elif len(grain) > 1:
        model_tests.append(
            {
                "dbt_utils.unique_combination_of_columns": {
                    "combination_of_columns": list(grain),
                }
            }
        )

    schema_doc = {
        "version": 2,
        "models": [
            {
                "name": safe_model,
                "description": f"Governed mart for: {query_spec.question or safe_model}",
                "config": {"contract": {"enforced": True}},
                "meta": {
                    "owner": business_owner,
                    "sla_freshness": freshness_sla,
                    "spec_id": query_spec.spec_id,
                    "spec_hash": query_spec.compute_spec_hash(),
                },
                "tests": model_tests,
                "columns": schema_columns,
            }
        ],
    }
    schema_yaml = yaml.safe_dump(schema_doc, sort_keys=False, allow_unicode=True)

    # 4. Separate dbt-native Lightdash semantic YAML (meta.dimension / meta.metrics, never MetricFlow syntax)
    ld_columns = []
    for col in all_cols:
        dtype = col_types.get(col, "double" if col in agg_map else "varchar")
        if col in agg_map:
            ld_type = _lightdash_metric_type(agg_map[col])
            ld_columns.append(
                {
                    "name": col,
                    "meta": {
                        "dimension": {"type": "number", "hidden": True},
                        "metrics": {
                            f"{col}_metric": {
                                "type": ld_type,
                                "label": col.replace("_", " ").title(),
                                "description": f"Canonical {ld_type} metric for {col}",
                            }
                        },
                    },
                }
            )
        else:
            ld_columns.append(
                {
                    "name": col,
                    "meta": {
                        "dimension": {
                            "type": _lightdash_dim_type(col, dtype),
                            "label": col.replace("_", " ").title(),
                        }
                    },
                }
            )

    lightdash_doc = {
        "version": 2,
        "models": [
            {
                "name": safe_model,
                "meta": {
                    "label": safe_model.replace("_", " ").title(),
                    "group_label": "AI Analytics Workbench",
                },
                "columns": ld_columns,
            }
        ],
    }
    lightdash_yaml = yaml.safe_dump(lightdash_doc, sort_keys=False, allow_unicode=True)

    asset_id = f"asset_{query_spec.compute_spec_hash()[:8]}"
    contract = AnalyticsAssetContract(
        asset_id=asset_id,
        asset_version=query_spec.version,
        model_name=safe_model,
        business_owner=business_owner,
        query_spec=query_spec,
        metric_expression=", ".join(f"{fn}({c})" for c, fn in agg_map.items()),
        grain=list(grain),
        freshness_sla=freshness_sla,
        lightdash_explore=safe_model,
        certification_status="PROPOSED_ASSET",
    )
    manifest = BIAssetManifest(
        asset_id=asset_id,
        asset_version=query_spec.version,
        environment="staging",
        model_name=safe_model,
        warehouse_relation=f"{schema_name}.{safe_model}",
        grain=list(grain),
        dimensions=dim_cols,
        measures=measure_cols,
        upstream_models=upstream_relations,
        lightdash_explore=safe_model,
        lightdash_status=lightdash_status,
        certification_status="PROPOSED_ASSET",
        owner=business_owner,
        tenant_policy=tenant_policy,
    )
    return DbtAndLightdashBundle(
        contract=contract,
        dbt_sql=dbt_sql,
        schema_yaml=schema_yaml,
        lightdash_yaml=lightdash_yaml,
        bi_asset_manifest=manifest,
    )
