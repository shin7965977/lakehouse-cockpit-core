"""Neon PostgreSQL Real-dbt Data Governance & SCD Type 2 Demo Engine.

Executes REAL dbt Core commands via `dbt.cli.main.dbtRunner` against live Neon PostgreSQL
(single-company Jaffle Shop e-commerce model, no tenant_id):
  - Day 0  : Reset raw tables -> real `dbt snapshot` + `dbt run` + `dbt test --store-failures`
  - Day 5  : Normal orders -> `dbt run -s candidate_fct_orders` -> `dbt test --store-failures` -> publish `fct_orders_dbt`
  - Day 10 : Customer upgrades -> real `dbt snapshot` (SCD Type 2) -> `dbt run -s dim_customers_dbt mart_scd_comparison`
  - Day 15 : Dirty upstream rows -> `dbt test -s candidate_fct_orders --store-failures` FAILS ->
             Gold untouched (Last-Known-Good) + failed rows auto-stored by dbt in `dbt_dev_dbt_test__audit.*`
  - Day 20 : Semantic drift PR in `ci_pr` -> Schema Contract PASS, CI Data Diff & Reconciliation BLOCK
"""

from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from functools import wraps
import json
import os
from pathlib import Path
import random
import subprocess
import sys
from typing import Any
from urllib.parse import urlparse

from dbt.cli.main import dbtRunner
import pandas as pd
import psycopg2
from psycopg2.extras import RealDictCursor, execute_values

try:
    from .dbt_catalog import (
        CatalogColumn,
        CatalogMetric,
        CatalogRelation,
        DbtMetadataCatalog,
    )
except (ImportError, ValueError):
    try:
        from services.dbt_catalog import (
            CatalogColumn,
            CatalogMetric,
            CatalogRelation,
            DbtMetadataCatalog,
        )
    except (ImportError, ValueError):
        from cockpit_core.services.dbt_catalog import (
            CatalogColumn,
            CatalogMetric,
            CatalogRelation,
            DbtMetadataCatalog,
        )


ROOT_DIR = Path(__file__).resolve().parents[1]
DBT_PROJECT_DIR = ROOT_DIR / "examples" / "jaffle_dbt"

DEMO_BASE_DATE = date(2025, 1, 1)
DEMO_H1_END = date(2025, 6, 30)
DEFAULT_FRESHNESS_BUDGET_HOURS = 24
FRESHNESS_TEST_NAME = "day15_published_orders_freshness"
DAY20_REVENUE_TEST_NAME = "day20_realized_revenue_rule"
PUBLISHED_ORDERS_TABLE = "fct_orders_dbt"
ELEMENTARY_SCHEMA = "dbt_dev_elementary"
DEFAULT_ELEMENTARY_REPORT_PATH = ROOT_DIR / "examples" / "demo_artifacts" / "elementary_report.html"
DEFAULT_TIMELINE_SNAPSHOTS_PATH = ROOT_DIR / "examples" / "demo_artifacts" / "timeline_snapshots.json"
DEMO_WRITE_ADVISORY_LOCK_ID = 91015

PRODUCTS_SEED = [
    (1, "Classic Cheese Jaffle", "Jaffle", 12.00, 4.20),
    (2, "Truffle Mushroom Jaffle", "Jaffle", 16.50, 6.10),
    (3, "Smoked Brisket Jaffle", "Jaffle", 18.00, 7.40),
    (4, "Spicy Kimchi Jaffle", "Jaffle", 15.00, 5.30),
    (5, "Oat Flat White", "Beverage", 5.50, 1.40),
    (6, "Cold Brew Tonic", "Beverage", 6.50, 1.75),
    (7, "Matcha Latte", "Beverage", 6.00, 1.90),
    (8, "Craft Ginger Beer", "Beverage", 5.00, 1.60),
    (9, "Salted Caramel Brownie", "Dessert", 7.50, 2.30),
    (10, "Cinnamon Sugar Churros", "Dessert", 8.00, 2.40),
    (11, "Morning Office Box (10x)", "Bundle", 135.00, 48.00),
    (12, "Team Lunch Catering Pack", "Bundle", 240.00, 88.00),
]

REGIONS = ["DACH", "Benelux", "Nordics", "Southern EU"]
FIRST_NAMES = [
    "Lukas", "Hannah", "Felix", "Sophie", "Jonas", "Mia", "Leon", "Emma",
    "Noah", "Clara", "Paul", "Laura", "Finn", "Anna", "Elias", "Julia",
    "Ben", "Lea", "Maximilian", "Lena", "Tiago", "Ines", "Diogo", "Sofia",
]
LAST_NAMES = [
    "Mueller", "Schmidt", "Weber", "Fischer", "Meyer", "Wagner", "Becker",
    "Hoffmann", "Schaefer", "Koch", "Silva", "Santos", "Ferreira", "Pereira",
    "De Vries", "Bakker", "Lindqvist", "Bergstrom", "Rossi", "Bianchi",
]


def get_database_url(explicit_url: str | None = None) -> str:
    """Resolve Neon PostgreSQL URL from explicit argument or environment."""
    url = (
        explicit_url
        or os.getenv("DATABASE_URL")
        or os.getenv("NEON_DATABASE_URL")
        or ""
    ).strip()
    if not url:
        raise RuntimeError(
            "DATABASE_URL is missing. Set DATABASE_URL in .env or Streamlit Secrets."
        )
    return url


def _connect(db_url: str | None = None):
    return psycopg2.connect(get_database_url(db_url))


def _serialize_demo_writes(run):
    @wraps(run)
    def serialized(db_url=None, **kwargs):
        # Session lock spans the separate dbt connections and their commits.
        with closing(_connect(db_url)) as conn:
            with conn, conn.cursor() as cur:
                cur.execute(f"SELECT pg_advisory_lock({DEMO_WRITE_ADVISORY_LOCK_ID})")
            return run(db_url, **kwargs)

    return serialized


def _neon_env_vars(db_url: str | None = None) -> dict[str, str]:
    parsed = urlparse(get_database_url(db_url))
    return {
        "NEON_HOST": parsed.hostname or "",
        "NEON_USER": parsed.username or "",
        "NEON_PASSWORD": parsed.password or "",
        "NEON_DB": (parsed.path or "/neondb").lstrip("/"),
    }


def _set_dbt_env(db_url: str | None = None) -> None:
    os.environ.update(_neon_env_vars(db_url))


_FAST_DBT_VARS = json.dumps(
    {
        "disable_run_results": True,
        "disable_tests_results": True,
        "disable_dbt_artifacts_autoupload": True,
        "disable_dbt_invocation_autoupload": True,
        "disable_freshness_results": True,
    }
)


def _invoke_dbt(
    args: list[str],
    db_url: str | None = None,
    *,
    tests_only: bool = False,
    collect_elementary: bool = False,
) -> tuple[bool, list[dict[str, Any]]]:
    """Execute a real dbt command in-process via dbtRunner against Neon PostgreSQL (fast interactive mode)."""
    _set_dbt_env(db_url)
    runner = dbtRunner()
    common = ["--project-dir", str(DBT_PROJECT_DIR), "--profiles-dir", str(DBT_PROJECT_DIR)]

    if not (DBT_PROJECT_DIR / "dbt_packages").exists() and args[0] != "deps":
        deps_res = runner.invoke(["deps", *common])
        if not deps_res.success:
            raise RuntimeError(f"dbt deps failed: {deps_res.exception}")

    extra_vars = ["--vars", _FAST_DBT_VARS] if args[0] != "deps" and not collect_elementary else []
    res = runner.invoke([*args, *common, *extra_vars])
    if res.exception is not None:
        raise RuntimeError(f"dbt {args[0]} failed: {res.exception}")
    node_results: list[dict[str, Any]] = []
    if res.result is not None and hasattr(res.result, "results"):
        for r in res.result.results:
            node = getattr(r, "node", None)
            rtype = str(getattr(node, "resource_type", "")).lower()
            status_val = str(getattr(r, "status", ""))
            if tests_only and "test" not in rtype and status_val.lower() != "error":
                continue
            node_name = getattr(node, "name", "") or getattr(node, "unique_id", "")
            failures = getattr(r, "failures", 0)
            relation_name = getattr(node, "relation_name", "") or ""
            node_results.append(
                {
                    "test_or_model": node_name,
                    "status": status_val,
                    "message": getattr(r, "message", None),
                    "passed": status_val.lower() in ("pass", "success"),
                    "violations": int(failures) if failures is not None else 0,
                    "audit_table": relation_name if "dbt_test__audit" in relation_name else "",
                    "audit_alias": getattr(node, "alias", None),
                }
            )
    return bool(res.success), node_results


