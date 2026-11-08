-- =====================================================================
-- Garmin Training Analytics: warehouse schema (DuckDB)
--
-- Four tables, from least to most detailed:
--   activities (1 per FIT file) -> sessions -> laps
--                                          \-> records
-- plus ingest_log, the loader's audit trail.
--
-- Conventions
--   * Keys are single VARCHAR columns built as "<part 1>_<part 2>" (no composite keys).
--   * Units are SI and included in column names (_m, _s, _mps, _deg, ...).
--     Conversions to miles / min-per-mile happen at analysis time, never here.
--   * Coordinates are converted from FIT semicircles to degrees at ingestion:
--       degrees = semicircles * 180 / 2^31
--   * All timestamps are UTC (TIMESTAMPTZ). Local time = UTC + activities.tz_offset_s.
--   * Speed and altitude come from the FIT "enhanced_" fields. The original 16-bit
--     speed / altitude fields are never populated in this data (see docs/data_notes.md §4b).
--   * Most measurement columns allow NULL on purpose: availability varies by sport,
--     and sensors drop out. Missing values are flagged by data-quality checks,
--     not rejected at load time. Only identifiers and start times are NOT NULL.
--   * unknown_* (undocumented) FIT fields and placeholder fields (e.g. power phase)
--     are not stored.
--
-- Rerunning: tables are dropped child-first so foreign keys never block the drop,
-- then created parent-first so every REFERENCES target already exists.
-- =====================================================================

-- Quality objects (sql/quality_checks.sql) reference sessions, so drop them first.
DROP VIEW  IF EXISTS session_quality;
DROP TABLE IF EXISTS quality_flags;
DROP TABLE IF EXISTS ingest_log;
DROP TABLE IF EXISTS records;
DROP TABLE IF EXISTS laps;
DROP TABLE IF EXISTS sessions;
DROP TABLE IF EXISTS activities;


-- ---------------------------------------------------------------------
-- ingest_log: one row per activity FIT file the loader attempted.
-- Audit trail: what was loaded, what was skipped, and why.
-- No foreign key to activities: failed files never get an activity row.
-- ---------------------------------------------------------------------
CREATE TABLE ingest_log (
    source_file     VARCHAR NOT NULL,       -- file name only
    source          VARCHAR NOT NULL,       -- 'bulk_export' or 'manual_addition'
    status          VARCHAR NOT NULL CHECK (status IN ('loaded', 'duplicate', 'error')),
    activity_id     VARCHAR,                -- NULL if the file couldn't be parsed
    n_sessions      INTEGER,
    n_laps          INTEGER,
    n_records       INTEGER,
    error           VARCHAR,                -- exception message, or why it was a duplicate
    logged_at       TIMESTAMPTZ NOT NULL DEFAULT current_timestamp
);


-- ---------------------------------------------------------------------
-- activities: one row per FIT activity file (one recording on the watch).
-- Describes the file and recording only. Workout data lives in sessions.
-- Sources: file_id message, activity message, and the file itself.
-- ---------------------------------------------------------------------
CREATE TABLE activities (
    -- "<serial_number>_<time_created as YYYYMMDDTHHMMSSZ>", e.g. "1234567890_20260504T222802Z".
    -- Identifies the recording itself, so it's stable across reruns and across
    -- different copies of the same file (bulk export vs. manual download).
    activity_id     VARCHAR PRIMARY KEY,

    serial_number   BIGINT      NOT NULL,   -- file_id.serial_number (the watch); = JSON deviceId
    time_created    TIMESTAMPTZ NOT NULL,   -- file_id.time_created (recording start), UTC
    manufacturer    VARCHAR,                -- file_id.manufacturer, e.g. 'garmin'
    product         VARCHAR,                -- file_id.product, e.g. 'fr955'

    -- activity.num_sessions: what the file claims. Compare with the actual
    -- number of rows in sessions as a data-quality check.
    num_sessions    INTEGER,

    -- Local time zone offset in seconds, computed as
    -- activity.local_timestamp - activity.timestamp (e.g. -14400 for EDT).
    -- fitdecode labels local_timestamp as UTC even though it's local wall-clock
    -- time, so subtract the raw values rather than converting time zones.
    tz_offset_s     INTEGER,

    -- Where the file came from. 'manual_addition' = downloaded individually from
    -- Garmin Connect because the bulk export left it out (see docs/data_notes.md §5).
    source          VARCHAR     NOT NULL CHECK (source IN ('bulk_export', 'manual_addition')),
    source_file     VARCHAR     NOT NULL,   -- file name only (no directories)

    -- SHA-256 of the file's bytes. Not the ID: used to detect a file whose
    -- contents changed and duplicate copies of the same file.
    file_hash       VARCHAR     NOT NULL,

    loaded_at       TIMESTAMPTZ NOT NULL DEFAULT current_timestamp
);


