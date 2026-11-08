-- =====================================================================
-- Data-quality checks (Phase 2)
--
-- Run after the loader:  python -m garmin_analytics.quality.run_checks
--
-- Output
--   quality_flags    one row per (session, check) that found something
--   session_quality  view: every session with its flag counts and a 0-100 score
--
-- Severity
--   error    the summary data itself is wrong or inconsistent  (-30 points)
--   warning  some readings are unreliable; analyses may want to filter them (-10 points)
--   info     a known limitation, not a defect (0 points), e.g. treadmill distance
--
-- Thresholds were chosen from the data's actual distributions
-- (see docs/data_notes.md §9), not guessed.
-- =====================================================================

-- ---- Thresholds ------------------------------------------------------
SET VARIABLE hr_min_bpm          = 30;   -- below this isn't a real exercising HR
SET VARIABLE hr_max_bpm          = 230;  -- above this isn't physiologically plausible
SET VARIABLE hr_spike_bpm        = 30;   -- HR change between readings <= 2 s apart
SET VARIABLE hr_flatline_s       = 60;   -- identical HR for this long = sensor stuck
SET VARIABLE distance_tolerance  = 0.02; -- session vs. record distance, relative
SET VARIABLE gps_missing_frac    = 0.10; -- outdoor session missing GPS on >10% of records
SET VARIABLE recording_gap_s     = 60;   -- no records for this long


-- ---- Helpers ---------------------------------------------------------
-- Great-circle distance in meters between two lat/lon points.
CREATE OR REPLACE TEMP MACRO haversine_m(lat1, lon1, lat2, lon2) AS
    2 * 6371000 * asin(sqrt(
        pow(sin(radians(lat2 - lat1) / 2), 2)
        + cos(radians(lat1)) * cos(radians(lat2)) * pow(sin(radians(lon2 - lon1) / 2), 2)
    ));

-- Fastest believable speed (m/s) between two GPS points, by sport.
-- Running p99.99 in this data is 8.8 m/s, cycling max is 15 m/s.
CREATE OR REPLACE TEMP MACRO max_plausible_speed_mps(sport) AS
    CASE sport
        WHEN 'cycling'  THEN 25
        WHEN 'running'  THEN 12
        WHEN 'swimming' THEN 6
        ELSE 8   -- walking, hiking, racket, transition, ...
    END;


-- ---- Output table ----------------------------------------------------
DROP VIEW  IF EXISTS session_quality;
DROP TABLE IF EXISTS quality_flags;

CREATE TABLE quality_flags (
    session_id   VARCHAR NOT NULL REFERENCES sessions (session_id),
    check_name   VARCHAR NOT NULL,
    severity     VARCHAR NOT NULL CHECK (severity IN ('error', 'warning', 'info')),
    n_affected   INTEGER,          -- records (or laps) involved; NULL for session-level checks
    first_at     TIMESTAMPTZ,      -- first affected reading, to jump to it
    detail       VARCHAR,          -- human-readable explanation
    PRIMARY KEY (session_id, check_name)
);


-- =====================================================================
-- Heart rate
-- =====================================================================

-- hr_out_of_range (error): readings outside a physiologically possible range.
INSERT INTO quality_flags
SELECT session_id, 'hr_out_of_range', 'error', count(*), min(recorded_at),
       format('{} readings outside {}-{} bpm (min {}, max {})', count(*),
              getvariable('hr_min_bpm'), getvariable('hr_max_bpm'),
              min(heart_rate_bpm), max(heart_rate_bpm))
FROM records
WHERE heart_rate_bpm < getvariable('hr_min_bpm') OR heart_rate_bpm > getvariable('hr_max_bpm')
GROUP BY session_id;

-- hr_spike (warning): HR jumps too far between readings that are close in time.
-- Optical sensors do this when the watch shifts on the wrist.
INSERT INTO quality_flags
WITH diffs AS (
    SELECT session_id, recorded_at,
           abs(heart_rate_bpm - lag(heart_rate_bpm) OVER w)            AS jump,
           epoch(recorded_at - lag(recorded_at) OVER w)               AS gap_s
    FROM records
    WINDOW w AS (PARTITION BY session_id ORDER BY record_index)
)
SELECT session_id, 'hr_spike', 'warning', count(*), min(recorded_at),
       format('{} HR jumps of >= {} bpm within 2 s (largest {})',
              count(*), getvariable('hr_spike_bpm'), max(jump))