def _dbt_failure_reason(results: list[dict[str, Any]]) -> str:
    failures = [
        result.get("message") or f"{result['test_or_model']}: {result['status']}"
        for result in results
        if not result["passed"]
    ]
    return " | ".join(failures) or "No failed dbt node details were returned."


def _publish_gold(db_url: str | None, *models: str) -> None:
    succeeded, results = _invoke_dbt(["run", "--select", *models], db_url)
    if not succeeded:
        raise RuntimeError(f"Gold publish failed: {_dbt_failure_reason(results)}")


def _generate_baseline_data() -> dict[str, list[tuple[Any, ...]]]:
    """Deterministically generate Day 0 Jaffle Shop baseline (6 months, H1 2025)."""
    rng = random.Random(42)

    customers: list[tuple[Any, ...]] = []
    for cid in range(1, 121):
        name = f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}"
        if cid <= 12:
            tier = "VIP"
        elif cid <= 40:
            tier = "Silver"
        else:
            tier = "Standard"
        region = REGIONS[cid % len(REGIONS)]
        customers.append((cid, name, tier, region, DEMO_BASE_DATE))

    orders: list[tuple[Any, ...]] = []
    order_items: list[tuple[Any, ...]] = []
    order_id = 1001
    item_id = 1

    total_days = (DEMO_H1_END - DEMO_BASE_DATE).days + 1
    for _ in range(520):
        r = rng.random()
        if r < 0.30:
            cid = rng.randint(1, 12)
        elif r < 0.55:
            cid = rng.randint(13, 40)
        elif r < 0.80:
            cid = rng.randint(41, 60)
        else:
            cid = rng.randint(61, 120)

        odate = DEMO_BASE_DATE + timedelta(days=rng.randint(0, total_days - 1))
        status_r = rng.random()
        if status_r < 0.84:
            status = "Completed"
        elif status_r < 0.93:
            status = "Pending"
        else:
            status = "Returned"

        n_items = rng.randint(1, 4)
        order_total = 0.0
        cost_total = 0.0
        for _ in range(n_items):
            if cid <= 12 or (41 <= cid <= 55 and rng.random() < 0.35):
                prod = rng.choice(PRODUCTS_SEED)
            else:
                prod = rng.choice(PRODUCTS_SEED[:10])
            pid, _pname, _cat, uprice, ucost = prod
            qty = rng.randint(1, 3)
            line_tot = round(uprice * qty, 2)
            order_total = round(order_total + line_tot, 2)
            cost_total = round(cost_total + round(ucost * qty, 2), 2)
            order_items.append((item_id, order_id, pid, qty, uprice, line_tot))
            item_id += 1

        orders.append((order_id, cid, odate, status, order_total, cost_total))
        order_id += 1

    return {
        "products": PRODUCTS_SEED,
        "customers": customers,
        "orders": orders,
        "order_items": order_items,
    }


def _sync_gold_explore_views(cur) -> None:
    """Point Explore-layer `gold.*` views directly at the dbt-published Gold tables."""
    cur.execute(
        """
        DROP SCHEMA IF EXISTS gold CASCADE;
        CREATE SCHEMA gold;

        CREATE VIEW gold.fct_orders AS
        SELECT * FROM dbt_dev_dbt_gold.fct_orders_dbt;

        CREATE VIEW gold.dim_customers_scd2 AS
        SELECT * FROM dbt_dev_dbt_gold.dim_customers_dbt;

        CREATE VIEW gold.dim_products AS
        SELECT
            product_id, product_name, category,
            unit_price::DOUBLE PRECISION AS unit_price,
            unit_cost::DOUBLE PRECISION AS unit_cost,
            ROUND((unit_price - unit_cost) / NULLIF(unit_price, 0), 4)::DOUBLE PRECISION AS gross_margin_pct
        FROM raw.raw_products;

        CREATE VIEW gold.fct_order_items AS
        SELECT
            order_item_id, order_id, product_id, quantity,
            unit_price::DOUBLE PRECISION AS unit_price,
            line_total::DOUBLE PRECISION AS line_total
        FROM raw.raw_order_items;

        CREATE VIEW gold.mart_customer_value AS
        SELECT
            c.customer_id, c.customer_name, c.customer_tier, c.region,
            COUNT(o.order_id) AS order_count,
            COALESCE(SUM(o.realized_revenue), 0.0)::DOUBLE PRECISION AS total_revenue,
            COALESCE(AVG(CASE WHEN o.is_completed THEN o.order_total END), 0.0)::DOUBLE PRECISION AS average_order_value,
            COALESCE(MAX(CASE WHEN o.is_completed THEN o.order_total END), 0.0)::DOUBLE PRECISION AS max_order_amount,
            COALESCE(SUM(o.gross_profit), 0.0)::DOUBLE PRECISION AS total_gross_profit
        FROM dbt_dev_dbt_gold.dim_customers_dbt c
        LEFT JOIN dbt_dev_dbt_gold.fct_orders_dbt o ON c.customer_id = o.customer_id
        WHERE c.is_current = TRUE
        GROUP BY c.customer_id, c.customer_name, c.customer_tier, c.region;
        """
    )


def _log_state(
    cur,
    *,
    run_day: int,
    sim_date: date,
    event_type: str,
    status: str,
    summary: str,
    details: dict[str, Any],
) -> int:
    cur.execute(
        """
        CREATE SCHEMA IF NOT EXISTS governance;
        CREATE TABLE IF NOT EXISTS governance.pipeline_runs (
            run_id SERIAL PRIMARY KEY,
            run_day INTEGER NOT NULL,
            sim_date DATE NOT NULL,
            event_type VARCHAR(64) NOT NULL,
            status VARCHAR(48) NOT NULL,
            summary TEXT NOT NULL,
            details_json TEXT NOT NULL,
            executed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO governance.pipeline_runs (run_day, sim_date, event_type, status, summary, details_json)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING run_id
        """,
        (run_day, sim_date, event_type, status, summary, json.dumps(details, default=str)),
    )
    return int(cur.fetchone()[0])


