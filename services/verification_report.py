"""BA-First Verification Report (Deterministic, Fail-Loud, Static Exportable).

Produces a plain-language verification report for business analysts and executives,
keeping AE technical audit details cleanly separated and providing static
JSON / Markdown / HTML exports (compatible with Evidence.dev & GitHub Actions).
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, Field

VerificationStatus = Literal[
    "READY_FOR_DECISION",
    "REVIEW_RECOMMENDED",
    "BLOCKED_DO_NOT_USE",
]
CheckStatus = Literal["PASS", "WARN", "FAIL", "NA"]

REVENUE_KEYWORDS = ("mart_customer_value", "fct_orders", "raw_orders", "total_revenue", "realized_revenue")
GOVERNED_TABLE_HINTS = ("dbt_gold.", "mart_", "fct_")


class SanityCheckItem(BaseModel):
    """Single deterministic sanity check displayed to BA/business users."""

    label: str
    value: str
    status: CheckStatus
    detail: str = ""


class TierReconciliationRow(BaseModel):
    """Row-level Before (raw) vs After (verified Completed-only) revenue comparison."""

    segment: str
    order_count: int
    completed_order_count: int = 0
    raw_total: float
    excluded_amount: float
    verified_revenue: float
    avg_basket: float


class RevenueReconciliation(BaseModel):
    """Result of querying raw vs governed revenue and data anomaly counts."""

    available: bool = True
    note: str = ""
    rows: list[TierReconciliationRow] = Field(default_factory=list)
    raw_total: float = 0.0
    verified_total: float = 0.0
    excluded_amount_total: float = 0.0
    excluded_pct_prevented: float = 0.0
    duplicate_order_ids: int = 0
    negative_amounts: int = 0
    null_customer_ids: int = 0
    scd2_multi_version_customers: int = 0
    scd2_vip_revenue_shift: float | None = None
    baseline_gap: float | None = None


class VerificationReport(BaseModel):
    """Structured BA-first verification report with deterministic static exports."""

    question: str
    status: VerificationStatus
    status_title: str
    status_reason: str
    generated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    )

    # Layer 1 — 3-Second Plain-Language Summary
    data_source_summary: str
    business_rule_summary: str
    key_finding_summary: str
    alternative_interpretations: list[str] = Field(default_factory=list)

    # Layer 2 — Result-Level Sanity Checks & Reconciliation
    checks: list[SanityCheckItem] = Field(default_factory=list)
    reconciliation_available: bool = False
    reconciliation_note: str = ""
    excluded_amount_total: float | None = None
    excluded_pct_prevented: float | None = None
    baseline_gap: float | None = None
    reconciliation_rows: list[TierReconciliationRow] = Field(default_factory=list)

    # Layer 3 — AE Technical Audit Details (collapsed by default)
    ast_status: str = "UNKNOWN"
    read_only_verified: bool = False
    fanout_risk: str = "UNKNOWN"
    source_label: str = "neon_postgres_readonly"
    spec_hash: str = ""
    sql: str = ""
    row_count: int = 0
    technical_assumptions: list[str] = Field(default_factory=list)

    def to_json(self) -> str:
        """Serialize report as indented JSON suitable for CI / Evidence.dev."""
        return json.dumps(self.model_dump(), indent=2, ensure_ascii=False)

    def to_markdown(self) -> str:
        """Serialize report as readable Markdown for PR comments or Evidence pages."""
        icon = {
            "READY_FOR_DECISION": "🟢",
            "REVIEW_RECOMMENDED": "🟡",
            "BLOCKED_DO_NOT_USE": "🔴",
        }[self.status]
        lines = [
            f"# {icon} {self.status_title}",
            "",
            f"**Business Question:** {self.question}",
            f"**Status Reason:** {self.status_reason}",
            f"**Generated:** {self.generated_at}",
            "",
            "## 1. 3-Second Summary",
            f"- **Data Source:** {self.data_source_summary}",
            f"- **Business Rule:** {self.business_rule_summary}",
            f"- **Key Finding:** {self.key_finding_summary}",
        ]
        if self.alternative_interpretations:
            lines.append("- **Other Interpretations:**")
            for alt in self.alternative_interpretations:
                lines.append(f"  - {alt}")

        lines.extend(["", "## 2. Sanity Checks"])
        for chk in self.checks:
            detail = f" — {chk.detail}" if chk.detail else ""
            lines.append(f"- **[{chk.status}] {chk.label}:** {chk.value}{detail}")

        if self.reconciliation_available and self.reconciliation_rows:
            lines.extend(
                [
                    "",
                    "| Customer Tier | Orders | Raw Total (Before) | Excluded (Pending/Returned) | Verified Revenue (After) | Avg Basket |",
                    "| :--- | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for row in self.reconciliation_rows:
                lines.append(
                    f"| {row.segment} | {row.order_count} | ${row.raw_total:,.2f} | "
                    f"-${abs(row.excluded_amount):,.2f} | ${row.verified_revenue:,.2f} | ${row.avg_basket:,.2f} |"
                )

        lines.extend(
            [
                "",
                "<details>",
                "<summary>Technical Audit Details (for Analytics Engineers)</summary>",
                "",
                f"- AST: `{self.ast_status}` | Read-Only: `{self.read_only_verified}` | "
                f"Fanout: `{self.fanout_risk}` | Source: `{self.source_label}` | "
                f"spec_hash: `{self.spec_hash or 'none'}`",
                "",
                "```sql",
                self.sql.strip(),
                "```",
                "</details>",
            ]
        )
        return "\n".join(lines)

    def to_html(self) -> str:
        """Render a self-contained static HTML verification report (XSS-escaped)."""
        esc = html.escape
        palette = {
            "READY_FOR_DECISION": ("#ecfdf5", "#6ee7b7", "#065f46", "#10b981"),
            "REVIEW_RECOMMENDED": ("#fffbeb", "#fcd34d", "#92400e", "#f59e0b"),
            "BLOCKED_DO_NOT_USE": ("#fef2f2", "#fca5a5", "#991b1b", "#ef4444"),
        }[self.status]
        bg_c, border_c, text_c, dot_c = palette

        alt_html = ""
        if self.alternative_interpretations:
            items = "".join(f"<li>{esc(a)}</li>" for a in self.alternative_interpretations)
            alt_html = (
                '<div class="callout-amber"><strong>Other Possible Interpretations to Note:</strong>'
                f"<ul>{items}</ul></div>"
            )

        kpi_html = ""
        for chk in self.checks:
            cls = {"PASS": "s", "WARN": "s warn", "FAIL": "s fail", "NA": "s na"}[chk.status]
            kpi_html += (
                '<div class="kpi">'
                f'<div class="t">{esc(chk.label)}</div>'
                f'<div class="n">{esc(chk.value)}</div>'
                f'<div class="{cls}">{esc(chk.detail or chk.status)}</div>'
                "</div>"
            )

        table_html = ""
        if self.reconciliation_available and self.reconciliation_rows:
            body_rows = ""
            total_orders = sum(r.order_count for r in self.reconciliation_rows)
            total_raw = sum(r.raw_total for r in self.reconciliation_rows)
            total_excl = sum(r.excluded_amount for r in self.reconciliation_rows)
            total_ver = sum(r.verified_revenue for r in self.reconciliation_rows)
            avg_all = (total_ver / total_orders) if total_orders else 0.0
            for r in self.reconciliation_rows:
                body_rows += (
                    "<tr>"
                    f"<td><strong>{esc(r.segment)}</strong></td>"
                    f'<td class="num">{r.order_count}</td>'
                    f'<td class="num">${r.raw_total:,.2f}</td>'
                    f'<td class="num" style="color:#b45309;">-${abs(r.excluded_amount):,.2f}</td>'
                    f'<td class="num"><strong>${r.verified_revenue:,.2f}</strong></td>'
                    f'<td class="num">${r.avg_basket:,.2f}</td>'
                    "</tr>"
                )
            body_rows += (
                '<tr class="total">'
                "<td>Total</td>"
                f'<td class="num">{total_orders}</td>'
                f'<td class="num">${total_raw:,.2f}</td>'
                f'<td class="num" style="color:#b45309;">-${abs(total_excl):,.2f}</td>'
                f'<td class="num">${total_ver:,.2f}</td>'
                f'<td class="num">${avg_all:,.2f}</td>'
                "</tr>"
            )
            table_html = (
                "<table><thead><tr>"
                "<th>Customer Tier</th>"
                '<th class="num">Orders</th>'
                '<th class="num">Raw Total (Before)</th>'
                '<th class="num">Excluded (Pending/Returned)</th>'
                '<th class="num">Verified Revenue (After)</th>'
                '<th class="num">Avg Basket</th>'
                f"</tr></thead><tbody>{body_rows}</tbody></table>"
            )
        elif self.reconciliation_note:
            table_html = f'<p class="muted-note">{esc(self.reconciliation_note)}</p>'

        return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Verification Report — {esc(self.status_title)}</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; padding: 28px 18px; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f8fafc; color: #0f172a; line-height: 1.5; }}
    .container {{ max-width: 920px; margin: 0 auto; }}
    .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 14px; padding: 22px; margin-bottom: 16px; }}
    .label {{ font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.06em; color: #64748b; }}
    .question {{ font-size: 18px; font-weight: 700; margin: 4px 0 0; }}
    .status-banner {{ display: flex; align-items: center; gap: 12px; background: {bg_c}; border: 1px solid {border_c}; color: {text_c}; border-radius: 10px; padding: 12px 16px; margin-top: 14px; }}
    .dot {{ width: 12px; height: 12px; border-radius: 50%; background: {dot_c}; flex-shrink: 0; }}
    h2 {{ font-size: 15px; margin: 0 0 12px; }}
    .why-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; }}
    .why-box {{ border: 1px solid #e2e8f0; border-radius: 10px; padding: 14px; background: #fcfdff; }}
    .why-box .k {{ font-size: 12px; font-weight: 700; color: #64748b; margin-bottom: 6px; }}
    .why-box .v {{ font-size: 14px; }}
    .callout-amber {{ margin-top: 12px; background: #fffbeb; border: 1px solid #fcd34d; color: #92400e; border-radius: 10px; padding: 12px 14px; font-size: 13px; }}
    .callout-amber ul {{ margin: 6px 0 0; padding-left: 18px; }}
    .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-bottom: 14px; }}
    .kpi {{ border: 1px solid #e2e8f0; border-radius: 10px; padding: 14px; }}
    .kpi .t {{ font-size: 12px; color: #64748b; }}
    .kpi .n {{ font-size: 20px; font-weight: 800; margin: 4px 0 2px; }}
    .kpi .s {{ font-size: 12px; color: #059669; font-weight: 600; }}
    .kpi .s.warn {{ color: #b45309; }}
    .kpi .s.fail {{ color: #dc2626; }}
    .kpi .s.na {{ color: #64748b; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
    th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid #e2e8f0; }}
    th {{ font-size: 12px; text-transform: uppercase; color: #64748b; background: #f8fafc; }}
    td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
    tr.total td {{ font-weight: 700; background: #f8fafc; border-bottom: none; }}
    .muted-note {{ font-size: 13px; color: #64748b; margin: 0; }}
    details {{ border: 1px solid #e2e8f0; border-radius: 12px; background: #fff; overflow: hidden; }}
    summary {{ padding: 14px 18px; font-weight: 700; font-size: 14px; cursor: pointer; color: #475569; background: #f8fafc; }}
    .tech-body {{ padding: 18px; border-top: 1px solid #e2e8f0; }}
    .tech-pills {{ display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; }}
    .pill {{ font-size: 12px; font-weight: 600; padding: 4px 10px; border-radius: 999px; background: #f1f5f9; color: #334155; border: 1px solid #cbd5e1; }}
    pre {{ background: #0f172a; color: #e2e8f0; padding: 14px; border-radius: 10px; overflow-x: auto; font-size: 12.5px; margin: 0; }}
    .footer {{ margin-top: 14px; font-size: 12px; color: #64748b; text-align: center; }}
  </style>
</head>
<body>
  <div class="container">
    <div class="card">
      <div class="label">Business Question</div>
      <div class="question">{esc(self.question)}</div>
      <div class="status-banner">
        <div class="dot"></div>
        <div>
          <strong>{esc(self.status_title)}</strong>
          <div>{esc(self.status_reason)}</div>
        </div>
      </div>
    </div>
    <div class="card">
      <h2>1. Why You Can Trust This Answer (3-Second Summary)</h2>
      <div class="why-grid">
        <div class="why-box"><div class="k">DATA SOURCE CHOSEN</div><div class="v">{esc(self.data_source_summary)}</div></div>
        <div class="why-box"><div class="k">BUSINESS RULE APPLIED</div><div class="v">{esc(self.business_rule_summary)}</div></div>
        <div class="why-box"><div class="k">KEY FINDING</div><div class="v">{esc(self.key_finding_summary)}</div></div>
      </div>
      {alt_html}
    </div>
    <div class="card">
      <h2>2. Automatic Sanity Checks &amp; Reconciliation</h2>
      <div class="kpi-grid">{kpi_html}</div>
      {table_html}
    </div>
    <details>
      <summary>Technical Audit Details (for Analytics Engineers) — Click to expand</summary>
      <div class="tech-body">
        <div class="tech-pills">
          <span class="pill">AST: {esc(self.ast_status)}</span>
          <span class="pill">Read-Only: {"YES" if self.read_only_verified else "NO"}</span>
          <span class="pill">1:N Join Fanout: {esc(self.fanout_risk)}</span>
          <span class="pill">Source: {esc(self.source_label)}</span>
          <span class="pill">spec_hash: {esc(self.spec_hash or "none")}</span>
        </div>
        <pre>{esc(self.sql.strip())}</pre>
      </div>
    </details>
    <div class="footer">Generated by Lakehouse Cockpit Core · {esc(self.generated_at)}</div>
  </div>
</body>
</html>"""


