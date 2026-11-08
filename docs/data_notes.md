# Data Notes: Garmin Export Reconciliation

Notes on what the Garmin bulk export contains, how it lines up with Garmin Connect, and the figuring out discrepancy with one activity that was missing from the bulk export. These notes record how each conclusion was reached, including hypotheses that turned out wrong.

- **Export requested:** October 2026, via garmin.com → Account → Data Management → Export Your Data
- **Device:** Garmin Forerunner 955

## 1. What's in the export

All files live under `DI_CONNECT/`. The folders that matter for this project:

| Folder | Contents | Used for |
|---|---|---|
| `DI-Connect-Uploaded-Files/` | Two zips (`UploadedFiles_0-_Part1.zip`, `Part2.zip`) of raw FIT files | Phase 1 ingestion (activities) |
| `DI-Connect-Fitness/` | `*_summarizedActivities.json`: one summary per activity, split across 3 files of up to 300 activities each | Cross-checking ingestion |
| `DI-Connect-Wellness/`, `DI-Connect-Metrics/` | Sleep, resting HR, endurance/hill scores, etc. (JSON) | Phase 3 enrichment |

The FIT zips are not unzipped in the export. They were extracted into `DI-Connect-Uploaded-Files/fit_files/`.

## 2. FIT file inventory

**Process:** counted zip entries, then counted extracted `.fit` files, then read the `file_id` message (always the first data message) from every file and counted its `type` field. Each file was recorded as *counted*, *failed to parse*, or *no `file_id`*, and the three totals were checked to sum to the file count.

| Step | Count | Notes |
|---|---|---|
| Entries in the two zips | 12,138 | |
| `.fit` files after extraction | 12,137 | One entry was a `.txt` (see below) |
| Parsed successfully | 12,137 | 0 parse failures, 0 files missing `file_id` |

**The `.txt` file:** `<email>_318975297012.txt` is actually a **zip archive**, as identified by inspecting its bytes rather than trusting the extension. It's a watch **settings backup** dated 2025-03-17: `Settings.fit`, ~90 per-sport activity-profile files (all exactly 4,556 bytes), and multisport profiles. It contains no recorded workouts and is excluded.

**File types (`file_id.type`):**