def _normalize_utc(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def _demo_timestamp(sim_date: date, now: datetime | None = None) -> datetime:
    """Return a deterministic UTC timestamp for a demo scenario day."""
    if now is not None:
        return _normalize_utc(now)
    return datetime(sim_date.year, sim_date.month, sim_date.day, 9, 0, 0, tzinfo=timezone.utc)


def _format_utc(ts: datetime) -> str:
    return _normalize_utc(ts).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ensure_publication_status_table(cur) -> None:
    cur.execute(
        """
        CREATE SCHEMA IF NOT EXISTS governance;
        CREATE TABLE IF NOT EXISTS governance.publication_status (
            table_name VARCHAR(120) PRIMARY KEY,
            last_published_at TIMESTAMPTZ NOT NULL,
            checked_at TIMESTAMPTZ NOT NULL,
            budget_hours INTEGER NOT NULL DEFAULT 24
        );
        """
    )


def _record_publication_status(
    cur,
    *,
    last_published_at: datetime,
    checked_at: datetime,
    budget_hours: int = DEFAULT_FRESHNESS_BUDGET_HOURS,
) -> None:
    _ensure_publication_status_table(cur)
    cur.execute(
        """
        INSERT INTO governance.publication_status (
            table_name, last_published_at, checked_at, budget_hours
        )
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (table_name) DO UPDATE SET
            last_published_at = EXCLUDED.last_published_at,
            checked_at = EXCLUDED.checked_at,
            budget_hours = EXCLUDED.budget_hours
        """,
        (
            PUBLISHED_ORDERS_TABLE,
            _normalize_utc(last_published_at),
            _normalize_utc(checked_at),
            int(budget_hours),
        ),
    )


def _read_last_published_at(cur) -> datetime | None:
    _ensure_publication_status_table(cur)
    cur.execute(
        "SELECT last_published_at FROM governance.publication_status WHERE table_name = %s",
        (PUBLISHED_ORDERS_TABLE,),
    )
    row = cur.fetchone()
    return _normalize_utc(row[0]) if row and row[0] is not None else None


@_serialize_demo_writes
def reset_demo(db_url: str | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    """Day 0: Reset raw tables & dbt schemas in Neon, then run real dbt snapshot + run + test."""
    seed = _generate_baseline_data()
    published_at = _demo_timestamp(DEMO_H1_END, now)
    with _connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE SCHEMA IF NOT EXISTS raw;
                CREATE SCHEMA IF NOT EXISTS ci_pr;
                CREATE SCHEMA IF NOT EXISTS governance;

                DROP SCHEMA IF EXISTS dbt_snapshots CASCADE;
                DROP SCHEMA IF EXISTS dbt_dev_dbt_test__audit CASCADE;
                DROP SCHEMA IF EXISTS dbt_dev_dbt_staging CASCADE;
                DROP SCHEMA IF EXISTS dbt_dev_dbt_gold CASCADE;
                DROP TABLE IF EXISTS ci_pr.fct_orders_pr CASCADE;
                DROP TABLE IF EXISTS governance.pipeline_runs CASCADE;
                DROP TABLE IF EXISTS governance.publication_status CASCADE;

                DROP TABLE IF EXISTS raw.raw_order_items CASCADE;
                DROP TABLE IF EXISTS raw.raw_orders CASCADE;
                DROP TABLE IF EXISTS raw.raw_customers CASCADE;
                DROP TABLE IF EXISTS raw.raw_products CASCADE;

                CREATE TABLE raw.raw_products (
                    product_id INTEGER PRIMARY KEY,
                    product_name VARCHAR(120) NOT NULL,
                    category VARCHAR(60) NOT NULL,
                    unit_price NUMERIC(12, 2) NOT NULL,
                    unit_cost NUMERIC(12, 2) NOT NULL
                );
                CREATE TABLE raw.raw_customers (
                    customer_id INTEGER PRIMARY KEY,
                    customer_name VARCHAR(120) NOT NULL,
                    customer_tier VARCHAR(32) NOT NULL,
                    region VARCHAR(64) NOT NULL,
                    updated_at DATE NOT NULL
                );
                CREATE TABLE raw.raw_orders (
                    order_id INTEGER,
                    customer_id INTEGER,
                    order_date DATE,
                    status VARCHAR(32),
                    order_total NUMERIC(12, 2),
                    cost_total NUMERIC(12, 2)
                );
                CREATE TABLE raw.raw_order_items (
                    order_item_id INTEGER,
                    order_id INTEGER,
                    product_id INTEGER,
                    quantity INTEGER,
                    unit_price NUMERIC(12, 2),
                    line_total NUMERIC(12, 2)
                );
                """
            )
            execute_values(cur, "INSERT INTO raw.raw_products VALUES %s", seed["products"])
            execute_values(cur, "INSERT INTO raw.raw_customers VALUES %s", seed["customers"])
            execute_values(cur, "INSERT INTO raw.raw_orders VALUES %s", seed["orders"])
            execute_values(cur, "INSERT INTO raw.raw_order_items VALUES %s", seed["order_items"])
        conn.commit()

    # Single consolidated `dbt build` (replaces 5 separate invocations!)
    ok_all, test_rows = _invoke_dbt(
        [
            "build",
            "--select",
            "stg_orders",
            "stg_customers",
            "snap_customers_dbt",
            "candidate_fct_orders",
            "dim_customers_dbt",
            "fct_orders_dbt",
            "mart_scd_comparison",
            "--store-failures",
        ],
        db_url,
    )
    if not ok_all:
        raise RuntimeError(f"Day 0 dbt build failed: {test_rows}")

    with _connect(db_url) as conn:
        with conn.cursor() as cur:
            _sync_gold_explore_views(cur)
            _record_publication_status(
                cur,
                last_published_at=published_at,
                checked_at=published_at,
            )
            cur.execute("SELECT COUNT(*), ROUND(SUM(realized_revenue)::numeric, 2) FROM dbt_dev_dbt_gold.fct_orders_dbt")
            order_cnt, total_rev = cur.fetchone()
            cur.execute("SELECT COUNT(*) FROM dbt_snapshots.snap_customers_dbt")
            snap_cnt = int(cur.fetchone()[0])
            details = {
                "dbt_commands": [
                    "dbt build --select stg_orders stg_customers snap_customers_dbt candidate_fct_orders dim_customers_dbt fct_orders_dbt mart_scd_comparison --store-failures",
                ],
                "customers": len(seed["customers"]),
                "orders": int(order_cnt),
                "order_items": len(seed["order_items"]),
                "realized_revenue": float(total_rev or 0.0),
                "snapshot_versions": snap_cnt,
                "published_demo_at": _format_utc(published_at),
            }
            _log_state(
                cur,
                run_day=0,
                sim_date=DEMO_H1_END,
                event_type="RESET_BASELINE",
                status="HEALTHY",
                summary=f"Day 0 real dbt baseline built: {order_cnt} orders, {snap_cnt} initial dbt snapshot rows.",
                details=details,
            )
        conn.commit()
    return {"run_day": 0, "status": "HEALTHY", **details}


@_serialize_demo_writes
def run_day5_normal_refresh(db_url: str | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    """Day 5: Insert 25 clean orders -> real dbt run candidate -> real dbt test --store-failures -> publish Gold."""
    sim_date = date(2025, 7, 5)
    checked_at = _demo_timestamp(sim_date, now)
    rng = random.Random(505)

    with _connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM raw.raw_order_items WHERE order_id BETWEEN 5001 AND 5099")
            cur.execute("DELETE FROM raw.raw_orders WHERE order_id BETWEEN 5001 AND 5099")
            new_orders, new_items = [], []
            item_id = 50001
            for idx in range(25):
                oid = 5001 + idx
                cid = rng.randint(1, 100)
                odate = date(2025, 7, 1) + timedelta(days=idx % 5)
                status = "Completed" if idx % 6 != 0 else "Pending"
                prod = rng.choice(PRODUCTS_SEED[:10])
                qty = rng.randint(1, 3)
                otot = round(prod[3] * qty, 2)
                ctot = round(prod[4] * qty, 2)
                new_orders.append((oid, cid, odate, status, otot, ctot))
                new_items.append((item_id, oid, prod[0], qty, prod[3], otot))
                item_id += 1
            execute_values(cur, "INSERT INTO raw.raw_orders VALUES %s", new_orders)
            execute_values(cur, "INSERT INTO raw.raw_order_items VALUES %s", new_items)
        conn.commit()

    # Real dbt Write-Audit-Publish (1 build call for candidate+tests, 1 run call to publish Gold)
    all_passed, wap_checks = _invoke_dbt(
        ["build", "--select", "candidate_fct_orders", "--store-failures"],
        db_url,
        tests_only=True,
    )
    if all_passed:
        _publish_gold(db_url, "fct_orders_dbt", "mart_scd_comparison")

    with _connect(db_url) as conn:
        with conn.cursor() as cur:
            if all_passed:
                _sync_gold_explore_views(cur)
                effective_published_at = checked_at
                _record_publication_status(cur, last_published_at=checked_at, checked_at=checked_at)
            else:
                effective_published_at = _read_last_published_at(cur)
            cur.execute("SELECT COUNT(*), ROUND(SUM(realized_revenue)::numeric, 2) FROM dbt_dev_dbt_gold.fct_orders_dbt")
            total_orders, total_rev = cur.fetchone()
            details = {
                "dbt_commands": [
                    "dbt run --select stg_orders candidate_fct_orders",
                    "dbt test --select candidate_fct_orders --store-failures",
                    "dbt run --select fct_orders_dbt mart_scd_comparison" if all_passed else "(SKIPPED Gold publish — tests failed)",
                ],
                "new_orders_added": len(new_orders),
                "wap_checks": wap_checks,
                "published_to_gold": all_passed,
                "gold_order_count": int(total_orders),
                "gold_realized_revenue": float(total_rev or 0.0),
                "published_demo_at": _format_utc(effective_published_at) if effective_published_at else None,
            }
            _log_state(
                cur,
                run_day=5,
                sim_date=sim_date,
                event_type="DAY5_NORMAL_REFRESH",
                status="HEALTHY" if all_passed else "DEGRADED_LKG",
                summary=(
                    f"Day 5 real dbt WAP PASSED ({len(wap_checks)}/{len(wap_checks)} tests): +{len(new_orders)} orders published to dbt_gold.fct_orders_dbt."
                    if all_passed
                    else "Day 5 dbt test FAILED (upstream still contains unresolved dirty rows from Day 15 — Gold preserved at LKG)."
                ),
                details=details,
            )
        conn.commit()
    return {"run_day": 5, "sim_date": str(sim_date), "status": "HEALTHY" if all_passed else "DEGRADED_LKG", **details}


@_serialize_demo_writes
def run_day10_scd_type2(db_url: str | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    """Day 10: Update 15 customers in raw -> real `dbt snapshot` (SCD Type 2) -> rebuild mart_scd_comparison."""
    sim_date = date(2025, 7, 10)
    checked_at = _demo_timestamp(sim_date, now)
    upgrade_ids = list(range(41, 56))

    with _connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE raw.raw_customers
                SET customer_tier = 'VIP',
                    region = CASE WHEN MOD(customer_id, 2) = 0 THEN 'DACH' ELSE region END,
                    updated_at = %s
                WHERE customer_id = ANY(%s)
                """,
                (sim_date, upgrade_ids),
            )
            cur.execute("DELETE FROM raw.raw_order_items WHERE order_id BETWEEN 10001 AND 10099")
            cur.execute("DELETE FROM raw.raw_orders WHERE order_id BETWEEN 10001 AND 10099")
            rng = random.Random(1010)
            post_orders, post_items = [], []
            item_id = 100001
            for idx, cid in enumerate(upgrade_ids):
                oid = 10001 + idx
                prod = PRODUCTS_SEED[10] if idx % 2 == 0 else PRODUCTS_SEED[2]
                qty = rng.randint(1, 2)
                otot = round(prod[3] * qty, 2)
                ctot = round(prod[4] * qty, 2)
                post_orders.append((oid, cid, sim_date, "Completed", otot, ctot))
                post_items.append((item_id, oid, prod[0], qty, prod[3], otot))
                item_id += 1
            execute_values(cur, "INSERT INTO raw.raw_orders VALUES %s", post_orders)
            execute_values(cur, "INSERT INTO raw.raw_order_items VALUES %s", post_items)
        conn.commit()

    # Consolidated real dbt snapshot + candidate WAP + Gold SCD comparison mart
    all_passed, wap_checks = _invoke_dbt(
        ["build", "--select", "snap_customers_dbt", "dim_customers_dbt", "candidate_fct_orders", "--store-failures"],
        db_url,
        tests_only=True,
    )
    if all_passed:
        _publish_gold(db_url, "fct_orders_dbt", "mart_scd_comparison")
    else:
        _publish_gold(db_url, "mart_scd_comparison")
    status = "HEALTHY" if all_passed else "DEGRADED_LKG"

    with _connect(db_url) as conn:
        with conn.cursor() as cur:
            _sync_gold_explore_views(cur)
            if all_passed:
                effective_published_at = checked_at
                _record_publication_status(cur, last_published_at=checked_at, checked_at=checked_at)
            else:
                effective_published_at = _read_last_published_at(cur)
            cur.execute("SELECT COUNT(*) FROM dbt_snapshots.snap_customers_dbt")
            total_snap_rows = int(cur.fetchone()[0])
            details = {
                "dbt_commands": [
                    "dbt snapshot",
                    "dbt run --select dim_customers_dbt candidate_fct_orders",
                    "dbt test --select candidate_fct_orders --store-failures",
                    "dbt run --select fct_orders_dbt mart_scd_comparison"
                    if all_passed else "dbt run --select mart_scd_comparison",
                ],
                "upgraded_customers": len(upgrade_ids),
                "total_snapshot_rows": total_snap_rows,
                "post_upgrade_orders_added": len(post_orders),
                "published_demo_at": _format_utc(effective_published_at) if effective_published_at else None,
            }
            _log_state(
                cur,
                run_day=10,
                sim_date=sim_date,
                event_type="DAY10_SCD_TYPE2_SNAPSHOT",
                status=status,
                summary=(
                    f"Day 10 dbt snapshot recorded {total_snap_rows} SCD2 rows, and Gold was published."
                    if all_passed
                    else f"Day 10 candidate validation failed. Gold publication was skipped. {_dbt_failure_reason(wap_checks)}"
                ),
                details=details,
            )
        conn.commit()
    return {"run_day": 10, "sim_date": str(sim_date), "status": status, **details}


def run_day15_dirty_data_wap(
    db_url: str | None = None,
    *,
    now: datetime | None = None,
    budget_hours: int = DEFAULT_FRESHNESS_BUDGET_HOURS,
) -> dict[str, Any]:
    """Inject the Day 15 fixture, audit the candidate, and preserve published Gold."""
    return _run_day15_wap(db_url, repair=False, now=now, budget_hours=budget_hours)


def repair_day15_dirty_data_wap(
    db_url: str | None = None,
    *,
    now: datetime | None = None,
    budget_hours: int = DEFAULT_FRESHNESS_BUDGET_HOURS,
) -> dict[str, Any]:
    """Remove the known Day 15 fixture, retest the candidate, and publish on success."""
    return _run_day15_wap(db_url, repair=True, now=now, budget_hours=budget_hours)


@_serialize_demo_writes
def _run_day15_wap(
    db_url: str | None,
    *,
    repair: bool,
    now: datetime | None = None,
    budget_hours: int = DEFAULT_FRESHNESS_BUDGET_HOURS,
) -> dict[str, Any]:
    sim_date = date(2025, 7, 15)
    checked_at = _demo_timestamp(sim_date, now)
    dirty_rows = [
        (1001, 5, sim_date, "Completed", 420.00, 120.00),
        (1002, 8, sim_date, "Completed", 180.00, 60.00),
        (15001, 12, sim_date, "Completed", -350.00, 50.00),
        (15002, 19, sim_date, "Completed", -95.00, 20.00),
        (15003, None, sim_date, "Completed", 210.00, 70.00),
    ]

    with closing(_connect(db_url)) as conn:
        with conn, conn.cursor() as cur:
            if repair:
                cur.execute(
                    "SELECT status FROM governance.pipeline_runs WHERE run_day = 15 "
                    "ORDER BY run_id DESC LIMIT 1"
                )
                latest = cur.fetchone()
                if not latest or latest[0] != "DEGRADED_LKG":
                    raise RuntimeError("Run the Day 15 dirty batch before repairing it.")
            cur.execute(
                "SELECT COUNT(*), ROUND(SUM(realized_revenue)::numeric, 2) "
                "FROM dbt_dev_dbt_gold.fct_orders_dbt"
            )
            lkg_count, lkg_rev = cur.fetchone()
            prior_last_published_at = _read_last_published_at(cur)
            # Match only the injected demo fixture, including its nullable customer key.
            execute_values(
                cur,
                """
                DELETE FROM raw.raw_orders AS orders
                USING (VALUES %s) AS fixture(
                    order_id, customer_id, order_date, status, order_total, cost_total
                )
                WHERE (orders.order_id, orders.customer_id, orders.order_date,
                       orders.status, orders.order_total, orders.cost_total)
                   IS NOT DISTINCT FROM (
                    fixture.order_id, fixture.customer_id, fixture.order_date,
                    fixture.status, fixture.order_total, fixture.cost_total
                )
                """,
                dirty_rows,
            )
            if not repair:
                execute_values(cur, "INSERT INTO raw.raw_orders VALUES %s", dirty_rows)

        checks = ["build", "--select", "candidate_fct_orders", "--store-failures"]
        all_passed, wap_checks = _invoke_dbt(
            checks,
            db_url,
            tests_only=True,
            collect_elementary=True,
        )
        failed_checks = [check for check in wap_checks if not check["passed"]]
        failure_aliases = {
            check.get("audit_alias") for check in failed_checks if check.get("violations", 0) > 0
        }
        if (not all_passed and not failed_checks) or (not repair and all_passed):
            raise RuntimeError("Day 15 did not produce its expected candidate test results.")

        candidate_quality = "PASS" if (all_passed and bool(wap_checks) and not failed_checks) else "FAIL"
        publish = repair and candidate_quality == "PASS"
        commands = ["dbt " + " ".join(checks)]
        if publish:
            _publish_gold(db_url, "fct_orders_dbt", "mart_scd_comparison")
            commands.append("dbt run --select fct_orders_dbt mart_scd_comparison")
        else:
            commands.append("# Gold publish skipped: candidate checks did not pass")

        # Advance publication watermark ONLY on a successful Gold publication (including 0-new-order refreshes).
        effective_last_published_at = checked_at if publish else prior_last_published_at
        with conn, conn.cursor() as cur:
            if publish:
                _sync_gold_explore_views(cur)
            if effective_last_published_at is not None:
                _record_publication_status(
                    cur,
                    last_published_at=effective_last_published_at,
                    checked_at=checked_at,
                    budget_hours=budget_hours,
                )

        age_hours = None
        freshness_status = "UNKNOWN"
        freshness_error = None
        freshness_dbt_results = []
        if effective_last_published_at is not None:
            age = checked_at - effective_last_published_at
            age_hours = round(age.total_seconds() / 3600.0, 2)
            within_budget = age <= timedelta(hours=budget_hours)
            freshness_args = [
                "test", "--select", FRESHNESS_TEST_NAME, "--vars", '{"run_day15_freshness_check": true}'
            ]
            commands.append(f"dbt test --select {FRESHNESS_TEST_NAME} --vars 'run_day15_freshness_check: true'")
            try:
                freshness_ok, freshness_dbt_results = _invoke_dbt(
                    freshness_args, db_url, tests_only=True, collect_elementary=True,
                )
                freshness_rule = next(
                    (r for r in freshness_dbt_results if r["test_or_model"] == FRESHNESS_TEST_NAME), None
                )
                expected_status = "pass" if within_budget else "fail"
                if freshness_rule is None:
                    freshness_error = f"dbt did not return {FRESHNESS_TEST_NAME}. {_dbt_failure_reason(freshness_dbt_results)}"
                elif (
                    freshness_rule["status"].lower() != expected_status
                    or freshness_ok != within_budget
                    or any(r["status"].lower() == "error" for r in freshness_dbt_results)
                ):
                    freshness_error = f"dbt freshness check did not complete as expected. {_dbt_failure_reason(freshness_dbt_results)}"
                else:
                    freshness_status = "FRESH" if within_budget else "STALE"
            except RuntimeError as exc:
                freshness_error = str(exc)
        if freshness_error:
            freshness_status = "ERROR"
        publication_freshness = {
            "status": freshness_status,
            "last_published_at": (
                _format_utc(effective_last_published_at) if effective_last_published_at is not None else None
            ),
            "checked_at": _format_utc(checked_at),
            "age_hours": age_hours,
            "budget_hours": int(budget_hours),
            "dbt_results": freshness_dbt_results,
            "error": freshness_error,
        }

        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as audit_cur:
                failure_rows = [
                    row for row in _fetch_dbt_audit_failures(audit_cur)
                    if row["dbt_audit_table"] in failure_aliases
                ] if failed_checks else []
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*), ROUND(SUM(realized_revenue)::numeric, 2) "
                    "FROM dbt_dev_dbt_gold.fct_orders_dbt"
                )
                gold_count, gold_rev = cur.fetchone()
                cur.execute(
                    """
                    SELECT
                        COUNT(*) FILTER (WHERE order_id IS NULL) AS null_order_ids,
                        COUNT(*) - COUNT(DISTINCT order_id) - COUNT(*) FILTER (WHERE order_id IS NULL) AS duplicate_order_ids
                    FROM dbt_dev_dbt_gold.fct_orders_dbt
                    """
                )
                null_order_ids, duplicate_order_ids = cur.fetchone()
                published_order_key_quality = (
                    "PASS"
                    if int(null_order_ids or 0) == 0 and int(duplicate_order_ids or 0) == 0
                    else "FAIL"
                )
                status = "HEALTHY" if publish else "DEGRADED_LKG"
                if publish:
                    event_type = "DAY15_DIRTY_DATA_WAP_RECOVERED"
                    summary = "Day 15 repair passed the same candidate checks and published Gold."
                    if freshness_error:
                        status = "DEGRADED_OBSERVABILITY"
                        summary += f" Freshness check failed to execute: {freshness_error}"
                elif repair:
                    event_type = "DAY15_DIRTY_DATA_WAP_RETRY_BLOCK"
                    summary = "Day 15 repair did not pass candidate checks. Gold remains at Last-Known-Good."
                else:
                    event_type = "DAY15_DIRTY_DATA_WAP_BLOCK"
                    summary = "Day 15 candidate checks failed. Gold remains at Last-Known-Good."
                details = {
                    "dbt_commands": commands,
                    "injected_dirty_rows": 0 if repair else len(dirty_rows),
                    "wap_checks": wap_checks,
                    "failed_check_count": len(failed_checks),
                    "failure_rows": failure_rows,
                    "published_to_gold": publish,
                    "lkg_preserved": not publish,
                    "lkg_order_count": int(lkg_count),
                    "lkg_realized_revenue": float(lkg_rev or 0.0),
                    "gold_order_count": int(gold_count),
                    "gold_realized_revenue": float(gold_rev or 0.0),
                    "candidate_quality": candidate_quality,
                    "published_order_key_quality": published_order_key_quality,
                    "publication_freshness": publication_freshness,
                    "published_demo_at": publication_freshness["last_published_at"],
                    "staleness_hours": age_hours,
                    "max_staleness_hours": int(budget_hours),
                }
                run_id = _log_state(
                    cur,
                    run_day=15,
                    sim_date=sim_date,
                    event_type=event_type,
                    status=status,
                    summary=summary,
                    details=details,
                )
    return {"run_day": 15, "run_id": run_id, "sim_date": str(sim_date), "status": status, **details}