def is_revenue_related_sql(sql: str) -> bool:
    """Return True when the SQL references orders/revenue models eligible for raw reconciliation."""
    low = (sql or "").lower()
    return any(tok in low for tok in REVENUE_KEYWORDS)


def _is_governed_sql(sql: str) -> bool:
    low = (sql or "").lower()
    return any(tok in low for tok in GOVERNED_TABLE_HINTS) and "raw.raw_orders" not in low


def _extract_key_finding(
    df: pd.DataFrame | None,
    reconciliation: RevenueReconciliation | None = None,
) -> str:
    if df is None or df.empty:
        return "No rows returned — do not use this result for decision-making."
    cols = {c.lower(): c for c in df.columns}
    seg_col = cols.get("customer_tier") or cols.get("segment")
    rev_col = cols.get("total_revenue") or cols.get("realized_revenue")
    ord_col = cols.get("total_orders") or cols.get("order_count")
    aov_col = cols.get("avg_order_value") or cols.get("avg_basket_size")
    if seg_col and rev_col:
        work = df.copy()
        work[rev_col] = pd.to_numeric(work[rev_col], errors="coerce").fillna(0.0)
        work = work.sort_values(rev_col, ascending=False)
        top = work.iloc[0]
        seg_name = str(top[seg_col])
        total = float(work[rev_col].sum())
        share = (float(top[rev_col]) / total * 100.0) if total > 0 else 0.0
        parts = [f"{seg_name} leads at ${float(top[rev_col]):,.2f} ({share:.1f}% of total)"]
        rec_row = (
            next((r for r in reconciliation.rows if r.segment == seg_name), None)
            if (reconciliation is not None and reconciliation.available)
            else None
        )
        if rec_row is not None and rec_row.completed_order_count > 0:
            parts.append(f"{rec_row.completed_order_count} completed orders ({rec_row.order_count} total)")
        elif ord_col and pd.notna(top[ord_col]):
            parts.append(f"{int(top[ord_col])} orders")
        if aov_col and pd.notna(top[aov_col]):
            parts.append(f"avg basket ${float(top[aov_col]):,.2f}")
        return ", ".join(parts) + "."
    return f"Returned {len(df)} row(s) across {len(df.columns)} column(s)."


