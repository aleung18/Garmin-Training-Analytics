"""Garmin Training Analytics dashboard.

Run from the repo root (after building the warehouse):

    streamlit run dashboard/app.py

Reads data/warehouse/training.duckdb read-only. Four tabs:
  Overview           training volume by sport over time
  Running            pace, heart rate and aerobic efficiency of outdoor runs
  Data Quality       results of sql/quality_checks.sql
  Activity Explorer  heart rate and pace through a single session

No GPS coordinates are shown anywhere, so screenshots don't reveal locations.
"""

from pathlib import Path

import duckdb
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

DB_PATH = Path(__file__).resolve().parents[1] / "data/warehouse/training.duckdb"
METERS_PER_MILE = 1609.344

st.set_page_config(page_title="Training Analytics", page_icon="📈", layout="wide")


# ---------------------------------------------------------------------
# Colors: validated categorical palette, stepped separately per mode
# ---------------------------------------------------------------------
IS_DARK = getattr(getattr(st.context, "theme", None), "type", "light") == "dark"

SPORT_GROUPS = ["Running", "Strength", "Cycling", "Swimming", "Other"]  # fixed order
if IS_DARK:
    SPORT_COLORS = dict(zip(SPORT_GROUPS, ["#3987e5", "#d95926", "#199e70", "#c98500", "#898781"]))
    GRID, AXIS, INK_2 = "#2c2c2a", "#383835", "#c3c2b7"
