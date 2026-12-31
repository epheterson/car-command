"""A drive or charge deleted in TeslaMate leaves the lists and totals here too.

TeslaMate keeps no note of what was deleted, so the drives and charges it holds are listed (cc_teslamate_rows) and
the list is compared before each rebuild. One gone from it is hidden here, never deleted: Unhide brings it back, and
so does its return to TeslaMate. A deleted drive's readings stay in TeslaMate, where they lose only their drive; one
whose readings are gone too was lost with its database (an old backup put back, another database), and stays here.

One from the last day and a half is not hidden but gone: the live window is TeslaMate's own (history.write_history).
Its row stays, so that its miles do not come back as a drive with no signal (not_gone).

What is hidden is only what TeslaMate brought in and nobody has changed here. More than LIMIT gone at once waits for
an answer on Settings > Cars and sources."""

from __future__ import annotations

from bisect import bisect_left
from datetime import datetime, timedelta

import driveedits

CONFIRM = timedelta(minutes=9)  # gone at two looks this far apart: a restore under way has its tables empty for a while
LIMIT = 5
NEAR = timedelta(minutes=2)  # a replay starts a drive at its first reading, not at TeslaMate's start
MOVED = 0.1  # miles: TeslaMate itself drops a drive that went nowhere when it closes it
OURS = r"^(teslamate-|fill:teslamate:|tm-)"  # the import ids of what TeslaMate brought in
KINDS = ("drive", "charge")

DDL = """
CREATE TABLE IF NOT EXISTS cc_teslamate_rows (
    vin        VARCHAR NOT NULL,
    kind       VARCHAR NOT NULL,                -- 'drive' or 'charge'
    tm_id      BIGINT NOT NULL,
    start_date TIMESTAMPTZ NOT NULL,
    end_date   TIMESTAMPTZ,
    gone_since TIMESTAMPTZ,                     -- first looked for and not found
    settled    BOOLEAN NOT NULL DEFAULT FALSE,  -- dealt with: not hidden again after an Unhide
    hid        INTEGER[] NOT NULL DEFAULT '{}', -- the drives or charges hidden for it
    PRIMARY KEY (vin, kind, start_date)
);
CREATE INDEX IF NOT EXISTS cc_teslamate_rows_gone ON cc_teslamate_rows (vin) WHERE gone_since IS NOT NULL;
"""


def _all(conn, sql: str, args=()) -> list[tuple]:
    return [tuple(r.values()) if isinstance(r, dict) else tuple(r) for r in conn.execute(sql, args).fetchall()]


def check(conn, vin: str, have: dict[str, dict[datetime, tuple]], with_readings, now: datetime) -> bool:
    """Compare what TeslaMate holds (`have`: {kind: {start: (id, end)}}) with the list, and hide here what has gone from it. True when a list or
    total here has changed. `with_readings`: which of these starts still have readings there, by their place. The first
    look only makes the list. The caller commits."""
    driveedits.lock(conn, vin)  # an answer on the page, an edit and an import wait for this, and it for them
    known = _all(conn, "SELECT kind, start_date, tm_id, end_date, gone_since, settled, hid FROM cc_teslamate_rows WHERE vin = %s", (vin,))
    listed, changed, lost, waiting = {(r[0], r[1]) for r in known}, False, [], []
    ids = {kind: {i: a for a, (i, _b) in rows.items()} for kind, rows in have.items()}
    for kind, start, tm_id, end, since, settled, hid in known:
        moved = ids[kind].get(tm_id)
        if start in have[kind]:
            if since is not None:
                changed |= _back(conn, vin, kind, start, hid)
            elif have[kind][start][1] != end:
                conn.execute("UPDATE cc_teslamate_rows SET end_date = %s WHERE vin = %s AND kind = %s AND start_date = %s", (have[kind][start][1], vin, kind, start))
        elif moved is not None and abs(moved - start) < timedelta(hours=1):  # the same one, its start put right
            if since is not None:
                changed |= _back(conn, vin, kind, start, hid)
            _drop(conn, vin, kind, start)
        elif since is None:
            lost.append((kind, start, end))
        elif not settled:
            waiting.append((kind, start, end, since))
    kept = with_readings([s for _k, s, _e in lost])
    for n, (kind, start, end) in enumerate(lost):
        if n in kept and (end is not None or kind == "charge" or _went(conn, vin, start)):
            conn.execute("UPDATE cc_teslamate_rows SET gone_since = %s WHERE vin = %s AND kind = %s AND start_date = %s", (now, vin, kind, start))
        else:
            _drop(conn, vin, kind, start)
    if waiting:  # what the live window took out itself leaves nothing to hide, or to ask about
        ours = {k: _begun(conn, vin, k) for k in KINDS}
        held = [w for w in waiting if _any_in(ours[w[0]], w[1] - NEAR, (w[2] or w[1]) + NEAR)]
        there = {h[:2] for h in held}
        for kind, start, *_ in waiting:
            if (kind, start) not in there:
                _settle(conn, vin, kind, start, [])
        waiting = held
    if len(kept) + len(waiting) <= LIMIT:
        for kind, start, end, since in waiting:
            if now - since >= CONFIRM:
                changed |= _hide(conn, vin, kind, start, end, have[kind])
    new = [(vin, kind, i, a, b) for kind, rows in have.items() for a, (i, b) in rows.items() if (kind, a) not in listed]
    if new:
        cols = [list(c) for c in zip(*new)]
        conn.execute(
            "INSERT INTO cc_teslamate_rows (vin, kind, tm_id, start_date, end_date) SELECT * FROM unnest(%s::text[], %s::text[], %s::bigint[], %s::timestamptz[], %s::timestamptz[]) ON CONFLICT DO NOTHING",
            cols,
        )
    return changed