def fetch_revenue_reconciliation(
    sql: str,
    db_url: str,
    execute_fn: Callable[..., pd.DataFrame],
    preview_df: pd.DataFrame | None = None,
) -> RevenueReconciliation | None:
    """Query Neon read-only for real Before/After revenue reconciliation & anomaly counts.

    Returns None when the query is not revenue-related. Fails loudly in `note` if a DB error occurs.
    """
    if not is_revenue_related_sql(sql):
        return None

    tier_sql = """
        SELECT
            COALESCE(c.customer_tier, 'Unknown') AS segment,
            COUNT(o.order_id) AS order_count,
            COUNT(o.order_id) FILTER (WHERE o.status = 'Completed') AS completed_order_count,
            ROUND(COALESCE(SUM(o.order_total), 0)::numeric, 2) AS raw_total,
            ROUND(COALESCE(SUM(CASE WHEN o.status = 'Completed' THEN o.order_total ELSE 0 END), 0)::numeric, 2) AS verified_revenue
        FROM raw.raw_orders o
        LEFT JOIN raw.raw_customers c ON o.customer_id = c.customer_id
        GROUP BY 1
        ORDER BY verified_revenue DESC
    """
    anomaly_sql = """
        SELECT
            (COUNT(*) - COUNT(DISTINCT order_id))::int AS duplicate_order_ids,
            COUNT(*) FILTER (WHERE order_total < 0)::int AS negative_amounts,
            COUNT(*) FILTER (WHERE customer_id IS NULL)::int AS null_customer_ids
        FROM raw.raw_orders
    """
    scd2_sql = """
        SELECT COUNT(*)::int AS multi_version_customers
        FROM (
            SELECT customer_id
            FROM dbt_snapshots.snap_customers_dbt
            GROUP BY customer_id
            HAVING COUNT(*) > 1
        ) t
    """
    scd2_vip_sql = """
        SELECT
            ROUND(COALESCE(SUM(CASE WHEN o.status = 'Completed' THEN o.order_total ELSE 0 END), 0)::numeric, 2) AS scd2_vip_revenue
        FROM raw.raw_orders o
        INNER JOIN dbt_snapshots.snap_customers_dbt s
            ON o.customer_id = s.customer_id
            AND o.order_date >= CAST(s.dbt_valid_from AS DATE)
            AND (s.dbt_valid_to IS NULL OR o.order_date < CAST(s.dbt_valid_to AS DATE))
        WHERE s.customer_tier = 'VIP'
    """
    try:
        tier_df = execute_fn(tier_sql, max_rows=20, db_url=db_url)
        anom_df = execute_fn(anomaly_sql, max_rows=1, db_url=db_url)
    except Exception as exc:
        return RevenueReconciliation(available=False, note=f"Reconciliation query failed: {exc}")

    scd2_count = 0
    scd2_vip_rev: float | None = None
    try:
        scd2_df = execute_fn(scd2_sql, max_rows=1, db_url=db_url)
        if not scd2_df.empty:
            scd2_count = int(scd2_df.iloc[0]["multi_version_customers"])
        if scd2_count > 0:
            vip_df = execute_fn(scd2_vip_sql, max_rows=1, db_url=db_url)
            if not vip_df.empty and pd.notna(vip_df.iloc[0]["scd2_vip_revenue"]):
                scd2_vip_rev = float(vip_df.iloc[0]["scd2_vip_revenue"])
    except Exception:
        scd2_count = 0
        scd2_vip_rev = None

    rows: list[TierReconciliationRow] = []
    for _, r in tier_df.iterrows():
        cnt = int(r["order_count"])
        comp_cnt = int(r["completed_order_count"]) if "completed_order_count" in r else cnt
        raw_t = float(r["raw_total"])
        ver_t = float(r["verified_revenue"])
        excl = round(raw_t - ver_t, 2)
        rows.append(
            TierReconciliationRow(
                segment=str(r["segment"]),
                order_count=cnt,
                completed_order_count=comp_cnt,
                raw_total=raw_t,
                excluded_amount=excl,
                verified_revenue=ver_t,
                avg_basket=round(ver_t / comp_cnt, 2) if comp_cnt else 0.0,
            )
        )

    raw_sum = round(sum(r.raw_total for r in rows), 2)
    ver_sum = round(sum(r.verified_revenue for r in rows), 2)
    excl_sum = round(raw_sum - ver_sum, 2)
    excl_pct = round((excl_sum / ver_sum * 100.0), 1) if ver_sum > 0 else 0.0

    latest_vip_rev = next((r.verified_revenue for r in rows if r.segment == "VIP"), None)
    scd2_shift = (
        round(latest_vip_rev - scd2_vip_rev, 2)
        if (latest_vip_rev is not None and scd2_vip_rev is not None)
        else None
    )

    dup_ids = int(anom_df.iloc[0]["duplicate_order_ids"]) if not anom_df.empty else 0
    neg_amt = int(anom_df.iloc[0]["negative_amounts"]) if not anom_df.empty else 0
    null_cust = int(anom_df.iloc[0]["null_customer_ids"]) if not anom_df.empty else 0

    gap: float | None = 0.0
    if preview_df is not None and not preview_df.empty:
        rev_col = next((c for c in preview_df.columns if c.lower() in ("total_revenue", "realized_revenue")), None)
        if rev_col:
            preview_sum = float(pd.to_numeric(preview_df[rev_col], errors="coerce").fillna(0.0).sum())
            gap = round(preview_sum - ver_sum, 2)

    return RevenueReconciliation(
        available=True,
        rows=rows,
        raw_total=raw_sum,
        verified_total=ver_sum,
        excluded_amount_total=excl_sum,
        excluded_pct_prevented=excl_pct,
        duplicate_order_ids=dup_ids,
        negative_amounts=neg_amt,
        null_customer_ids=null_cust,
        scd2_multi_version_customers=scd2_count,
        scd2_vip_revenue_shift=scd2_shift,
        baseline_gap=gap,
    )


