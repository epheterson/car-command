"""What another source holds that Car Command does not: compared drive by drive, added without touching the rest.

Each source hands over its history a window at a time in the shape an import writes, and each of its drives and
charges is looked for among those held. `run` counts them, or writes the missing ones (history.write_history,
fill=True). A drive counted twice is worse than one left out, so one is missing only when nothing held is near it in
time, no held drive covers its miles on any day, no held one is the same but for the clock, it fits between the
odometer before and after it, and something happened in it. Anything else is left."""

from __future__ import annotations

import logging
import time
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta

import driveedits
import history_writer
from history import INTERVAL_TABLES, HeldChanged, fill_after_import, undo_fill, write_history
from tessie_import import covers, merge

LOG = logging.getLogger("carcommand.missing")
NEAR = timedelta(minutes=30)  # two sources' clocks for one drive can differ this much; its miles then say it is the same
LONGEST = timedelta(days=2)  # no drive or charge runs longer: how far before one a held one that reaches it may begin
SETTLED = timedelta(days=2)  # a rolling source rewrites its last 36 hours, and would take what was added there with it
MIN_MI = 0.1  # the pages leave shorter drives out
QUARTER = timedelta(days=90)  # TeslaFi's summaries are asked for a quarter at a time, this many quiet ones in a row ending it
QUIET = 4
SECOND = timedelta(seconds=1)
MINUTE = timedelta(minutes=1)
CLOCK = timedelta(hours=14)  # the furthest two time zones are apart: a clock read wrong is off by whole quarters of an hour, up to this
MIN_KWH, MIN_RISE = 0.1, 1.0  # a charge that added less of both added nothing
TOP_MPH = 130  # faster than this from end to end is a wrong figure, not a drive
FITS_MI = 0.5  # how far a drive may overlap the odometer of the one before or after it
LISTED = 60  # how many of the missing are named in the result
RUNS = [*INTERVAL_TABLES, "inside_temperatures", "modes", "charging_electrics"]
# (kind, key in a replay, start, end, the figure at its start and end, how far that figure may be off)
KINDS = (
    ("drives", "trips", "start_date", "destination_date", "start_odometer", "destination_odometer", 0.5),
    ("charges", "charging_sessions", "session_start_date", "session_end_date", "start_level", "end_level", 5.0),
)


class OtherWriter(Exception):
    """The car's history was given to another source meanwhile."""


def held(conn, vin: str, lo: datetime, hi: datetime) -> dict:
    """This car's drives and charges near [lo, hi] as (start, end, figure, figure), and the time its states cover."""
    out = {}
    for kind, table, a, b, x, y, _slack in KINDS:
        sql = f"SELECT {a}, COALESCE({b}, {a}), {x}, {y} FROM {table} WHERE vin = %s AND COALESCE({b}, {a}) >= %s AND {a} <= %s ORDER BY {a}"
        out[kind] = _tuples(conn, sql, (vin, lo - NEAR, hi + NEAR))
    # every held drive's odometer, whatever its date: a car drives its miles once
    out["miles"] = _tuples(
        conn,
        "SELECT start_odometer, destination_odometer, start_date, COALESCE(destination_date, start_date) FROM trips WHERE vin = %s AND destination_odometer > start_odometer ORDER BY start_date",
        (vin,),
    )
    out["states"] = _tuples(conn, "SELECT first_date, last_date FROM states WHERE vin = %s AND last_date >= %s AND first_date <= %s", (vin, lo, hi))
    return out


def _tuples(conn, sql: str, args) -> list[tuple]:
    from psycopg.rows import tuple_row

    with conn.cursor(row_factory=tuple_row) as cur:
        return cur.execute(sql, args).fetchall()


def size_of(row: dict, x: str, y: str) -> float | None:
    """A drive's miles or a charge's rise in level; Tessie lists a drive's miles and no odometer."""
    return row[y] - row[x] if row[x] is not None and row[y] is not None else row.get("miles")