FROM diffs
WHERE gap_s <= 2 AND jump >= getvariable('hr_spike_bpm')
GROUP BY session_id;

-- hr_flatline (warning): HR stuck at exactly one value for too long.
-- "Gaps and islands": start a new group every time HR changes, then measure each group.
INSERT INTO quality_flags
WITH marked AS (
    SELECT session_id, record_index, recorded_at, heart_rate_bpm,
           CASE WHEN heart_rate_bpm IS DISTINCT FROM lag(heart_rate_bpm) OVER w
                THEN 1 ELSE 0 END AS is_change
    FROM records
    WINDOW w AS (PARTITION BY session_id ORDER BY record_index)
),
grouped AS (
    SELECT *, sum(is_change) OVER (PARTITION BY session_id ORDER BY record_index) AS run_id
    FROM marked
),
runs AS (
    SELECT session_id, run_id, any_value(heart_rate_bpm) AS hr, count(*) AS n,
           min(recorded_at) AS run_start,
           epoch(max(recorded_at) - min(recorded_at)) AS secs
    FROM grouped
    GROUP BY session_id, run_id
)
SELECT session_id, 'hr_flatline', 'warning', sum(n), min(run_start),
       format('HR frozen for >= {} s in {} stretch(es), longest {} s at {} bpm',
              getvariable('hr_flatline_s'), count(*), max(secs), arg_max(hr, secs))
FROM runs
WHERE secs >= getvariable('hr_flatline_s')
GROUP BY session_id;


-- =====================================================================
-- GPS
-- =====================================================================

-- gps_jump (warning): consecutive GPS points imply an impossible speed.
-- Typically when the signal is reacquired after tall buildings or tunnels.
INSERT INTO quality_flags
WITH points AS (
    SELECT r.session_id, s.sport, r.recorded_at,
           haversine_m(lag(r.latitude_deg) OVER w, lag(r.longitude_deg) OVER w,
                       r.latitude_deg, r.longitude_deg)              AS step_m,
           epoch(r.recorded_at - lag(r.recorded_at) OVER w)         AS gap_s
    FROM records r JOIN sessions s USING (session_id)
    WHERE r.latitude_deg IS NOT NULL
    WINDOW w AS (PARTITION BY r.session_id ORDER BY r.record_index)
)
SELECT session_id, 'gps_jump', 'warning', count(*), min(recorded_at),
       format('{} GPS points imply > {} m/s for {} (largest jump {} m)',
              count(*), any_value(max_plausible_speed_mps(sport)), any_value(sport),
              round(max(step_m)))
FROM points
WHERE gap_s > 0 AND step_m / gap_s > max_plausible_speed_mps(sport)
GROUP BY session_id;

-- gps_missing (warning): an outdoor session where GPS dropped out partway
-- (missing on > 10% of records, but not all). Sessions with no GPS at all
-- were recorded indoors or with GPS off: see estimated_distance below.
INSERT INTO quality_flags
SELECT r.session_id, 'gps_missing', 'warning',
       count(*) FILTER (WHERE r.latitude_deg IS NULL),
       min(r.recorded_at) FILTER (WHERE r.latitude_deg IS NULL),
       format('GPS missing on {}% of records', round(100 * avg((r.latitude_deg IS NULL)::INT), 1))
FROM records r JOIN sessions s USING (session_id)
WHERE (s.sport, s.sub_sport) IN (('running', 'generic'), ('walking', 'generic'),
                                 ('cycling', 'generic'), ('hiking', 'generic'))
GROUP BY r.session_id
HAVING avg((r.latitude_deg IS NULL)::INT) > getvariable('gps_missing_frac')
   AND count(r.latitude_deg) > 0;


-- =====================================================================
-- Consistency between summary and detail
-- =====================================================================

