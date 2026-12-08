"""Read-Only Warehouse Adapters (DuckDB Sandbox + Fail-Loud PostgreSQL Contract)."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any, Protocol

import duckdb
import pandas as pd
import sqlglot
from pydantic import BaseModel, Field
from sqlglot import exp


class WarehouseAdapterError(RuntimeError):
    """Explicit Fail-Loud warehouse adapter error."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ExecutionResult(BaseModel):
    dialect: str
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    explain_plan: str = ""
    source_label: str = ""
    dry_run_bytes: int | None = None


class WarehouseAdapter(Protocol):
    dialect: str

    def capabilities(self) -> dict[str, Any]: ...

    def explain(self, sql: str) -> str: ...

    def execute_readonly(self, sql: str, max_rows: int = 100) -> ExecutionResult: ...


_DUCKDB_ONLY_FUNCTIONS = {
    "read_csv",
    "read_csv_auto",
    "read_parquet",
    "read_json",
    "strftime",
    "strptime",
    "list_value",
    "struct_pack",
    "arg_max",
    "arg_min",
}


class DuckDBAdapter:
    """Read-only DuckDB sandbox adapter (supports in-memory DataFrames or read_only=True .duckdb file)."""

    dialect = "duckdb"

    def __init__(
        self,
        *,
        db_path: str | Path | None = None,
        dataframes: dict[str, pd.DataFrame] | None = None,
    ) -> None:
        self.db_path = Path(db_path) if db_path else None
        self.dataframes = dataframes or {}

    def capabilities(self) -> dict[str, Any]:
        return {
            "dialect": "duckdb",
            "read_only": True,
            "supports_explain": True,
            "mode": "file_readonly" if self.db_path else "in_memory",
        }

    def _open_connection(self) -> duckdb.DuckDBPyConnection:
        if self.db_path is not None:
            if not self.db_path.exists():
                raise WarehouseAdapterError(
                    "DUCKDB_FILE_NOT_FOUND",
                    f"DuckDB database file not found: {self.db_path}",
                )
            con = duckdb.connect(str(self.db_path), read_only=True)
            schemas = [
                str(r[0])
                for r in con.execute(
                    "SELECT DISTINCT table_schema FROM information_schema.tables "
                    "WHERE table_schema NOT IN ('information_schema', 'pg_catalog')"
                ).fetchall()
            ]
            # Prioritize gold -> silver -> bronze -> main so dbt models resolve without schema prefix
            schemas.sort(
                key=lambda s: (
                    0 if "gold" in s.lower() else 1 if "silver" in s.lower() else 2 if "bronze" in s.lower() else 3,
                    s,
                )
            )
            if schemas:
                quoted = ",".join(f'"{s}"' for s in schemas)
                con.execute(f"SET search_path = '{quoted}'")
            return con
        con = duckdb.connect(":memory:")
        for tbl_name, df in self.dataframes.items():
            if isinstance(df, pd.DataFrame):
                con.register(tbl_name, df)
        return con

    def explain(self, sql: str) -> str:
        clean_sql = (sql or "").strip().rstrip(";")
        con = self._open_connection()
        try:
            plan_rows = con.execute(f"EXPLAIN {clean_sql}").fetchall()
            return "\n".join(str(r[-1]) for r in plan_rows)
        except Exception as exc:
            raise WarehouseAdapterError("EXPLAIN_FAILED", f"DuckDB EXPLAIN failed: {exc}") from exc
        finally:
            con.close()

    def execute_readonly(self, sql: str, max_rows: int = 100) -> ExecutionResult:
        clean_sql = (sql or "").strip().rstrip(";")
        bounded_limit = max(1, min(10000, int(max_rows)))
        con = self._open_connection()
        try:
            plan_rows = con.execute(f"EXPLAIN {clean_sql}").fetchall()
            explain_plan = "\n".join(str(r[-1]) for r in plan_rows)
            df = con.execute(
                f"SELECT * FROM ({clean_sql}) AS _ae_sandbox LIMIT {bounded_limit}"
            ).df()
            # Convert NaN/Timestamps to JSON-safe values
            safe_df = df.where(pd.notnull(df), None)
            rows = safe_df.to_dict(orient="records")
            return ExecutionResult(
                dialect="duckdb",
                columns=list(df.columns),
                rows=rows,
                row_count=len(rows),
                explain_plan=explain_plan,
                source_label=str(self.db_path) if self.db_path else "duckdb://in-memory",
            )
        except Exception as exc:
            raise WarehouseAdapterError(
                "EXECUTION_FAILED", f"DuckDB read-only execution failed: {exc}"
            ) from exc
        finally:
            con.close()