def judge(item: tuple, over: list[tuple], near: list[tuple], slack: float) -> str:
    """ "missing", "same" or "differs" for one drive or charge (start, end, figure, figure, size), against the held
    ones it touches and the ones near it that nothing in the source touches."""
    a, b, x, y, size = item
    size = None if size is None else abs(size)
    if over:
        shared = sum((min(h[1], b) - max(h[0], a) for h in over), timedelta())
        if shared * 2 < b - a:
            return "differs"
        if size is None or any(h[2] is None or h[3] is None for h in over):
            return "same"
        return "same" if abs(size - sum(abs(h[3] - h[2]) for h in over)) <= max(slack, size * 0.05) else "differs"
    for h in near if size else ():
        if h[2] is None or h[3] is None:
            continue
        (p, q), (lo, hi) = sorted((h[2], h[3])), sorted((x, y)) if x is not None and y is not None else (None, None)
        if min(hi, q) - max(lo, p) >= size / 2 if lo is not None else abs(q - p - size) <= max(slack, size * 0.05):
            return "same"
    return "missing"


def happened(kind: str, r: dict, size: float | None, took: timedelta) -> bool:
    """Whether the car drove or charged at all, by the source's own figures. One that cannot say how far or how much is not added."""
    if took < timedelta() or size is None:
        return False
    if kind == "charges":
        return size >= MIN_RISE or (r.get("real_charged") or 0) >= MIN_KWH
    return size >= MIN_MI and r.get("max_mph") != 0


def covered(x: float, y: float, miles: list[tuple]) -> bool:
    """Whether held drives already account for half of these odometer miles, whatever day they say it was."""
    done, at = 0.0, x
    for p, q in sorted((m[0], m[1]) for m in miles if m[0] < y and m[1] > x):
        done += max(0.0, min(q, y) - max(p, at))
        at = max(at, min(q, y))
    return done * 2 >= y - x


def fits(a: datetime, b: datetime, x: float, y: float, miles: list[tuple]) -> bool:
    """Whether the odometer runs on from the held drive before it to this one, and from this one to the next."""
    before = max((m for m in miles if m[2] < a), key=lambda m: m[2], default=None)
    after = min((m for m in miles if m[2] >= a), key=lambda m: m[2], default=None)
    return (before is None or before[1] <= x + FITS_MI) and (after is None or after[0] >= y - FITS_MI)


def by_another_clock(a: datetime, b: datetime, x, y, size: float, held: list[tuple], slack: float) -> bool:
    """Whether a held one is this one with its clock read wrong: the hour repeated when summer time ends, or another
    time zone. It began a whole number of quarter hours away, took as long, and has the same figures."""
    for p, q, u, v in held:
        off = abs(p - a)
        if not 0 < off.total_seconds() <= CLOCK.total_seconds() or abs((q - p) - (b - a)) > 2 * MINUTE or u is None or v is None:
            continue
        apart = off % timedelta(minutes=15)
        if min(apart, timedelta(minutes=15) - apart) > 2 * MINUTE:
            continue
        same = abs(u - x) <= slack and abs(v - y) <= slack if x is not None and y is not None else abs(v - u - size) <= max(0.1, size * 0.02)
        if same:
            return True
    return False


def meets(h: tuple, a: datetime, b: datetime) -> bool:
    """Whether a held one shares time with [a, b]. One that ends the second this begins, as a stretch with no signal
    does, is beside it; one of no length needs only to touch."""
    lo, hi = max(h[0], a), min(h[1], b)
    return lo < hi or (lo == hi and (a == b or h[0] == h[1]))


def compare(out: dict, have: dict) -> tuple[list[tuple], int]:
    """The source's drives and charges that are not held, as (start, end, key, row) in time order, and how many differ
    from what is held, or do not fit in it, and are left."""
    gone, differ = [], 0
    miles = have.get("miles") or [(h[2], h[3], h[0], h[1]) for h in have["drives"] if h[2] is not None and h[3] is not None and h[3] > h[2]]
    for kind, key, a, b, x, y, slack in KINDS:
        starts, mine, touched = [h[0] for h in have[kind]], [], set()
        for r in out.get(key) or []:
            size = size_of(r, x, y)
            if r[b] is None or (kind == "drives" and size is not None and size < MIN_MI):
                continue
            around = range(bisect_left(starts, r[a] - LONGEST), bisect_right(starts, r[b] + NEAR))
            over = [i for i in around if meets(have[kind][i], r[a], r[b])]
            touched.update(over)
            mine.append((r, size, over, around))
        for r, size, over, around in mine:
            near = [have[kind][i] for i in around if i not in touched and have[kind][i][1] >= r[a] - NEAR] if not over else []
            is_ = judge((r[a], r[b], r[x], r[y], size), [have[kind][i] for i in over], near, slack)
            if is_ == "missing":
                rest = [h for i, h in enumerate(have[kind]) if i not in touched]
                if not happened(kind, r, size, r[b] - r[a]) or by_another_clock(r[a], r[b], r[x], r[y], size, rest, 1.0 if kind == "charges" else 0.2):
                    continue
                if kind == "drives":
                    odo = r[x] is not None and r[y] is not None
                    if odo and covered(r[x], r[y], miles):
                        continue
                    if (odo and not fits(r[a], r[b], r[x], r[y], miles)) or size > TOP_MPH * (r[b] - r[a] + MINUTE).total_seconds() / 3600:
                        is_ = "differs"
                # a car does not charge and drive at once: more than a minute's rounding of it is another clock
                other = have["charges" if kind == "drives" else "drives"]
                if any(min(h[1], r[b]) - max(h[0], r[a]) > MINUTE for h in other):
                    is_ = "differs"
            differ += is_ == "differs"
            if is_ == "missing":
                gone.append((r[a], r[b], key, r))
    return sorted(gone, key=lambda g: g[0]), differ


