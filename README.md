# Garmin Training Analytics

End-to-end analytics on my own endurance training data (Garmin Forerunner 955): raw FIT files → DuckDB warehouse → data-quality checks → EDA and statistical testing → predictive modeling → dashboard.

## Data source

Garmin's official full-account export (garmin.com → Account → Data Management → Export Your Data). No API access or scraping required. Weather is joined in from the free [Open-Meteo historical API](https://open-meteo.com/en/docs/historical-weather-api).

Raw data is personal and is git-ignored. Drop the unzipped export into `data/raw/garmin_export/`.

## Layout

```
data/
  raw/garmin_export/   unzipped Garmin export (FIT files + wellness JSON)
  raw/weather/         cached Open-Meteo responses
  interim/             intermediate parquet files, if useful
  warehouse/           training.duckdb
sql/                   table DDL and analysis queries
src/garmin_analytics/
  ingest/              FIT → DuckDB loader, wellness JSON loader, weather fetcher
  quality/             data-quality checks (GPS jumps, HR spikes, dropouts)
  features/            training load, pace/HR features, weather joins
  models/              predictive models + evaluation
notebooks/             EDA and hypothesis tests, numbered in order
dashboard/             Streamlit app
reports/figures/       exported charts for the write-up
tests/                 pytest tests for ingestion and quality checks
docs/                  design notes (start with ingestion_guide.md)
```

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
```

## Usage

```bash
python -m garmin_analytics.ingest.load_fit   # build the warehouse + run quality checks (~2.5 min)
streamlit run dashboard/app.py               # open the dashboard
python -m pytest                             # tests (data-dependent tests skip without the export)
```

## Dashboard

A Streamlit + Plotly dashboard over the warehouse, with sport and date filters shared across four tabs:

- **Overview**: weekly training time by sport, time by sport, monthly running mileage
- **Running**: pace vs. heart rate and aerobic efficiency (meters per heartbeat) over time, for outdoor runs only (estimated-distance runs are excluded using the quality flags)
- **Data Quality**: sessions flagged per check, quality-score distribution, and a filterable table of flagged sessions
- **Activity Explorer**: heart rate and pace through any single session

No GPS coordinates are displayed, so screenshots don't reveal locations.

![Dashboard overview: weekly training time by sport](reports/figures/dashboard_overview.png)

![Running tab: pace vs. heart rate and aerobic efficiency](reports/figures/dashboard_running.png)

## Roadmap

- [x] **Phase 1: Ingestion.** Parse FIT files into session / lap / record tables in DuckDB (see `docs/ingestion_guide.md`). Build with `python -m garmin_analytics.ingest.load_fit`; verification in `docs/data_notes.md` §8
- [x] **Phase 2: Data quality.** Per-session quality score, flagged GPS/HR anomalies (`sql/quality_checks.sql`); results in `docs/data_notes.md` §9
- [ ] **Phase 3: Enrichment.** Wellness data (sleep, resting HR, HRV) and weather joined onto activities
- [ ] **Phase 4: EDA + inference.** Descriptive stats, hypothesis tests with confidence intervals (e.g. heat vs. HR at fixed pace)
- [ ] **Phase 5: Modeling.** Predict race/effort performance or next-day readiness; time-based train/test split
- [ ] **Phase 6: Dashboard + write-up.** Streamlit dashboard (done: `dashboard/app.py`) and a short findings report
