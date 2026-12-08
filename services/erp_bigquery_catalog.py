"""Certified ERP BigQuery Gold Catalog & SQLGlot AST Security Gate (Stage 4)."""

from __future__ import annotations

from typing import Any

import sqlglot
from sqlglot import exp

DEFAULT_BQ_PROJECT = "yubon-erp"
DEFAULT_BQ_LOCATION = "asia-southeast1"

# 5 tenant-scoped business marts (MUST enforce tenant_id = <requested_tenant_id>)
TENANT_SCOPED_GOLD_TABLES: dict[str, dict[str, Any]] = {
    "erp_gold.mart_executive_monthly_pl": {
        "fqn": "`yubon-erp.erp_gold.mart_executive_monthly_pl`",
        "alias": "monthly_pl",
        "description": "Monthly P&L and cashflow breakdown by account, department, and project.",
        "grain": ["tenant_id", "pl_row_key"],
        "columns": [
            "tenant_id",
            "pl_row_key",
            "year_month",
            "month_start_date",
            "account_id",
            "account_number",
            "account_name",
            "account_type",
            "pl_section",
            "cash_flow_category",
            "department_name",
            "project_name",
            "entry_line_count",
            "debit_amount",
            "credit_amount",
            "signed_pl_amount",
        ],
    },
    "erp_gold.mart_sales_customer_performance": {
        "fqn": "`yubon-erp.erp_gold.mart_sales_customer_performance`",
        "alias": "sales_performance",
        "description": "Order-level sales performance by customer, department, project, and credit memo flags.",
        "grain": ["tenant_id", "sales_order_id"],
        "columns": [
            "tenant_id",
            "sales_order_id",
            "order_number",
            "order_date",
            "year_month",
            "month_start_date",
            "order_status",
            "order_source",
            "is_completed",
            "is_credit_memo",
            "customer_id",
            "customer_name",
            "customer_category",
            "customer_city",
            "department_name",
            "project_name",
            "gross_sales_amount",
            "credit_memo_amount",
            "net_sales_amount",
        ],
    },
    "erp_gold.mart_procurement_supplier_spend": {
        "fqn": "`yubon-erp.erp_gold.mart_procurement_supplier_spend`",
        "alias": "procurement_spend",
        "description": "Monthly procurement PO and receipt spend in TWD by supplier and category.",
        "grain": ["tenant_id", "year_month", "supplier_id"],
        "columns": [
            "tenant_id",
            "year_month",
            "month_start_date",
            "supplier_id",
            "supplier_code",
            "supplier_name",
            "supplier_category",
            "supplier_city",
            "po_count",
            "po_amount_twd",
            "receipt_count",
            "receipt_amount_twd",
        ],
    },
    "erp_gold.fct_invoices": {
        "fqn": "`yubon-erp.erp_gold.fct_invoices`",
        "alias": "invoices",
        "description": "Invoice billing, paid amounts, and outstanding AR balances.",
        "grain": ["tenant_id", "invoice_id"],
        "columns": [
            "tenant_id",
            "invoice_id",
            "invoice_number",
            "invoice_date",
            "invoice_status",
            "total_amount",
            "paid_amount",
            "outstanding_amount",
            "module_active_since",
        ],
    },
    "erp_gold.mart_customer_rfm": {
        "fqn": "`yubon-erp.erp_gold.mart_customer_rfm`",
        "alias": "customer_rfm",
        "description": "Pre-materialized customer RFM segmentation (recency, frequency, monetary net sales).",
        "grain": ["tenant_id", "customer_id"],
        "columns": [
            "tenant_id",
            "customer_id",
            "customer_code",
            "customer_name",
            "customer_category",
            "customer_city",
            "as_of_date",
            "last_order_date",
            "recency_days",
            "order_frequency",
            "credit_memo_count",
            "gross_sales_total",
            "credit_memo_total",
            "monetary_net_sales",
            "r_score",
            "f_score",
            "m_score",
            "rfm_segment",
        ],
    },
}

