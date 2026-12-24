"""The drive and charge lists against the Stats table, on one fixture in a real Postgres
(pgserver; skipped without it): the same drives, the same charges, the same totals."""

import contextlib
import importlib
import itertools
import os
from datetime import datetime, timedelta, timezone

import pytest

pgserver = pytest.importorskip("pgserver")
psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost:1/x")
os.environ.setdefault("REST_USER", "u")
os.environ.setdefault("REST_PASSWORD", "p")

T0 = datetime(2026, 3, 1, 18, 0, tzinfo=timezone.utc)
H = timedelta(hours=1)
VIN = "ALPHA0000000000001"
SCHEMAS = itertools.count()
# the database plugin's tables, the columns the site reads
PLUGIN = """
CREATE TABLE vehicles (vin VARCHAR PRIMARY KEY, name VARCHAR, manufacturer VARCHAR, model VARCHAR, type VARCHAR);
CREATE TABLE drives (id SERIAL PRIMARY KEY, vin VARCHAR, drive_id VARCHAR, type VARCHAR, capacity DOUBLE PRECISION);
CREATE TABLE locations (uid VARCHAR PRIMARY KEY, road VARCHAR, city VARCHAR);
CREATE TABLE trips (
    id SERIAL PRIMARY KEY, vin VARCHAR NOT NULL, start_date TIMESTAMPTZ NOT NULL, destination_date TIMESTAMPTZ,
    start_position_latitude DOUBLE PRECISION, start_position_longitude DOUBLE PRECISION, start_location_uid VARCHAR,
    destination_position_latitude DOUBLE PRECISION, destination_position_longitude DOUBLE PRECISION, destination_location_uid VARCHAR,
    start_odometer DOUBLE PRECISION, destination_odometer DOUBLE PRECISION, UNIQUE (vin, start_date));
CREATE TABLE charging_sessions (
    id SERIAL PRIMARY KEY, vin VARCHAR, session_start_date TIMESTAMPTZ, session_end_date TIMESTAMPTZ, plug_connected_date TIMESTAMPTZ, plug_disconnected_date TIMESTAMPTZ,
    start_level DOUBLE PRECISION, end_level DOUBLE PRECISION, charging_type VARCHAR, location_uid VARCHAR, session_position_latitude DOUBLE PRECISION,
    session_position_longitude DOUBLE PRECISION, session_odometer DOUBLE PRECISION, session_charge_type VARCHAR, real_charged DOUBLE PRECISION, real_cost DOUBLE PRECISION);
"""


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    srv = pgserver.get_server(str(tmp_path_factory.mktemp("pg")), cleanup_mode="delete")
    yield srv
    srv.cleanup()


@pytest.fixture
def car(server, monkeypatch):
    """(app, connection): one car with 60 kWh usable, 0.25 kWh a rated mile and 0.20 a kWh at home."""
    app = importlib.import_module("app")
    with psycopg.connect(server.get_uri(), row_factory=dict_row) as conn:
        name = f"t{next(SCHEMAS)}"  # a schema of its own for each test
        conn.execute(f"CREATE SCHEMA {name}")
        conn.execute(f"SET search_path TO {name}")
        conn.execute(PLUGIN)
        app.apply_schema(conn)
        conn.execute("INSERT INTO vehicles (vin, name) VALUES (%s, 'Alpha')", (VIN,))
        conn.execute("INSERT INTO drives (vin, capacity) VALUES (%s, 60)", (VIN,))
        conn.execute("INSERT INTO cc_vehicle_facts (vin, kwh_per_rated_mi, home_rate, home_rate_estimate) VALUES (%s, 0.25, 0.2, FALSE)", (VIN,))
        conn.commit()
        monkeypatch.setattr(app, "db", lambda timeout=None: contextlib.nullcontext(conn))
        monkeypatch.setattr(app, "places", lambda: app.PlaceIndex([]))
        app._cache.clear()
        yield app, conn
    app._cache.clear()


def drive(conn, hours, miles, levels=(None, None), ranges=(None, None), source_kwh=None):
    start = T0 + hours * H
    tid = conn.execute(
        "INSERT INTO trips (vin, start_date, destination_date, start_odometer, destination_odometer) VALUES (%s, %s, %s, 1000, %s) RETURNING id", (VIN, start, start + H / 2, 1000 + miles)
    ).fetchone()["id"]
    conn.execute("INSERT INTO cc_trip_facts (trip_id, level_start, level_end, range_start, range_end) VALUES (%s, %s, %s, %s, %s)", (tid, *levels, *ranges))
    if source_kwh is not None:
        conn.execute("INSERT INTO cc_trip_extras (vin, start_date, kwh) VALUES (%s, %s, %s)", (VIN, start, source_kwh))
    return tid