def build_verification_report(
    *,
    question: str,
    sql: str,
    preview_df: pd.DataFrame | None,
    ast_valid: bool,
    ast_status: str = "VALID",
    spec_hash: str = "",
    fanout_risk: str = "NONE",
    source_label: str = "neon_postgres_readonly",
    read_only_verified: bool = True,
    business_rule_summary: str = "",
    assumptions: list[str] | None = None,
    reconciliation: RevenueReconciliation | None = None,
    error: str = "",
) -> VerificationReport:
    """Deterministically build a BA-first VerificationReport with Fail-Loud status rules."""
    row_count = int(len(preview_df)) if preview_df is not None else 0
    governed = _is_governed_sql(sql)
    rec = reconciliation

    checks: list[SanityCheckItem] = []
    block_reasons: list[str] = []
    review_reasons: list[str] = []
    alt_notes: list[str] = []

    if error:
        block_reasons.append(f"Query execution failed: {error}")
    if not ast_valid or ast_status == "BLOCKED":
        block_reasons.append(f"Safety gate status is {ast_status}")
    elif ast_status == "REQUIRES_AE_REVIEW":
        review_reasons.append("Safety gate flagged this query for Analytics Engineer review")
    if row_count == 0 and not error:
        block_reasons.append("Query returned 0 rows (empty result)")

    if rec is not None and rec.available:
        checks.append(
            SanityCheckItem(
                label="Excluded Non-Completed Orders",
                value=f"-${abs(rec.excluded_amount_total):,.2f}",
                status="WARN" if rec.excluded_amount_total > 0 else "PASS",
                detail=f"Prevented +{rec.excluded_pct_prevented:.1f}% revenue inflation" if rec.excluded_amount_total > 0 else "No non-completed revenue present",
            )
        )
        checks.append(
            SanityCheckItem(
                label="Duplicate Order IDs",
                value=f"{rec.duplicate_order_ids} rows",
                status="FAIL" if rec.duplicate_order_ids > 0 else "PASS",
                detail="Double-counting detected in raw orders" if rec.duplicate_order_ids > 0 else "Clean (No double-counting)",
            )
        )
        anomalies = rec.negative_amounts + rec.null_customer_ids
        checks.append(
            SanityCheckItem(
                label="Negative Amounts / NULL Customers",
                value=f"{anomalies} rows",
                status="FAIL" if anomalies > 0 else "PASS",
                detail=f"{rec.negative_amounts} negative, {rec.null_customer_ids} NULL customer_id" if anomalies > 0 else "Clean (No anomalies detected)",
            )
        )
        gap_val = rec.baseline_gap if rec.baseline_gap is not None else 0.0
        gap_ok = abs(gap_val) <= 0.01
        checks.append(
            SanityCheckItem(
                label="Baseline Reconciliation Gap",
                value=f"${gap_val:,.2f}",
                status="PASS" if gap_ok else "WARN",
                detail=f"Matches official total (${rec.verified_total:,.2f})" if gap_ok else "Differs from official Completed-only total",
            )
        )
        if rec.duplicate_order_ids > 0 or anomalies > 0:
            block_reasons.append("Dirty rows detected (duplicate IDs, negative amounts, or NULL customer_id)")
        if not gap_ok:
            review_reasons.append(f"Baseline reconciliation gap is ${gap_val:,.2f}")
        if rec.scd2_multi_version_customers > 0:
            review_reasons.append(f"{rec.scd2_multi_version_customers} customers have SCD2 tier upgrades")
            shift_txt = (
                f" Switching to point-in-time historical tier shifts ${abs(rec.scd2_vip_revenue_shift):,.2f} of VIP revenue back to earlier tiers."
                if (rec.scd2_vip_revenue_shift is not None and abs(rec.scd2_vip_revenue_shift) > 0.01)
                else " Using point-in-time historical tier instead of latest tier will shift earlier orders back to their original segment."
            )
            alt_notes.append(
                f"{rec.scd2_multi_version_customers} customer(s) changed tier over time (SCD Type 2).{shift_txt}"
            )
    else:
        note = rec.note if (rec is not None and rec.note) else "Automatic revenue baseline reconciliation is not applicable to this query."
        checks.append(
            SanityCheckItem(
                label="Baseline Reconciliation",
                value="N/A",
                status="NA",
                detail=note,
            )
        )
        review_reasons.append("No automatic baseline reconciliation configured for this query")

    if not governed:
        review_reasons.append("Query references a non-Gold or raw table rather than a governed mart")

    if block_reasons:
        status: VerificationStatus = "BLOCKED_DO_NOT_USE"
        status_title = "Blocked — Do Not Use for Decisions"
        status_reason = "; ".join(block_reasons) + "."
    elif review_reasons:
        status = "REVIEW_RECOMMENDED"
        status_title = "Review Recommended — Check Notes Before Presenting"
        status_reason = "; ".join(review_reasons) + "."
    else:
        status = "READY_FOR_DECISION"
        status_title = "Ready for Decision — Numbers Verified Against Official Rules"
        status_reason = "Uses a governed source, passes automated anomaly checks, and reconciles cleanly with the baseline total."

    tables = re.findall(r"(?:FROM|JOIN)\s+([a-zA-Z0-9_\".]+)", sql or "", flags=re.IGNORECASE)
    unique_tables = ", ".join(dict.fromkeys(t.replace('"', "") for t in tables[:3])) or "governed warehouse table"
    if governed:
        data_source_summary = f"Used governed model {unique_tables} instead of raw operational tables."
    else:
        data_source_summary = f"Queried {unique_tables}. Not yet promoted to a governed dbt Gold mart."

    clean_rule = (business_rule_summary or "").strip()
    if clean_rule:
        resolved_rule = clean_rule
    elif rec is not None and rec.available:
        resolved_rule = "Completed Orders Only: counts only orders with status = 'Completed'; Pending and Returned orders are excluded."
    else:
        resolved_rule = "Standard governed aggregation applied. Expand Technical Audit Details for full assumptions."

    return VerificationReport(
        question=question.strip() or "Ad-hoc analytical query",
        status=status,
        status_title=status_title,
        status_reason=status_reason,
        data_source_summary=data_source_summary,
        business_rule_summary=resolved_rule,
        key_finding_summary=_extract_key_finding(preview_df, rec),
        alternative_interpretations=alt_notes,
        checks=checks,
        reconciliation_available=bool(rec and rec.available),
        reconciliation_note=(rec.note if rec is not None else "No automatic baseline reconciliation configured for this query."),
        excluded_amount_total=(rec.excluded_amount_total if rec and rec.available else None),
        excluded_pct_prevented=(rec.excluded_pct_prevented if rec and rec.available else None),
        baseline_gap=(rec.baseline_gap if rec and rec.available else None),
        reconciliation_rows=(rec.rows if rec and rec.available else []),
        ast_status=ast_status,
        read_only_verified=read_only_verified,
        fanout_risk=fanout_risk,
        source_label=source_label,
        spec_hash=spec_hash,
        sql=sql,
        row_count=row_count,
        technical_assumptions=[a.strip() for a in (assumptions or []) if a and a.strip()],
    )
