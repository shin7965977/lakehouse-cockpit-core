"""Generate Elementary OSS HTML report against Neon PostgreSQL.

By default, preserves existing stored Elementary test runs (including intentional
failures from Day 15 quality/freshness and Day 20 revenue-rule checks) without
overwriting them via `dbt build`. Pass `--run-dbt-build` if you explicitly want
to execute `dbt build` before `edr report`; even then, test failures are preserved
as evidence instead of aborting report generation.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.neon_demo_engine import (
    DEFAULT_ELEMENTARY_REPORT_PATH,
    generate_elementary_report,
)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Generate Elementary OSS report from Neon.")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_ELEMENTARY_REPORT_PATH,
        help="Destination HTML file path.",
    )
    parser.add_argument(
        "--run-dbt-build",
        action="store_true",
        help="Run `dbt build` before `edr report` (still preserves test failures as evidence).",
    )
    parser.add_argument(
        "--days-back",
        type=int,
        default=14,
        help="Number of days of Elementary run history to include in the report.",
    )
    args = parser.parse_args(argv)

    load_dotenv(ROOT / ".env")
    db_url = os.getenv("DATABASE_URL") or os.getenv("NEON_DATABASE_URL") or ""
    if not db_url:
        raise RuntimeError("DATABASE_URL is required in .env to generate an Elementary report.")

    dbt_args = ["build"] if args.run_dbt_build else None
    result = generate_elementary_report(
        db_url=db_url,
        output_path=args.output,
        dbt_args=dbt_args,
        allow_dbt_test_failure=True,
        days_back=args.days_back,
    )
    out_path = Path(result["report_path"])
    size_bytes = out_path.stat().st_size if out_path.exists() else 0
    print(
        f"\nSUCCESS: Generated Elementary report at {out_path} ({size_bytes:,} bytes) "
        f"[preserved_existing_runs={result['preserved_existing_runs']}, "
        f"preserved_failing_run={result['preserved_failing_run']}, "
        f"dbt_exit_code={result['dbt_exit_code']}]"
    )


if __name__ == "__main__":
    main()