@_serialize_demo_writes
def run_day20_semantic_drift_ci(
    db_url: str | None = None, *, restore_rule: bool = False
) -> dict[str, Any]:
    """Check a drifted PR or repair its existing candidate against the same orders."""
    sim_date = date(2025, 7, 20)
    test_name = DAY20_REVENUE_TEST_NAME

    with closing(_connect(db_url)) as conn:
        with conn.cursor() as cur:
            if restore_rule:
                cur.execute(
                    """
                    UPDATE ci_pr.fct_orders_pr
                    SET realized_revenue = CASE WHEN status = 'Completed' THEN order_total ELSE 0.0 END,
                        gross_profit = CASE WHEN status = 'Completed' THEN order_total - cost_total ELSE 0.0 END
                    """
                )
            else:
                cur.execute(
                    """
                    DROP TABLE IF EXISTS ci_pr.fct_orders_pr;
                    CREATE TABLE ci_pr.fct_orders_pr AS
                    SELECT
                        order_id, customer_id, order_date, order_month, status, is_completed,
                        order_total,
                        order_total AS realized_revenue,
                        cost_total,
                        (order_total - cost_total) AS gross_profit
                    FROM dbt_dev_dbt_gold.fct_orders_dbt;
                    """
                )

            cur.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'dbt_dev_dbt_gold' AND table_name = 'fct_orders_dbt' ORDER BY ordinal_position"
            )
            prod_cols = cur.fetchall()
            cur.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'ci_pr' AND table_name = 'fct_orders_pr' ORDER BY ordinal_position"
            )
            pr_cols = cur.fetchall()
            schema_match = prod_cols == pr_cols
            cur.execute(
                """
                SELECT COUNT(*),
                       ROUND(COALESCE(SUM(order_total) FILTER (WHERE status = 'Completed'), 0)::numeric, 2),
                       ROUND(COALESCE(SUM(order_total - cost_total)
                           FILTER (WHERE status = 'Completed'), 0)::numeric, 2),
                       ROUND(COALESCE(SUM(realized_revenue), 0)::numeric, 2),
                       ROUND(COALESCE(SUM(gross_profit), 0)::numeric, 2)
                FROM ci_pr.fct_orders_pr
                """
            )
            prod_rows, prod_rev, prod_gp, pr_rev, pr_gp = cur.fetchone()
            conn.commit()

            dbt_ok, dbt_results = _invoke_dbt(
                ["test", "--select", test_name, "--store-failures", "--vars", '{"run_day20_checks": true}'],
                db_url,
                tests_only=True,
                collect_elementary=True,
            )
            rule_result = next((result for result in dbt_results if result["test_or_model"] == test_name), None)
            rule_passed = dbt_ok and rule_result is not None and rule_result["passed"]

            prod_rev_f = float(prod_rev or 0.0)
            pr_rev_f = float(pr_rev or 0.0)
            delta_rev = round(pr_rev_f - prod_rev_f, 2)
            delta_pct = round(delta_rev / abs(prod_rev_f) * 100.0, 2) if prod_rev_f else None
            drift_blocked = abs(delta_pct) > 5.0 if delta_pct is not None else delta_rev != 0
            delta_label = f"{delta_pct:+.2f}%" if delta_pct is not None else "n/a (zero baseline)"
            merge_allowed = schema_match and not drift_blocked and rule_passed
            status = "CI_CHECKS_PASSED" if merge_allowed else "PR_BLOCKED"
            rule_detail = (
                f"dbt recorded {rule_result['violations']} violations ({rule_result['status']})."
                if rule_result is not None
                else "dbt did not return a result for the revenue rule."
            )

            ci_gates = [
                {
                    "gate": "1. Schema comparison (columns & data types)",
                    "status": "PASS" if schema_match else "FAIL",
                    "detail": f"Baseline has {len(prod_cols)} columns. Candidate has {len(pr_cols)} columns.",
                },
                {
                    "gate": "2. CI Data Diff (same order data, max 5% drift)",
                    "status": "BLOCKED" if drift_blocked else "PASS",
                    "detail": (
                        f"Realized revenue changed by {delta_label} ({delta_rev:+,.2f}): "
                        f"baseline {prod_rev_f:,.2f}, candidate {pr_rev_f:,.2f}."
                    ),
                },
                {
                    "gate": "3. dbt revenue rule (only Completed orders contribute)",
                    "status": "PASS" if rule_passed else "FAIL",
                    "detail": rule_detail,
                },
            ]

            details = {
                "dbt_commands": [f"dbt test --select {test_name} --store-failures --vars 'run_day20_checks: true'"],
                "dbt_results": dbt_results,
                "pr_branch": "feat/update-revenue-filter",
                "drifted_rule": (
                    "Restored the Completed-only revenue rule on the same orders."
                    if restore_rule
                    else "Removed the Completed-only revenue rule."
                ),
                "ci_gates": ci_gates,
                "merge_allowed": merge_allowed,
                "prod_revenue": prod_rev_f,
                "pr_revenue": pr_rev_f,
                "delta_revenue": delta_rev,
                "delta_pct": delta_pct,
                "prod_gross_profit": float(prod_gp or 0.0),
                "pr_gross_profit": float(pr_gp or 0.0),
                "row_count": int(prod_rows),
            }
            _log_state(
                cur,
                run_day=20,
                sim_date=sim_date,
                event_type="DAY20_SEMANTIC_DRIFT_REPAIR" if restore_rule else "DAY20_SEMANTIC_DRIFT_CI",
                status=status,
                summary=(
                    f"Simulated CI {'passed' if merge_allowed else 'blocked the candidate'}."
                    f" Realized revenue change: {delta_label}."
                ),
                details=details,
            )
        conn.commit()
    return {"run_day": 20, "sim_date": str(sim_date), "status": status, **details}