| Type | Count | Meaning | Decision |
|---|---|---|---|
| `monitoring_b` | 5,395 | All-day monitoring (steps, HR, stress) | Skip for Phase 1 |
| `44` | 3,484 | Undocumented Garmin type (not in fitdecode's profile) | Skip |
| `41` | 1,297 | Undocumented | Skip |
| `activity` | **656** | Recorded workouts | **Ingest** |
| `49` | 653 | Undocumented | Skip |
| `68` | 651 | Undocumented | Skip |
| `segment_list` | 1 | Segments | Skip |

Undocumented numeric types are not interpreted, because there's no public spec to check against. Wellness data will come from the JSON instead.

Also excluded: one golf scorecard FIT file in `DI-GOLF/`, which isn't an activity recording.

## 3. Activities by sport

Each activity file's `session` message gives its `sport` and `sub_sport`. Counts use the **first** session in each file:

| sport | sub_sport | Count |
|---|---|---|
| running | generic | 278 |
| training | strength_training | 190 |
| walking | generic | 71 |
| swimming | lap_swimming | 31 |
| running | treadmill | 20 |
| cycling | generic | 16 |
| hiit | generic | 12 |
| cycling | indoor_cycling | 11 |
| generic | generic | 9 |
| training | cardio_training | 5 |
| fitness_equipment | stair_climbing | 5 |
| running | track | 2 |
| swimming | open_water | 2 (one is the 70.3 file) |
| racket | pickleball | 2 |
| hiking | generic | 2 |
| **Total** | | **656** |

- **`generic` / `generic` (9)** = a custom **sauna** activity. **Confirmed:** `session.sport_profile_name` is `'Sauna'` for all 9. (Also consistent with the JSON labeling exactly 9 activities `other`.)
- **`sport_profile_name`** (the activity name on the watch) matches the sport for every example ('Run', 'Pool Swim', 'Track Run', …). It's the most readable activity label available.
- **Strength and cardio** are `sport = training`, distinguished only by `sub_sport`. Both columns are needed.
- Every activity file has at least one `session` message.

## 4. Multisport (70.3 triathlon)

The triathlon is **one FIT file** with **5 `session` messages**: open-water swim, transition, bike, transition, run.

Garmin represents it differently in each source:

| Source | Entries for the triathlon |
|---|---|
| FIT files | 1 file (5 sessions inside) |
| JSON export | 6: 1 `multi_sport` parent + 5 children (each with a `parentId`) |
| Garmin Connect (web) | 6: the "Fayette Multisport" parent plus 5 legs (swim, T1, bike, T2, run), each separately exportable. Checked on the activity page |

**How the levels connect inside the file:**

| Session | Sport | Start (UTC) | `first_lap_index` | `num_laps` |
|---|---|---|---|---|
| 0 | swimming / open_water | 10:48:36 | 0 | 5 |
| 1 | transition | 11:37:32 | 5 | 1 |
| 2 | cycling | 11:41:26 | 6 | 12 |
| 3 | transition | 14:53:37 | 18 | 1 |
| 4 | running | 14:56:40 | 19 | 14 |

- **Sessions → laps:** the file has 33 `lap` messages in order (`message_index` 0–32), and each session covers a range of them (`first_lap_index` to `first_lap_index + num_laps − 1`). The ranges add up to exactly 33 with no gaps or overlaps.
- **Sessions → records:** records have no session or lap field. They link to sessions **by timestamp**: a record belongs to the session where `start_time ≤ timestamp < next session's start_time`. The records span 10:48:36–17:23:28 UTC = 23,692 s, matching the multisport parent's duration in the JSON.
- **Records aren't always one per second:** 14,895 records over 23,692 s. The open-water swim probably logs less often.

**Schema implication:** activities and sessions are different levels of detail. One activity can have several sessions. Laps link to sessions by index range, and records link by timestamp range, assigned during ingestion.

## 4b. Field survey (one example file per sport)

**Process:** for one example file of each of the 15 `(sport, sub_sport)` pairs, recorded which fields had at least one non-empty value in `session`, `lap` and `record` messages, then made a fields × sports table for each level (`notebooks/03_sport_examples.ipynb`).

| Level | Fields with data | Present in every sport |
|---|---|---|
| session | 86 | sport, sub_sport, sport_profile_name, start_time, elapsed/timer time, distance, calories, avg/max HR, `enhanced_avg_speed`, `first_lap_index`, `num_laps` (plus some `unknown_*`) |
| lap | 70 | start_time, elapsed/timer time, distance, calories, avg/max HR, `enhanced_avg_speed`, sport (plus `unknown_155`) |
| record | 28 | only `timestamp` and `heart_rate` (plus `unknown_135`, `unknown_136`) |

**Findings:**
- **Speed and altitude only appear as `enhanced_speed` / `enhanced_altitude`.** These are the 32-bit versions of the original 16-bit fields (which max out around 65.5 m/s and roughly −500 to 12,600 m). The original `speed` / `altitude` never have values in this data. Use the enhanced fields and rename them.
- **GPS** appears for outdoor run, walk, hike, bike, open-water swim and pickleball. It's missing for treadmill, indoor bike, pool and track runs.
- **Running power and running dynamics** (`power`, `stance_time`, `step_length`, `vertical_oscillation`, `vertical_ratio`) appear for running only. `temperature` appears for open water only.
- **Pool swim records have only `timestamp` and `heart_rate`.** Pool distance is in `length` messages (one per pool length). The laps have `num_lengths` / `first_length_index`. A `lengths` table will be needed for pool swims.
- **Strength and HIIT sessions have no `lap` messages**, even though `num_laps = 1`. Don't assume `num_laps` equals the actual lap count. Strength details may be in `set` messages (to check).
- **Power-phase fields** (`avg_left_power_phase`, etc.) show as "present" in every sport, including strength and sauna, so they're probably placeholder values. Present doesn't mean meaningful; check values before keeping a field.
- **Limitation:** one example per sport. A missing field could be specific to that one file, so check a second file before relying on a 0.

**Track runs:** two activities use the 'Track Run' profile (2025-09-14, 1,610 m; 2026-04-24, 5,180 m). **Neither has any GPS records.** At least one was on an indoor track. Their distances are lap-counted, not GPS-measured, so flag them in pace analysis.

## 5. Reconciling activity counts

### Starting point

| Source | Count |
|---|---|
| Garmin Connect app | 661 |
| JSON export (`summarizedActivities`) | 662 |
| FIT files with `type = activity` | 656 |

### Process

1. **First hypothesis: the gap is the triathlon.** It's 1 FIT file but several JSON entries. This explained most of the difference but not all of it.

2. **Compared counts per sport.** The FIT `(sport, sub_sport)` counts were compared with the JSON's `activityType` counts. Every type matched once the triathlon legs were accounted for, **except running: 280 in the JSON vs. 278 in the FIT files.** One extra JSON run is the triathlon's run leg. That left **one JSON run with no FIT file**, which narrowed the search from 656 activities to 279 runs.

3. **Matched runs by start time.** File names can't link the two sources (see §6), so runs were matched on start time:
   - JSON: `activityType == "running"`, excluding entries with a `parentId` (the triathlon leg), with `startTimeGmt` converted from epoch milliseconds to UTC → **279** runs
   - FIT: sessions with `sport == running`, `sub_sport == generic`, in single-session files, using `session.start_time` (already UTC) → **278** runs
   - `pd.merge_asof(direction="nearest", tolerance=2min)` → **exactly 1 unmatched JSON run**: a run on 2026-05-04 22:28:01 UTC ("West Lafayette - Threshold", 4.03 mi, 32:37)

4. **Ruled out hypotheses:**
   - *Entered by hand in Connect:* ruled out. Its `deviceId` (the watch serial number, redacted here) is the same as on all 279 JSON runs, so the watch recorded it.
   - *The mislabeled `.txt` file:* ruled out. It's a settings backup with no recorded workouts (§2).
   - *Activity type edited in Connect, so the FIT file is under a different sport:* ruled out. No FIT session of **any** sport starts within ±24 hours of the run (the nearest is a strength session about 7 hours earlier).
   - *Start times differing by more than the 2-minute tolerance:* ruled out by the same ±24-hour search.

5. **Searched every file, not just activities.** Read `file_id.time_created` from all 12,137 FIT files. Only two were created within 3 hours of the run: a `monitoring_b` file and a type-`44` file created at 23:02:34 UTC, about 2 minutes after the run ended. Neither is an activity file.

6. **Confirmed with a direct download.** The activity was downloaded from Garmin Connect (activity page → Export Original). Its contents match the JSON entry exactly:

   | | Downloaded FIT | JSON entry |
   |---|---|---|
   | sport | running / generic | running |
   | start (UTC) | 2026-05-04 22:28:01 | 2026-05-04 22:28:01 |
   | distance | 6,483.47 m | 648,347 cm |
   | duration | 1,957.48 s | 1,957,484 ms |
   | device serial | matches | matches |

   A SHA-256 hash comparison found **no identical file among the 12,137 exported files.**

### Conclusion

The bulk export **left out the FIT file for one activity** (the 2026-05-04 run). Garmin Connect and the JSON both include it. The file still exists on Garmin's side and was downloaded by hand.

Final reconciliation:

| Source | Triathlon | Other activities | Total |
|---|---|---|---|
| JSON export | 6 | 656 | 662 |
| FIT export | 1 | 655 | 656 |
| FIT export + manual download | 1 | **656** | 657 |

### JSON (662) vs. Connect Lifetime Totals (661)

Connect stores the triathlon the same way as the JSON (parent + 5 legs), and the May 4 run appears in both, so the one-activity difference needed a separate explanation.

**Hypothesis:** Connect's Lifetime Totals leave out the multisport parent. The parent's distance and time are the sum of its legs, so counting both would double-count the race.

**Test:** summed the JSON activities with and without the parent and compared against Connect's Lifetime Totals page (checked 2026-10-28, most recent activity 2026-10-25 in both sources):

| | Connect Lifetime Totals | JSON, all 662 | JSON without the parent |
|---|---|---|---|
| Activities | 661 | 662 | **661** |
| Distance | 2,039.07 mi | 2,109.80 mi | **2,039.07 mi** |
| Time | 523:49:16 | 530:24:07 | **523:49:15** (1 s rounding) |
| Total ascent | 66,037 ft | 68,255 ft | **66,037 ft** |

**Why this is convincing, not a coincidence:**
- The count alone proves nothing, because dropping *any* single activity gives 661.
- Distance narrows it down: 2,109.80 − 2,039.07 = **70.73 mi**, exactly the parent's distance (the full 70.3 course). No ordinary activity is anywhere near that.
- Time and ascent also match exactly at the same time.
- The other option, dropping the 5 legs and keeping the parent, gives the same distance, time and ascent (the parent is the sum of its legs) but leaves **657** activities, not 661. Only "drop the parent" matches all four numbers.

**Conclusion (strongly supported, inferred rather than documented by Garmin):** Connect's Lifetime Totals count the 5 legs and leave out the multisport parent. The difference is a counting rule, not missing data. A side finding: Connect's "Time" matches the JSON `duration` field, not `elapsedDuration` or `movingDuration`.

**Schema implication:** never add up parent and child activities together, or multisport events get double-counted.

**Fix:** the downloaded file is kept in `data/raw/manual_additions/` and not mixed into the export folder, so the raw export stays exactly as delivered and the manual addition is easy to identify.

## 6. Field and unit notes

**FIT files**
- Units are SI no matter what the watch displays: meters, m/s, seconds. Auto-laps of 1609.34 m are 1-mile laps.
- Latitude and longitude are in **semicircles**: `degrees = semicircles × 180 / 2^31`. Convert at ingestion.
- Timestamps are UTC.
- Many message types appear as `unknown_###` (proprietary or undocumented). Skipped.

**JSON (`summarizedActivities`)**
- `startTimeGmt` / `startTimeLocal`: **epoch milliseconds**
- `distance`: **centimeters** (confirmed: 648,347 cm = 4.03 mi, matching Connect)
- `duration`, `elapsedDuration`, `movingDuration`: **milliseconds** (confirmed: 1,957,484 ms = 32:37)
- `elevationGain`: **centimeters** (confirmed by the Lifetime Totals ascent match)
- `calories`: **likely kilojoules**, not kcal (see §7). Use FIT `session.total_calories` (kcal) as the main value
- `deviceId` matches the FIT `file_id.serial_number`

**File naming**
- Bulk export: `<email>_<id>.fit`. The ID is **not** the activity ID.
- Single-activity download: `<activityId>_ACTIVITY.fit`
- Because of this, file names can't link FIT files to JSON entries. Link them on **start time** (and device) instead.

## 7. Open questions

- What the undocumented file types (`41`, `44`, `49`, `68`) contain. The type-44 file written about 2 minutes after the May 4 run suggests a post-activity file, but this is unconfirmed.
- **JSON `calories` units: likely kilojoules, needs one or two more checks.**
  - *Totals:* over the same 661 activities (parent excluded), the JSON sums to 1,238,319 vs. 295,540 in Connect's Lifetime Totals, about **4.19×**. This applies to every activity, so it isn't caused by one large activity like the 70.3. It points to a unit difference.
  - *Single activity (May 4 run):* the FIT `session.total_calories` is **464 kcal**. The JSON `calories` is **1,944.17**, also **4.19×**.
  - *Hypothesis:* the JSON stores **kilojoules** (1 kcal = 4.184 kJ). 1,944.17 kJ ÷ 4.184 = 464.67 kcal, and the FIT value of 464 fits if Garmin rounds down to a whole number. Rounding down every activity would also explain why the ratio comes out slightly above 4.184 rather than exactly equal to it.
  - *To confirm:* compare JSON `calories` ÷ 4.184 with the calories Connect shows for 2–3 more activities of different sports.
  - *Decision for now:* use FIT `total_calories` (kcal). Convert JSON `calories` before using it anywhere.
- Whether strength workouts contain `set` messages (sets, reps, weight), which could become a `sets` table.
- ~~Whether record timestamps are unique within an activity.~~ **Resolved:** no activity has a repeated record timestamp, and records are in time order in every file. `record_index` stays the key anyway (it doesn't depend on that property).
- ~~Whether other activities are also missing their FIT files.~~ **Resolved (§8):** every one of the 661 warehouse sessions matches a JSON entry by start time, so only the May 4 run was missing.

## 8. Warehouse verification (after the first full load)

The loader (`python -m garmin_analytics.ingest.load_fit`) loads 657 activities, 661 sessions, 2,656 laps and 1,330,691 records, with 0 errors in `ingest_log`.

**Counts.** 661 sessions = Connect's Lifetime Totals activity count. Sessions by sport match the counts in §3.

**Integrity checks (all pass):**
- `activities.num_sessions` equals the actual number of session rows for every activity.
- Every lap falls in exactly one session's `[first_lap_index, first_lap_index + num_laps)` range.
- The only records without a `lap_id` (289,609) belong to strength and HIIT sessions, which have no lap messages. Every record in a session that has laps is linked to one.
- The 70.3 splits into 2,936 / 77 / 3,028 / 45 / 8,809 records (swim / T1 / bike / T2 / run), 14,895 in total, matching §4.

**Time.** Total `total_timer_time_s` across sessions = 1,885,756 s = **523:49:16**, matching Connect's Lifetime Totals exactly.

**Distance.** Total session distance = **2,037.75 mi**, vs. **2,039.07 mi** in Connect (and in the JSON, excluding the multisport parent). Matching each session to its JSON entry by start time (within 2 minutes; all 661 matched) shows the whole 1.32 mi gap comes from three treadmill runs:

| Date (UTC) | FIT distance | JSON distance | Difference |
|---|---|---|---|
| 2025-03-25 | 4,842 m | 5,375 m | +533 m |
| 2025-04-06 | 4,209 m | 5,198 m | +990 m |
| 2025-09-11 | 4,628 m | 5,230 m | +602 m |
| **Total** | | | **+2,124 m = 1.32 mi** |

Treadmill distance comes from the watch's wrist-based estimate. These runs were most likely corrected in Connect afterward (treadmill "Calibrate and Save", or an edited distance), which updates Connect's summary but not the original FIT file. Every other session matches within 10 m.

**Implication:** for treadmill runs, FIT distance (and therefore pace) is the watch's estimate. Analyses of pace should either exclude treadmill runs (`sub_sport = 'treadmill'`) or take distance from the JSON for them.

**Stray file.** A single-activity download (`24657822017_ACTIVITY.fit`, the Oct 9 2026 run) had been left loose in `data/raw/garmin_export/`. The loader's duplicate check flagged it (same `activity_id` as a bulk-export file). The loader now only reads the bulk export from `DI-Connect-Uploaded-Files/`, so stray files there are ignored.

## 9. Data quality (Phase 2)

Checks live in `sql/quality_checks.sql` and run automatically at the end of the loader (or alone with `python -m garmin_analytics.quality.run_checks`). Results go into `quality_flags` (one row per session and check) and the `session_quality` view (flag counts plus a 0–100 score: −30 per error, −10 per warning, info is free).

**Thresholds came from the data, not guesses.** Exploration before writing the checks:
- HR is **never NULL** (0 of 1.33M records), so sensor problems show up as *implausible* or *frozen* values, not gaps. HR ranges 34–210 bpm.
- Consecutive HR readings (≤2 s apart) change by 0 bpm at the median, 5 at p99, 13 at p99.9. A change of ≥30 bpm is rare (137 times) → `hr_spike`.
- Identical HR for ≥60 s happens in only 3 sessions → `hr_flatline`.
- Implied running speed between GPS points: p99.99 = 8.8 m/s; cycling max 15 m/s → per-sport limits (running 12, cycling 25, swimming 6, other 8 m/s).
- Session distance matches record distance within 2% for every session that has record-level distance.
- **Max HR 210 (2026-10-07 run) is not flagged on purpose:** HR climbs smoothly 201 → 210 over 6 s at the end of an effort, which looks real, not like a glitch.
- **Rejected check — "cadence lock"** (optical HR latching onto step rate): running HR and cadence (in steps/min) both sit around 160–180, so they overlap naturally; HR was within 2 bpm of cadence on 7% of records in the median run. The check couldn't tell real readings from errors.

**Results (661 sessions):**

| Check | Severity | Sessions | What it means |
|---|---|---|---|
| `hr_spike` | warning | 86 | ≥30 bpm jump within 2 s (137 jumps total) |
| `gps_jump` | warning | 24 | GPS points implying impossible speed (45 points) |
| `gps_missing` | warning | 3 | GPS dropped out partway through an outdoor session |
| `hr_flatline` | warning | 3 | HR frozen ≥60 s (longest: 430 s at 99 bpm, strength 2026-09-18) |
| `lap_count_mismatch` | info | 202 | Strength/HIIT sessions claim 1 lap but write none (Garmin quirk) |
| `estimated_distance` | info | 43 | No GPS: 20 treadmill, 11 indoor cycling, 2 track, 10 runs/walks recorded with GPS off |
| `recording_gap` | info | 32 | Gaps of >60 s between records (40 gaps) |
| `hr_out_of_range`, `distance_mismatch` | error | 0 | Guard checks: none found |

**Scores:** 546 sessions (82.6%) score 100, 114 score 90–99, 1 scores 80. No session has an error.

**Implications for analysis:**
- Pace/speed analyses should exclude `estimated_distance` sessions (43), not only `sub_sport = 'treadmill'` (20): 10 outdoor-profile runs/walks had GPS off.
- HR analyses can keep spike-flagged sessions (a handful of readings each) but should drop the flagged readings themselves or use medians.

**Tested:** `tests/test_quality.py` injects an HR spike, an out-of-range HR, a 1 km GPS teleport and a 10% distance error into real data and checks each is flagged.