def _drop(conn, vin: str, kind: str, start: datetime) -> None:
    conn.execute("DELETE FROM cc_teslamate_rows WHERE vin = %s AND kind = %s AND start_date = %s", (vin, kind, start))


def _back(conn, vin: str, kind: str, start: datetime, hid: list[int]) -> bool:
    """It is in TeslaMate again: what was hidden for it shows again."""
    n = conn.execute("DELETE FROM cc_hidden WHERE kind = %s AND ref_id = ANY(%s)", (kind, hid)).rowcount if hid else 0
    conn.execute("UPDATE cc_teslamate_rows SET gone_since = NULL, settled = FALSE, hid = '{}' WHERE vin = %s AND kind = %s AND start_date = %s", (vin, kind, start))
    if n:
        _figures(conn, vin)
    return n > 0


def _figures(conn, vin: str) -> None:
    """The car's recent Wh/mi counts the drives the lists show: worked out again at the next pass."""
    if driveedits._has(conn, "cc_vehicle_facts"):
        conn.execute("UPDATE cc_vehicle_facts SET recent_updated_at = NULL WHERE vin = %s", (vin,))


def _hide(conn, vin: str, kind: str, start: datetime, end: datetime | None, still: dict | list) -> bool:
    """Hide what is held for one gone from TeslaMate, and note it. `still`: the starts TeslaMate has yet, whose drives
    are not this one's though they lie inside it (one left open for days, ended by hand)."""
    lo, hi = start - NEAR, (end or start) + NEAR
    if kind == "drive":  # by where it began in TeslaMate, though a missed start moved ours back (cc_late_starts)
        sql = (
            "SELECT t.id, t.start_date, t.destination_date, COALESCE(l.old_start, t.start_date) AS begun FROM trips t LEFT JOIN cc_late_starts l ON l.trip_id = t.id"
            " WHERE t.vin = %s AND COALESCE(l.old_start, t.start_date) BETWEEN %s AND %s"
        )
    else:
        sql = "SELECT id, session_start_date, session_end_date, session_start_date AS begun FROM charging_sessions WHERE vin = %s AND session_start_date BETWEEN %s AND %s"
    rows = _all(conn, sql, (vin, lo, hi))
    hid = []
    for i, s, e, begun in rows:
        if e is None or (end is not None and e > end + NEAR) or any(abs(begun - t) <= NEAR for t in still):
            continue
        if _teslamates(conn, vin, s, e) and not _changed(conn, vin, kind, i, s, e):
            hid += [r[0] for r in _all(conn, "INSERT INTO cc_hidden (kind, ref_id) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING ref_id", (kind, i))]
    _settle(conn, vin, kind, start, hid)
    if hid:
        _figures(conn, vin)
    return bool(hid)


def _settle(conn, vin: str, kind: str, start: datetime, hid: list[int]) -> None:
    conn.execute("UPDATE cc_teslamate_rows SET settled = TRUE, hid = %s::integer[] WHERE vin = %s AND kind = %s AND start_date = %s", (hid, vin, kind, start))


def _late(conn, vin: str) -> dict[int, datetime]:
    return dict(_all(conn, "SELECT trip_id, old_start FROM cc_late_starts WHERE vin = %s", (vin,)))


def _begun(conn, vin: str, kind: str) -> list[datetime]:
    """When each drive or charge held began in its source, in order."""
    if kind == "charge":
        return [a for (a,) in _all(conn, "SELECT session_start_date FROM charging_sessions WHERE vin = %s ORDER BY 1", (vin,))]
    late = _late(conn, vin)
    return sorted(late.get(i, a) for i, a in _all(conn, "SELECT id, start_date FROM trips WHERE vin = %s", (vin,)))


def _any_in(times: list[datetime], lo: datetime, hi: datetime) -> bool:
    n = bisect_left(times, lo)
    return n < len(times) and times[n] <= hi


def _went(conn, vin: str, start: datetime) -> bool:
    """Whether the drive held from this start got anywhere."""
    sql = "SELECT 1 FROM trips WHERE vin = %s AND start_date BETWEEN %s AND %s AND destination_odometer - start_odometer >= %s LIMIT 1"
    return bool(_all(conn, sql, (vin, start - NEAR, start + NEAR, MOVED)))