-- ---------------------------------------------------------------------
-- sessions: one row per session message.
-- Usually 1 per activity. A multisport activity (the 70.3) has several:
-- swim, transition, bike, transition, run.
-- Holds the workout's summary data. Laps and records get sport and
-- profile name by joining here.
-- ---------------------------------------------------------------------
CREATE TABLE sessions (
    session_id      VARCHAR PRIMARY KEY,    -- "<activity_id>_<session_index>"
    activity_id     VARCHAR NOT NULL REFERENCES activities (activity_id),
    session_index   INTEGER NOT NULL,       -- position of the session within its file (0, 1, ...)

    sport               VARCHAR,            -- e.g. 'running', 'training', 'generic'
    sub_sport           VARCHAR,            -- e.g. 'treadmill', 'strength_training'; needed to tell apart types within a sport
    sport_profile_name  VARCHAR,            -- activity name on the watch, e.g. 'Run', 'Sauna'

    start_time          TIMESTAMPTZ NOT NULL,
    total_elapsed_time_s DOUBLE,            -- includes pauses
    total_timer_time_s   DOUBLE,            -- excludes pauses; use this for pace
    total_distance_m     DOUBLE,
    total_calories_kcal  INTEGER,           -- FIT kcal. (JSON calories are likely kJ: don't mix.)

    avg_heart_rate_bpm  SMALLINT,
    max_heart_rate_bpm  SMALLINT,
    avg_speed_mps       DOUBLE,             -- enhanced_avg_speed. May be 0 for non-moving sports (sauna, strength): a "fake zero", filter by sport
    max_speed_mps       DOUBLE,             -- enhanced_max_speed

    -- Which laps belong to this session: message_index in
    -- [first_lap_index, first_lap_index + num_laps). This is what the file claims:
    -- strength and HIIT sessions report num_laps = 1 but contain no lap messages.
    first_lap_index     INTEGER,
    num_laps            INTEGER,

    -- GPS (outdoor sports only), converted from semicircles
    start_lat_deg       DOUBLE,
    start_lon_deg       DOUBLE,
    end_lat_deg         DOUBLE,
    end_lon_deg         DOUBLE,

    total_ascent_m      DOUBLE,
    total_descent_m     DOUBLE,

    -- Raw FIT cadence including the fractional part (avg_cadence + avg_fractional_cadence).
    -- Units depend on sport: strides/min for run/walk (x2 for steps/min), rpm for cycling.
    -- Conversion is done at analysis time, filtered by sport.
    avg_cadence         DOUBLE,
    max_cadence         DOUBLE,

    -- Power: running power from the watch (no cycling power meter in this data)
    avg_power_w         SMALLINT,
    max_power_w         SMALLINT,
    normalized_power_w  SMALLINT,

    -- Running dynamics (running only)
    avg_stance_time_ms          DOUBLE,
    avg_step_length_mm          DOUBLE,
    avg_vertical_oscillation_mm DOUBLE,
    avg_vertical_ratio_pct      DOUBLE,

    -- Swimming (pool swims; per-length detail would go in a future lengths table)
    pool_length_m           DOUBLE,
    num_lengths             INTEGER,
    total_strokes           INTEGER,
    avg_stroke_distance_m   DOUBLE,

    -- Post-workout self-ratings, stored as in FIT (0-100):
    -- workout_rpe = RPE x 10 (50 = 5/10); workout_feel in steps of 25 (0 = very weak ... 100 = very strong)
    workout_rpe         SMALLINT,
    workout_feel        SMALLINT,

    -- Garmin training effect scores (0.0-5.0)
    total_training_effect           DOUBLE,
    total_anaerobic_training_effect DOUBLE,

    UNIQUE (activity_id, session_index)
);


-- ---------------------------------------------------------------------
-- laps: one row per lap message.
-- Some sessions have no laps (strength, HIIT), which is expected.
-- Sport is not stored here: join to sessions.
-- ---------------------------------------------------------------------
CREATE TABLE laps (
    -- "<activity_id>_<message_index>". message_index counts laps across the whole
    -- file (the 70.3 run's laps are 19-32), so it's unique within an activity.
    lap_id          VARCHAR PRIMARY KEY,

    -- Assigned at ingestion: the session whose
    -- [first_lap_index, first_lap_index + num_laps) range contains message_index.
    session_id      VARCHAR NOT NULL REFERENCES sessions (session_id),
    message_index   INTEGER NOT NULL,

    start_time           TIMESTAMPTZ NOT NULL,
    total_elapsed_time_s DOUBLE,
    total_timer_time_s   DOUBLE,
    total_distance_m     DOUBLE,
    total_calories_kcal  INTEGER,

    avg_heart_rate_bpm  SMALLINT,
    max_heart_rate_bpm  SMALLINT,
    avg_speed_mps       DOUBLE,             -- enhanced_avg_speed
    max_speed_mps       DOUBLE,             -- enhanced_max_speed

    -- Why the lap ended: e.g. 'distance' (auto-lap), 'manual' (lap button), 'session_end'
    lap_trigger         VARCHAR,
    -- Effort type in structured workouts: e.g. 'warmup', 'active', 'interval', 'rest', 'cooldown'
    intensity           VARCHAR,
    -- Step of a planned (structured) workout this lap belongs to. Repeats share a step index.
    wkt_step_index      INTEGER,

    start_lat_deg       DOUBLE,
    start_lon_deg       DOUBLE,
    end_lat_deg         DOUBLE,
    end_lon_deg         DOUBLE,

    total_ascent_m      DOUBLE,
    total_descent_m     DOUBLE,
    max_altitude_m      DOUBLE,             -- enhanced_max_altitude
    min_altitude_m      DOUBLE,             -- enhanced_min_altitude

    avg_cadence         DOUBLE,             -- raw FIT cadence incl. fractional part; units by sport (see sessions)
    avg_power_w         SMALLINT,

    -- Pool swimming
    num_lengths         INTEGER,
    first_length_index  INTEGER,
    swim_stroke         VARCHAR,
    total_strokes       INTEGER
);


-- ---------------------------------------------------------------------
-- records: one row per record message (one reading).
-- Usually once per second, but not guaranteed (the 70.3 has 14,895 records over
-- 23,692 s). The largest table: about 1.5-2 million rows. Keep it narrow.
-- ---------------------------------------------------------------------
CREATE TABLE records (
    -- "<activity_id>_<record_index>". record_index = position of the record in
    -- its file, counted by the loader. Timestamps aren't used in the key because
    -- their uniqueness within an activity hasn't been checked (docs/data_notes.md §7).
    record_id       VARCHAR PRIMARY KEY,

    -- activity_id duplicates what session_id already implies. Kept on purpose
    -- (an exception to normalization): it's part of record_id and makes
    -- "all records for an activity" queries simple.
    activity_id     VARCHAR NOT NULL REFERENCES activities (activity_id),

    -- Assigned at ingestion by time: the session where
    -- start_time <= recorded_at < next session's start_time.
    session_id      VARCHAR NOT NULL REFERENCES sessions (session_id),

    -- Assigned at ingestion by lap time ranges. NULL for sessions without laps.
    lap_id          VARCHAR REFERENCES laps (lap_id),

    record_index    INTEGER NOT NULL,
    recorded_at     TIMESTAMPTZ NOT NULL,   -- record.timestamp, UTC (named to avoid the SQL keyword)

    heart_rate_bpm  SMALLINT,               -- nullable: sensor dropouts happen
    latitude_deg    DOUBLE,                 -- converted from semicircles
    longitude_deg   DOUBLE,
    distance_m      DOUBLE,                 -- CUMULATIVE distance so far, not distance per reading
    speed_mps       DOUBLE,                 -- enhanced_speed
    altitude_m      DOUBLE,                 -- enhanced_altitude
    cadence         DOUBLE,                 -- raw FIT cadence + fractional_cadence; units by sport (see sessions)
    power_w         SMALLINT,

    -- Running dynamics
    stance_time_ms          DOUBLE,
    step_length_mm          DOUBLE,
    vertical_oscillation_mm DOUBLE,
    vertical_ratio_pct      DOUBLE,

    temperature_c   SMALLINT                -- open-water swim only, in this data
);
