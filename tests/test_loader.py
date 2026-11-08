"""Tests for the row builders and the loader, using two real FIT files.

The FIT files are personal data and git-ignored, so these tests skip
themselves when the files aren't present (e.g. on a fresh clone).

Known values were checked against Garmin Connect (see docs/data_notes.md).
"""

from collections import Counter
from types import SimpleNamespace

import duckdb
import pytest

from garmin_analytics.ingest.build_rows import (
    MESSAGE_NAMES,
    _value,
    build_activity_row,
    build_lap_rows,
    build_record_rows,
    build_session_rows,
)
from garmin_analytics.ingest.fit_utils import get_messages
from garmin_analytics.ingest.load_fit import REPO_ROOT, build_all_rows, write_warehouse

MAY_4_RUN = REPO_ROOT / "data/raw/manual_additions/22766592791_ACTIVITY.fit"
HALF_IRONMAN = (
    REPO_ROOT
    / "data/raw/garmin_export/FIT_file_data_10_27_2026/DI_CONNECT"
    / "DI-Connect-Uploaded-Files/fit_files/ashton.leung18@gmail.com_348902565064.fit"
)


def _require(path):
    if not path.exists():
        pytest.skip(f"personal FIT file not present: {path.name}")


def _build(path, source):
    messages = get_messages(path, MESSAGE_NAMES)
    activity = build_activity_row(path, messages, source)
    sessions = build_session_rows(messages, activity["activity_id"])
    laps = build_lap_rows(messages, sessions)
    records = build_record_rows(messages, activity["activity_id"], sessions, laps)
    return activity, sessions, laps, records


# ---------------------------------------------------------------------
# No FIT file needed
# ---------------------------------------------------------------------
def test_value_skips_empty_duplicate_field():
    # Some FIT messages contain the same field twice; only one copy has a value.
    message = SimpleNamespace(fields=[
        SimpleNamespace(name="enhanced_max_speed", value=None),
        SimpleNamespace(name="enhanced_max_speed", value=3.2),
    ])
    assert _value(message, "enhanced_max_speed") == 3.2
    assert _value(message, "missing_field") is None


# ---------------------------------------------------------------------
# May 4 2026 run: 4.03 mi, 32:37, 8 laps
# ---------------------------------------------------------------------
def test_may_4_run_rows():
    _require(MAY_4_RUN)
    activity, sessions, laps, records = _build(MAY_4_RUN, "manual_addition")

    assert activity["activity_id"].endswith("_20260504T222802Z")
    assert activity["tz_offset_s"] == -4 * 3600  # EDT
    assert activity["num_sessions"] == 1
    assert activity["source_file"] == MAY_4_RUN.name
    assert len(activity["file_hash"]) == 64  # SHA-256 hex

    assert len(sessions) == 1
    run = sessions[0]
    assert run["sport"] == "running"
    assert run["total_distance_m"] / 1609.344 == pytest.approx(4.03, abs=0.005)
    assert run["total_timer_time_s"] == pytest.approx(32 * 60 + 37, abs=1)

    assert len(laps) == 8
    assert len(records) == 1958
    assert all(r["lap_id"] is not None for r in records)
    assert [r["record_index"] for r in records] == list(range(len(records)))

    # Coordinates converted from semicircles: West Lafayette, IN
    assert run["start_lat_deg"] == pytest.approx(40.4, abs=0.2)
    assert run["start_lon_deg"] == pytest.approx(-86.9, abs=0.2)


# ---------------------------------------------------------------------
# 70.3 triathlon: one file, five sessions
# ---------------------------------------------------------------------
def test_half_ironman_multisport_split():
    _require(HALF_IRONMAN)
    activity, sessions, laps, records = _build(HALF_IRONMAN, "bulk_export")

    assert activity["num_sessions"] == 5
    assert [s["sport"] for s in sessions] == ["swimming", "transition", "cycling", "transition", "running"]

    # Laps assigned by each session's lap range (message_index is file-wide)
    laps_per_session = Counter(l["session_id"] for l in laps)
    assert [laps_per_session[s["session_id"]] for s in sessions] == [5, 1, 12, 1, 14]
    run_lap_indexes = sorted(l["message_index"] for l in laps if l["session_id"] == sessions[4]["session_id"])
    assert run_lap_indexes == list(range(19, 33))

    # Records assigned by timestamp
    records_per_session = Counter(r["session_id"] for r in records)
    assert [records_per_session[s["session_id"]] for s in sessions] == [2936, 77, 3028, 45, 8809]
    assert len(records) == 14895


# ---------------------------------------------------------------------
# Loader: write to a temporary database, check keys, rerun, duplicates
# ---------------------------------------------------------------------
def test_loader_writes_and_reruns(tmp_path):
    _require(MAY_4_RUN)
    _require(HALF_IRONMAN)
    db = tmp_path / "test.duckdb"
    files = [(HALF_IRONMAN, "bulk_export"), (MAY_4_RUN, "manual_addition"),
             (MAY_4_RUN, "manual_addition")]  # third entry is a deliberate duplicate

    for _ in range(2):  # second pass proves the load is rerunnable
        rows, log = build_all_rows(files)
        write_warehouse(db, rows, log)

    con = duckdb.connect(str(db), read_only=True)
    count = lambda sql: con.execute(sql).fetchone()[0]

    assert count("SELECT count(*) FROM activities") == 2
    assert count("SELECT count(*) FROM sessions") == 6
    assert count("SELECT count(*) FROM laps") == 8 + 33
    assert count("SELECT count(*) FROM records") == 1958 + 14895
    assert count("SELECT count(*) FROM ingest_log WHERE status = 'loaded'") == 2
    assert count("SELECT count(*) FROM ingest_log WHERE status = 'duplicate'") == 1

    # Every record links to a session of the same activity
    assert count("""
        SELECT count(*) FROM records r JOIN sessions s USING (session_id)
        WHERE r.activity_id <> s.activity_id
    """) == 0
    con.close()