# 2 platform-level DataOps observability metadata tables (read-only, no tenant_id column)
PLATFORM_METADATA_TABLES: dict[str, dict[str, Any]] = {
    "erp_gold.mart_data_freshness": {
        "fqn": "`yubon-erp.erp_gold.mart_data_freshness`",
        "alias": "data_freshness",
        "description": "Pipeline freshness and Bronze vs. Source row-count reconciliation status.",
        "grain": ["table_name"],
        "columns": [
            "table_name",
            "sync_mode",
            "source_row_count",
            "bronze_row_count",
            "row_count_match",
            "sync_status",
            "last_bronze_synced_at",
            "gold_published_at",
        ],
    },
    "erp_elementary.elementary_test_results": {
        "fqn": "`yubon-erp.erp_elementary.elementary_test_results`",
        "alias": "elementary_tests",
        "description": "Automated dbt & Elementary data quality test outcomes and severities.",
        "grain": ["test_name", "detected_at"],
        "columns": [
            "test_name",
            "status",
            "detected_at",
            "table_name",
            "severity",
        ],
    },
}

CERTIFIED_ERP_TABLES: dict[str, dict[str, Any]] = {
    **TENANT_SCOPED_GOLD_TABLES,
    **PLATFORM_METADATA_TABLES,
}

CERTIFIED_ERP_METRICS: dict[str, dict[str, str]] = {
    "net_profit_twd": {
        "table": "erp_gold.mart_executive_monthly_pl",
        "formula": "SUM(signed_pl_amount) WHERE tenant_id = <tenant_id>",
        "description": "Net P&L profit/loss in TWD across selected months, departments, and projects.",
    },
    "net_sales_amount": {
        "table": "erp_gold.mart_sales_customer_performance",
        "formula": "SUM(net_sales_amount) WHERE tenant_id = <tenant_id> AND is_completed = TRUE",
        "description": "Completed net sales revenue after credit memos.",
    },
    "procurement_po_spend_twd": {
        "table": "erp_gold.mart_procurement_supplier_spend",
        "formula": "SUM(po_amount_twd) WHERE tenant_id = <tenant_id>",
        "description": "Total supplier purchase order spend in TWD.",
    },
    "outstanding_ar_amount": {
        "table": "erp_gold.fct_invoices",
        "formula": "SUM(outstanding_amount) WHERE tenant_id = <tenant_id>",
        "description": "Total unpaid/outstanding accounts receivable invoice balance.",
    },
    "customer_rfm_segments": {
        "table": "erp_gold.mart_customer_rfm",
        "formula": "COUNT(DISTINCT customer_id), SUM(monetary_net_sales) GROUP BY rfm_segment WHERE tenant_id = <tenant_id>",
        "description": "Customer distribution and net revenue by RFM segment.",
    },
}

_FORBIDDEN_AST_TYPES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Merge,
    exp.Command,
)

_FORBIDDEN_KEYWORDS = ("truncate", "grant", "revoke", "export data", "execute immediate")


def _normalize_bq_table(table_expr: exp.Table) -> str:
    """Normalize a BigQuery SQLGlot Table expression into 'dataset.table' lowercase."""
    db = (table_expr.db or "").strip("`\" ").lower()
    name = (table_expr.name or "").strip("`\" ").lower()
    # Handle backtick-quoted single identifier containing dots, e.g. `yubon-erp.erp_gold.fct_invoices`
    if not db and "." in name:
        parts = [p.strip("`\" ") for p in name.split(".") if p.strip("`\" ")]
        if len(parts) >= 2:
            return f"{parts[-2]}.{parts[-1]}"
    if db and name:
        return f"{db}.{name}"
    return name


