# Ingestion Guide: FIT → DuckDB

A roadmap for writing the loader yourself. It explains what to build and what to watch out for, but it has no solution code.

## 0. Find your FIT files

After unzipping the Garmin export, look under `DI_CONNECT/`. The activity files are usually inside nested zip files in a folder like `DI-Connect-Uploaded-Files/`. Folder names change between export versions, so explore with `find data/raw/garmin_export -name "*.fit" | head` (unzip the inner archives first).

Wellness data (sleep, resting HR, stress, etc.) lives in JSON files in sibling folders such as `DI-Connect-Wellness/`. Ignore these until Phase 3.

**Checkpoint:** you can count your FIT files, and the count is in the same ballpark as your activity count on Garmin Connect.

## 1. Look at one file before writing a loader

Open one run's FIT file with `fitdecode` in a notebook and print every message type and how many of each there are. Messages you'll care about:

| Message | What it is | Rows per activity |
|---|---|---|
| `file_id` | Device, file type, creation time | 1 |
| `session` | Whole-activity summary: sport, distance, duration, avg HR | 1 (more for multisport, e.g. a triathlon) |
| `lap` | Per-lap/split summary | a few to dozens |
| `record` | Time series, usually one per second: HR, speed, lat/long, altitude, cadence, temp | thousands |
| `event` | Timer start/stop (pauses) | a handful |

**Checkpoint:** you can say which fields appear in `record` for a run and which ones are missing for a pool swim or a strength workout.

## 2. Design the tables before writing code

Write the `CREATE TABLE` statements in `sql/schema.sql` first. Questions to answer:

- What is the primary key of an activity? (The filename? `file_id` time_created + serial number?) How do `session`, `lap`, and `record` rows point back to it?
- Do you keep `record` as one wide table, even though swims have no GPS and strength sessions have almost nothing?
- Which columns do you keep, and which do you throw away?
- Units: store SI (meters, m/s, seconds) and convert only when displaying, or store run-friendly units like min/km?

## 3. Gotchas you will hit

- **Coordinates are in "semicircles"**, not degrees. Look up the conversion; it involves 2^31.
- **Timestamps are UTC.** Local time of day (for questions like "do I run faster in the morning?") needs a timezone offset. Look for `local_timestamp` in the `activity` message.
- **`speed` vs. `enhanced_speed`** (and `altitude` vs. `enhanced_altitude`): newer devices populate the enhanced versions. Pick one rule and apply it consistently.
- **Missing values are normal.** HR drops out, GPS is missing indoors, and treadmill runs have no lat/long. Store NULLs; don't fill them during ingestion.
- **Pauses:** timestamps jump when you stop the watch. Elapsed time and moving time differ for this reason.
- **Multisport files** (triathlon, brick sessions) contain several `session` messages in one file. Your 70.3 file is a good test case.
- **Developer fields** (Connect IQ apps, Stryd, etc.) show up as extra unnamed fields. Decide whether to ignore them.
- **Corrupt or truncated files** exist in every large export. The loader should log and skip them instead of crashing.

## 4. Make it rerunnable

A good loader can be rerun without creating duplicate rows. Options: drop and rebuild everything, or track which files are already loaded in a small `ingest_log` table (filename, hash, loaded_at, status, row counts, error message). The log table also gives you a free audit trail to mention in interviews.

## 5. Verify

- Total distance and duration per activity from your tables should match what Garmin Connect shows, within rounding.
- `SELECT sport, COUNT(*) ... GROUP BY sport` should look like your real training mix.
- Write at least one pytest test that loads a single small FIT file and checks row counts and a few known values.

**Done when:** one command builds `data/warehouse/training.duckdb` from the raw export, it's safe to rerun, and you can query a week of training in SQL.
