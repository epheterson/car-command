"""A connector car's charge the database plugin closed without ever opening.

The plugin opens a session when the car's charging state turns CHARGING, but it looks the
session up newest-start first with a missing start sorting first, so a plug-in that made a
start-less session can leave a real charge with an end, a start level and an end level, and
no start (seen on one car: 23 to 90 %, about 78 kWh). Every page counts a charge from its
start, so that charge was nowhere. This puts the start back from the car's own record: the
first CHARGING state after the cable was plugged in (locked, if it says) and before the end.

A session is filled only when the battery rose at least a point, the car's states say it was
charging, and no other session of the car with a start overlaps it (a fragment of a charge
that is already counted stays as it is). Sessions with no end, or no rise, are left alone.

A charge the plugin never saw at all is made from the recorder's readings (Nov 2026: the
plugin's thread died for two days and an overnight charge, 26 to 90 %, left no row). A run
of Charging readings becomes a session when it has ended, the battery rose, no counted
session overlaps it and no CHARGING state of the plugin is within SLACK of it.

Run in the background by app.py beside the drive rebuild, and by hand as
`make charge-starts FROM=2026-09-04 [VIN=...] [ARGS=--dry-run]`.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime, timedelta

import zonelist

LOG = logging.getLogger("chargestart")

# A charge made from readings has no energy of its own: nothing measured it. Its estimate, the
# battery's rise at the car's own kWh per percent (the median of its measured charges), is kept
# here, so the facts can use it and the page can say it is one.
DDL = """
CREATE TABLE IF NOT EXISTS cc_charge_estimates (
    session_id INTEGER PRIMARY KEY,
    kwh        DOUBLE PRECISION NOT NULL,
    per_pct    DOUBLE PRECISION NOT NULL
)"""
RATIO_RISE = 20.0  # percent: measured charges at least this big set the car's kWh per percent
RATIO_MIN = 3  # ...and at least this many of them
TZ = zonelist.zone(os.environ.get("TZ"))
MIN_RISE = 1.0  # percent: less than this is not a charge to count
SLACK = timedelta(minutes=3)  # the recorder and the plugin poll the same tree a minute apart at most


def plan(sessions: list[dict], charging: list[dict]) -> list[dict]:
    """The starts to fill: [{id, start}]. `sessions` are one car's rows (id, session_start_date,
    session_end_date, plug_connected_date, plug_locked_date, start_level, end_level);
    `charging` its CHARGING state rows (first, last), in time order."""
    started = [(s["session_start_date"], s["session_end_date"]) for s in sessions if s["session_start_date"] is not None]
    out = []
    for s in sessions:
        end, plugged = s["session_end_date"], s["plug_locked_date"] or s["plug_connected_date"]
        if s["session_start_date"] is not None or end is None or plugged is None:
            continue
        if s["start_level"] is None or s["end_level"] is None or s["end_level"] - s["start_level"] < MIN_RISE:
            continue
        first = next((c for c in charging if c["last"] >= plugged and c["first"] < end), None)
        if first is None:
            continue
        start = max(first["first"], plugged)
        if any(a < end and (b is None or b > start) for a, b in started):
            continue  # a fragment of a charge already counted
        out.append({"id": s["id"], "start": start, "end": end, "from": s["start_level"], "to": s["end_level"]})
    return out


def unseen(sessions: list[dict], charging: list[dict], readings: list[dict]) -> list[dict]:
    """Charges to create from the recorder: [{start, end, from, to, lat, lon}]. `readings` are
    the recorder's (at, state, level, latitude, longitude) in time order; a run of Charging
    readings ends at the next reading, whose level is where the charge got to."""
    counted = [(s["session_start_date"], s["session_end_date"]) for s in sessions if s["session_start_date"] is not None]
    out, run = [], []
    for r in readings:
        if r["state"] == "Charging":
            run.append(r)
            continue
        if run:
            start, end = run[0]["at"], r["at"]
            levels = [x["level"] for x in run + [r] if x["level"] is not None]
            seen = any(c["first"] - SLACK <= x["at"] <= (c["last"] or c["first"]) + SLACK for c in charging for x in run)
            overlaps = any(a < end and (b is None or b > start) for a, b in counted)
            if levels and max(levels) - levels[0] >= MIN_RISE and not seen and not overlaps:
                out.append({"start": start, "end": end, "from": levels[0], "to": max(levels), "lat": run[0]["latitude"], "lon": run[0]["longitude"]})
            run = []
    return out  # a run still going is left for a later round


def per_pct(conn, vin: str) -> float | None:
    """The car's kWh per percent: the median over its measured charges of a good size, None with too few."""
    rows = _rows(
        conn,
        "SELECT f.kwh / (c.end_level - c.start_level) AS r FROM charging_sessions c JOIN cc_charge_facts f ON f.session_id = c.id"
        " LEFT JOIN cc_charge_estimates e ON e.session_id = c.id"
        " WHERE c.vin = %s AND e.session_id IS NULL AND f.kwh > 0 AND c.end_level - c.start_level >= %s ORDER BY 1",
        (vin, RATIO_RISE),
    )
    got = [r["r"] for r in rows]
    if len(got) < RATIO_MIN:
        return None
    mid = len(got) // 2
    return got[mid] if len(got) % 2 else (got[mid - 1] + got[mid]) / 2