def by_hand(conn, kind: str, ref_id: int) -> None:
    """Someone hides or unhides this one: from now on that is theirs, whatever TeslaMate does. Before the change
    itself: a check under way may be showing it again, and is waited for."""
    table = "trips" if kind == "drive" else "charging_sessions"
    conn.execute(f"SELECT pg_advisory_xact_lock(%s, hashtext(vin)) FROM {table} WHERE id = %s", (driveedits.LOCK, ref_id))  # driveedits.lock
    conn.execute("UPDATE cc_teslamate_rows SET hid = array_remove(hid, %s) WHERE kind = %s AND %s = ANY(hid)", (ref_id, kind, ref_id))


def _teslamates(conn, vin: str, a: datetime, b: datetime) -> bool:
    """Whether TeslaMate, and nothing else, brought in this stretch."""
    imports = [i for (i,) in _all(conn, "SELECT id ~ %s FROM cc_imports WHERE vin = %s AND first_at <= %s AND last_at >= %s", (OURS, vin, b, a))]
    other = _all(conn, "SELECT 1 FROM cc_positions WHERE vin = %s AND at BETWEEN %s AND %s AND (import_id IS NULL OR import_id !~ %s) LIMIT 1", (vin, a, b, OURS))
    return bool(imports) and all(imports) and not other


def _changed(conn, vin: str, kind: str, i: int, a: datetime, b: datetime) -> bool:
    """Whether someone added, edited, tagged, noted or paid for this one here: then it is theirs, and stays."""

    def any_row(table: str, where: str, args: tuple) -> bool:
        return driveedits._has(conn, table) and bool(_all(conn, f"SELECT 1 FROM {table} WHERE {where} LIMIT 1", args))

    if any_row("cc_manual", "kind = %s AND ref_id = %s", (kind, i)):
        return True
    if kind == "charge":
        return any_row("cc_chargers", "vin = %s AND start_date = %s AND paid IS NOT NULL", (vin, a))
    return (
        any_row("cc_drive_edits", "a_id = %s OR b_id = %s", (i, i)) or any_row("cc_drive_excluded", "vin = %s AND at BETWEEN %s AND %s", (vin, a, b)) or any_row("cc_drive_tags", "trip_id = %s", (i,))
    )


def not_gone(conn, vin: str, found: list[dict], trips: list[dict]) -> list[dict]:
    """The stretches with no signal (nosignal.plan) but for those where a drive deleted in TeslaMate was: its miles
    are still on the odometer, and would come back as one, or on the start or end of the drive beside it. `trips`:
    the drives held; one still held (hidden) leaves no such hole."""
    if not found:
        return found
    holes, late = [], _late(conn, vin)
    for a, b in _all(conn, "SELECT start_date, COALESCE(end_date, start_date) FROM cc_teslamate_rows WHERE vin = %s AND kind = 'drive' AND gone_since IS NOT NULL", (vin,)):
        if any(abs(late.get(t["id"], t["start"]) - a) <= NEAR for t in trips):
            continue
        before, after = [t["end"] for t in trips if t["end"] is not None and t["end"] <= a + NEAR], [t["start"] for t in trips if t["start"] >= b - NEAR]
        holes.append((max(before, default=a), min(after, default=b)))
    return [g for g in found if not any(lo < g["end"] and hi > g["start"] for lo, hi in holes)]


# ---- the question, when many are gone at once


def asked(conn, now: datetime) -> list[dict]:
    """The cars with more gone than is hidden without asking: [{vin, drives, charges}]."""
    sql = (
        "SELECT vin, COUNT(*) FILTER (WHERE kind = 'drive') AS drives, COUNT(*) FILTER (WHERE kind = 'charge') AS charges FROM cc_teslamate_rows"
        " WHERE gone_since <= %s AND NOT settled GROUP BY vin HAVING COUNT(*) > %s ORDER BY vin"
    )
    return [{"vin": v, "drives": d, "charges": c} for v, d, c in _all(conn, sql, (now - CONFIRM, LIMIT))]


def answer(conn, vin: str, hide: bool, now: datetime) -> bool:
    """Hide them all, or keep them: kept ones leave the list, and are not asked about again. The caller commits."""
    driveedits.lock(conn, vin)
    rows = _all(conn, "SELECT kind, start_date, end_date FROM cc_teslamate_rows WHERE vin = %s AND gone_since <= %s AND NOT settled", (vin, now - CONFIRM))
    still = {k: [s for (s,) in _all(conn, "SELECT start_date FROM cc_teslamate_rows WHERE vin = %s AND kind = %s AND gone_since IS NULL", (vin, k))] for k in KINDS}
    changed = False
    for kind, start, end in rows:
        if hide:
            changed |= _hide(conn, vin, kind, start, end, still[kind])
        else:
            _drop(conn, vin, kind, start)
    return changed