def test_the_drive_list_and_the_stats_table_add_up_the_same_energy_and_cost(car):
    app, conn = car
    drive(conn, 0, 60, levels=(90, 90), source_kwh=5.0)  # a summary drive: no battery line inside it
    drive(conn, 1, 60, ranges=(200, 170))  # from rated range
    drive(conn, 2, 40, levels=(60, 55))  # from the level alone
    rows = app.drives(None, None)
    stats = app.summarize_sql(None, "month", None)[0]
    assert sum(r["kwh_used"] for r in rows) == pytest.approx(15.5)
    assert stats["used_kwh"] == pytest.approx(15.5) and stats["drive_cost"] == pytest.approx(sum(r["cost"] for r in rows)) == pytest.approx(3.1)
    assert app._efficiency_load()[(VIN, None)] == pytest.approx(15.5 * 1000 / 160)


def charge(conn, hours, kwh, cost, hidden=False):
    start = T0 + hours * H
    sid = conn.execute("INSERT INTO charging_sessions (vin, session_start_date, session_end_date) VALUES (%s, %s, %s) RETURNING id", (VIN, start, start + H)).fetchone()["id"]
    conn.execute("INSERT INTO cc_charge_facts (session_id, kwh, cost, cost_source) VALUES (%s, %s, %s, 'plan')", (sid, kwh, cost))
    if hidden:
        conn.execute("INSERT INTO cc_hidden (kind, ref_id) VALUES ('charge', %s)", (sid,))


@pytest.mark.parametrize("floor, kwh, cost", [(0.0, 30.3, 6.06), (0.5, 30.0, 6.0)])
def test_stats_and_the_petrol_comparison_count_the_charges_the_list_shows(car, monkeypatch, floor, kwh, cost):
    app, conn = car
    monkeypatch.setattr(app, "MIN_CHARGE_KWH", floor)
    charge(conn, 0, 30.0, 6.0)
    charge(conn, 2, 0.3, 0.06)  # a plug-in blip: under the minimum when one is set
    charge(conn, 4, 50.0, 40.0, hidden=True)
    listed = app.charges(None, None)
    stats = app.summarize_sql(None, "month", None)[0]
    groups = app.charge_groups(None, None, None)
    assert sum(r["kwh"] for r in listed) == pytest.approx(kwh)
    assert stats["added_kwh"] == pytest.approx(kwh) and stats["cost"] == pytest.approx(cost) and stats["charges"] + stats["topups"] == len(listed)
    assert sum(g["kwh"] for g in groups) == pytest.approx(kwh) and sum(g["cost"] for g in groups) == pytest.approx(cost) and sum(g["n"] for g in groups) == len(listed)


def test_a_charge_priced_before_the_charger_was_looked_at_is_priced_again_once(car, springfield_plan):
    import facts

    app, conn = car
    conn.execute("CREATE TABLE charging_powers (vin VARCHAR, first_date TIMESTAMPTZ, last_date TIMESTAMPTZ, power DOUBLE PRECISION)")
    start = T0 + 12 * H  # 22:00 in Springfield: all off-peak, 0.40 a kWh
    for i, sid in enumerate((1, 2)):
        at = start + i * 24 * H
        conn.execute(
            "INSERT INTO charging_sessions (id, vin, session_start_date, session_end_date, session_position_latitude, session_position_longitude, real_charged, charging_type)"
            " VALUES (%s, %s, %s, %s, 39.8, -89.6, 40, 'AC')",
            (sid, VIN, at, at + 6 * H),
        )
        conn.execute(
            "INSERT INTO cc_charge_facts (session_id, kwh, cost, plan, cost_source, at_home, off_peak_kwh, region) VALUES (%s, 40, %s, 'Springfield', %s, TRUE, 40, '')",
            (sid, 12.0, "plan" if sid == 1 else "hand"),
        )
    for i in range(72):  # the charger's readings for both: 240 V at 31 A
        for day in (0, 1):
            at = start + day * 24 * H + timedelta(minutes=5 * i)
            conn.execute("INSERT INTO cc_charging_electrics (vin, first_date, last_date, volts, amps) VALUES (%s, %s, %s, 240, 31)", (VIN, at, at))
    conn.commit()
    fill = lambda: facts.fill_charge_facts(conn, VIN, app.TZ, lambda a, b: True)
    assert fill() == 1, "the plan-priced one; a price typed in is not looked at"
    assert fill() == 0, "once"
    got = conn.execute("SELECT session_id, kwh, cost, drawn_kwh FROM cc_charge_facts ORDER BY session_id").fetchall()
    assert got[0]["kwh"] == 40 and got[0]["drawn_kwh"] == pytest.approx(44.64) and got[0]["cost"] == pytest.approx(44.64 * 0.40)
    assert got[1]["cost"] == 12.0 and got[1]["drawn_kwh"] is None