def _has_strict_tenant_predicate(where_expr: exp.Where | None, tenant_id: int) -> tuple[bool, str]:
    """Verify WHERE clause enforces `tenant_id = <tenant_id>` via top-level AND (no OR bypass)."""
    if where_expr is None or where_expr.this is None:
        return False, f"Missing mandatory WHERE tenant_id = {tenant_id} predicate."

    # Decompose top-level AND conjuncts; an OR at top level can bypass tenant isolation!
    conjuncts: list[exp.Expression] = []

    def _collect_and(node: exp.Expression) -> None:
        if isinstance(node, exp.Paren):
            _collect_and(node.this)
        elif isinstance(node, exp.And):
            _collect_and(node.left)
            _collect_and(node.right)
        else:
            conjuncts.append(node)

    _collect_and(where_expr.this)

    for conj in conjuncts:
        if isinstance(conj, exp.EQ):
            left, right = conj.left, conj.right
            col_side = left if isinstance(left, exp.Column) else right if isinstance(right, exp.Column) else None
            lit_side = right if col_side is left else left
            if col_side is not None and col_side.name.lower() == "tenant_id":
                if isinstance(lit_side, exp.Literal) and lit_side.is_number:
                    try:
                        if int(float(lit_side.this)) == int(tenant_id):
                            return True, "Tenant isolation verified."
                    except ValueError:
                        pass
                return False, f"tenant_id filter must equal requested tenant_id={tenant_id}."

    return False, f"Query must include a top-level AND predicate `tenant_id = {tenant_id}` (OR bypasses blocked)."


def validate_erp_bigquery_sql(sql: str, tenant_id: int) -> tuple[bool, str, list[str]]:
    """Validate BigQuery SQL via SQLGlot AST: Read-Only SELECT, 7-table whitelist, tenant_id isolation."""
    raw = (sql or "").strip()
    if not raw:
        return False, "SQL query is empty.", []

    low = raw.lower()
    for kw in _FORBIDDEN_KEYWORDS:
        if kw in low:
            return False, f"Forbidden SQL keyword detected: '{kw}'.", []

    try:
        statements = sqlglot.parse(raw, read="bigquery")
    except Exception as exc:
        return False, f"BigQuery SQLGlot parse error: {exc}", []

    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        return False, f"Exactly 1 read-only SELECT statement is allowed (got {len(statements)}).", []

    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.Union)):
        return False, f"Only read-only SELECT/UNION queries are allowed (got {type(tree).__name__}).", []

    for forbidden in _FORBIDDEN_AST_TYPES:
        if tree.find(forbidden) is not None:
            return False, f"Blocked forbidden SQL operation: {forbidden.__name__}.", []

    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE) if cte.alias_or_name}
    referenced: list[str] = []
    requires_tenant = False

    for tbl in tree.find_all(exp.Table):
        norm = _normalize_bq_table(tbl)
        if not norm or norm in cte_names:
            continue
        if norm not in CERTIFIED_ERP_TABLES:
            return (
                False,
                f"Table '{norm}' is outside the 7 certified ERP BigQuery Gold / Elementary tables.",
                [],
            )
        if norm not in referenced:
            referenced.append(norm)
        if norm in TENANT_SCOPED_GOLD_TABLES:
            requires_tenant = True

    if not referenced:
        return False, "Query must reference at least one certified ERP BigQuery table.", []

    if requires_tenant:
        # Check every SELECT block that directly reads a tenant-scoped table
        selects_reading_tenant_table: list[exp.Select] = []
        for sel in tree.find_all(exp.Select):
            direct_tables = [
                _normalize_bq_table(t)
                for t in sel.find_all(exp.Table)
                if t.find_ancestor(exp.Select) is sel
            ]
            if any(dt in TENANT_SCOPED_GOLD_TABLES for dt in direct_tables):
                selects_reading_tenant_table.append(sel)

        for sel in selects_reading_tenant_table:
            ok_t, msg_t = _has_strict_tenant_predicate(sel.args.get("where"), tenant_id)
            if not ok_t:
                return False, msg_t, referenced

    return True, f"BigQuery AST Gate passed ({len(referenced)} certified table(s), tenant_id={tenant_id}).", referenced


def build_erp_semantic_manifest() -> dict[str, Any]:
    """Return the certified ERP Gold Semantic Layer manifest for LLM grounding."""
    return {
        "project_id": DEFAULT_BQ_PROJECT,
        "location": DEFAULT_BQ_LOCATION,
        "certified_tables": CERTIFIED_ERP_TABLES,
        "certified_metrics": CERTIFIED_ERP_METRICS,
    }