def stretches(gone: list[tuple], have: dict) -> list[list[tuple]]:
    """Missing drives and charges side by side, written together with the time between them when nothing is held there."""
    spans = merge([h[:2] for h in have["drives"] + have["charges"]] + [s[:2] for s in have["states"]])
    out: list[list[tuple]] = []
    end = None
    for g in gone:
        if out and (g[0] <= end + 2 * SECOND or not covers(spans, end + SECOND, g[0] - SECOND)):
            out[-1].append(g)
            end = max(end, g[1])
        else:
            out.append([g])
            end = g[1]
    return out


def between(whole: dict, have: dict) -> dict:
    """A stretch to write, its ends moved off the held drives and charges they overlap by a minute's rounding: the
    readings of those stay theirs."""
    lo, hi = whole["first"], whole["last"]
    for h in have["drives"] + have["charges"]:
        if h[0] < lo < h[1] <= lo + MINUTE:
            lo = h[1]
        if hi - MINUTE <= h[0] < hi < h[1]:
            hi = h[0]
    if (lo, hi) == (whole["first"], whole["last"]) or lo >= hi:
        return whole
    runs = {k: [(max(a, lo), min(b, hi), v) for a, b, v in whole.get(k) or [] if (a < hi and b > lo) or (a == b and lo <= a <= hi)] for k in RUNS}
    return {**whole, **runs, "positions": [p for p in whole["positions"] if lo <= p[0] <= hi], "first": lo, "last": hi}


def named(a: datetime, b: datetime, key: str, r: dict) -> dict:
    """One of the missing, for the result's list."""
    if key == "trips":
        return {"at": a.isoformat(), "miles": round(size_of(r, "start_odometer", "destination_odometer") or 0, 1)}
    return {"at": a.isoformat(), "kwh": r.get("real_charged"), "levels": [r["start_level"], r["end_level"]]}


def part(out: dict, group: list[tuple]) -> dict:
    """The replay cut to one stretch: its missing drives and charges, and every reading between its ends."""
    lo, hi = group[0][0], max(g[1] for g in group)
    p = {k: [(max(a, lo), min(b, hi), v) for a, b, v in out.get(k) or [] if (a < hi and b > lo) or (a == b and lo <= a <= hi)] for k in RUNS}
    at = [r[0] for r in out["positions"]]
    p["positions"] = out["positions"][bisect_left(at, lo) : bisect_right(at, hi)]
    for key in ("trips", "charging_sessions"):
        p[key] = [g[3] for g in group if g[2] == key]
    return {**p, "software": [], "first": lo, "last": hi, "rows": len(p["positions"]) + len(group)}


def run(connect, windows, car: dict, source: str, tz, write: bool = False, progress=lambda pct, text: None, detail=None, undo=None, writer: str | None = None) -> dict:
    """Go through a source's `windows` of (from, to, replay or None, percent done), and count what is not held, or add
    it. `car` has vin, name, model and capacity; `source` is the word the import ids carry. `detail(group)` reads a
    stretch in full before it is written, for a source that lists its drives first. `undo(id)` is told each import id
    before it is written, so whoever keeps them for `take_out` has it whatever happens next. An error on the way carries
    what was done by then as `so_far`: each stretch is kept as it is written. `writer`: nobody asked for this, so it
    stops once another source is chosen to write the car's history."""
    got = {"drives": 0, "charges": 0, "miles": 0.0, "differ": 0, "positions": 0, "first": None, "last": None, "known": False, "list": []}
    try:
        _through(got, connect, windows, car, source, tz, write, progress, detail, undo, writer)
    except Exception as err:
        err.so_far = got
        raise
    got["list"].sort(key=lambda n: n["at"], reverse=True)
    return got