def _fetch_dbt_audit_failures(cur) -> list[dict[str, Any]]:
    """Dynamically read real failed rows stored by `dbt test --store-failures` in `dbt_dev_dbt_test__audit`."""
    cur.execute(
        """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = 'dbt_dev_dbt_test__audit'
        ORDER BY table_name
        """
    )
    audit_tables = [r["table_name"] for r in cur.fetchall()]
    all_failures: list[dict[str, Any]] = []
    for tbl in audit_tables:
        cur.execute(f'SELECT * FROM dbt_dev_dbt_test__audit."{tbl}" LIMIT 25')
        rows = cur.fetchall()
        for row in rows:
            row_dict = dict(row)
            all_failures.append(
                {
                    "dbt_audit_table": tbl,
                    "failed_record_details": json.dumps(row_dict, default=str),
                }
            )
    return all_failures


def fetch_demo_state(db_url: str | None = None) -> dict[str, Any]:
    """Read live state directly from dbt-materialized Neon tables (zero hardcoded quarantine)."""
    with _connect(db_url) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT EXISTS (
                    SELECT 1 FROM information_schema.tables
                    WHERE table_schema = 'dbt_dev_dbt_gold' AND table_name = 'mart_scd_comparison'
                ) AS initialized
                """
            )
            if not cur.fetchone()["initialized"]:
                return {"initialized": False}

            cur.execute(
                "SELECT run_day, sim_date, event_type, status, summary, details_json, executed_at "
                "FROM governance.pipeline_runs ORDER BY run_id DESC LIMIT 1"
            )
            latest = dict(cur.fetchone()) if cur.rowcount else None

            cur.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(ROUND(SUM(realized_revenue)::numeric, 2), 0) AS rev "
                "FROM dbt_dev_dbt_gold.fct_orders_dbt"
            )
            gold_stats = dict(cur.fetchone())

            cur.execute(
                "SELECT COUNT(*) AS total_versions, COUNT(DISTINCT customer_id) AS unique_customers "
                "FROM dbt_snapshots.snap_customers_dbt"
            )
            snap_stats = dict(cur.fetchone())

            # Real dbt Gold model: mart_scd_comparison
            cur.execute("SELECT * FROM dbt_dev_dbt_gold.mart_scd_comparison ORDER BY customer_tier")
            scd_comparison = [dict(r) for r in cur.fetchall()]

            # Real dbt snapshot table: dbt_snapshots.snap_customers_dbt
            cur.execute(
                """
                SELECT customer_id, customer_name, customer_tier, region,
                       dbt_valid_from, dbt_valid_to, (dbt_valid_to IS NULL) AS is_current
                FROM dbt_snapshots.snap_customers_dbt
                WHERE customer_id IN (
                    SELECT customer_id FROM dbt_snapshots.snap_customers_dbt GROUP BY customer_id HAVING COUNT(*) > 1
                )
                ORDER BY customer_id, dbt_valid_from
                LIMIT 20
                """
            )
            scd_changed_rows = [dict(r) for r in cur.fetchall()]

            # Real dbt --store-failures audit tables (zero hardcoded quarantine!)
            dbt_audit_failures = _fetch_dbt_audit_failures(cur)
            cur.execute(
                "SELECT run_id, details_json FROM governance.pipeline_runs "
                "WHERE event_type = 'DAY15_DIRTY_DATA_WAP_BLOCK' "
                "AND jsonb_array_length(details_json::jsonb -> 'failure_rows') > 0 "
                "ORDER BY run_id DESC LIMIT 1"
            )
            last_failure = cur.fetchone()
            day15_failure_evidence = (
                {
                    "run_id": last_failure["run_id"],
                    "rows": json.loads(last_failure["details_json"])["failure_rows"],
                }
                if last_failure else None
            )

    return {
        "initialized": True,
        "latest_run": latest,
        "gold_order_count": int(gold_stats["cnt"]),
        "gold_realized_revenue": float(gold_stats["rev"]),
        "snapshot_versions": int(snap_stats["total_versions"]),
        "unique_customers": int(snap_stats["unique_customers"]),
        "quarantine_count": len(dbt_audit_failures),
        "scd_comparison": scd_comparison,
        "scd_changed_rows": scd_changed_rows,
        "quarantine_rows": dbt_audit_failures,
        "day15_failure_evidence": day15_failure_evidence,
    }


def execute_neon_readonly(sql: str, *, max_rows: int = 100, db_url: str | None = None) -> pd.DataFrame:
    """Execute a validated read-only SELECT query against Neon gold/snapshots schemas."""
    with _connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL search_path TO gold, dbt_dev_dbt_gold, dbt_snapshots, public")
            cur.execute("SET LOCAL statement_timeout = '8000'")
            cur.execute(sql)
            cols = [desc[0] for desc in (cur.description or [])]
            rows = cur.fetchmany(max_rows)
            return pd.DataFrame(rows, columns=cols)


def _normalize_elementary_timestamp(value: Any) -> tuple[datetime, str]:
    """Return (sort_key_utc, iso_str) for an Elementary detected_at timestamp."""
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        dt_utc = dt.astimezone(timezone.utc)
        return dt_utc, _format_utc(dt_utc)
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"Unparseable Elementary detected_at timestamp: {raw!r}") from exc
        dt_utc = parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        return dt_utc, raw
    raise ValueError(f"Missing or empty Elementary detected_at timestamp: {value!r}")


def _summarize_gate_rows(rows: list[dict[str, Any]], *, label: str) -> dict[str, Any]:
    pass_statuses = {"pass", "success"}
    fail_statuses = {"fail", "error"}
    ordered = sorted(rows, key=lambda r: r["_sort_ts"])
    fail_rows = [r for r in ordered if r["status"] in fail_statuses]
    pass_rows = [r for r in ordered if r["status"] in pass_statuses]

    has_failure = bool(fail_rows)
    has_pass = bool(pass_rows)

    # Group by invocation_id (when present) so a single failing invocation with mixed
    # passing + failing tests cannot false-positive as a recovery.
    invocations: list[tuple[datetime, list[dict[str, Any]]]] = []
    inv_map: dict[str, list[dict[str, Any]]] = {}
    for idx, r in enumerate(ordered):
        inv_key = r["invocation_id"] or f"__anon_{idx}"
        inv_map.setdefault(inv_key, []).append(r)
    for inv_rows in inv_map.values():
        invocations.append((max(item["_sort_ts"] for item in inv_rows), inv_rows))
    invocations.sort(key=lambda pair: pair[0])

    if invocations:
        last_inv_rows = invocations[-1][1]
        if any(item["status"] in fail_statuses for item in last_inv_rows):
            latest_status = next(item["status"] for item in last_inv_rows if item["status"] in fail_statuses)
        else:
            latest_status = last_inv_rows[-1]["status"]
    else:
        latest_status = None

    # Every test_unique_id that failed must also have a strictly later passing run.
    per_test: dict[str, list[dict[str, Any]]] = {}
    for r in ordered:
        per_test.setdefault(r["test_unique_id"] or "__unnamed__", []).append(r)
    all_failed_tests_recovered = bool(fail_rows) and all(
        any(
            r["status"] in pass_statuses
            and r["_sort_ts"] > max(f["_sort_ts"] for f in t_rows if f["status"] in fail_statuses)
            for r in t_rows
        )
        and t_rows[-1]["status"] in pass_statuses
        for t_rows in per_test.values()
        if any(r["status"] in fail_statuses for r in t_rows)
    )

    first_fail_inv_idx = next(
        (i for i, (_, inv_rows) in enumerate(invocations) if any(r["status"] in fail_statuses for r in inv_rows)),
        None,
    )
    last_inv_clean_pass = bool(
        invocations
        and invocations[-1][1]
        and all(r["status"] in pass_statuses for r in invocations[-1][1])
    )
    failure_and_recovery_verified = bool(
        has_failure
        and has_pass
        and first_fail_inv_idx is not None
        and len(invocations) - 1 > first_fail_inv_idx
        and last_inv_clean_pass
        and all_failed_tests_recovered
    )

    recent_runs = [
        {
            "test_unique_id": r["test_unique_id"],
            "table_name": r["table_name"],
            "column_name": r["column_name"],
            "status": r["status"],
            "detected_at": r["detected_at"],
            "invocation_id": r["invocation_id"],
            "failures": r["failures"],
        }
        for r in reversed(ordered[-10:])
    ]
    return {
        "label": label,
        "has_failure": has_failure,
        "has_pass": has_pass,
        "failure_and_recovery_verified": failure_and_recovery_verified,
        "latest_status": latest_status,
        "failure_count": len(fail_rows),
        "pass_count": len(pass_rows),
        "first_failure_at": fail_rows[0]["detected_at"] if fail_rows else None,
        "last_recovery_at": pass_rows[-1]["detected_at"] if pass_rows else None,
        "latest_detected_at": ordered[-1]["detected_at"] if ordered else None,
        "matched_tests": sorted({r["test_unique_id"] for r in ordered if r["test_unique_id"]}),
        "recent_runs": recent_runs,
    }


def summarize_elementary_gate_evidence(
    rows: list[dict[str, Any]],
    *,
    snapshot_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify Day 15 quality/freshness and Day 20 revenue-rule fail -> pass transitions from Elementary history.

    Observes stored Elementary test results independently of gate decisions and explicitly
    separates recent live Elementary executions from frozen historical timeline snapshots.
    """
    normalized: list[dict[str, Any]] = []
    for raw in rows:
        sort_ts, ts_str = _normalize_elementary_timestamp(raw.get("detected_at"))
        test_uid = str(raw.get("test_unique_id") or raw.get("test_name") or "").strip()
        table_name = str(raw.get("table_name") or "").strip()
        col_name = raw.get("column_name")
        status_val = str(raw.get("status") or "").strip().lower()
        failures_val = raw.get("failures")
        normalized.append(
            {
                "test_unique_id": test_uid,
                "table_name": table_name,
                "column_name": str(col_name) if col_name is not None else None,
                "status": status_val,
                "detected_at": ts_str,
                "invocation_id": str(raw.get("invocation_id") or ""),
                "failures": int(failures_val) if failures_val is not None else 0,
                "_sort_ts": sort_ts,
            }
        )

    day15_quality_rows = [
        r
        for r in normalized
        if "candidate_fct_orders" in r["test_unique_id"].lower()
        or r["table_name"].lower() == "candidate_fct_orders"
    ]
    day15_freshness_rows = [
        r for r in normalized if FRESHNESS_TEST_NAME in r["test_unique_id"].lower()
    ]
    day20_revenue_rows = [
        r for r in normalized if DAY20_REVENUE_TEST_NAME in r["test_unique_id"].lower()
    ]

    gates = {
        "day15_quality": _summarize_gate_rows(
            day15_quality_rows,
            label="Day 15 Candidate Quality (duplicate/null order keys)",
        ),
        "day15_freshness": _summarize_gate_rows(
            day15_freshness_rows,
            label=f"Day 15 Publication Freshness ({FRESHNESS_TEST_NAME})",
        ),
        "day20_revenue_rule": _summarize_gate_rows(
            day20_revenue_rows,
            label=f"Day 20 Realized Revenue Rule ({DAY20_REVENUE_TEST_NAME})",
        ),
    }

    ordered_all = sorted(normalized, key=lambda r: r["_sort_ts"])
    latest_detected_at = ordered_all[-1]["detected_at"] if ordered_all else None
    days_meta = (snapshot_metadata or {}).get("days")

    return {
        "all_gates_verified": all(g["failure_and_recovery_verified"] for g in gates.values()),
        "gates": gates,
        "live_executions": {
            "origin": "LIVE_ELEMENTARY_EXECUTIONS",
            "is_frozen": False,
            "source_table": f"{ELEMENTARY_SCHEMA}.elementary_test_results",
            "total_rows": len(normalized),
            "latest_detected_at": latest_detected_at,
        },
        "frozen_snapshot": {
            "origin": "FROZEN_TIMELINE_SNAPSHOT",
            "is_frozen": True,
            "available": bool(snapshot_metadata),
            "generated_at_utc": (snapshot_metadata or {}).get("generated_at_utc"),
            "source": (snapshot_metadata or {}).get("source"),
            "days": sorted(days_meta.keys()) if isinstance(days_meta, dict) else [],
        },
    }


