"""A Tesla, live and free: follow a TeslaMate database.

CarConnectivity has no Tesla connector and Tesla's own API now bills per call, so the
Tesla flow that costs nothing is the logger everyone already runs. TeslaMate streams from
the car and keeps positions, charges, states and software updates in its Postgres; this
reads that database the way the TeslaFi poller reads its feed, replays a rolling window
into Car Command's own tables under one import id per car, and writes the newest
position each minute so the Now page is live. Nothing is written to TeslaMate.

What TeslaMate logged before Car Command followed it comes in behind that, a month at a
time and backwards, for the followed cars only, around whatever another source or a
file holds, so nothing is written twice.

TESLAMATE_DB_URL in stack/.env points at it (postgresql://teslamate:…@host:5432/teslamate).
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import history_writer
import teslamate_gone
from history import _t, fill_after_import, first_logged, write_history
from teslafi_import import USABLE_KWH
from teslamate_import import replay_tables, samples_from_tables

LOG = logging.getLogger("carcommand.teslamate")
DEFAULT_TZ = ZoneInfo("America/Los_Angeles")
WINDOW = timedelta(hours=36)
PAST_STEP = timedelta(days=30)  # a busy month is some 50,000 positions once thinned
AROUND = timedelta(minutes=15)  # after its start: a deleted one's readings. Before it, an old backup's last ones may be
LOOKUPS = 50
PAST_BUDGET_S = 30  # how long one tick may spend on older history, so the newest position stays a minute old

TOUCHING = timedelta(hours=1)  # an import that ends this close to where the next begins leaves nothing out between them

# TeslaMate keeps several positions a second; one each few seconds draws the same line in a fifteenth of the
# rows. Under routematch.SPARSE_GAP_S, or every drive would be matched to the roads as a sparse source's are.
EVERY_S = 5
FOREVER = datetime(9999, 1, 1)
# Each takes the car's id, from when, and up to when. Positions are thinned here, in TeslaMate's database, so the
# rest never crosses the network. Always kept: both ends of a drive and of a pause in one (TeslaMate leaves some
# drives open over several trips), its fastest reading, everything parked, and the row a charge takes its place from.
TABLES = {
    "positions": f"""SELECT * FROM (
        SELECT p.*, ROW_NUMBER() OVER (PARTITION BY drive_id, FLOOR(EXTRACT(EPOCH FROM date) / {EVERY_S}) ORDER BY date) AS nth,
               date - LAG(date) OVER drive AS since_last, LEAD(date) OVER drive - date AS to_next, ROW_NUMBER() OVER (PARTITION BY drive_id ORDER BY speed DESC NULLS LAST, date) = 1 AS fastest
        FROM positions p WHERE car_id = %s AND date >= %s AND date < %s WINDOW drive AS (PARTITION BY drive_id ORDER BY date)) q
        WHERE nth = 1 OR drive_id IS NULL OR fastest OR since_last IS NULL OR to_next IS NULL OR since_last > INTERVAL '1 minute' OR to_next > INTERVAL '1 minute'
           OR id IN (SELECT position_id FROM charging_processes) ORDER BY date""",
    "charges": "SELECT c.* FROM charges c JOIN charging_processes p ON p.id = c.charging_process_id WHERE p.car_id = %s AND c.date >= %s AND c.date < %s ORDER BY c.date",
    "charging_processes": "SELECT * FROM charging_processes WHERE car_id = %s AND (end_date >= %s OR end_date IS NULL) AND start_date < %s ORDER BY start_date",
    "states": "SELECT * FROM states WHERE car_id = %s AND (end_date >= %s OR end_date IS NULL) AND start_date < %s ORDER BY start_date",
    "updates": "SELECT * FROM updates WHERE car_id = %s AND start_date >= %s AND start_date < %s ORDER BY start_date",
}


def import_id(vin: str) -> str:
    return f"teslamate-live:{vin}"


def past_id(vin: str, start: datetime) -> str:
    """One import a stretch of older history: a rolling import's own id would clear every later stretch with it."""
    return f"teslamate-past:{vin}:{start:%Y-%m-%dT%H%M%S}"


