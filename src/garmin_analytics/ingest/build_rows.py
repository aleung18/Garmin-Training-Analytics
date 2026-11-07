"""Turn parsed FIT messages into rows for the warehouse tables.

Each build_* function returns plain dicts whose keys match the column names in
sql/schema.sql. Nothing here touches DuckDB, so every function can be tested in a
notebook by printing its output.

Typical use for one file:

    messages = get_messages(path, MESSAGE_NAMES)
    activity = build_activity_row(path, messages, source="bulk_export")
    sessions = build_session_rows(messages, activity["activity_id"])
    laps     = build_lap_rows(messages, sessions)
    records  = build_record_rows(messages, activity["activity_id"], sessions, laps)
"""

import bisect
import hashlib
from pathlib import Path

from garmin_analytics.ingest.fit_utils import semicircles_to_degrees

# Message types the build functions need. Pass this to get_messages.
MESSAGE_NAMES = ["file_id", "activity", "session", "lap", "record"]


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------
def _value(message, name):
    """Return a field's value, or None if the field is missing or empty.

    Some messages contain the same field name twice (e.g. enhanced_avg_speed),
    and only one copy holds a value. fitdecode's get_value returns the first
    copy, which may be the empty one, so take the first non-None value.
    """
    for field in message.fields:
        if field.name == name and field.value is not None:
            return field.value
    return None


def _first_value(message, *names):
    """Return the value of the first listed field that has one.

    Used where fitdecode names a field differently by sport, e.g.
    avg_running_cadence (running) vs. avg_cadence (everything else).
    """
    for name in names:
        value = _value(message, name)
        if value is not None:
            return value
    return None


def _cadence(message, whole_names, fraction_name):
    """Whole cadence + fractional part (e.g. 84 + 0.5), in raw FIT units."""
    whole = _first_value(message, *whole_names)
    if whole is None:
        return None
    fraction = _value(message, fraction_name) or 0
    return whole + fraction


def _degrees(message, name):
    return semicircles_to_degrees(_value(message, name))


def _file_sha256(path):
    """SHA-256 of the file's bytes, read in chunks so large files don't load at once."""
    sha = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


# ---------------------------------------------------------------------
# activities: 1 row per file
# ---------------------------------------------------------------------
def build_activity_row(path, messages, source):
    """Build the single activities row for one FIT file.

    source is 'bulk_export' or 'manual_addition'.
    """
    file_id = messages["file_id"][0]
    activity = messages["activity"][0] if messages["activity"] else None

    serial_number = _value(file_id, "serial_number")
    time_created = _value(file_id, "time_created")

    # local_timestamp is local wall-clock time but fitdecode labels it UTC,
    # so subtracting the two raw values gives the offset (e.g. -14400 for EDT).
    tz_offset_s = None
    num_sessions = None
    if activity is not None:
        num_sessions = _value(activity, "num_sessions")
        local_ts = _value(activity, "local_timestamp")
        utc_ts = _value(activity, "timestamp")
        if local_ts is not None and utc_ts is not None:
            tz_offset_s = round((local_ts - utc_ts).total_seconds())

    return {
        "activity_id": f"{serial_number}_{time_created:%Y%m%dT%H%M%SZ}",
        "serial_number": serial_number,
        "time_created": time_created,
        "manufacturer": _value(file_id, "manufacturer"),
        "product": _first_value(file_id, "garmin_product", "product"),
        "num_sessions": num_sessions,
        "tz_offset_s": tz_offset_s,
        "source": source,
        "source_file": Path(path).name,
        "file_hash": _file_sha256(path),
    }


