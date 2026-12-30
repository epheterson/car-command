"""TeslaMate's older history, brought in behind the live window a month at a time, against a real Postgres (pgserver):
every drive, charge and position once, nothing another source holds touched, and the live window left as it was."""

import asyncio
import time
from datetime import datetime, timedelta, timezone

import pytest

import history
import recorder
import teslamate_live
from teslamate_live import TeslaMatePoller, import_id

pgserver = pytest.importorskip("pgserver")
psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402
from test_nosignal_sql import SCHEMA  # noqa: E402

VIN = "ALPHA0000000000001"
CAR = {"id": 1, "vin": VIN, "name": "Alpha", "model": "3", "trim_badging": None}
NOW = datetime.now(timezone.utc).replace(microsecond=0, second=0)
H, M = timedelta(hours=1), timedelta(minutes=1)
STRETCHES = "".join(
    f"CREATE TABLE {t} (id SERIAL PRIMARY KEY, {'vin VARCHAR' if key == 'vin' else 'drive_id INTEGER'}, first_date TIMESTAMPTZ, last_date TIMESTAMPTZ, {col} {'VARCHAR' if 'state' in col else 'DOUBLE PRECISION'});"
    for t, (col, key) in history.INTERVAL_TABLES.items()
)
OURS = SCHEMA + STRETCHES + "CREATE TABLE vehicles (vin VARCHAR PRIMARY KEY, name VARCHAR, manufacturer VARCHAR, model VARCHAR, type VARCHAR);"
TESLAMATE = """
CREATE TABLE cars (id INTEGER, vin TEXT, name TEXT, model TEXT, trim_badging TEXT);
CREATE TABLE drives (id SERIAL PRIMARY KEY, car_id INTEGER, start_date TIMESTAMP, end_date TIMESTAMP);
CREATE TABLE positions (id SERIAL PRIMARY KEY, car_id INTEGER, drive_id INTEGER, date TIMESTAMP, latitude NUMERIC, longitude NUMERIC, odometer DOUBLE PRECISION, battery_level INTEGER, speed INTEGER);
CREATE TABLE charging_processes (id SERIAL PRIMARY KEY, car_id INTEGER, start_date TIMESTAMP, end_date TIMESTAMP, position_id INTEGER);
CREATE TABLE charges (id SERIAL PRIMARY KEY, charging_process_id INTEGER, date TIMESTAMP, battery_level INTEGER, charge_energy_added NUMERIC, charger_power INTEGER);
CREATE TABLE states (id SERIAL PRIMARY KEY, car_id INTEGER, state TEXT, start_date TIMESTAMP, end_date TIMESTAMP);
CREATE TABLE updates (id SERIAL PRIMARY KEY, car_id INTEGER, start_date TIMESTAMP, end_date TIMESTAMP, version TEXT);
"""


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    srv = pgserver.get_server(str(tmp_path_factory.mktemp("pg")), cleanup_mode="delete")
    with psycopg.connect(srv.get_uri(), autocommit=True) as c:
        c.execute("CREATE DATABASE tm")
    yield srv
    srv.cleanup()


@pytest.fixture
def poller(server, monkeypatch):
    ours = lambda: psycopg.connect(server.get_uri(), row_factory=dict_row)  # noqa: E731
    mate = lambda: psycopg.connect(server.get_uri("tm"), row_factory=dict_row)  # noqa: E731
    with ours() as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        c.execute(OURS + recorder.DDL + history.IMPORT_DDL)
    with mate() as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        c.execute(TESLAMATE)
        c.execute("INSERT INTO cars VALUES (1, %s, 'Alpha', '3', NULL)", (VIN,))
        fill(c)
    monkeypatch.setattr(teslamate_live, "fill_after_import", lambda *a: (0, 0))  # the facts are test_facts_sql's
    p = TeslaMatePoller("postgresql://x", connect=ours, connect_teslamate=mate, tz=timezone.utc)
    p.ours, p.mate = ours, mate
    return p