def _through(got: dict, connect, windows, car: dict, source: str, tz, write: bool, progress, detail, undo, writer) -> None:
    vin, name = car["vin"], car["name"]
    with connect() as conn:
        got["known"] = bool(_tuples(conn, "SELECT 1 WHERE EXISTS (SELECT 1 FROM trips WHERE vin = %s) OR EXISTS (SELECT 1 FROM charging_sessions WHERE vin = %s)", (vin, vin)))
    undo = undo if got["known"] else None  # a car that was not here would be left behind, empty
    for lo, hi, out, pct in windows:
        progress(pct, f"{'Adding to' if write else 'Comparing'} {name}: {lo:%b %Y}")
        if not out or not out["rows"]:
            continue
        with connect() as conn:
            have = held(conn, vin, lo, hi)
            conn.commit()
            gone, differ = compare(out, have)
            got["differ"] += differ
            groups = stretches(gone, have)
            # everything is read before anything is written: a source that stops answering leaves no half month
            wholes = [detail(g) if detail else part(out, g) for g in groups] if write else groups
            wrote: list[tuple] = []
            for group, whole in zip(groups, wholes):
                if whole is None:
                    continue
                if write:
                    history_writer.lock(conn, vin)
                    driveedits.lock(conn, vin)  # an import still writing takes only this one: what it brings is held once it is done
                    if writer and history_writer.writes(conn, vin, writer) is False:
                        raise OtherWriter("another source writes this car's history now")
                    a, b = group[0][0], max(g[1] for g in group)
                    now = held(conn, vin, a, b)
                    if any(h[0] < b and h[1] > a and h not in have[kind] for kind in ("drives", "charges") for h in now[kind]):
                        conn.commit()  # another writer brought some of it in since; the next check sees the rest
                        continue
                    # Tessie's list has no odometer, its routes do: only now can the miles say they are held on another day
                    if detail and any(None not in (t["start_odometer"], t["destination_odometer"]) and covered(t["start_odometer"], t["destination_odometer"], now["miles"]) for t in whole["trips"]):
                        got["differ"] += len(group)
                        continue
                    whole = {**between(whole, now), "software": []}
                    iid = f"fill:{source}:{vin}:{a:%Y-%m-%dT%H%M%S}:{b:%Y-%m-%dT%H%M%S}"  # both ends: the same id again would clear all the earlier one wrote
                    if undo:
                        undo(iid)
                    try:
                        counts = write_history(conn, vin, name, car.get("make") or "Tesla", car.get("model"), car.get("capacity"), whole, iid, f"{source} gaps", tz, fill=True, undo=bool(undo))
                    except HeldChanged:
                        LOG.warning("%s: a stretch from %s would have changed what is held; left out", source, f"{a:%Y-%m-%d}")
                        got["differ"] += len(group)
                        continue
                    wrote += group
                    got["positions"] += counts.get("cc_positions", 0)
                for a, b, key, r in group:
                    got["drives" if key == "trips" else "charges"] += 1
                    if key == "trips":
                        got["miles"] += size_of(r, "start_odometer", "destination_odometer") or 0
                    if len(got["list"]) < LISTED:
                        got["list"].append(named(a, b, key, r))
                    got["first"], got["last"] = min(got["first"] or a, a), max(got["last"] or b, b)
            if wrote:
                fill_after_import(conn, vin, tz)
                keep_figures(conn, vin, [g[3] for g in wrote if g[2] == "trips" and "max_mph" in g[3]])
                conn.commit()


def take_out(connect, vin: str, ids: list[str]) -> dict:
    """Undo what `run` wrote under these import ids, the last first: how many drives and charges went, and how many
    stretches stay because they were changed since."""
    got = {"drives": 0, "charges": 0, "stay": 0}
    for iid in reversed(ids):
        with connect() as conn:
            history_writer.lock(conn, vin)
            gone = undo_fill(conn, vin, iid)
            conn.commit()
        if gone is None:
            got["stay"] += 1
        else:
            got["drives"], got["charges"] = got["drives"] + gone[0], got["charges"] + gone[1]
    return got