def model_name(car: dict) -> str | None:
    """ "Model 3" from TeslaMate's model letter, with the trim when it knows it."""
    letter = (car.get("model") or "").strip().upper()
    base = {"S": "Model S", "3": "Model 3", "X": "Model X", "Y": "Model Y"}.get(letter)
    trim = (car.get("trim_badging") or "").strip()
    return f"{base} {trim}".strip() if base else None


def window_start(now: datetime, floor: datetime | None, resume: datetime | None) -> datetime:
    """36 hours back, opened further to an hour before the last successful rebuild, never before the floor."""
    start = now - WINDOW
    if resume is not None and resume - timedelta(hours=1) < start:
        start = resume - timedelta(hours=1)
    if floor is not None and start < floor:
        start = floor
    return start


def list_cars(tm) -> list[dict]:
    """TeslaMate's cars: what the poller follows, and what Settings lists when a database is added."""
    return [dict(r) for r in tm.execute("SELECT id, vin, name, model, trim_badging FROM cars WHERE vin IS NOT NULL ORDER BY id").fetchall()]


class TeslaMatePoller:
    def __init__(self, db_url: str | None, connect, connect_teslamate=None, interval_s: int = 60, rebuild_every_s: int = 600, tz: ZoneInfo = DEFAULT_TZ) -> None:
        self.db_url = (db_url or "").strip()
        self.connect = connect
        self.connect_teslamate = connect_teslamate or self._connect_teslamate
        self.interval_s, self.rebuild_every_s, self.tz = interval_s, rebuild_every_s, tz
        self.last_rebuild: dict[str, datetime] = {}
        self.last_pos: dict[str, datetime] = {}
        self.stamps: dict[str, tuple | None] = {}  # vin -> sessions_stamp at the last rebuild
        self.on_history = None  # called with the VIN when its stored drives or charges have changed
        self.on_progress = None  # called with the VIN when the drive or charge under way has been read further
        self.readings: dict[str, dict[str, tuple]] = {}  # vin -> the newest reading of a drive and of a charge, a tick ago
        self.past_more = False  # the last tick ran out of time with older history left
        self.past_done: set[str] = set()  # the cars whose older history is all in
        self.past_wait: dict[str, datetime] = {}  # vin -> when to try again after a failure
        self.task: asyncio.Task | None = None
        self.vins: list[str] = []  # the cars to follow; empty follows every car in the database
        self.results: dict[str, tuple[datetime | None, str | None]] = {}  # vin -> (last success, last error), for Settings

    def use(self, db_url: str | None, vins: list[str] | None = None) -> None:
        """A database and the cars to follow, from Settings, while running."""
        if (db_url or "").strip() != self.db_url:  # another database may go back further
            self.past_done, self.past_wait, self.stamps, self.readings = set(), {}, {}, {}
        self.db_url, self.vins = (db_url or "").strip(), list(vins or [])
        if not self.db_url or (self.task and not self.task.done()):
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self.task = asyncio.create_task(self.run())

    def followed(self, cars: list[dict]) -> list[dict]:
        return [c for c in cars if not self.vins or c["vin"] in self.vins]

    def _connect_teslamate(self):
        import psycopg
        from psycopg.rows import dict_row

        return psycopg.connect(self.db_url, row_factory=dict_row, connect_timeout=10)

    # ---- reading TeslaMate
    def cars(self, tm) -> list[dict]:
        return list_cars(tm)

    def tables_since(self, tm, car_id: int, since: datetime, until: datetime | None = None) -> dict[str, list[dict]]:
        until_naive = until.astimezone(timezone.utc).replace(tzinfo=None) if until else FOREVER
        since_naive = since.astimezone(timezone.utc).replace(tzinfo=None)  # TeslaMate's columns are timestamp without time zone, in UTC
        tables = {name: [dict(r) for r in tm.execute(sql, (car_id, since_naive, until_naive)).fetchall()] for name, sql in TABLES.items()}
        # A state that began before the window would make the replay, and so the clear before
        # it, start there, with none of the positions of the drives in between loaded.
        for r in tables["states"]:
            if r.get("start_date") is not None and r["start_date"] < since_naive:
                r["start_date"] = since_naive
        return tables

    def sessions_stamp(self, tm, car_id: int) -> tuple | None:
        """The newest drive to end, and the newest charge to begin and to end: a different answer means there is
        something to read. Not a drive's start: read then, it would stand as a drive of no miles."""
        rows = tm.execute(
            "SELECT (SELECT MAX(end_date) FROM drives WHERE car_id = %s) AS drive, c.begun, c.ended FROM (SELECT MAX(id) AS begun, MAX(end_date) AS ended FROM charging_processes WHERE car_id = %s) c",
            (car_id, car_id),
        ).fetchall()
        return tuple(dict(rows[0]).values()) if rows else None

    def held_there(self, tm, car_id: int) -> dict[str, dict[datetime, tuple]]:
        """Every drive and charge TeslaMate holds for a car: {kind: {start: (id, end)}}."""
        out = {}
        for kind, table in (("drive", "drives"), ("charge", "charging_processes")):
            rows = [dict(r) for r in tm.execute(f"SELECT id, start_date, end_date FROM {table} WHERE car_id = %s AND start_date IS NOT NULL", (car_id,)).fetchall()]
            out[kind] = {r["start_date"].replace(tzinfo=timezone.utc): (r["id"], r["end_date"] and r["end_date"].replace(tzinfo=timezone.utc)) for r in rows}
        return out

    def with_readings(self, tm, car_id: int, starts: list[datetime]) -> set[int]:
        """Which of these still have readings from their start on, by their place in the list. One query each, planned
        for its own times (never prepared): planned for any, TeslaMate's index on them goes unused and it reads every
        position. Of very many, a few spread among them speak for all."""
        asked = range(0, len(starts), max(1, -(-len(starts) // LOOKUPS)))
        sql = "SELECT 1 FROM positions WHERE car_id = %s AND date BETWEEN %s AND %s LIMIT 1"
        at = [t.astimezone(timezone.utc).replace(tzinfo=None) for t in starts]
        found = {n for n in asked if tm.execute(sql, (car_id, at[n], at[n] + AROUND), prepare=False).fetchone()}
        return found if len(starts) <= LOOKUPS else set(range(len(starts))) if len(found) == len(asked) else set()

    def moved_on(self, tm, vin: str, car_id: int, p: dict | None) -> bool:
        """Whether the drive or charge under way has a newer reading than a tick ago, or the drive has just ended. Its
        readings say so, not a missing end: TeslaMate never closes some of them. A charge's first counts: it comes
        seconds after the charge opens, and a tick between the two found nothing to read."""
        now = {}
        if p and p.get("drive_id"):
            now["drive"] = (p["drive_id"], p["date"])
        c = tm.execute("SELECT p.id, (SELECT MAX(date) FROM charges WHERE charging_process_id = p.id) AS at FROM charging_processes p WHERE car_id = %s ORDER BY id DESC LIMIT 1", (car_id,)).fetchone()
        if c and c["at"]:
            now["charge"] = (c["id"], c["at"])
        before, self.readings[vin] = self.readings.get(vin), now
        if before is None:
            return False
        on, drive = before.get("drive"), now.get("drive")
        ended = on and p and not drive
        return now.get("charge") != before.get("charge") or bool(ended or (on and drive and drive[0] == on[0] and drive[1] > on[1]))

    def is_writer(self, vin: str) -> bool:
        with self.connect() as conn:
            return history_writer.writes(conn, vin, "teslamate") is not False

    def newest_position(self, tm, car_id: int) -> dict | None:
        r = tm.execute("SELECT date, latitude, longitude, odometer, battery_level, speed, drive_id FROM positions WHERE car_id = %s ORDER BY date DESC LIMIT 1", (car_id,)).fetchone()
        return dict(r) if r else None

    def spans(self, vin: str, since: datetime) -> list[tuple[datetime, datetime]]:
        """TeslaMate's own drives and charges for this car since `since`, as (start, end) in
        UTC, one still under way ending now: what a handover to it must not cut."""
        since_naive = since.astimezone(timezone.utc).replace(tzinfo=None)
        now = datetime.now(timezone.utc)

        def aware(t):
            return None if t is None else (t if t.tzinfo else t.replace(tzinfo=timezone.utc))

        with self.connect_teslamate() as tm:
            car = next((c for c in self.cars(tm) if c["vin"] == vin), None)
            if car is None:
                return []
            rows = []
            for table in ("drives", "charging_processes"):
                rows += [dict(r) for r in tm.execute(f"SELECT start_date, end_date FROM {table} WHERE car_id = %s AND (end_date >= %s OR end_date IS NULL)", (car["id"], since_naive)).fetchall()]
        return [(aware(r["start_date"]), aware(r["end_date"]) or now) for r in rows if r["start_date"] is not None]

    # ---- writing ours
    def rebuild(self, vin: str, car: dict, tables: dict, now: datetime, floor: datetime | None) -> dict | None:
        samples = samples_from_tables(tables, vin, car.get("name") or vin)
        if not samples:
            return None
        out = replay_tables(tables, vin, car.get("name") or vin)
        model = model_name(car)
        with self.connect() as conn:
            history_writer.lock(conn, vin)
            if history_writer.writes(conn, vin, "teslamate") is False:
                conn.commit()
                self.last_rebuild[vin] = now
                return None  # another source writes this car's history
            counts = write_history(conn, vin, car.get("name") or vin, "Tesla", model, USABLE_KWH.get(model or ""), out, import_id(vin), "teslamate live", self.tz, rolling=True)
            fill_after_import(conn, vin, self.tz)
            conn.execute("CREATE TABLE IF NOT EXISTS cc_state (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute(
                "INSERT INTO cc_state (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (f"teslamate_rebuild:{vin}", f"ok {now.isoformat()} positions={counts.get('cc_positions', 0)}"),
            )
            conn.commit()
        self.last_rebuild[vin] = now
        return counts

    def floors(self, vin: str) -> tuple[datetime | None, datetime | None]:
        """(the end of every other import for this car, how far this poller got last time)."""
        with self.connect() as conn:
            other = conn.execute("SELECT MAX(last_at) AS t FROM cc_imports WHERE vin = %s AND id <> %s", (vin, import_id(vin))).fetchone()
            mine = conn.execute("SELECT last_at AS t FROM cc_imports WHERE id = %s", (import_id(vin),)).fetchone()
        return (other["t"] if other else None), (mine["t"] if mine else None)

    def open_window(self, vin: str, start: datetime, floor: datetime | None) -> datetime:
        with self.connect() as conn:
            return history_writer.open_window(conn, vin, start, floor)

    def record_position(self, vin: str, p: dict, now: datetime) -> bool:
        """The newest TeslaMate position into cc_positions, once, so Now shows the car where it is."""
        at = p["date"] if p["date"].tzinfo else p["date"].replace(tzinfo=timezone.utc)
        if self.last_pos.get(vin) == at or p.get("latitude") is None:
            return False
        state = "DRIVING" if p.get("drive_id") else "PARKED"
        with self.connect() as conn:
            if history_writer.writes(conn, vin, "teslamate") is False:
                return False  # the position is history: only the car's writer keeps it
            conn.execute(
                "INSERT INTO cc_positions (vin, at, latitude, longitude, level, odometer, state, speed, import_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (
                    vin,
                    at,
                    p["latitude"],
                    p["longitude"],
                    p.get("battery_level"),
                    (p["odometer"] * 0.621371) if p.get("odometer") is not None else None,
                    state,
                    (p["speed"] * 0.621371) if p.get("speed") is not None else None,
                    import_id(vin),
                ),
            )
            conn.commit()
        self.last_pos[vin] = at
        return True

    # ---- older history
    def past_from(self, tm, vin: str, car_id: int) -> tuple[datetime | None, datetime | None]:
        """Where the next stretch of older history ends (everything from there on is stored), and where the
        import before it ends: a file loaded years ago holds its own time, not the time since. No end while
        a drive or charge that began before the live window is still going, before the first rebuild, or
        while another source writes the car."""
        with self.connect() as conn:
            if history_writer.writes(conn, vin, "teslamate") is False:
                return None, None  # another source writes this car's history: nothing to read a month for
            kept = _t(conn.execute("SELECT value FROM cc_state WHERE key = %s", (f"teslamate_past:{vin}",)).fetchone())
            held = [_t(r) for r in conn.execute("SELECT first_at, last_at FROM cc_imports WHERE vin = %s AND first_at IS NOT NULL AND last_at IS NOT NULL", (vin,)).fetchall()]
            mine = _t(conn.execute("SELECT first_at FROM cc_imports WHERE id = %s", (import_id(vin),)).fetchone())
            logged = None if kept else first_logged(conn, vin)
        if mine is None or mine[0] is None:
            return None, None
        hi = datetime.fromisoformat(kept[0]) if kept else min(mine[0], logged or mine[0])
        for a, b in sorted(held, key=lambda r: r[1], reverse=True):
            if a < hi <= b + TOUCHING:
                hi = a
        floor = max((b for _a, b in held if b + TOUCHING < hi), default=None)
        if kept or hi < mine[0]:
            return hi, floor
        # the first live window opened wherever 36 hours back was: a drive or charge it cut is read whole
        while True:
            over = [e for s, e in self.sessions(tm, car_id, hi, hi) if s < hi]
            if any(e is None for e in over):
                return None, None
            if not over:
                return hi, floor
            hi = max(over) + history_writer.CUT

    def sessions(self, tm, car_id: int, a: datetime, b: datetime) -> list[tuple[datetime, datetime | None]]:
        """TeslaMate's drives and charges touching [a, b], as (start, end) in UTC; no end for one still going.
        TeslaMate never closes some of them: one with a later one after it, or days old, is over, not under way."""
        lo, hi = (t.astimezone(timezone.utc).replace(tzinfo=None) for t in (a, b))
        rows = []
        for table in ("drives", "charging_processes"):
            rows += tm.execute(
                f"SELECT start_date, end_date FROM (SELECT start_date, COALESCE(end_date, CASE WHEN start_date < %s OR EXISTS (SELECT 1 FROM {table} n WHERE n.car_id = t.car_id AND n.start_date > t.start_date)"
                f" THEN start_date END) AS end_date FROM {table} t WHERE car_id = %s AND start_date <= %s) s WHERE end_date >= %s OR end_date IS NULL",
                (datetime.now(timezone.utc).replace(tzinfo=None) - history_writer.LOOK_BACK, car_id, hi, lo),
            ).fetchall()
        return [(r["start_date"].replace(tzinfo=timezone.utc), r["end_date"].replace(tzinfo=timezone.utc) if r["end_date"] else None) for r in rows]

    def past_start(self, tm, car_id: int, hi: datetime) -> datetime | None:
        """Where the stretch ending at `hi` opens: PAST_STEP back, moved to just before a drive (the car awake,
        no sleep cut in two) and clear of every drive and charge. None when TeslaMate has nothing before `hi`."""
        naive = lambda t: t.astimezone(timezone.utc).replace(tzinfo=None)  # noqa: E731
        first = tm.execute(
            "SELECT LEAST((SELECT MIN(start_date) FROM drives WHERE car_id = %s), (SELECT MIN(start_date) FROM charging_processes WHERE car_id = %s), (SELECT MIN(start_date) FROM states WHERE car_id = %s)) AS t",
            (car_id, car_id, car_id),
        ).fetchone()["t"]
        if first is None or first >= naive(hi):
            return None
        lo = hi - PAST_STEP
        drive = tm.execute("SELECT MAX(start_date) AS t FROM drives WHERE car_id = %s AND start_date <= %s", (car_id, naive(lo))).fetchone()["t"]
        if drive is None:
            return first.replace(tzinfo=timezone.utc)
        lo = drive.replace(tzinfo=timezone.utc)
        busy = [(s, e or s) for s, e in self.sessions(tm, car_id, lo - history_writer.LOOK_BACK, lo)]
        return max(history_writer.boundary(lo, busy), first.replace(tzinfo=timezone.utc))

    def tables_between(self, tm, car_id: int, lo: datetime, hi: datetime) -> dict[str, list[dict]]:
        tables = self.tables_since(tm, car_id, lo, hi)
        last = (hi - history_writer.CUT).astimezone(timezone.utc).replace(tzinfo=None)
        for r in tables["states"]:  # only its part inside the stretch, or it would run over what is stored after
            r["end_date"] = min(r["end_date"] or last, last)
        return tables

    def keep_reached(self, conn, vin: str, at: datetime) -> None:
        conn.execute("INSERT INTO cc_state (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (f"teslamate_past:{vin}", at.isoformat()))

    def past_step(self, tm, car: dict, now: datetime) -> bool:
        """Bring in the stretch before what is stored. True while there may be more."""
        vin = car["vin"]
        hi, floor = self.past_from(tm, vin, car["id"])
        if hi is None:
            return False
        lo = self.past_start(tm, car["id"], hi)
        if lo is None:
            self.past_done.add(vin)
            LOG.info("teslamate history %s: all of it is in", vin)
            return False
        if floor and lo <= floor:  # up to that import and no further; a drive or charge it ends inside stays as it has it
            lo = max([floor] + [e or hi for s, e in self.sessions(tm, car["id"], floor, floor)]) + history_writer.CUT
            if lo >= hi:
                with self.connect() as conn:
                    self.keep_reached(conn, vin, floor)
                    conn.commit()
                return True
        tables = self.tables_between(tm, car["id"], lo, hi)
        name, model = car.get("name") or vin, model_name(car)
        out = replay_tables(tables, vin, name) if tables["positions"] or tables["states"] or tables["charges"] else None
        del tables
        with self.connect() as conn:
            history_writer.lock(conn, vin)
            if history_writer.writes(conn, vin, "teslamate") is False:
                conn.commit()
                return False  # another source writes this car's history
            self.keep_reached(conn, vin, lo)
            if out and out["rows"]:
                # the live window's own readings of a drive it had cut: this stretch holds all of it
                conn.execute("DELETE FROM cc_positions WHERE import_id = %s AND at < %s", (import_id(vin), hi))
                conn.execute("DELETE FROM cc_software WHERE import_id = %s AND seen_at < %s", (import_id(vin), hi))
                counts = write_history(conn, vin, name, "Tesla", model, USABLE_KWH.get(model or ""), out, past_id(vin, lo), "teslamate past", self.tz, rolling=True)
                fill_after_import(conn, vin, self.tz)
                LOG.info("teslamate history %s back to %s: %s trips, %s charges, %s positions", vin, lo.date(), counts.get("trips"), counts.get("charging_sessions"), counts.get("cc_positions"))
            conn.commit()
        return True

    def past(self, tm, car: dict, now: datetime, until: float) -> None:
        vin = car["vin"]
        if vin in self.past_done or now < self.past_wait.get(vin, now):
            return
        wrote = False
        try:
            while time.monotonic() < until:
                if not self.past_step(tm, car, now):
                    return
                wrote = True
            self.past_more = True
        except Exception as err:  # noqa: BLE001 - older history can wait; the live car cannot
            LOG.warning("teslamate history for %s: %s", vin, err)
            self.past_wait[vin] = now + timedelta(seconds=self.rebuild_every_s)
        finally:
            if wrote:  # once a tick: the pages fill in as it goes
                self.changed(vin)

    def look_for_gone(self, tm, vin: str, car_id: int, now: datetime) -> None:
        """What was deleted in TeslaMate, before the rebuild that would read its miles as a drive with no signal."""
        try:
            with self.connect() as conn:
                if history_writer.writes(conn, vin, "teslamate") is False:
                    return
                with tm.transaction():  # a query that fails here must not take the rebuild's connection with it
                    changed = teslamate_gone.check(conn, vin, self.held_there(tm, car_id), lambda starts: self.with_readings(tm, car_id, starts), now)
                conn.commit()
            if changed:
                self.changed(vin)
        except Exception as err:  # noqa: BLE001 - the rebuild goes on without it
            LOG.warning("teslamate deletions for %s: %s", vin, err)

    def changed(self, vin: str) -> None:
        if self.on_history:
            self.on_history(vin)

    # ---- the loop
    def tick(self) -> None:
        now, until = datetime.now(timezone.utc), time.monotonic() + PAST_BUDGET_S
        self.past_more = False
        try:
            tm_conn = self.connect_teslamate()
        except Exception:
            for vin in self.vins:
                self.results[vin] = (self.results.get(vin, (None, None))[0], "TeslaMate did not answer")
            raise
        with tm_conn as tm:
            for car in self.followed(self.cars(tm)):
                vin, p = car["vin"], None
                try:
                    p = self.newest_position(tm, car["id"])
                    if p:
                        self.record_position(vin, p, now)
                    self.results[vin] = (now, None)
                except Exception as err:  # noqa: BLE001
                    LOG.warning("teslamate position for %s: %s", vin, err)
                    self.results[vin] = (self.results.get(vin, (None, None))[0], f"{type(err).__name__}: {str(err)[:120]}")
                last, stamp, further, parked, read = self.last_rebuild.get(vin), None, False, False, self.readings.get(vin)
                try:
                    stamp = self.sessions_stamp(tm, car["id"])
                    further = self.moved_on(tm, vin, car["id"], p) and self.is_writer(vin)
                    parked = further and "drive" in (read or {}) and "drive" not in self.readings[vin]  # over, whether or not TeslaMate closes it
                except Exception as err:  # noqa: BLE001 - the timed rebuild still comes
                    LOG.warning("teslamate sessions for %s: %s", vin, err)
                    self.readings[vin] = read
                moved = stamp is not None and stamp != self.stamps.get(vin)
                if last is None or moved or further or (now - last).total_seconds() >= self.rebuild_every_s:
                    self.look_for_gone(tm, vin, car["id"], now)
                    try:
                        floor, resume = self.floors(vin)
                        tables = self.tables_since(tm, car["id"], self.open_window(vin, window_start(now, floor, resume), floor))
                        counts = self.rebuild(vin, car, tables, now, floor)
                        self.stamps[vin] = stamp
                        if counts and (moved or parked):
                            self.changed(vin)
                        elif counts and further and self.on_progress:
                            self.on_progress(vin)
                        if counts:
                            LOG.info("teslamate rebuild %s: %s trips, %s charges, %s positions", vin, counts.get("trips"), counts.get("charging_sessions"), counts.get("cc_positions"))
                    except Exception as err:  # noqa: BLE001
                        LOG.warning("teslamate rebuild failed for %s: %s", vin, err)
                        self.readings[vin] = read  # not stored: the next tick tries again
            for car in self.followed(self.cars(tm)):  # after every car's live part
                if car["vin"] in self.last_rebuild:
                    self.past(tm, car, now, until)

    async def run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.tick)
            except Exception as err:  # noqa: BLE001
                LOG.warning("teslamate tick failed: %s", err)
            await asyncio.sleep(1 if self.past_more else self.interval_s)

    def start(self) -> None:
        if not self.db_url:
            LOG.info("no TESLAMATE_DB_URL; no TeslaMate to follow")
            return
        self.task = asyncio.get_event_loop().create_task(self.run())


def check(db_url: str, days: int = 3) -> str:
    """What a rebuild would see, without writing: cars and sample counts. `python3 teslamate_live.py --check`."""
    p = TeslaMatePoller(db_url, connect=None)
    lines = []
    with p.connect_teslamate() as tm:
        for car in p.cars(tm):
            since = datetime.now(timezone.utc) - timedelta(days=days)
            tables = p.tables_since(tm, car["id"], since)
            samples = samples_from_tables(tables, car["vin"], car.get("name") or car["vin"])
            out = replay_tables(tables, car["vin"], car.get("name") or car["vin"]) if samples else {}
            lines.append(
                f"{car.get('name')} ({model_name(car)}): {len(tables['positions'])} positions, {len(tables['charges'])} charge rows, {len(tables['states'])} states → {len(samples)} samples, {len(out.get('trips', []))} trips, {len(out.get('charging_sessions', []))} charges in the last {days} days"
            )
    return "\n".join(lines)


if __name__ == "__main__":
    import os
    import sys

    if "--check" in sys.argv:
        print(check(os.environ["TESLAMATE_DB_URL"], int(sys.argv[sys.argv.index("--check") + 1]) if len(sys.argv) > sys.argv.index("--check") + 1 else 3))