class PostgresAdapter:
    """PostgreSQL dialect validator & Fail-Loud read-only adapter (never silently falls back)."""

    dialect = "postgres"

    def __init__(self, *, database_url: str | None = None) -> None:
        self.database_url = (
            database_url
            if database_url is not None
            else os.getenv("AE_ISOLATED_POSTGRES_URL", "")
        ).strip()

    def capabilities(self) -> dict[str, Any]:
        return {
            "dialect": "postgres",
            "read_only": True,
            "driver_installed": bool(
                importlib.util.find_spec("psycopg") or importlib.util.find_spec("psycopg2")
            ),
            "isolated_url_configured": bool(self.database_url),
            "unsupported_duckdb_functions": sorted(_DUCKDB_ONLY_FUNCTIONS),
        }

    def transpile_and_check(self, sql: str, *, source_dialect: str = "duckdb") -> tuple[str, list[str]]:
        """Transpile SQL to Postgres via SQLGlot and return any unsupported DuckDB-only functions."""
        try:
            tree = sqlglot.parse_one((sql or "").strip(), read=source_dialect)
        except Exception as exc:
            raise WarehouseAdapterError(
                "TRANSPILE_PARSE_ERROR", f"Failed to parse SQL for Postgres transpilation: {exc}"
            ) from exc

        unsupported: list[str] = []
        raw_low = (sql or "").lower()
        for fn_tok in sorted(_DUCKDB_ONLY_FUNCTIONS):
            if f"{fn_tok}(" in raw_low and fn_tok not in unsupported:
                unsupported.append(fn_tok)
        for fn in tree.find_all(exp.Anonymous, exp.Func):
            name = (
                fn.name.lower()
                if isinstance(fn, exp.Anonymous)
                else fn.sql_name().lower()
            )
            if name in _DUCKDB_ONLY_FUNCTIONS and name not in unsupported:
                unsupported.append(name)
        return tree.sql(dialect="postgres"), unsupported

    def explain(self, sql: str) -> str:
        self._assert_ready()
        raise WarehouseAdapterError("POSTGRES_NOT_CONNECTED", "Isolated PostgreSQL connection not active.")

    def execute_readonly(self, sql: str, max_rows: int = 100) -> ExecutionResult:
        self._assert_ready()
        raise WarehouseAdapterError("POSTGRES_NOT_CONNECTED", "Isolated PostgreSQL connection not active.")

    def _assert_ready(self) -> None:
        if not self.database_url:
            raise WarehouseAdapterError(
                "POSTGRES_NOT_CONFIGURED",
                "AE_ISOLATED_POSTGRES_URL is not configured. Refusing to connect to production database or fall back silently.",
            )
        if not (importlib.util.find_spec("psycopg") or importlib.util.find_spec("psycopg2")):
            raise WarehouseAdapterError(
                "POSTGRES_DRIVER_MISSING",
                "PostgreSQL driver (`psycopg` or `psycopg2`) is not installed.",
            )