# ---------------------------------------------------------------------
# sessions: 1+ rows per file
# ---------------------------------------------------------------------
def build_session_rows(messages, activity_id):
    """Build one sessions row per session message, in start-time order."""
    sessions = sorted(messages["session"], key=lambda s: _value(s, "start_time"))

    rows = []
    for session_index, s in enumerate(sessions):
        sport = _value(s, "sport")
        rows.append({
            "session_id": f"{activity_id}_{session_index}",
            "activity_id": activity_id,
            "session_index": session_index,

            "sport": sport,
            "sub_sport": _value(s, "sub_sport"),
            "sport_profile_name": _value(s, "sport_profile_name"),

            "start_time": _value(s, "start_time"),
            "total_elapsed_time_s": _value(s, "total_elapsed_time"),
            "total_timer_time_s": _value(s, "total_timer_time"),
            "total_distance_m": _value(s, "total_distance"),
            "total_calories_kcal": _value(s, "total_calories"),

            "avg_heart_rate_bpm": _value(s, "avg_heart_rate"),
            "max_heart_rate_bpm": _value(s, "max_heart_rate"),
            "avg_speed_mps": _value(s, "enhanced_avg_speed"),
            "max_speed_mps": _value(s, "enhanced_max_speed"),

            "first_lap_index": _value(s, "first_lap_index"),
            "num_laps": _value(s, "num_laps"),

            "start_lat_deg": _degrees(s, "start_position_lat"),
            "start_lon_deg": _degrees(s, "start_position_long"),
            "end_lat_deg": _degrees(s, "end_position_lat"),
            "end_lon_deg": _degrees(s, "end_position_long"),

            "total_ascent_m": _value(s, "total_ascent"),
            "total_descent_m": _value(s, "total_descent"),

            "avg_cadence": _cadence(s, ["avg_running_cadence", "avg_cadence"], "avg_fractional_cadence"),
            "max_cadence": _cadence(s, ["max_running_cadence", "max_cadence"], "max_fractional_cadence"),

            "avg_power_w": _value(s, "avg_power"),
            "max_power_w": _value(s, "max_power"),
            "normalized_power_w": _value(s, "normalized_power"),

            "avg_stance_time_ms": _value(s, "avg_stance_time"),
            "avg_step_length_mm": _value(s, "avg_step_length"),
            "avg_vertical_oscillation_mm": _value(s, "avg_vertical_oscillation"),
            "avg_vertical_ratio_pct": _value(s, "avg_vertical_ratio"),

            "pool_length_m": _value(s, "pool_length"),
            "num_lengths": _value(s, "num_lengths"),
            # total_strokes also appears on a cycling session (pedal strokes);
            # the column is for swim strokes only.
            "total_strokes": _value(s, "total_strokes") if sport == "swimming" else None,
            "avg_stroke_distance_m": _value(s, "avg_stroke_distance"),

            "workout_rpe": _value(s, "workout_rpe"),
            "workout_feel": _value(s, "workout_feel"),

            "total_training_effect": _value(s, "total_training_effect"),
            "total_anaerobic_training_effect": _value(s, "total_anaerobic_training_effect"),
        })
    return rows


# ---------------------------------------------------------------------
# laps: 0+ rows per file
# ---------------------------------------------------------------------
def _session_for_lap(message_index, session_rows):
    """Session whose [first_lap_index, first_lap_index + num_laps) contains this lap."""
    for s in session_rows:
        first, n = s["first_lap_index"], s["num_laps"]
        if first is not None and n is not None and first <= message_index < first + n:
            return s["session_id"]
    return None


