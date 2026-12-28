"""TeslaMate's positions as they are read, thinned, against a real Postgres (pgserver)."""

from datetime import datetime, timedelta, timezone

import pytest

import history
import recorder
import teslamate_live
from teslamate_live import TeslaMatePoller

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


def test_a_reading_each_few_seconds_is_kept_with_the_ends_the_fastest_and_the_charge_s_place(poller):
    a, S = NOW.replace(tzinfo=None) - 10 * H, timedelta(seconds=1)
    with poller.mate() as tm:
        d = tm.execute("INSERT INTO drives (car_id, start_date) VALUES (1, %s) RETURNING id", (a,)).fetchone()["id"]
        # two trips TeslaMate left in one open drive, four readings a second, the fastest between two that are kept
        for trip in (a, a + 3 * H):
            for i in range(4 * 100 + 2):
                tm.execute(
                    "INSERT INTO positions (car_id, drive_id, date, latitude, longitude, odometer, battery_level, speed) VALUES (1, %s, %s, 39.7, -89.6, %s, 70, %s)",
                    (d, trip + i * S / 4, 5000 + i, 111 if i == 207 and trip == a else 60),
                )
        place = tm.execute("SELECT id FROM positions WHERE drive_id = %s AND odometer = 5003", (d,)).fetchone()["id"]
        tm.execute("INSERT INTO charging_processes (car_id, start_date, end_date, position_id) VALUES (1, %s, %s, %s)", (a + 5 * H, a + 6 * H, place))
        got = [r for r in poller.tables_since(tm, 1, a.replace(tzinfo=timezone.utc))["positions"] if r["drive_id"] == d]
    assert len(got) < 50 and max((y["date"] - x["date"]) for x, y in zip(got, got[1:]) if y["date"] - x["date"] < M) <= timedelta(seconds=teslamate_live.EVERY_S)
    assert [r["odometer"] for r in got if r["date"] < a + H][-1] == 5401 and got[-1]["odometer"] == 5401, "both trips end where they ended"
    assert max(r["speed"] for r in got) == 111 and place in [r["id"] for r in got]
    import routematch

    assert teslamate_live.EVERY_S < routematch.SPARSE_GAP_S
