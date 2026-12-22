"""Regression test verifying Before-mode ungoverned SQL matches the real Neon DDL."""

from __future__ import annotations

import duckdb

from examples.workbench_demo import BEFORE_UNGOVERNED_SQL


def test_before_ungoverned_sql_executes_against_real_raw_schema() -> None:
    """SQL in Before mode must run cleanly against the exact raw.raw_customers & raw.raw_orders DDL."""
    con = duckdb.connect(":memory:")
    con.execute("CREATE SCHEMA raw;")
    con.execute(
        """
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
        """
    )
    con.execute(
        """
        INSERT INTO raw.raw_customers VALUES
            (1, 'Alice', 'VIP', 'North', DATE '2025-01-10'),
            (2, 'Bob', 'Standard', 'South', DATE '2025-01-01');
        INSERT INTO raw.raw_orders VALUES
            (101, 1, DATE '2025-01-02', 'completed', 200.00, 100.00),
            (102, 2, DATE '2025-01-03', 'completed', 100.00, 50.00),
            (103, NULL, DATE '2025-01-15', 'completed', -50.00, 0.00);
        """
    )

    df = con.execute(BEFORE_UNGOVERNED_SQL).df()

    assert list(df.columns) == ["segment", "order_count", "total_revenue", "avg_basket_size"]
    assert set(df["segment"]) == {"VIP", "Standard", "Unknown"}
    vip_row = df[df["segment"] == "VIP"].iloc[0]
    assert float(vip_row["total_revenue"]) == 200.00
    assert int(vip_row["order_count"]) == 1
