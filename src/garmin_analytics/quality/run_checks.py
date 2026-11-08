"""Run the data-quality checks in sql/quality_checks.sql against the warehouse.

Run from the repo root, after the loader:

    python -m garmin_analytics.quality.run_checks

Rebuilds quality_flags and the session_quality view, then prints a summary.
"""

import argparse
from pathlib import Path

import duckdb

from garmin_analytics.ingest.load_fit import DEFAULT_DB_PATH, REPO_ROOT

CHECKS_PATH = REPO_ROOT / "sql/quality_checks.sql"


def run_checks(db_path):
    con = duckdb.connect(str(db_path))
    try:
        con.execute("BEGIN TRANSACTION")
        con.execute(CHECKS_PATH.read_text())
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def print_summary(db_path):
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        print("Flags by check:")
        print(con.sql("""
            SELECT check_name, severity, count(*) AS sessions, sum(n_affected) AS readings
            FROM quality_flags
            GROUP BY check_name, severity
            ORDER BY CASE severity WHEN 'error' THEN 1 WHEN 'warning' THEN 2 ELSE 3 END, sessions DESC
        """))
        print("Quality score distribution:")
        print(con.sql("""
            SELECT CASE WHEN quality_score = 100 THEN '100'
                        WHEN quality_score >= 90 THEN '90-99'
                        WHEN quality_score >= 70 THEN '70-89'
                        ELSE '< 70' END AS score,
                   count(*) AS sessions,
                   round(100 * count(*) / sum(count(*)) OVER (), 1) AS pct
            FROM session_quality
            GROUP BY 1
            ORDER BY min(quality_score) DESC
        """))
    finally:
        con.close()


def main():
    parser = argparse.ArgumentParser(description="Run data-quality checks on the warehouse.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    args = parser.parse_args()

    run_checks(args.db)
    print_summary(args.db)


if __name__ == "__main__":
    main()