def fill(tm) -> None:
    """Five weeks: a drive a day at one hour, a charge every third, asleep in between. One drive is under way 36 hours ago."""
    naive, odo = NOW.replace(tzinfo=None), 1000.0
    for day in range(35, 0, -1):
        start = naive - day * 24 * H - 12 * H - 10 * M  # day 1: from 36 h 10 min ago
        d = tm.execute("INSERT INTO drives (car_id, start_date, end_date) VALUES (1, %s, %s) RETURNING id", (start, start + 30 * M)).fetchone()["id"]
        for i in range(31):
            odo += 1
            pos = tm.execute(
                "INSERT INTO positions (car_id, drive_id, date, latitude, longitude, odometer, battery_level, speed) VALUES (1, %s, %s, %s, -89.6, %s, 70, 60) RETURNING id",
                (d, start + i * M, 39.7 + i / 1000, odo),
            ).fetchone()["id"]
        if day % 3 == 0:
            a = start + 40 * M
            c = tm.execute("INSERT INTO charging_processes (car_id, start_date, end_date, position_id) VALUES (1, %s, %s, %s) RETURNING id", (a, a + 2 * H, pos)).fetchone()["id"]
            for i in range(25):
                tm.execute("INSERT INTO charges (charging_process_id, date, battery_level, charge_energy_added, charger_power) VALUES (%s, %s, %s, %s, 7)", (c, a + i * 5 * M, 70 + i // 3, i * 0.6))
        tm.execute(
            "INSERT INTO states (car_id, state, start_date, end_date) VALUES (1, 'online', %s, %s), (1, 'asleep', %s, %s)", (start - 5 * M, start + 4 * H, start + 4 * H, start + 24 * H - 5 * M)
        )


def live(p) -> None:
    """The first rebuild, as tick does it: the last 36 hours."""
    with p.mate() as tm:
        assert p.rebuild(VIN, CAR, p.tables_since(tm, 1, NOW - teslamate_live.WINDOW), NOW, None)


def all_of_it(p) -> int:
    steps = 0
    with p.mate() as tm:
        while p.past_step(tm, CAR, NOW):
            steps += 1
            assert steps < 50
    return steps


def rows(p, sql, *args):
    with p.ours() as c:
        return c.execute(sql, args).fetchall()


def test_every_drive_charge_and_position_comes_in_once(poller):
    live(poller)
    assert len(rows(poller, "SELECT 1 FROM trips")) == 1, "the live window alone: the drive it cut"
    assert all_of_it(poller) >= 1 and VIN in poller.past_done
    trips = rows(poller, "SELECT start_date, destination_date, destination_odometer - start_odometer AS miles FROM trips ORDER BY start_date")
    assert len(trips) == 35 and all(t["destination_date"] - t["start_date"] == 30 * M for t in trips), "the one the live window cut is whole again"
    assert max(t["miles"] for t in trips) - min(t["miles"] for t in trips) < 0.01
    charges = rows(poller, "SELECT session_start_date, session_end_date, session_position_latitude AS lat FROM charging_sessions")
    assert len(charges) == 11 and all(c["lat"] is not None and c["session_end_date"] - c["session_start_date"] == 2 * H for c in charges)
    pos = rows(poller, "SELECT COUNT(*) AS n, COUNT(DISTINCT at) AS d FROM cc_positions")[0]
    assert pos["n"] == pos["d"] == 35 * 31
    over = "SELECT COUNT(*) AS n FROM states a JOIN states b ON a.id < b.id AND a.first_date < b.last_date AND b.first_date < a.last_date"
    assert rows(poller, over)[0]["n"] == 0, "no stretch lies over another"


def test_the_live_window_goes_on_after_it_and_a_second_pass_finds_nothing(poller):
    live(poller)
    all_of_it(poller)
    held = "SELECT (SELECT COUNT(*) FROM trips) AS t, (SELECT COUNT(*) FROM charging_sessions) AS c, (SELECT COUNT(*) FROM cc_positions) AS p"
    before = rows(poller, held)
    floor, resume = poller.floors(VIN)
    with poller.mate() as tm:
        start = poller.open_window(VIN, teslamate_live.window_start(NOW, floor, resume), floor)
        poller.rebuild(VIN, CAR, poller.tables_since(tm, 1, start), NOW, floor)
    poller.past_done.clear()  # a restart
    assert all_of_it(poller) == 0
    assert rows(poller, held) == before
    assert history.live_since(poller.ours(), VIN) <= NOW - 35 * 24 * H, "a file loaded later stops where this history starts"


def test_what_another_source_holds_is_left_alone(poller):
    live(poller)
    edge = NOW - 20 * 24 * H
    with poller.ours() as c:
        c.execute("INSERT INTO cc_imports (id, vin, filename, rows, first_at, last_at) VALUES ('export', %s, 'export.csv', 1, %s, %s)", (VIN, edge, edge + 5 * 24 * H))
        c.execute("INSERT INTO trips (vin, start_date, destination_date) VALUES (%s, %s, %s)", (VIN, edge + H, edge + 2 * H))
    all_of_it(poller)
    got = [r["start_date"] for r in rows(poller, "SELECT start_date FROM trips ORDER BY start_date")]
    with poller.mate() as tm:
        older = [r["start_date"].replace(tzinfo=timezone.utc) for r in tm.execute("SELECT start_date FROM drives WHERE start_date < %s ORDER BY start_date", (edge.replace(tzinfo=None),)).fetchall()]
        since = [
            r["start_date"].replace(tzinfo=timezone.utc)
            for r in tm.execute("SELECT start_date FROM drives WHERE start_date > %s ORDER BY start_date", ((edge + 5 * 24 * H).replace(tzinfo=None),)).fetchall()
        ]
    assert len(older) > 10 and len(since) > 10 and got == older + [edge + H] + since, "everything before it and since it ended, and nothing of TeslaMate's inside it"
    assert VIN in poller.past_done


def test_a_drive_the_file_ends_inside_stays_as_the_file_has_it(poller):
    live(poller)
    with poller.mate() as tm:
        a = tm.execute("SELECT start_date FROM drives ORDER BY start_date OFFSET 10 LIMIT 1").fetchone()["start_date"].replace(tzinfo=timezone.utc)
    with poller.ours() as c:
        c.execute("INSERT INTO cc_imports (id, vin, filename, rows, first_at, last_at) VALUES ('export', %s, 'export.csv', 1, %s, %s)", (VIN, a - 60 * 24 * H, a + 10 * M))
        c.execute("INSERT INTO trips (vin, start_date, destination_date) VALUES (%s, %s, %s)", (VIN, a, a + 10 * M))
    all_of_it(poller)
    got = rows(poller, "SELECT start_date, destination_date FROM trips ORDER BY start_date")
    assert len(got) == 25 and got[0]["destination_date"] == a + 10 * M and got[1]["start_date"] == a + 24 * H


def test_a_file_that_ends_inside_the_last_stretch_leaves_nothing_to_read(poller):
    live(poller)
    first = rows(poller, "SELECT first_at FROM cc_imports")[0]["first_at"]
    with poller.mate() as tm:  # one charge from before the file's end to past the live window's start
        tm.execute("DELETE FROM drives; DELETE FROM charging_processes")
        tm.execute("INSERT INTO charging_processes (car_id, start_date, end_date) VALUES (1, %s, %s)", ((first - 5 * H).replace(tzinfo=None), (first - M).replace(tzinfo=None)))
    with poller.ours() as c:
        c.execute("INSERT INTO cc_imports (id, vin, filename, rows, first_at, last_at) VALUES ('export', %s, 'export.csv', 1, %s, %s)", (VIN, first - 90 * 24 * H, first - 4 * H))
    assert all_of_it(poller) < 5 and VIN in poller.past_done


def test_one_tick_spends_only_so_long_and_a_failure_waits_its_turn(poller, monkeypatch):
    live(poller)
    with poller.mate() as tm:
        poller.past(tm, CAR, NOW, time.monotonic() - 1)
        assert len(rows(poller, "SELECT 1 FROM cc_imports")) == 1, "no time left: nothing read"
        asked = []
        monkeypatch.setattr(poller, "past_step", lambda *a: asked.append(1) or 1 / 0)
        poller.past(tm, CAR, NOW, time.monotonic() + 5)
        poller.past(tm, CAR, NOW + M, time.monotonic() + 5)
        poller.past(tm, CAR, NOW + 11 * M, time.monotonic() + 5)
    assert len(asked) == 2, "tried again only once the wait was over"


def test_nothing_is_read_before_the_live_window_is_in_nor_for_a_car_another_source_writes(poller):
    with poller.mate() as tm:
        assert poller.past_step(tm, CAR, NOW) is False and VIN not in poller.past_done
    live(poller)
    with poller.ours() as c:
        c.execute("INSERT INTO cc_state VALUES (%s, 'teslafi')", (f"history_writer:{VIN}",))
    poller.tables_between = lambda *a: pytest.fail("read a month it could not write")
    with poller.mate() as tm:
        assert poller.past_step(tm, CAR, NOW) is False
    assert [r["id"] for r in rows(poller, "SELECT id FROM cc_imports")] == [import_id(VIN)]


def test_sessions_teslamate_never_closed_do_not_hold_it_up_but_one_under_way_does(poller):
    old = NOW.replace(tzinfo=None) - 60 * 24 * H
    with poller.mate() as tm:
        for table in ("drives", "charging_processes"):
            tm.execute(f"INSERT INTO {table} (car_id, start_date) VALUES (1, %s), (1, %s)", (old, old + 40 * 24 * H + 7 * M))
    live(poller)
    all_of_it(poller)
    assert VIN in poller.past_done and len(rows(poller, "SELECT 1 FROM trips")) == 35
    with poller.mate() as tm:
        tm.execute("INSERT INTO charging_processes (car_id, start_date) VALUES (1, %s)", (NOW.replace(tzinfo=None) - H,))
        assert [e for _s, e in poller.sessions(tm, 1, NOW, NOW)] == [None]


def test_older_history_waits_for_a_charge_under_way_since_before_the_live_window(poller):
    live(poller)
    start = rows(poller, "SELECT first_at FROM cc_imports")[0]["first_at"].replace(tzinfo=None)
    with poller.mate() as tm:
        tm.execute("DELETE FROM drives WHERE start_date > %s", (start - 2 * H,))
        c = tm.execute("INSERT INTO charging_processes (car_id, start_date) VALUES (1, %s) RETURNING id", (start - H,)).fetchone()["id"]
        assert poller.past_step(tm, CAR, NOW) is False and VIN not in poller.past_done
        tm.execute("UPDATE charging_processes SET end_date = %s WHERE id = %s", (start + H, c))
        assert poller.past_step(tm, CAR, NOW) is True


def test_another_database_is_looked_through_again(poller):
    poller.past_done.add(VIN)
    poller.task = type("Running", (), {"done": lambda self: False})()
    poller.use("postgresql://x", [VIN])
    assert VIN in poller.past_done, "only who is followed changed"
    poller.use("postgresql://y", [VIN])
    assert not poller.past_done


def test_a_reading_each_few_seconds_is_kept_with_the_ends_the_fastest_and_the_charge_s_place(poller):
    a, S = NOW.replace(tzinfo=None) - 10 * H, timedelta(seconds=1)
    with poller.mate() as tm:
        d = tm.execute("INSERT INTO drives (car_id, start_date) VALUES (1, %s) RETURNING id", (a,)).fetchone()["id"]
        # two trips TeslaMate left in one open drive, four readings a second, the fastest between two that are kept
        for trip in (a, a + 3 * H):
            for i in range(4 * 100 + 2):
                tm.execute(
                    "INSERT INTO positions (car_id, drive_id, date, latitude, longitude, odometer, battery_level, speed) VALUES (1, %s, %s, 39.7, -89.6, %s, 70, %s)",
                    (d, trip + i * S / 4, 5000 + i, 111 if 201 <= i <= 210 and trip == a else 60),
                )
        place = tm.execute("SELECT id FROM positions WHERE drive_id = %s AND odometer = 5003", (d,)).fetchone()["id"]
        tm.execute("INSERT INTO charging_processes (car_id, start_date, end_date, position_id) VALUES (1, %s, %s, %s)", (a + 5 * H, a + 6 * H, place))
        got = [r for r in poller.tables_since(tm, 1, a.replace(tzinfo=timezone.utc))["positions"] if r["drive_id"] == d]
    assert len(got) < 50 and max((y["date"] - x["date"]) for x, y in zip(got, got[1:]) if y["date"] - x["date"] < M) <= timedelta(seconds=teslamate_live.EVERY_S)
    assert [r["odometer"] for r in got if r["date"] < a + H][-1] == 5401 and got[-1]["odometer"] == 5401, "both trips end where they ended"
    assert [r["speed"] for r in got].count(111) == 1, "one fastest reading, however many tie"
    assert place in [r["id"] for r in got]
    import routematch

    assert teslamate_live.EVERY_S < routematch.SPARSE_GAP_S


def test_a_drive_is_read_when_it_ends_not_when_it_begins(poller):
    read, told = [], []
    real = poller.rebuild
    poller.rebuild = lambda *a: read.append(1) or real(*a)
    poller.on_history = told.append
    poller.tick()
    poller.tick()
    assert len(read) == 1, "nothing new: the timed rebuild is not due"
    ids = "SELECT id, start_date FROM trips ORDER BY start_date"
    before, told[:] = rows(poller, ids), []
    with poller.mate() as tm:
        a = NOW.replace(tzinfo=None) - 20 * M
        d = tm.execute("INSERT INTO drives (car_id, start_date) VALUES (1, %s) RETURNING id", (a,)).fetchone()["id"]
        for i in range(16):
            tm.execute("INSERT INTO positions (car_id, drive_id, date, latitude, longitude, odometer, battery_level, speed) VALUES (1, %s, %s, 39.7, -89.6, %s, 70, 60)", (d, a + i * M, 5000 + i))
    poller.tick()
    assert len(read) == 1 and not told, "begun: not yet, or it would stand as a drive of no miles"
    with poller.mate() as tm:
        tm.execute("UPDATE drives SET end_date = %s WHERE id = %s", (a + 15 * M, d))
    poller.tick()
    assert len(read) == 2 and told == [VIN]
    after = rows(poller, ids)
    assert after[: len(before)] == before and len(after) == len(before) + 1, "the others keep their ids"
    with poller.mate() as tm:
        tm.execute("INSERT INTO charging_processes (car_id, start_date) VALUES (1, %s)", (NOW.replace(tzinfo=None),))
    poller.tick()
    assert len(read) == 3, "a charge is read when it begins too"


def drive_on(tm, d, at, odo) -> None:
    tm.execute("INSERT INTO positions (car_id, drive_id, date, latitude, longitude, odometer, battery_level, speed) VALUES (1, %s, %s, 39.7, -89.6, %s, 70, 60)", (d, at, odo))


def test_a_drive_under_way_grows_each_minute_as_one_drive(poller):
    changed, progress = [], []
    poller.on_history, poller.on_progress = changed.append, progress.append
    poller.tick()
    ids = "SELECT id, start_date FROM trips ORDER BY start_date"
    miles = "SELECT id, ROUND((destination_odometer - start_odometer)::numeric, 1)::float AS mi FROM trips ORDER BY start_date DESC LIMIT 1"
    before, changed[:] = rows(poller, ids), []
    a, seen = NOW.replace(tzinfo=None) - 20 * M, []
    with poller.mate() as tm:
        d = tm.execute("INSERT INTO drives (car_id, start_date) VALUES (1, %s) RETURNING id", (a,)).fetchone()["id"]
        drive_on(tm, d, a, 5000)
    poller.tick()
    assert rows(poller, ids) == before and not progress, "one reading is a drive of no miles"
    for i in (1, 2, 3):
        with poller.mate() as tm:
            drive_on(tm, d, a + i * M, 5000 + 10 * i)
        poller.tick()
        seen.append(rows(poller, miles)[0])
    assert [r["mi"] for r in seen] == [6.2, 12.4, 18.6] and len({r["id"] for r in seen}) == 1
    assert progress == [VIN] * 3 and not changed, "what adds up months waits for its end"
    poller.tick()
    assert len(progress) == 3, "no newer reading: nothing to read again, though TeslaMate has not closed it"
    with poller.mate() as tm:
        tm.execute("UPDATE drives SET end_date = %s WHERE id = %s", (a + 3 * M, d))
    poller.tick()
    assert changed == [VIN]
    after = rows(poller, ids)
    assert after[: len(before)] == before and [r["id"] for r in after[len(before) :]] == [seen[0]["id"]], "the others keep their ids"
    stored = "SELECT start_date, destination_date, start_odometer, destination_odometer FROM trips WHERE start_date >= %s"
    points, since = "SELECT at, odometer FROM cc_positions WHERE at >= %s ORDER BY at", NOW - 20 * M
    grown, at = rows(poller, stored, since), rows(poller, points, since)
    assert len(grown) == 1 and len(at) == 4
    with poller.ours() as c:
        c.execute("TRUNCATE trips, charging_sessions, cc_positions, cc_imports")
    live(poller)
    assert rows(poller, stored, since) == grown and rows(poller, points, since) == at, "as if read once, after it"


def test_a_charge_under_way_gains_its_energy_each_minute_where_it_is(poller):
    a = NOW.replace(tzinfo=None) - 20 * M
    with poller.mate() as tm:
        pos = tm.execute("INSERT INTO positions (car_id, date, latitude, longitude, odometer, battery_level) VALUES (1, %s, 39.8, -89.65, 5000, 50) RETURNING id", (a - M,)).fetchone()["id"]
    poller.tick()
    with poller.mate() as tm:
        c = tm.execute("INSERT INTO charging_processes (car_id, start_date, position_id) VALUES (1, %s, %s) RETURNING id", (a, pos)).fetchone()["id"]
    poller.tick()  # opened, with no reading yet
    seen, progress = [], []
    poller.on_progress = progress.append
    for i in range(1, 5):
        with poller.mate() as tm:
            tm.execute("INSERT INTO charges (charging_process_id, date, battery_level, charge_energy_added, charger_power) VALUES (%s, %s, %s, %s, 7)", (c, a + i * M, 50 + i, i * 0.5))
        poller.tick()
        seen.append(rows(poller, "SELECT id, end_level, real_charged, session_position_latitude::float AS lat FROM charging_sessions ORDER BY session_start_date DESC LIMIT 1")[0])
    assert progress == [VIN] * 4, "its first reading too"
    assert [r["end_level"] for r in seen[1:]] == [52, 53, 54] and {r["lat"] for r in seen[1:]} == {39.8}
    assert len({r["id"] for r in seen[1:]}) == 1
    kwh = [r["real_charged"] for r in seen[1:]]
    assert [round(b - a, 2) for a, b in zip(kwh, kwh[1:])] == [0.5, 0.5]
    assert rows(poller, "SELECT state FROM charging_states ORDER BY last_date DESC, first_date DESC LIMIT 1")[0]["state"] == "CHARGING"


def test_a_car_charging_says_so_until_it_stops(poller, monkeypatch):
    import app

    now = datetime.now(timezone.utc)
    a = now.replace(tzinfo=None) - 22 * M
    with poller.mate() as tm:
        c = tm.execute("INSERT INTO charging_processes (car_id, start_date) VALUES (1, %s) RETURNING id", (a,)).fetchone()["id"]
        for i in range(20):
            tm.execute("INSERT INTO charges (charging_process_id, date, battery_level, charge_energy_added, charger_power) VALUES (%s, %s, %s, %s, 7)", (c, a + i * M, 50 + i // 4, i * 0.1))
        parked = "INSERT INTO positions (car_id, date, latitude, longitude, odometer, battery_level) VALUES (1, %s, 39.9, -89.7, 5000, 54)"
        tm.execute(parked, (a + 19 * M + timedelta(seconds=10),))  # TeslaMate logs one every few minutes of a charge
    poller.tick()
    for name, stand_in in (("db", poller.ours), ("geocells", dict), ("geotowns", dict), ("places", list), ("vehicle_energy", dict), ("home_places", list)):
        monkeypatch.setattr(app, name, stand_in)
    car = app.stored_vehicle(VIN)
    assert (car["status"], car["soc"]) == ("Charging", 54)
    (banner,) = app.activity_banners([car])
    assert banner["kind"] == "charging"
    with poller.ours() as c2:
        assert app.activity_rows(c2, car, "charging", now) and not app.activity_rows(c2, dict(car, source="stream"), "charging", now), "a closed charge is another source's last"
        c2.execute("INSERT INTO charging_sessions (vin) VALUES (%s)", (VIN,))  # one with no start is not the newest
    at = a + 19 * M + timedelta(seconds=20)
    assert poller.record_position(VIN, {"date": at, "latitude": 39.9, "longitude": -89.7, "battery_level": 54}, now)
    assert app.stored_vehicle(VIN)["status"] == "Charging", "a parked position the rebuild has not read yet"
    with poller.mate() as tm:
        tm.execute("UPDATE charging_processes SET end_date = %s WHERE id = %s", (a + 19 * M, c))
        tm.execute(parked, (a + 22 * M,))
    poller.tick()
    car = app.stored_vehicle(VIN)
    assert car["status"] == "Idle" and app.activity_banners([car]) == []


def test_a_drive_teslamate_leaves_open_is_read_to_its_end_once_the_car_parks(poller):
    poller.tick()
    a, progress, changed = NOW.replace(tzinfo=None) - 20 * M, [], []
    poller.on_progress, poller.on_history = progress.append, changed.append
    with poller.mate() as tm:
        d = tm.execute("INSERT INTO drives (car_id, start_date) VALUES (1, %s) RETURNING id", (a,)).fetchone()["id"]
        drive_on(tm, d, a, 5000)
    poller.tick()
    with poller.mate() as tm:
        drive_on(tm, d, a + M, 5010)
        tm.execute("INSERT INTO positions (car_id, date, latitude, longitude, odometer, battery_level) VALUES (1, %s, 39.7, -89.6, 5010, 70)", (a + 4 * M,))
    poller.tick()
    poller.tick()
    assert changed == [VIN] and not progress, "it is over: what adds up months is read again too"
    assert rows(poller, "SELECT destination_date AS t FROM trips ORDER BY start_date DESC LIMIT 1")[0]["t"] == NOW - 19 * M


def test_a_reading_that_could_not_be_stored_is_tried_again_the_next_minute(poller):
    poller.tick()
    a, real, tries = NOW.replace(tzinfo=None) - 20 * M, poller.rebuild, []

    def rebuild(*args):
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("the database is restarting")
        return real(*args)

    with poller.mate() as tm:
        d = tm.execute("INSERT INTO drives (car_id, start_date) VALUES (1, %s) RETURNING id", (a,)).fetchone()["id"]
        drive_on(tm, d, a, 5000)
    poller.tick()
    poller.rebuild = rebuild
    with poller.mate() as tm:
        drive_on(tm, d, a + M, 5010)
    poller.tick()
    poller.tick()
    poller.tick()
    assert len(tries) == 2


def test_a_drive_under_way_is_not_read_for_a_car_another_source_writes(poller, monkeypatch):
    poller.tick()
    monkeypatch.setattr(teslamate_live.history_writer, "writes", lambda *a: False)
    read = []
    poller.rebuild = lambda *a: read.append(1)
    with poller.mate() as tm:
        d = tm.execute("INSERT INTO drives (car_id, start_date) VALUES (1, %s) RETURNING id", (NOW.replace(tzinfo=None),)).fetchone()["id"]
    for i in (0, 1, 2):
        with poller.mate() as tm:
            drive_on(tm, d, NOW.replace(tzinfo=None) + i * M, 5000 + i)
        poller.tick()
    assert not read


def test_a_car_with_only_teslamate_s_history_can_be_hidden(poller, monkeypatch):
    import app

    live(poller)
    all_of_it(poller)
    monkeypatch.setattr(app, "db", poller.ours)
    monkeypatch.setattr(app, "garage", dict)
    monkeypatch.setattr(app, "UNFOLLOWED", {VIN})
    app._cache.clear()
    assert app.hidden_cars() == {VIN}
    with poller.ours() as c:
        c.execute("INSERT INTO cc_imports (id, vin, filename, rows, first_at, last_at) VALUES ('export', %s, 'export.csv', 1, %s, %s)", (VIN, NOW, NOW))
    app._cache.clear()
    assert app.hidden_cars() == set(), "another import knows it"


def test_what_the_pages_kept_from_before_is_read_again():
    import app

    now = datetime.now(timezone.utc)
    app._cache.clear()
    for k in ("today", "place_stays", "recent_efficiency", "car_efficiency", "record_thumb:7", f"top_routes:{VIN}:90", f"charge_heat:{VIN}", f"calbat:{VIN}:2026-09:False", "settings"):
        app._cache[k] = (now, 1)
    app._driveprint_cache[VIN] = (now, [])
    app.history_changed(VIN)
    assert list(app._cache) == ["settings"] and VIN not in app._driveprint_cache
    app._cache.clear()


def test_a_drive_over_midnight_reads_both_months_again(monkeypatch):
    import app

    class FirstOfJune(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 6, 1, 0, 5, tzinfo=tz)

    monkeypatch.setattr(app, "datetime", FirstOfJune)
    app._cache.clear()
    for month in ("2026-04", "2026-05", "2026-06"):
        app._cache[f"calbat:{VIN}:{month}:False"] = (None, 1)
    app.history_progress(VIN)
    assert list(app._cache) == [f"calbat:{VIN}:2026-04:False"]
    app._cache.clear()


def test_a_drive_under_way_reads_again_only_what_shows_today():
    import app

    now, month = datetime.now(timezone.utc), f"{datetime.now(app.TZ):%Y-%m}"
    app._cache.clear()
    yesterday = f"{datetime.now(app.TZ) - timedelta(days=1):%Y-%m}"
    kept = {"place_stays", f"charge_heat:{VIN}", f"calbat:{VIN}:2020-01:False", "live-last-drive:other"}
    for k in (*kept, "today", "energy_today", f"live-last-drive:{VIN}", f"calbat:{VIN}:{month}:False", f"calbat:{VIN}:{yesterday}:False"):
        app._cache[k] = (now, 1)
    app.history_progress(VIN)
    assert set(app._cache) == kept
    app._cache.clear()


def test_older_history_left_when_time_runs_out_goes_on_without_the_minute_s_wait(poller, monkeypatch):
    told, waits = [], []
    poller.on_history = told.append
    live(poller)
    with poller.mate() as tm:
        poller.past(tm, CAR, NOW, time.monotonic() - 1)
        assert poller.past_more and not told
        monkeypatch.setattr(teslamate_live, "PAST_STEP", 5 * 24 * H)
        clock = iter([0, 9])
        monkeypatch.setattr(teslamate_live.time, "monotonic", lambda: next(clock))
        poller.past(tm, CAR, NOW, 5)
        monkeypatch.undo()
    assert told == [VIN] and VIN not in poller.past_done, "the pages hear of it as it comes in"

    async def sleep(s):
        waits.append(s)
        if len(waits) == 2:
            raise asyncio.CancelledError

    more = iter([True, False])
    monkeypatch.setattr(poller, "tick", lambda: setattr(poller, "past_more", next(more)))
    monkeypatch.setattr(teslamate_live.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(poller.run())
    assert waits == [1, poller.interval_s]