else:
    SPORT_COLORS = dict(zip(SPORT_GROUPS, ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#898781"]))
    GRID, AXIS, INK_2 = "#e1e0d9", "#c3c2b7", "#52514e"
PRIMARY = SPORT_COLORS["Running"]
SEVERITY_COLORS = {"error": "#d03b3b", "warning": "#fab219", "info": "#898781"}


def style(fig, height=360, y_title=None, x_title=None):
    """Shared chart chrome: recessive grid, no chart junk, legend on top."""
    has_legend = sum(1 for t in fig.data if t.showlegend is not False) > 1
    fig.update_layout(
        height=height,
        margin=dict(l=8, r=16, t=72 if has_legend else 44, b=8),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="system-ui, -apple-system, Segoe UI, sans-serif", color=INK_2, size=13),
        # Title pinned to the top of the figure; legend sits between it and the plot.
        title=dict(yref="container", y=0.97, yanchor="top", x=0, xanchor="left"),
        legend=dict(orientation="h", yanchor="bottom", y=1.01, xanchor="left", x=0,
                    title=None, traceorder="normal"),
        showlegend=has_legend,
        hoverlabel=dict(font_size=13),
        bargap=0.15,
    )
    fig.update_xaxes(showgrid=False, linecolor=AXIS, title=x_title, ticks="", automargin=True)
    fig.update_yaxes(gridcolor=GRID, zeroline=False, linecolor=AXIS, title=y_title, ticks="",
                     automargin=True)
    return fig


def show(fig, data=None, key=None):
    st.plotly_chart(fig, use_container_width=True, theme=None, key=key)
    if data is not None:
        with st.expander("View data"):
            st.dataframe(data, use_container_width=True, hide_index=True)


def pace_label(min_per_mile):
    if pd.isna(min_per_mile):
        return "–"
    m, s = divmod(round(min_per_mile * 60), 60)
    return f"{m}:{s:02d}/mi"


# ---------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------
@st.cache_data(show_spinner=False)
def load_sessions():
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        return con.execute("""
            SELECT
                s.session_id,
                s.activity_id,
                s.sport,
                s.sub_sport,
                s.sport_profile_name,
                -- local wall-clock time: UTC + the activity's offset
                (s.start_time AT TIME ZONE 'UTC') + to_seconds(coalesce(a.tz_offset_s, 0)) AS local_start,
                CASE s.sport
                    WHEN 'running'  THEN 'Running'
                    WHEN 'training' THEN 'Strength'
                    WHEN 'cycling'  THEN 'Cycling'
                    WHEN 'swimming' THEN 'Swimming'
                    ELSE 'Other'
                END AS sport_group,
                s.total_timer_time_s / 3600.0        AS hours,
                s.total_distance_m / 1609.344        AS miles,
                s.avg_speed_mps,
                s.avg_heart_rate_bpm,
                s.max_heart_rate_bpm,
                s.total_training_effect,
                q.quality_score,
                q.checks_flagged,
                coalesce(q.checks_flagged, '') LIKE '%estimated_distance%' AS estimated_distance
            FROM sessions s
            JOIN activities a USING (activity_id)
            JOIN session_quality q USING (session_id)
            ORDER BY s.start_time
        """).df()
    finally:
        con.close()


@st.cache_data(show_spinner=False)
def load_flags():
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        return con.execute("""
            SELECT f.session_id, f.check_name, f.severity, f.n_affected, f.detail
            FROM quality_flags f
        """).df()
    finally:
        con.close()


@st.cache_data(show_spinner=False)
def load_records(session_id):
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        return con.execute("""
            SELECT recorded_at, heart_rate_bpm, speed_mps, altitude_m, cadence
            FROM records
            WHERE session_id = ?
            ORDER BY record_index
        """, [session_id]).df()
    finally:
        con.close()


if not DB_PATH.exists():
    st.error(f"Warehouse not found at `{DB_PATH}`. Build it first: "
             "`python -m garmin_analytics.ingest.load_fit`")
    st.stop()

sessions = load_sessions()
flags = load_flags()


# ---------------------------------------------------------------------
# Filters (apply to every tab)
# ---------------------------------------------------------------------
st.title("Training Analytics")
st.caption("Garmin Forerunner 955 · FIT files → DuckDB warehouse → SQL quality checks → this dashboard")

first_day = sessions["local_start"].min().date()
last_day = sessions["local_start"].max().date()
f1, f2 = st.columns([2, 3])
with f1:
    date_range = st.date_input("Dates", value=(first_day, last_day),
                               min_value=first_day, max_value=last_day)
with f2:
    chosen_groups = st.multiselect("Sports", SPORT_GROUPS, default=SPORT_GROUPS)

start_day, end_day = (date_range if isinstance(date_range, tuple) and len(date_range) == 2
                      else (first_day, last_day))
view = sessions[
    sessions["sport_group"].isin(chosen_groups)
    & (sessions["local_start"].dt.date >= start_day)
    & (sessions["local_start"].dt.date <= end_day)
]
if view.empty:
    st.info("No sessions match these filters.")
    st.stop()

tab_overview, tab_running, tab_quality, tab_explorer = st.tabs(
    ["Overview", "Running", "Data Quality", "Activity Explorer"])


# ---------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------
with tab_overview:
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Sessions", f"{len(view):,}")
    k2.metric("Training time", f"{view['hours'].sum():,.0f} h")
    k3.metric("Distance", f"{view['miles'].sum():,.0f} mi")
    k4.metric("Avg. weekly time", f"{view['hours'].sum() / max(1, ((end_day - start_day).days + 1) / 7):.1f} h")

    # Weekly hours by sport, stacked
    weekly = (view.assign(week=view["local_start"].dt.to_period("W-SUN").dt.start_time)
                  .groupby(["week", "sport_group"], as_index=False)["hours"].sum())
    fig = go.Figure()
    for group in SPORT_GROUPS:  # fixed order = fixed colors, whatever the filter
        d = weekly[weekly["sport_group"] == group]
        if d.empty:
            continue
        fig.add_bar(x=d["week"], y=d["hours"], name=group,
                    marker=dict(color=SPORT_COLORS[group], line=dict(width=0)),
                    hovertemplate="Week of %{x|%b %d, %Y}<br>" + group + ": %{y:.1f} h<extra></extra>")
    fig.update_layout(barmode="stack", title=dict(text="Weekly training time", x=0, font_size=15))
    show(style(fig, y_title="hours"),
         weekly.pivot(index="week", columns="sport_group", values="hours").fillna(0).round(1).reset_index(),
         key="weekly")

    c1, c2 = st.columns(2)
    with c1:
        by_sport = (view.groupby("sport_group", as_index=False)
                        .agg(sessions=("session_id", "count"), hours=("hours", "sum")))
        by_sport["order"] = by_sport["sport_group"].map(SPORT_GROUPS.index)
        by_sport = by_sport.sort_values("order", ascending=False)
        fig = go.Figure(go.Bar(
            x=by_sport["hours"], y=by_sport["sport_group"], orientation="h",
            marker=dict(color=[SPORT_COLORS[g] for g in by_sport["sport_group"]]),
            text=[f"{h:,.0f} h · {n} sessions" for h, n in zip(by_sport["hours"], by_sport["sessions"])],
            textposition="outside", cliponaxis=False,
            hovertemplate="%{y}: %{x:.1f} h<extra></extra>"))
        fig.update_layout(title=dict(text="Time by sport", x=0, font_size=15), showlegend=False)
        fig.update_xaxes(showticklabels=False, showgrid=False, range=[0, by_sport["hours"].max() * 1.45])
        show(style(fig, height=300), by_sport.drop(columns="order").round(1), key="by_sport")
    with c2:
        monthly = (view[view["sport_group"] == "Running"]
                   .assign(month=lambda d: d["local_start"].dt.to_period("M").dt.start_time)
                   .groupby("month", as_index=False)["miles"].sum())
        fig = go.Figure(go.Bar(
            x=monthly["month"], y=monthly["miles"], marker_color=PRIMARY,
            hovertemplate="%{x|%b %Y}: %{y:.1f} mi<extra></extra>"))
        fig.update_layout(title=dict(text="Monthly running mileage", x=0, font_size=15))
        show(style(fig, height=300, y_title="miles"), monthly.round(1), key="monthly_miles")


# ---------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------
with tab_running:
    runs = view[(view["sport"] == "running") & ~view["estimated_distance"] & (view["miles"] >= 2)].copy()
    st.caption(
        f"{len(runs)} outdoor runs of 2+ miles. Treadmill, track and GPS-off runs are excluded: "
        "their distance is a wrist-based estimate (flagged `estimated_distance` by the quality checks).")
    if runs.empty:
        st.info("No outdoor runs in this selection.")
    else:
        runs["pace_min_mi"] = METERS_PER_MILE / runs["avg_speed_mps"] / 60
        # Aerobic efficiency: meters covered per heartbeat. Higher = fitter at the same effort.
        runs["m_per_beat"] = runs["avg_speed_mps"] * 60 / runs["avg_heart_rate_bpm"]
        runs["pace"] = runs["pace_min_mi"].map(pace_label)

        k1, k2, k3 = st.columns(3)
        k1.metric("Runs", f"{len(runs)}")
        k2.metric("Median pace", pace_label(runs["pace_min_mi"].median()))
        k3.metric("Median avg. HR", f"{runs['avg_heart_rate_bpm'].median():.0f} bpm")

        c1, c2 = st.columns(2)
        with c1:
            fig = go.Figure(go.Scatter(
                x=runs["avg_heart_rate_bpm"], y=runs["pace_min_mi"], mode="markers",
                marker=dict(size=9, color=PRIMARY, opacity=0.75,
                            line=dict(width=1, color="#1a1a19" if IS_DARK else "#fcfcfb")),
                customdata=runs[["local_start", "pace", "miles"]],
                hovertemplate="%{customdata[0]|%b %d, %Y}<br>%{customdata[1]} · %{x} bpm"
                              "<br>%{customdata[2]:.1f} mi<extra></extra>"))
            fig.update_layout(title=dict(text="Pace vs. average heart rate", x=0, font_size=15))
            fig.update_yaxes(autorange="reversed", tickvals=list(range(6, 14)),
                             ticktext=[f"{m}:00" for m in range(6, 14)])
            show(style(fig, y_title="pace (min/mi, faster ↑)", x_title="avg. heart rate (bpm)"),
                 runs[["local_start", "miles", "pace", "avg_heart_rate_bpm"]].round(2), key="pace_hr")
        with c2:
            monthly = (runs.assign(month=runs["local_start"].dt.to_period("M").dt.start_time)
                           .groupby("month", as_index=False)
                           .agg(m_per_beat=("m_per_beat", "median"), runs=("session_id", "count")))
            fig = go.Figure()
            fig.add_scatter(x=runs["local_start"], y=runs["m_per_beat"], mode="markers", name="Each run",
                            marker=dict(size=8, color=PRIMARY, opacity=0.3),
                            hovertemplate="%{x|%b %d, %Y}: %{y:.2f} m/beat<extra></extra>")
            fig.add_scatter(x=monthly["month"] + pd.Timedelta(days=14), y=monthly["m_per_beat"],
                            mode="lines+markers", name="Monthly median",
                            line=dict(width=2, color=PRIMARY), marker=dict(size=8),
                            customdata=monthly["runs"],
                            hovertemplate="%{x|%b %Y}: %{y:.2f} m/beat (%{customdata} runs)<extra></extra>")
            fig.update_layout(title=dict(text="Aerobic efficiency (meters per heartbeat)", x=0, font_size=15))
            show(style(fig, y_title="meters per heartbeat"), monthly.round(3), key="efficiency")
        st.caption("Meters per heartbeat = average speed ÷ average heart rate. "
                   "Rising over time means covering more ground for the same cardiac effort.")


# ---------------------------------------------------------------------
# Data quality
# ---------------------------------------------------------------------
with tab_quality:
    vflags = flags[flags["session_id"].isin(view["session_id"])]
    perfect = (view["quality_score"] == 100).mean()
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Sessions checked", f"{len(view):,}")
    k2.metric("Perfect score (100)", f"{perfect:.1%}")
    k3.metric("Sessions with warnings", f"{vflags.loc[vflags['severity'] == 'warning', 'session_id'].nunique():,}")
    k4.metric("Errors", f"{(vflags['severity'] == 'error').sum():,}")

    c1, c2 = st.columns([3, 2])
    with c1:
        by_check = (vflags.groupby(["check_name", "severity"], as_index=False)
                          .agg(sessions=("session_id", "nunique"))
                          .sort_values("sessions"))
        fig = go.Figure(go.Bar(
            x=by_check["sessions"], y=by_check["check_name"], orientation="h",
            marker_color=[SEVERITY_COLORS[s] for s in by_check["severity"]],
            text=[f"{n} · {s}" for n, s in zip(by_check["sessions"], by_check["severity"])],
            textposition="outside", cliponaxis=False,
            hovertemplate="%{y}: %{x} sessions<extra></extra>"))
        fig.update_layout(title=dict(text="Sessions flagged, by check", x=0, font_size=15), showlegend=False)
        fig.update_xaxes(showticklabels=False, range=[0, max(1, by_check["sessions"].max()) * 1.35])
        show(style(fig, height=330), by_check, key="by_check")
    with c2:
        bins = pd.cut(view["quality_score"], [-1, 69, 89, 99, 100], labels=["< 70", "70–89", "90–99", "100"])
        dist = bins.value_counts().reindex(["100", "90–99", "70–89", "< 70"]).reset_index()
        dist.columns = ["score", "sessions"]
        fig = go.Figure(go.Bar(
            x=dist["score"], y=dist["sessions"], marker_color=PRIMARY,
            text=dist["sessions"], textposition="outside", cliponaxis=False,
            hovertemplate="Score %{x}: %{y} sessions<extra></extra>"))
        fig.update_layout(title=dict(text="Quality score distribution", x=0, font_size=15))
        fig.update_yaxes(showticklabels=False, showgrid=False)
        show(style(fig, height=330), dist, key="score_dist")
    st.caption("Score = 100 − 30 per error − 10 per warning. Info flags (e.g. treadmill distance) cost nothing. "
               "Checks and thresholds: `sql/quality_checks.sql`.")

    st.subheader("Flagged sessions")
    severities = st.multiselect("Severity", ["error", "warning", "info"], default=["error", "warning"])
    table = (vflags[vflags["severity"].isin(severities)]
             .merge(view[["session_id", "local_start", "sport", "quality_score"]], on="session_id")
             .sort_values(["quality_score", "local_start"])
             [["local_start", "sport", "quality_score", "check_name", "severity", "detail"]])
    st.dataframe(table, use_container_width=True, hide_index=True,
                 column_config={"local_start": st.column_config.DatetimeColumn("start", format="YYYY-MM-DD HH:mm")})


# ---------------------------------------------------------------------
# Activity explorer
# ---------------------------------------------------------------------
with tab_explorer:
    options = view.sort_values("local_start", ascending=False)
    labels = {
        r.session_id: f"{r.local_start:%Y-%m-%d %H:%M} · {r.sport_profile_name or r.sport}"
                      + (f" · {r.miles:.1f} mi" if r.miles and r.miles > 0.05 else "")
        for r in options.itertuples()
    }
    session_id = st.selectbox("Session", list(labels), format_func=labels.get)
    s = options.set_index("session_id").loc[session_id]
    rec = load_records(session_id)

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Duration", f"{s['hours'] * 60:.0f} min")
    k2.metric("Distance", f"{s['miles']:.2f} mi" if s["miles"] and s["miles"] > 0 else "–")
    k3.metric("Avg / max HR", f"{s['avg_heart_rate_bpm']:.0f} / {s['max_heart_rate_bpm']:.0f} bpm"
              if pd.notna(s["avg_heart_rate_bpm"]) else "–")
    k4.metric("Quality score", f"{s['quality_score']:.0f}", help=s["checks_flagged"] or "No flags")

    if rec.empty:
        st.info("This session has no record-level data.")
    else:
        rec["minutes"] = (rec["recorded_at"] - rec["recorded_at"].iloc[0]).dt.total_seconds() / 60
        # Two separate charts on a shared x-axis rather than one chart with two y-axes.
        fig = go.Figure(go.Scatter(
            x=rec["minutes"], y=rec["heart_rate_bpm"], mode="lines",
            line=dict(width=2, color=PRIMARY),
            hovertemplate="%{x:.1f} min: %{y} bpm<extra></extra>"))
        fig.update_layout(title=dict(text="Heart rate", x=0, font_size=15), hovermode="x")
        show(style(fig, height=260, y_title="bpm"), key="hr_trace")

        if rec["speed_mps"].notna().any() and s["sport_group"] in ("Running", "Cycling", "Other"):
            smooth = rec["speed_mps"].rolling(15, min_periods=1, center=True).mean()
            if s["sport_group"] == "Running":
                y = (METERS_PER_MILE / smooth / 60).where(smooth > 1.0)  # hide standing still
                title, y_title = "Pace (15 s smoothing)", "min/mi (faster ↑)"
                hover = "%{x:.1f} min: %{y:.2f} min/mi<extra></extra>"
            else:
                y = smooth * 2.236936
                title, y_title = "Speed (15 s smoothing)", "mph"
                hover = "%{x:.1f} min: %{y:.1f} mph<extra></extra>"
            fig = go.Figure(go.Scatter(x=rec["minutes"], y=y, mode="lines",
                                       line=dict(width=2, color=PRIMARY), hovertemplate=hover))
            fig.update_layout(title=dict(text=title, x=0, font_size=15), hovermode="x")
            if s["sport_group"] == "Running":
                # Reversed (faster = up), capped at 16 min/mi so walk breaks don't squash the run.
                fastest = y.min() if y.notna().any() else 6
                fig.update_yaxes(range=[16, max(3, fastest - 0.5)])
            show(style(fig, height=260, y_title=y_title, x_title="minutes"), key="speed_trace")