def _rows(conn, sql: str, args) -> list[dict]:
    cur = conn.execute(sql, args)
    names = [d.name for d in cur.description]
    return [r if isinstance(r, dict) else dict(zip(names, r)) for r in cur.fetchall()]


def run(conn, vin: str, since: datetime, dry_run: bool = False) -> list[dict]:
    """Fill one car's missing starts since `since`; returns what was (or would be) filled."""
    sessions = _rows(
        conn,
        "SELECT id, session_start_date, session_end_date, plug_connected_date, plug_locked_date, start_level, end_level FROM charging_sessions"
        " WHERE vin = %s AND COALESCE(session_end_date, session_start_date, plug_connected_date) >= %s ORDER BY id",
        (vin, since - timedelta(days=1)),
    )
    charging = _rows(
        conn,
        "SELECT first_date AS first, last_date AS last FROM charging_states WHERE vin = %s AND state::text = 'CHARGING' AND last_date >= %s ORDER BY first_date",
        (vin, since - timedelta(days=1)),
    )
    readings = _rows(
        conn,
        "SELECT at, state, level, latitude, longitude FROM cc_positions WHERE vin = %s AND at >= %s AND import_id IS NULL AND state IS NOT NULL ORDER BY at",
        (vin, since - timedelta(days=1)),
    )
    fills = plan(sessions, charging)
    made = [c for c in unseen(sessions, charging, readings) if c["start"] >= since]
    if not dry_run:
        for f in fills:
            conn.execute("UPDATE charging_sessions SET session_start_date = %s WHERE id = %s AND session_start_date IS NULL", (f["start"], f["id"]))
        ratio = per_pct(conn, vin) if made else None
        for c in made:
            new = conn.execute(
                "INSERT INTO charging_sessions (vin, plug_connected_date, session_start_date, session_end_date, start_level, end_level, session_position_latitude, session_position_longitude)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (vin, session_start_date) DO NOTHING RETURNING id",
                (vin, c["start"], c["start"], c["end"], c["from"], c["to"], c["lat"], c["lon"]),
            ).fetchone()
            if new and ratio:
                sid = new["id"] if isinstance(new, dict) else new[0]
                conn.execute("INSERT INTO cc_charge_estimates (session_id, kwh, per_pct) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (sid, (c["to"] - c["from"]) * ratio, ratio))
        conn.commit()
    return fills + made


def line(f: dict, tz=TZ) -> str:
    if "id" not in f:
        return f"charge made from readings: {f['start'].astimezone(tz):%Y-%m-%d %H:%M} to {f['end'].astimezone(tz):%H:%M}, {f['from']:.0f} to {f['to']:.0f} %"
    return f"charge {f['id']}: started {f['start'].astimezone(tz):%Y-%m-%d %H:%M}, to {f['end'].astimezone(tz):%H:%M}, {f['from']:.0f} to {f['to']:.0f} %"


def main(argv: list[str] | None = None) -> int:
    import psycopg

    from driverebuild import connector_cars

    ap = argparse.ArgumentParser(description="fill a connector car's charges that have an end and no start, and make the ones the plugin never saw")
    ap.add_argument("since", help="ISO date or time")
    ap.add_argument("--vin", help="one car (default: every connector car)")
    ap.add_argument("--dry-run", action="store_true", help="list what would be filled and write nothing")
    args = ap.parse_args(argv)
    since = datetime.fromisoformat(args.since)
    if since.tzinfo is None:
        since = since.replace(tzinfo=TZ)
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        if args.dry_run:
            conn.execute("SET TRANSACTION READ ONLY")
        for vin, name in connector_cars(conn, since, args.vin):
            for f in run(conn, vin, since, dry_run=args.dry_run):
                print(f"{name}: {line(f)}")
        if args.dry_run:
            conn.rollback()
    print("dry run: nothing changed" if args.dry_run else "done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