def build_lap_rows(messages, session_rows):
    """Build one laps row per lap message.

    Raises ValueError if a lap fits no session's lap range, so a file with an
    unexpected structure is noticed instead of loaded with missing links.
    """
    activity_id = session_rows[0]["activity_id"]

    rows = []
    for lap in messages["lap"]:
        message_index = _value(lap, "message_index")
        session_id = _session_for_lap(message_index, session_rows)
        if session_id is None:
            raise ValueError(f"lap {message_index} of {activity_id} fits no session's lap range")

        sport = _value(lap, "sport")
        rows.append({
            "lap_id": f"{activity_id}_{message_index}",
            "session_id": session_id,
            "message_index": message_index,

            "start_time": _value(lap, "start_time"),
            "total_elapsed_time_s": _value(lap, "total_elapsed_time"),
            "total_timer_time_s": _value(lap, "total_timer_time"),
            "total_distance_m": _value(lap, "total_distance"),
            "total_calories_kcal": _value(lap, "total_calories"),

            "avg_heart_rate_bpm": _value(lap, "avg_heart_rate"),
            "max_heart_rate_bpm": _value(lap, "max_heart_rate"),
            "avg_speed_mps": _value(lap, "enhanced_avg_speed"),
            "max_speed_mps": _value(lap, "enhanced_max_speed"),

            "lap_trigger": _value(lap, "lap_trigger"),
            "intensity": _value(lap, "intensity"),
            "wkt_step_index": _value(lap, "wkt_step_index"),

            "start_lat_deg": _degrees(lap, "start_position_lat"),
            "start_lon_deg": _degrees(lap, "start_position_long"),
            "end_lat_deg": _degrees(lap, "end_position_lat"),
            "end_lon_deg": _degrees(lap, "end_position_long"),

            "total_ascent_m": _value(lap, "total_ascent"),
            "total_descent_m": _value(lap, "total_descent"),
            "max_altitude_m": _value(lap, "enhanced_max_altitude"),
            "min_altitude_m": _value(lap, "enhanced_min_altitude"),

            "avg_cadence": _cadence(lap, ["avg_running_cadence", "avg_cadence"], "avg_fractional_cadence"),
            "avg_power_w": _value(lap, "avg_power"),

            "num_lengths": _value(lap, "num_lengths"),
            "first_length_index": _value(lap, "first_length_index"),
            "swim_stroke": _value(lap, "swim_stroke"),
            "total_strokes": _value(lap, "total_strokes") if sport == "swimming" else None,
        })
    return rows


# ---------------------------------------------------------------------
# records: 1000s of rows per file
# ---------------------------------------------------------------------
def build_record_rows(messages, activity_id, session_rows, lap_rows):
    """Build one records row per record message.

    Each record is linked by time:
      * session: the last session whose start_time <= recorded_at
      * lap: the last lap *of that session* whose start_time <= recorded_at,
        or None if the session has no laps or the record comes before its first lap.
    Records before the first session's start are linked to the first session.
    """
    # Session start times, sorted (session_rows already are), for binary search.
    session_starts = [s["start_time"] for s in session_rows]

    # Per session: its laps' start times and IDs, sorted by start time.
    laps_by_session = {s["session_id"]: ([], []) for s in session_rows}
    for lap in sorted(lap_rows, key=lambda l: l["start_time"]):
        starts, ids = laps_by_session[lap["session_id"]]
        starts.append(lap["start_time"])
        ids.append(lap["lap_id"])

    rows = []
    for record_index, r in enumerate(messages["record"]):
        recorded_at = _value(r, "timestamp")

        # bisect_right - 1 = index of the last start <= recorded_at
        i = max(bisect.bisect_right(session_starts, recorded_at) - 1, 0)
        session_id = session_rows[i]["session_id"]

        lap_starts, lap_ids = laps_by_session[session_id]
        j = bisect.bisect_right(lap_starts, recorded_at) - 1
        lap_id = lap_ids[j] if j >= 0 else None

        rows.append({
            "record_id": f"{activity_id}_{record_index}",
            "activity_id": activity_id,
            "session_id": session_id,
            "lap_id": lap_id,
            "record_index": record_index,
            "recorded_at": recorded_at,

            "heart_rate_bpm": _value(r, "heart_rate"),
            "latitude_deg": _degrees(r, "position_lat"),
            "longitude_deg": _degrees(r, "position_long"),
            "distance_m": _value(r, "distance"),
            "speed_mps": _value(r, "enhanced_speed"),
            "altitude_m": _value(r, "enhanced_altitude"),
            "cadence": _cadence(r, ["cadence"], "fractional_cadence"),
            "power_w": _value(r, "power"),

            "stance_time_ms": _value(r, "stance_time"),
            "step_length_mm": _value(r, "step_length"),
            "vertical_oscillation_mm": _value(r, "vertical_oscillation"),
            "vertical_ratio_pct": _value(r, "vertical_ratio"),

            "temperature_c": _value(r, "temperature"),
        })
    return rows