-- distance_mismatch (error): session total distance disagrees with the
-- distance covered according to its records.
INSERT INTO quality_flags
WITH rec AS (
    SELECT session_id, max(distance_m) - min(distance_m) AS record_distance_m
    FROM records GROUP BY session_id
)
SELECT s.session_id, 'distance_mismatch', 'error', NULL, NULL,
       format('session says {} m, records cover {} m',
              round(s.total_distance_m), round(rec.record_distance_m))
FROM sessions s JOIN rec USING (session_id)
WHERE s.total_distance_m > 0
  AND abs(rec.record_distance_m - s.total_distance_m) / s.total_distance_m
      > getvariable('distance_tolerance');

-- lap_count_mismatch: the session's num_laps vs. the laps actually in the file.
-- Strength/HIIT claim 1 lap but write none: a known Garmin quirk, so 'info'.
-- Any other mismatch is an error.
INSERT INTO quality_flags
WITH actual AS (
    SELECT s.session_id, s.sport, s.num_laps, count(l.lap_id) AS n_laps
    FROM sessions s LEFT JOIN laps l USING (session_id)
    GROUP BY ALL
)
SELECT session_id, 'lap_count_mismatch',
       CASE WHEN n_laps = 0 AND sport IN ('training', 'hiit') THEN 'info' ELSE 'error' END,
       NULL, NULL,
       format('num_laps = {}, laps in file = {}', num_laps, n_laps)
FROM actual
WHERE num_laps IS DISTINCT FROM n_laps;


-- =====================================================================
-- Recording
-- =====================================================================

-- recording_gap (info): long stretches with no records, e.g. the watch was
-- paused, or lost the sensor. Durations and averages over time are affected.
INSERT INTO quality_flags
WITH gaps AS (
    SELECT session_id, recorded_at,
           epoch(recorded_at - lag(recorded_at) OVER (PARTITION BY session_id ORDER BY record_index)) AS gap_s
    FROM records
)
SELECT session_id, 'recording_gap', 'info', count(*), min(recorded_at),
       format('{} gap(s) of > {} s between records, longest {} s',
              count(*), getvariable('recording_gap_s'), round(max(gap_s)))
FROM gaps
WHERE gap_s > getvariable('recording_gap_s')
GROUP BY session_id;

-- estimated_distance (info): distance came from the watch's wrist-based
-- estimate, not GPS, so distance and pace are approximate (see data_notes §8).
-- Either an indoor sub-sport, or a running/walking/cycling/hiking session with
-- distance but not a single GPS point (recorded indoors or with GPS off).
INSERT INTO quality_flags
WITH gps AS (
    SELECT session_id, count(latitude_deg) AS n_gps FROM records GROUP BY session_id
)
SELECT s.session_id, 'estimated_distance', 'info', NULL, NULL,
       CASE WHEN s.sub_sport IN ('treadmill', 'indoor_cycling')
            THEN format('{}: distance and pace are wrist-based estimates', s.sub_sport)
            ELSE 'no GPS recorded: distance and pace are wrist-based estimates'
       END
FROM sessions s JOIN gps USING (session_id)
WHERE s.sub_sport IN ('treadmill', 'indoor_cycling')
   OR (s.sport IN ('running', 'walking', 'cycling', 'hiking')
       AND s.total_distance_m > 0 AND gps.n_gps = 0);


-- =====================================================================
-- Per-session score
-- =====================================================================
CREATE VIEW session_quality AS
SELECT
    s.session_id,
    s.activity_id,
    s.sport,
    s.sub_sport,
    s.start_time,
    count(f.check_name) FILTER (WHERE f.severity = 'error')   AS n_errors,
    count(f.check_name) FILTER (WHERE f.severity = 'warning') AS n_warnings,
    count(f.check_name) FILTER (WHERE f.severity = 'info')    AS n_info,
    greatest(0, 100
        - 30 * count(f.check_name) FILTER (WHERE f.severity = 'error')
        - 10 * count(f.check_name) FILTER (WHERE f.severity = 'warning')
    ) AS quality_score,
    string_agg(f.check_name, ', ' ORDER BY f.check_name) AS checks_flagged
FROM sessions s
LEFT JOIN quality_flags f USING (session_id)
GROUP BY s.session_id, s.activity_id, s.sport, s.sub_sport, s.start_time;
