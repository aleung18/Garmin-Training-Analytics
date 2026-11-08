"""Build data/warehouse/training.duckdb from the raw Garmin FIT files.

Run from the repo root:

    python -m garmin_analytics.ingest.load_fit

Every run rebuilds the warehouse from scratch (schema.sql drops and recreates
the tables), so it's safe to rerun. The rebuild happens in one transaction:
if anything fails partway, the previous warehouse is left untouched.

Steps:
  1. Find activity FIT files: the bulk export's DI-Connect-Uploaded-Files folder
     (which also contains thousands of non-activity files) plus
     data/raw/manual_additions/.
  2. Parse each file and build its rows (build_rows.py). A file that fails to
     parse is logged and skipped instead of stopping the run.
  3. Skip any file whose activity_id was already loaded (e.g. a manual download
     of an activity that's also in the bulk export).
  4. Recreate the tables and insert all rows; write one ingest_log row per file.
"""

import argparse
import time
from pathlib import Path

import duckdb
import pandas as pd

from garmin_analytics.ingest.build_rows import (
    MESSAGE_NAMES,
    build_activity_row,
    build_lap_rows,
    build_record_rows,
    build_session_rows,
)
from garmin_analytics.ingest.fit_utils import get_file_type, get_messages

# src/garmin_analytics/ingest/load_fit.py -> repo root is 3 levels above "ingest"
REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_EXPORT_DIR = REPO_ROOT / "data/raw/garmin_export"
DEFAULT_MANUAL_DIR = REPO_ROOT / "data/raw/manual_additions"
DEFAULT_DB_PATH = REPO_ROOT / "data/warehouse/training.duckdb"
SCHEMA_PATH = REPO_ROOT / "sql/schema.sql"

TABLES = ["activities", "sessions", "laps", "records"]  # parent-first insert order


def find_activity_files(export_dir, manual_dir):
    """Return [(path, source), ...]: bulk-export activity files first, then manual additions.

    Bulk export files are filtered to file_id.type == 'activity'. Files that can't
    even be opened are still returned so the load step logs them as errors.
    Manual additions are assumed to be activities.
    """
    found = []
    # Only look inside the export's uploaded-files folder: other folders hold
    # non-activity FIT files (e.g. DI-GOLF), and stray files dropped elsewhere
    # under export_dir shouldn't be treated as part of the bulk export.
    candidates = sorted(Path(export_dir).glob("**/DI-Connect-Uploaded-Files/**/*.fit"))
    for path in candidates:
        try:
            file_type = get_file_type(path)
        except Exception:
            file_type = "activity"  # unreadable: let the load step log the error
        if file_type == "activity":
            found.append((path, "bulk_export"))
    print(f"Scanned {len(candidates):,} export files: {len(found):,} activities")

    manual = sorted(Path(manual_dir).glob("*.fit"))
    found += [(path, "manual_addition") for path in manual]
    print(f"Manual additions: {len(manual):,}")
    return found


def build_all_rows(files):
    """Parse every file. Returns (rows_by_table, log_rows)."""
    rows = {table: [] for table in TABLES}
    log = []
    seen_ids = {}  # activity_id -> file name that loaded it

    for n, (path, source) in enumerate(files, start=1):
        entry = {"source_file": path.name, "source": source}
        try:
            messages = get_messages(path, MESSAGE_NAMES)
            activity = build_activity_row(path, messages, source)
            activity_id = activity["activity_id"]

            if activity_id in seen_ids:
                log.append({**entry, "status": "duplicate", "activity_id": activity_id,
                            "error": f"same activity_id as {seen_ids[activity_id]}"})
                continue

            sessions = build_session_rows(messages, activity_id)
            laps = build_lap_rows(messages, sessions)
            records = build_record_rows(messages, activity_id, sessions, laps)
        except Exception as e:
            log.append({**entry, "status": "error", "error": f"{type(e).__name__}: {e}"})
            continue

        # Only add rows once every build step for this file succeeded,
        # so a failing file never leaves partial rows behind.
        seen_ids[activity_id] = path.name
        rows["activities"].append(activity)
        rows["sessions"] += sessions
        rows["laps"] += laps
        rows["records"] += records
        log.append({**entry, "status": "loaded", "activity_id": activity_id,
                    "n_sessions": len(sessions), "n_laps": len(laps), "n_records": len(records)})

        if n % 100 == 0:
            print(f"  parsed {n:,}/{len(files):,} files")

    return rows, log


def write_warehouse(db_path, rows, log):
    """Recreate the tables and insert everything in a single transaction."""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    try:
        con.execute("BEGIN TRANSACTION")
        con.execute(SCHEMA_PATH.read_text())
        for table in TABLES + ["ingest_log"]:
            table_rows = log if table == "ingest_log" else rows[table]
            if not table_rows:
                continue
            df = pd.DataFrame(table_rows)  # noqa: F841 (DuckDB reads `df` by name)
            # BY NAME matches DataFrame columns to table columns by name, not position.
            con.execute(f"INSERT INTO {table} BY NAME SELECT * FROM df")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def print_summary(db_path):
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        print("\nRow counts:")
        for table in TABLES:
            count = con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            print(f"  {table:<11} {count:>10,}")
        print("\ningest_log:")
        for status, count in con.execute(
            "SELECT status, count(*) FROM ingest_log GROUP BY status ORDER BY status"
        ).fetchall():
            print(f"  {status:<11} {count:>10,}")
        problems = con.execute(
            "SELECT source_file, status, error FROM ingest_log WHERE status <> 'loaded'"
        ).fetchall()
        for source_file, status, error in problems:
            print(f"  [{status}] {source_file}: {error}")
    finally:
        con.close()


def main():
    parser = argparse.ArgumentParser(description="Build the DuckDB warehouse from Garmin FIT files.")
    parser.add_argument("--export-dir", type=Path, default=DEFAULT_EXPORT_DIR)
    parser.add_argument("--manual-dir", type=Path, default=DEFAULT_MANUAL_DIR)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--skip-quality", action="store_true",
                        help="don't run the data-quality checks after loading")
    args = parser.parse_args()

    start = time.time()
    files = find_activity_files(args.export_dir, args.manual_dir)
    rows, log = build_all_rows(files)
    write_warehouse(args.db, rows, log)
    print_summary(args.db)

    if not args.skip_quality:
        # Imported here: run_checks imports from this module, so a top-level
        # import would be circular.
        from garmin_analytics.quality import run_checks
        print("\n=== Data quality ===")
        run_checks.run_checks(args.db)
        run_checks.print_summary(args.db)

    print(f"\nDone in {time.time() - start:.0f}s -> {args.db}")


if __name__ == "__main__":
    main()