class BigQueryAdapter:
    """Read-Only BigQuery WarehouseAdapter with mandatory dry_run=True cost guardrail (Fail-Loud)."""

    dialect = "bigquery"

    def __init__(
        self,
        *,
        project_id: str | None = None,
        location: str | None = None,
        max_bytes_billed: int | None = None,
        client: Any | None = None,
    ) -> None:
        self.project_id = (
            project_id
            if project_id is not None
            else os.getenv("ERP_BQ_PROJECT_ID", os.getenv("GOOGLE_CLOUD_PROJECT", "yubon-erp"))
        ).strip()
        self.location = (
            location if location is not None else os.getenv("ERP_BQ_LOCATION", "asia-southeast1")
        ).strip()
        default_cap = int(os.getenv("ERP_BQ_MAX_BYTES_BILLED", str(100 * 1024 * 1024)))
        self.max_bytes_billed = int(max_bytes_billed if max_bytes_billed is not None else default_cap)
        self._injected_client = client

    def capabilities(self) -> dict[str, Any]:
        return {
            "dialect": "bigquery",
            "read_only": True,
            "supports_explain": True,
            "project_id": self.project_id,
            "location": self.location,
            "max_bytes_billed": self.max_bytes_billed,
            "driver_installed": bool(importlib.util.find_spec("google.cloud.bigquery")),
        }

    def _get_client(self) -> tuple[Any, Any]:
        if self._injected_client is not None:
            return self._injected_client, None
        if not importlib.util.find_spec("google.cloud.bigquery"):
            raise WarehouseAdapterError(
                "BIGQUERY_DRIVER_MISSING",
                "google-cloud-bigquery is not installed. Refusing to fall back silently.",
            )
        import json as _json
        from google.cloud import bigquery

        sa_json = os.getenv("ERP_BQ_SERVICE_ACCOUNT_JSON", "").strip()
        try:
            if sa_json:
                from google.oauth2 import service_account

                info = _json.loads(sa_json)
                creds = service_account.Credentials.from_service_account_info(
                    info,
                    scopes=["https://www.googleapis.com/auth/bigquery.readonly"],
                )
                client = bigquery.Client(
                    project=self.project_id or info.get("project_id"),
                    credentials=creds,
                    location=self.location,
                )
            else:
                client = bigquery.Client(project=self.project_id or None, location=self.location)
            return client, bigquery
        except Exception as exc:
            raise WarehouseAdapterError(
                "BIGQUERY_AUTH_FAILED",
                f"Failed to initialize BigQuery read-only client: {exc}",
            ) from exc

    def _build_job_config(self, bigquery_mod: Any, *, dry_run: bool) -> Any:
        if bigquery_mod is None:
            return {
                "dry_run": dry_run,
                "use_query_cache": True,
                "maximum_bytes_billed": self.max_bytes_billed,
            }
        return bigquery_mod.QueryJobConfig(
            dry_run=dry_run,
            use_query_cache=True,
            maximum_bytes_billed=self.max_bytes_billed,
        )

    def dry_run(self, sql: str) -> int:
        """Execute a BigQuery dry_run=True check and return total_bytes_processed (Fail-Loud on cap overrun)."""
        clean_sql = (sql or "").strip().rstrip(";")
        if not clean_sql:
            raise WarehouseAdapterError("EMPTY_SQL", "SQL query cannot be empty.")
        client, bq_mod = self._get_client()
        try:
            job = client.query(
                clean_sql,
                job_config=self._build_job_config(bq_mod, dry_run=True),
                location=self.location,
            )
            scanned = int(getattr(job, "total_bytes_processed", 0) or 0)
        except WarehouseAdapterError:
            raise
        except Exception as exc:
            raise WarehouseAdapterError(
                "BIGQUERY_DRY_RUN_FAILED",
                f"BigQuery dry-run failed: {exc}",
            ) from exc

        if scanned > self.max_bytes_billed:
            raise WarehouseAdapterError(
                "DRY_RUN_LIMIT_EXCEEDED",
                (
                    f"BigQuery dry-run estimated {scanned:,} bytes, exceeding the "
                    f"safety cap of {self.max_bytes_billed:,} bytes. Query blocked."
                ),
            )
        return scanned

    def explain(self, sql: str) -> str:
        scanned = self.dry_run(sql)
        return (
            f"BigQuery Dry-Run OK (project={self.project_id}, location={self.location}, "
            f"estimated_bytes={scanned:,}, cap={self.max_bytes_billed:,})"
        )

    def execute_readonly(self, sql: str, max_rows: int = 100) -> ExecutionResult:
        clean_sql = (sql or "").strip().rstrip(";")
        bounded_limit = max(1, min(1000, int(max_rows)))
        scanned = self.dry_run(clean_sql)
        client, bq_mod = self._get_client()
        wrapped = f"SELECT * FROM ({clean_sql}) AS _ae_bq_sandbox LIMIT {bounded_limit}"
        try:
            job = client.query(
                wrapped,
                job_config=self._build_job_config(bq_mod, dry_run=False),
                location=self.location,
            )
            result_iter = job.result()
            rows: list[dict[str, Any]] = []
            columns: list[str] = []
            for row in result_iter:
                rec = dict(row.items()) if hasattr(row, "items") else dict(row)
                if not columns:
                    columns = list(rec.keys())
                clean_rec: dict[str, Any] = {}
                for k, v in rec.items():
                    if hasattr(v, "isoformat"):
                        clean_rec[k] = v.isoformat()
                    elif isinstance(v, (int, float, str, bool)) or v is None:
                        clean_rec[k] = v
                    else:
                        clean_rec[k] = float(v) if hasattr(v, "__float__") else str(v)
                rows.append(clean_rec)
            return ExecutionResult(
                dialect="bigquery",
                columns=columns,
                rows=rows,
                row_count=len(rows),
                explain_plan=(
                    f"BigQuery Dry-Run OK (estimated_bytes={scanned:,}, "
                    f"location={self.location}, limit={bounded_limit})"
                ),
                source_label=f"bigquery://{self.project_id} ({self.location})",
                dry_run_bytes=scanned,
            )
        except WarehouseAdapterError:
            raise
        except Exception as exc:
            raise WarehouseAdapterError(
                "BIGQUERY_EXECUTION_FAILED",
                f"BigQuery read-only execution failed: {exc}",
            ) from exc