def _load_frozen_snapshot_metadata(snapshot_path: Path | None = None) -> dict[str, Any] | None:
    path = snapshot_path or DEFAULT_TIMELINE_SNAPSHOTS_PATH
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to parse frozen snapshot metadata at {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(
            f"Frozen snapshot metadata at {path} must be a JSON object, got {type(data).__name__}."
        )
    return data


def fetch_elementary_evidence(
    db_url: str | None = None,
    *,
    limit: int = 200,
    snapshot_path: Path | None = None,
) -> dict[str, Any]:
    """Read stored Elementary test execution history read-only and summarize gate evidence."""
    with _connect(db_url) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '8000'")
            cur.execute(
                f"""
                SELECT
                    test_unique_id,
                    table_name,
                    column_name,
                    status,
                    detected_at,
                    invocation_id,
                    COALESCE(failures, 0) AS failures
                FROM {ELEMENTARY_SCHEMA}.elementary_test_results
                ORDER BY detected_at DESC
                LIMIT %s
                """,
                (int(limit),),
            )
            rows = [dict(r) for r in cur.fetchall()]

    snap_meta = _load_frozen_snapshot_metadata(snapshot_path)
    summary = summarize_elementary_gate_evidence(rows, snapshot_metadata=snap_meta)
    summary["recent_rows"] = [
        {
            "table_name": str(r.get("table_name") or ""),
            "column_name": str(r.get("column_name") or "-"),
            "test_unique_id": str(r.get("test_unique_id") or ""),
            "status": str(r.get("status") or ""),
            "failures": int(r.get("failures") or 0),
            "detected_at": _normalize_elementary_timestamp(r.get("detected_at"))[1],
        }
        for r in rows[:30]
    ]
    return summary


def _build_dbt_subprocess_env(db_url: str | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env.update(_neon_env_vars(db_url))
    env["DBT_PROFILES_DIR"] = str(DBT_PROJECT_DIR)
    return env


def generate_elementary_report(
    db_url: str | None = None,
    *,
    output_path: Path | None = None,
    dbt_args: list[str] | None = None,
    allow_dbt_test_failure: bool = True,
    days_back: int = 14,
) -> dict[str, Any]:
    """Generate an Elementary HTML report observing stored run history independently of gate decisions.

    By default (`dbt_args=None`), preserves all already-recorded Elementary runs without
    running `dbt build` (which would overwrite or mask earlier failing test runs).
    When `dbt_args` is provided with `allow_dbt_test_failure=True`, an intentionally failing
    dbt run (non-zero exit code) is preserved as evidence and `edr report` still executes.
    """
    env = _build_dbt_subprocess_env(db_url)
    out_html = Path(output_path) if output_path is not None else DEFAULT_ELEMENTARY_REPORT_PATH
    out_html.parent.mkdir(parents=True, exist_ok=True)

    dbt_exit_code: int | None = None
    preserved_failing_run = False

    if dbt_args:
        dbt_cmd = [
            sys.executable,
            "-m",
            "dbt.cli.main",
            *dbt_args,
            "--project-dir",
            str(DBT_PROJECT_DIR),
            "--profiles-dir",
            str(DBT_PROJECT_DIR),
        ]
        dbt_res = subprocess.run(
            dbt_cmd,
            cwd=str(DBT_PROJECT_DIR),
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        dbt_exit_code = int(dbt_res.returncode)
        if dbt_exit_code != 0:
            if not allow_dbt_test_failure:
                raise RuntimeError(
                    f"dbt command failed (exit={dbt_exit_code}): {' '.join(dbt_cmd)}\n{dbt_res.stderr or dbt_res.stdout}"
                )
            preserved_failing_run = True

    # These tests are enabled only for their scenarios. Register both definitions so
    # Elementary can join previously stored results to the report's test catalog.
    catalog_cmd = [
        sys.executable,
        "-m",
        "dbt.cli.main",
        "run-operation",
        "elementary.upload_dbt_tests",
        "--project-dir",
        str(DBT_PROJECT_DIR),
        "--profiles-dir",
        str(DBT_PROJECT_DIR),
        "--args",
        '{"should_commit": true}',
        "--vars",
        '{"run_day15_freshness_check": true, "run_day20_checks": true}',
    ]
    catalog_res = subprocess.run(
        catalog_cmd,
        cwd=str(DBT_PROJECT_DIR),
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    if catalog_res.returncode:
        raise RuntimeError(
            "Elementary test catalog update failed: "
            f"{catalog_res.stderr or catalog_res.stdout}"
        )

    edr_cmd = [
        "edr",
        "report",
        "--profiles-dir",
        str(DBT_PROJECT_DIR),
        "--project-dir",
        str(DBT_PROJECT_DIR),
        "--file-path",
        str(out_html),
        "--days-back",
        str(int(days_back)),
        "--open-browser",
        "false",
    ]
    edr_res = subprocess.run(
        edr_cmd,
        cwd=str(DBT_PROJECT_DIR),
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    if edr_res.returncode != 0:
        raise RuntimeError(
            f"edr report failed (exit={edr_res.returncode}): {edr_res.stderr or edr_res.stdout}"
        )

    return {
        "report_path": str(out_html),
        "generated_at_utc": _format_utc(datetime.now(timezone.utc)),
        "evidence_origin": "LIVE_ELEMENTARY_REPORT",
        "preserved_existing_runs": dbt_args is None,
        "preserved_failing_run": preserved_failing_run,
        "dbt_exit_code": dbt_exit_code,
        "edr_exit_code": int(edr_res.returncode),
    }


def build_jaffle_catalog() -> DbtMetadataCatalog:
    """Build the governed DbtMetadataCatalog for the single-company Jaffle Shop Neon warehouse."""
    relations = [
        CatalogRelation(
            unique_id="model.jaffle_governance_demo.fct_orders",
            name="fct_orders",
            schema_name="gold",
            layer="gold",
            last_run_status="pass",
            description="Order-level fact table (grain: order_id). Use realized_revenue for Completed orders only.",
            columns=[
                CatalogColumn(name="order_id", data_type="integer", description="Primary key of order", tests=["not_null", "unique"]),
                CatalogColumn(name="customer_id", data_type="integer", description="Customer foreign key", tests=["not_null"]),
                CatalogColumn(name="order_date", data_type="date", description="Order date", tests=["not_null"]),
                CatalogColumn(name="order_month", data_type="varchar", description="Order YYYY-MM"),
                CatalogColumn(name="status", data_type="varchar", description="Completed | Pending | Returned"),
                CatalogColumn(name="is_completed", data_type="boolean", description="True when status = Completed"),
                CatalogColumn(name="order_total", data_type="double", description="Gross order amount"),
                CatalogColumn(name="realized_revenue", data_type="double", description="Completed order revenue"),
                CatalogColumn(name="cost_total", data_type="double", description="Order COGS"),
                CatalogColumn(name="gross_profit", data_type="double", description="Completed revenue minus COGS"),
            ],
        ),
        CatalogRelation(
            unique_id="model.jaffle_governance_demo.fct_order_items",
            name="fct_order_items",
            schema_name="gold",
            layer="gold",
            last_run_status="pass",
            description="Order line-item fact table (grain: order_item_id). 1:N child of fct_orders.",
            columns=[
                CatalogColumn(name="order_item_id", data_type="integer", description="Primary key of line item", tests=["not_null", "unique"]),
                CatalogColumn(name="order_id", data_type="integer", description="Foreign key to fct_orders", tests=["not_null"]),
                CatalogColumn(name="product_id", data_type="integer", description="Foreign key to dim_products", tests=["not_null"]),
                CatalogColumn(name="quantity", data_type="integer", description="Units purchased"),
                CatalogColumn(name="unit_price", data_type="double", description="Unit selling price"),
                CatalogColumn(name="line_total", data_type="double", description="Line subtotal"),
            ],
        ),
        CatalogRelation(
            unique_id="model.jaffle_governance_demo.dim_customers_scd2",
            name="dim_customers_scd2",
            schema_name="gold",
            layer="gold",
            last_run_status="pass",
            description="SCD Type 2 customer dimension built via dbt snapshot (grain: dbt_scd_id).",
            columns=[
                CatalogColumn(name="dbt_scd_id", data_type="varchar", description="SCD Type 2 surrogate key", tests=["not_null", "unique"]),
                CatalogColumn(name="customer_id", data_type="integer", description="Natural customer key", tests=["not_null"]),
                CatalogColumn(name="customer_name", data_type="varchar", description="Customer full name"),
                CatalogColumn(name="customer_tier", data_type="varchar", description="Standard | Silver | VIP"),
                CatalogColumn(name="region", data_type="varchar", description="DACH | Benelux | Nordics | Southern EU"),
                CatalogColumn(name="dbt_valid_from", data_type="date", description="Version effective start date"),
                CatalogColumn(name="dbt_valid_to", data_type="date", description="Version effective end date (NULL if current)"),
                CatalogColumn(name="is_current", data_type="boolean", description="True for active version"),
            ],
        ),
        CatalogRelation(
            unique_id="model.jaffle_governance_demo.dim_products",
            name="dim_products",
            schema_name="gold",
            layer="gold",
            last_run_status="pass",
            description="Conformed product catalog dimension (grain: product_id).",
            columns=[
                CatalogColumn(name="product_id", data_type="integer", description="Primary key", tests=["not_null", "unique"]),
                CatalogColumn(name="product_name", data_type="varchar", description="Product display name"),
                CatalogColumn(name="category", data_type="varchar", description="Jaffle | Beverage | Dessert | Bundle"),
                CatalogColumn(name="unit_price", data_type="double", description="Selling price"),
                CatalogColumn(name="unit_cost", data_type="double", description="Unit COGS"),
                CatalogColumn(name="gross_margin_pct", data_type="double", description="Gross margin ratio"),
            ],
        ),
        CatalogRelation(
            unique_id="model.jaffle_governance_demo.mart_customer_value",
            name="mart_customer_value",
            schema_name="gold",
            layer="gold",
            last_run_status="pass",
            description="Pre-aggregated customer value mart (grain: customer_id). Eliminates ad-hoc 1:N joins.",
            columns=[
                CatalogColumn(name="customer_id", data_type="integer", description="Primary key", tests=["not_null", "unique"]),
                CatalogColumn(name="customer_name", data_type="varchar", description="Customer name"),
                CatalogColumn(name="customer_tier", data_type="varchar", description="Current customer tier"),
                CatalogColumn(name="region", data_type="varchar", description="Current region"),
                CatalogColumn(name="order_count", data_type="integer", description="Total orders"),
                CatalogColumn(name="total_revenue", data_type="double", description="Completed revenue"),
                CatalogColumn(name="average_order_value", data_type="double", description="Mean completed order value"),
                CatalogColumn(name="max_order_amount", data_type="double", description="Largest single completed order"),
                CatalogColumn(name="total_gross_profit", data_type="double", description="Total gross profit"),
            ],
        ),
    ]

    metrics = [
        CatalogMetric(
            name="total_revenue",
            label="Total Realized Revenue",
            description="Sum of realized_revenue from Completed orders in fct_orders.",
            semantic_model="orders",
            source_relation="fct_orders",
            measure_agg="sum",
            measure_expr="realized_revenue",
            dimensions=["order_month", "status", "customer_id"],
        ),
        CatalogMetric(
            name="order_count",
            label="Order Count",
            description="Count of orders in fct_orders.",
            semantic_model="orders",
            source_relation="fct_orders",
            measure_agg="count",
            measure_expr="order_id",
            dimensions=["order_month", "status", "customer_id"],
        ),
        CatalogMetric(
            name="gross_profit",
            label="Gross Profit",
            description="Sum of gross_profit (realized_revenue - cost_total) in fct_orders.",
            semantic_model="orders",
            source_relation="fct_orders",
            measure_agg="sum",
            measure_expr="gross_profit",
            dimensions=["order_month", "customer_id"],
        ),
    ]

    return DbtMetadataCatalog(relations=relations, metrics=metrics)


JAFFLE_ONE_TO_MANY_JOINS: set[tuple[str, str]] = {
    ("fct_orders", "fct_order_items"),
    ("dim_customers_scd2", "fct_orders"),
    ("dim_products", "fct_order_items"),
}
