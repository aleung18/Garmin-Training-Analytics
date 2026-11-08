"""Tests for sql/quality_checks.sql.

Loads two real FIT files into a temporary warehouse, then injects known
problems into the records and checks that the right flags appear.
Skips when the personal FIT files aren't present.
"""

import duckdb
import pytest

from garmin_analytics.ingest.load_fit import build_all_rows, write_warehouse
from garmin_analytics.quality.run_checks import run_checks
from tests.test_loader import HALF_IRONMAN, MAY_4_RUN, _require


@pytest.fixture
def warehouse(tmp_path):
    _require(MAY_4_RUN)
    _require(HALF_IRONMAN)
    db = tmp_path / "test.duckdb"
    rows, log = build_all_rows([(MAY_4_RUN, "manual_addition"), (HALF_IRONMAN, "bulk_export")])
    write_warehouse(db, rows, log)
    return db


def _flags(db, check_name):
    con = duckdb.connect(str(db), read_only=True)
    try:
        return con.execute(
            "SELECT s.sport, f.n_affected FROM quality_flags f JOIN sessions s USING (session_id) "
            "WHERE f.check_name = ?", [check_name]
        ).fetchall()
    finally:
        con.close()


def _execute(db, sql):
    con = duckdb.connect(str(db))
    try:
        con.execute(sql)
    finally:
        con.close()


MAY_4_RECORD = "(SELECT record_id FROM records WHERE activity_id LIKE '%_20260504T222802Z' AND record_index = 500)"


def test_clean_files_have_no_errors(warehouse):
    run_checks(warehouse)
    con = duckdb.connect(str(warehouse), read_only=True)
    assert con.execute("SELECT count(*) FROM quality_flags WHERE severity = 'error'").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM session_quality").fetchone()[0] == 6
    con.close()


def test_injected_hr_spike_is_flagged(warehouse):
    _execute(warehouse, f"UPDATE records SET heart_rate_bpm = heart_rate_bpm + 60 WHERE record_id = {MAY_4_RECORD}")
    run_checks(warehouse)
    may_4 = [n for sport, n in _flags(warehouse, "hr_spike") if sport == "running"]
    assert may_4 and max(may_4) >= 2  # the jump up and the jump back down


def test_injected_out_of_range_hr_is_an_error(warehouse):
    _execute(warehouse, f"UPDATE records SET heart_rate_bpm = 250 WHERE record_id = {MAY_4_RECORD}")
    run_checks(warehouse)
    assert _flags(warehouse, "hr_out_of_range") == [("running", 1)]


def test_injected_gps_teleport_is_flagged(warehouse):
    # Move one point ~1 km north: an impossible 1 km in 1 second.
    _execute(warehouse, f"UPDATE records SET latitude_deg = latitude_deg + 0.01 WHERE record_id = {MAY_4_RECORD}")
    run_checks(warehouse)
    assert any(sport == "running" and n >= 2 for sport, n in _flags(warehouse, "gps_jump"))


def test_injected_distance_mismatch_is_an_error(warehouse):
    _execute(warehouse, "UPDATE sessions SET total_distance_m = total_distance_m * 1.10 "
                        "WHERE activity_id LIKE '%_20260504T222802Z'")
    run_checks(warehouse)
    assert [sport for sport, _ in _flags(warehouse, "distance_mismatch")] == ["running"]
