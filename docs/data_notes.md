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

- **`generic` / `generic` (9)** = a custom **sauna** activity. Supporting evidence: the JSON labels exactly 9 activities `other`, and these match the custom activity used for sauna sessions.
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

**Schema implication:** activities and sessions are different levels of detail. One activity can have several sessions.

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
   - `pd.merge_asof(direction="nearest", tolerance=2min)` → **exactly 1 unmatched JSON run**: activity `22766592791`, 2026-05-04 22:28:01 UTC ("West Lafayette - Threshold", 4.03 mi, 32:37)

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

The bulk export **left out the FIT file for one activity** (2026-05-04 run, activity ID 22766592791). Garmin Connect and the JSON both include it. The file still exists on Garmin's side and was downloaded by hand.

Final reconciliation:

| Source | Triathlon | Other activities | Total |
|---|---|---|---|
| JSON export | 6 | 656 | 662 |
| FIT export | 1 | 655 | 656 |
| FIT export + manual download | 1 | **656** | 657 |

The Garmin Connect app's total (661) is one less than the JSON's (662), even though Connect stores the triathlon the same way as the JSON (parent + 5 legs). The May 4 run appears in Connect, so this difference isn't the missing file. It's a difference in how the app's total is counted, and it doesn't affect the data (see §7).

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
- `deviceId` matches the FIT `file_id.serial_number`

**File naming**
- Bulk export: `<email>_<id>.fit`. The ID is **not** the activity ID.
- Single-activity download: `<activityId>_ACTIVITY.fit`
- Because of this, file names can't link FIT files to JSON entries. Link them on **start time** (and device) instead.

## 7. Open questions

- What the undocumented file types (`41`, `44`, `49`, `68`) contain. The type-44 file written about 2 minutes after the May 4 run suggests a post-activity file, but this is unconfirmed.
- Why the Connect app's activity total (661) is one less than the JSON (662). Connect's activity page shows the triathlon as a parent plus 5 legs, the same as the JSON, so the app's total may leave out multisport parents, or something else may explain it. This doesn't affect ingestion, since every activity in the JSON is accounted for.
- Whether other activities are also missing their FIT files. The by-sport comparison suggests only this one, but a full start-time match across **all** sports (not just running) would confirm it.