def keep(connect, ids: list[str]) -> None:
    """These stay: what it would take to undo them is dropped."""
    with connect() as conn:
        if _tuples(conn, "SELECT 1 WHERE to_regclass('cc_fill_undo') IS NOT NULL", ()):
            conn.execute("DELETE FROM cc_fill_undo WHERE import_id = ANY(%s)", (ids,))
        conn.commit()


def keep_figures(conn, vin: str, trips: list[dict]) -> None:
    """The top speed, temperature and tag a source's list gives for a drive (TeslaFi's summaries, Tessie)."""
    if trips:
        from teslafi_history import save_trip_facts

        save_trip_facts(conn, vin, trips)


def settled(out: dict | None, lo: datetime, hi: datetime, top: datetime) -> dict | None:
    """Only the drives and charges that begin in [lo, hi) and are over by `top`: a source asked by date hands back more."""
    if out is None:
        return None
    return {**out, **{key: [r for r in out[key] if lo <= r[a] < hi and r[b] is not None and r[b] <= top] for _kind, key, a, b, *_ in KINDS}}


# ---- the sources
def teslamate_windows(tm, car: dict, now: datetime):
    """A TeslaMate car's whole history, a stretch at a time from two days ago back, read as following it reads it."""
    from teslamate_import import replay_tables
    from teslamate_live import TeslaMatePoller

    p, cid = TeslaMatePoller(None, connect=None), car["id"]
    top = now - SETTLED
    hi = history_writer.boundary(top, [(s, e or top) for s, e in p.sessions(tm, cid, top - history_writer.LOOK_BACK, top)])
    first = tm.execute("SELECT MIN(start_date) AS t FROM drives WHERE car_id = %s", (cid,)).fetchone()["t"]
    first = first.replace(tzinfo=now.tzinfo) if first else hi
    while (lo := p.past_start(tm, cid, hi)) is not None and lo < hi:
        tables = p.tables_between(tm, cid, lo, hi)
        some = tables["positions"] or tables["states"] or tables["charges"]
        out = replay_tables(tables, car["vin"], car.get("name") or car["vin"]) if some else None
        yield lo, hi, out, min(99.0, 100 * (top - lo) / max(top - first, timedelta(days=1)))
        hi = lo


def file_windows(out: dict, now: datetime):
    """A TeslaFi export already read, as one window."""
    top = min(out["last"] + SECOND, now - SETTLED)
    if out["first"] < top:
        yield out["first"], top, settled(out, out["first"], top, top), 92


def feed_windows(token: str, vin: str, now: datetime, fetch=None, sleep=None, top: datetime | None = None, over: datetime | None = None):
    """TeslaFi's summaries by the token it is followed with, a quarter at a time from two days ago (or `top`) back,
    until a year of them is empty. `over`: when what is asked for has ended, where that is not `top` itself."""
    import teslafi_history as th

    fetch, sleep = fetch or th.http_fetch, sleep or time.sleep
    top = top or now - SETTLED
    hi, quiet, done = top, 0, 0
    while quiet < QUIET:
        lo = hi - QUARTER
        rows = []
        for command in ("drives", "charges"):
            rows.append(fetch(token, command, (lo - timedelta(days=1)).date(), (hi + timedelta(days=1)).date()))
            sleep(1)
        done += 1
        quiet = 0 if any(rows) else quiet + 1
        yield lo, hi, settled(th.build(*rows, vin, None), lo, hi, over or top), min(95.0, done * 4.0)
        hi = lo


def tessie_windows(fetch, vin: str, name: str, now: datetime):
    """Tessie's lists, a month at a time back, until a year of them is empty. The routes are read when one is added."""
    import tessie_import as ti
    from teslafi_history import build_rows

    top, quiet = now - SETTLED, 0
    for n, (lo, hi) in enumerate(ti.month_windows(top, None)):
        drives, charges = ti.listed(fetch, vin, lo, hi)
        quiet = 0 if drives or charges else quiet + 1
        yield lo, min(hi, top), settled(build_rows(drives, charges, vin, name), lo, min(hi, top), top), min(95.0, n * 1.5)
        if quiet >= ti.STOP_AFTER:
            return


def tessie_detail(fetch, vin: str, name: str):
    import tessie_import as ti

    return lambda group: ti.read_rows(fetch, vin, name, [g[3] for g in group if g[2] == "trips"], [g[3] for g in group if g[2] == "charging_sessions"])[0]
