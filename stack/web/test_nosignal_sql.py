"""Filling a dead zone against a real Postgres (pgserver): the drive is added through history.fill_gaps, marked, never
over a real drive, once only, and a dry run writes nothing."""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import driverebuild
import history
import nosignal
import recorder

pgserver = pytest.importorskip("pgserver")
psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

T0 = datetime(2026, 11, 3, 17, 0, tzinfo=timezone.utc)
M = timedelta(minutes=1)
DAY = timedelta(days=1)
VIN = "ALPHA0000000000001"
SCHEMA = """
CREATE TABLE trips (
    id SERIAL PRIMARY KEY, vin VARCHAR NOT NULL, start_date TIMESTAMPTZ NOT NULL, destination_date TIMESTAMPTZ,
    start_position_latitude DOUBLE PRECISION, start_position_longitude DOUBLE PRECISION, start_location_uid VARCHAR,
    destination_position_latitude DOUBLE PRECISION, destination_position_longitude DOUBLE PRECISION, destination_location_uid VARCHAR,
    start_odometer DOUBLE PRECISION, destination_odometer DOUBLE PRECISION, UNIQUE (vin, start_date));
-- the CarConnectivity database plugin's tables, with the live column lists (the plugin makes these; nothing here is invented)
CREATE TABLE drives (id SERIAL PRIMARY KEY, vin VARCHAR, drive_id VARCHAR, type VARCHAR, capacity DOUBLE PRECISION, capacity_total DOUBLE PRECISION, wltp_range DOUBLE PRECISION);
CREATE TABLE charging_sessions (
    id SERIAL PRIMARY KEY, vin VARCHAR, plug_connected_date TIMESTAMPTZ, plug_locked_date TIMESTAMPTZ, plug_unlocked_date TIMESTAMPTZ,
    session_start_date TIMESTAMPTZ, session_end_date TIMESTAMPTZ, plug_disconnected_date TIMESTAMPTZ, start_level DOUBLE PRECISION, end_level DOUBLE PRECISION,
    session_charge_type VARCHAR, session_position_latitude DOUBLE PRECISION, session_position_longitude DOUBLE PRECISION, session_odometer DOUBLE PRECISION,
    charging_type VARCHAR, location_uid VARCHAR, charging_station_uid VARCHAR, meter_start_kwh DOUBLE PRECISION, meter_end_kwh DOUBLE PRECISION,
    price_per_kwh DOUBLE PRECISION, price_per_min DOUBLE PRECISION, price_per_session DOUBLE PRECISION, real_charged DOUBLE PRECISION, real_cost DOUBLE PRECISION);
CREATE TABLE cc_state (key TEXT PRIMARY KEY, value TEXT);
"""


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    srv = pgserver.get_server(str(tmp_path_factory.mktemp("pg")), cleanup_mode="delete")
    yield srv
    srv.cleanup()


@pytest.fixture
def conn(server):
    with psycopg.connect(server.get_uri(), row_factory=dict_row) as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        c.execute(SCHEMA)
        c.execute(recorder.DDL)  # cc_positions as the site makes it
        c.execute(history.IMPORT_DDL)  # cc_trip_extras and cc_gap_drives as the site makes them
        c.execute("INSERT INTO drives (vin, capacity) VALUES (%s, 100)", (VIN,))
        yield c


@pytest.fixture
def importing(conn, server):
    """The rest of the database plugin's tables too, which a file import writes to (skipped without the plugin)."""
    sqlalchemy = pytest.importorskip("sqlalchemy")
    pytest.importorskip("carconnectivity_plugins.database")
    sys.path.insert(0, str(Path(__file__).parent.parent / "cc"))
    import init_db

    conn.commit()
    init_db.plugin_metadata().create_all(sqlalchemy.create_engine(server.get_uri().replace("postgresql://", "postgresql+psycopg://", 1)))
    conn.execute("CREATE TABLE cc_drive_tags (trip_id INTEGER PRIMARY KEY, tag VARCHAR NOT NULL, note TEXT)")
    conn.execute("CREATE TABLE cc_hidden (kind VARCHAR, ref_id INTEGER, PRIMARY KEY (kind, ref_id))")
    conn.row_factory = psycopg.rows.tuple_row
    return conn


def drive(conn, a, b, odo0, odo1):
    return conn.execute(
        "INSERT INTO trips (vin, start_date, destination_date, start_odometer, destination_odometer, start_position_latitude, start_position_longitude,"
        " destination_position_latitude, destination_position_longitude) VALUES (%s, %s, %s, %s, %s, 39.0, -89.0, 39.1, -89.1) RETURNING id",
        (VIN, T0 + a * M, None if b is None else T0 + b * M, odo0, odo1),
    ).fetchone()["id"]


def lost_day(conn):
    drive(conn, 0, 60, 2380.0, 2395.57)
    drive(conn, 165, 180, 2402.47, 2410.0)
    conn.execute(
        "INSERT INTO cc_positions (vin, at, latitude, longitude, odometer, level) VALUES (%s, %s, 39.1, -89.1, 2395.5, 80), (%s, %s, 39.2, -89.2, 2402.5, 74)", (VIN, T0 + 59 * M, VIN, T0 + 166 * M)
    )


def trips(conn):
    return conn.execute(
        "SELECT t.id, t.start_date, t.destination_date, t.start_odometer, t.destination_odometer, (g.trip_id IS NOT NULL) AS gap FROM trips t LEFT JOIN cc_gap_drives g ON g.trip_id = t.id ORDER BY t.start_date"
    ).fetchall()


def test_the_dead_zone_becomes_one_marked_drive_with_its_energy(conn):
    lost_day(conn)
    assert len(history.fill_gaps(conn, VIN, T0 - DAY)) == 1
    rows = trips(conn)
    assert [r["gap"] for r in rows] == [False, True, False]
    mid = rows[1]
    assert (mid["start_date"], mid["destination_date"], mid["start_odometer"], mid["destination_odometer"]) == (T0 + 60 * M, T0 + 165 * M, 2395.57, 2402.47)
    assert conn.execute("SELECT kwh FROM cc_trip_extras WHERE vin = %s AND start_date = %s", (VIN, T0 + 60 * M)).fetchone()["kwh"] == pytest.approx(6.0)


def test_a_rerun_adds_nothing_and_the_real_drives_are_untouched(conn):
    lost_day(conn)
    before = trips(conn)
    history.fill_gaps(conn, VIN, T0 - DAY)
    assert history.fill_gaps(conn, VIN, T0 - DAY) == []
    rows = trips(conn)
    assert len(rows) == 3 and rows[0] == before[0] and rows[2] == before[1], "the two real drives are as they were"
    assert conn.execute("SELECT COUNT(*) AS n FROM cc_gap_drives").fetchone()["n"] == 1


def test_a_dry_run_reads_only(conn):
    lost_day(conn)
    found = history.fill_gaps(conn, VIN, T0 - DAY, dry_run=True)
    assert len(found) == 1 and len(trips(conn)) == 2
    assert conn.execute("SELECT COUNT(*) AS n FROM cc_gap_drives").fetchone()["n"] == 0


def test_a_car_that_slept_with_no_gap_and_a_small_step_get_nothing(conn):
    drive(conn, 0, 60, 2380.0, 2395.57)
    drive(conn, 600, 620, 2395.57, 2400.0)
    drive(conn, 700, 720, 2400.3, 2405.0)
    assert history.fill_gaps(conn, VIN, T0 - DAY) == [] and len(trips(conn)) == 3


def test_a_stretch_with_a_drive_in_it_is_filled_around_the_drive_never_over_it(conn):
    lost_day(conn)
    real = drive(conn, 100, 110, 2398.0, 2399.0)
    added = history.fill_gaps(conn, VIN, T0 - DAY)
    assert [(g["start"], g["end"]) for g in added] == [(T0 + 60 * M, T0 + 100 * M), (T0 + 110 * M, T0 + 165 * M)]
    assert conn.execute("SELECT destination_odometer FROM trips WHERE id = %s", (real,)).fetchone()["destination_odometer"] == 2399.0
    assert history.fill_gaps(conn, VIN, T0 - DAY) == []


def test_a_charge_in_the_silence_splits_the_filled_drive_and_a_rerun_adds_nothing(conn):
    lost_day(conn)
    conn.execute(
        "INSERT INTO charging_sessions (vin, session_start_date, session_end_date, session_position_latitude, session_position_longitude) VALUES (%s, %s, %s, 39.15, -89.15)",
        (VIN, T0 + 100 * M, T0 + 130 * M),
    )
    assert len(history.fill_gaps(conn, VIN, T0 - DAY)) == 2
    assert [(r["start_date"], r["destination_date"]) for r in trips(conn) if r["gap"]] == [(T0 + 60 * M, T0 + 100 * M), (T0 + 130 * M, T0 + 165 * M)]
    assert history.fill_gaps(conn, VIN, T0 - DAY) == []


def test_a_charge_with_no_place_leaves_a_note_on_the_one_drive(conn):
    lost_day(conn)
    conn.execute("INSERT INTO charging_sessions (vin, session_start_date, session_end_date) VALUES (%s, %s, %s)", (VIN, T0 + 100 * M, T0 + 130 * M))
    assert len(history.fill_gaps(conn, VIN, T0 - DAY)) == 1
    assert "no place" in conn.execute("SELECT note FROM cc_gap_drives").fetchone()["note"]


def test_a_gap_row_whose_trip_a_reimport_replaced_is_dropped(conn):
    lost_day(conn)
    history.fill_gaps(conn, VIN, T0 - DAY)
    conn.execute("DELETE FROM trips WHERE id IN (SELECT trip_id FROM cc_gap_drives)")
    assert len(history.fill_gaps(conn, VIN, T0 - DAY)) == 1
    assert conn.execute("SELECT COUNT(*) AS n FROM cc_gap_drives").fetchone()["n"] == 1


def test_a_slow_long_stretch_is_a_window_that_keeps_its_miles_and_energy(conn):
    drive(conn, 0, 60, 2380.0, 2395.57)
    drive(conn, 400, 420, 2404.66, 2410.0)  # 9.09 mi over six hours
    conn.execute(
        "INSERT INTO cc_positions (vin, at, latitude, longitude, odometer, level) VALUES (%s, %s, 39.1, -89.1, 2395.5, 80), (%s, %s, 39.2, -89.2, 2404.7, 75)", (VIN, T0 + 59 * M, VIN, T0 + 401 * M)
    )
    (g,) = history.fill_gaps(conn, VIN, T0 - DAY)
    assert g["window"] is True and g["miles"] == pytest.approx(9.09) and g["kwh"] == pytest.approx(5.0)
    assert conn.execute("SELECT window_only FROM cc_gap_drives").fetchone()["window_only"] is True
    lost_ok = nosignal.is_window(T0, T0 + 22 * M, 6.9)
    assert lost_ok is False, "6.9 miles in 22 minutes is a drive"


def test_the_automatic_fill_only_takes_silences_that_began_after_it_went_live(conn):
    lost_day(conn)  # the silence began at +60 min, in the past
    assert history.fill_gaps(conn, VIN, T0 - DAY, auto=True) == [], "first run: the floor is set to now, and this silence is older"
    floor = conn.execute("SELECT value FROM cc_state WHERE key = %s", (nosignal.LIVE_KEY,)).fetchone()["value"]
    assert history.fill_gaps(conn, VIN, T0 - DAY, auto=True) == []
    assert conn.execute("SELECT value FROM cc_state WHERE key = %s", (nosignal.LIVE_KEY,)).fetchone()["value"] == floor, "stored once"
    assert len(history.fill_gaps(conn, VIN, T0 - DAY)) == 1, "the hand-run fill still reaches back"


def test_a_dry_automatic_run_writes_no_floor(conn):
    lost_day(conn)
    history.fill_gaps(conn, VIN, T0 - DAY, dry_run=True, auto=True)
    assert conn.execute("SELECT COUNT(*) AS n FROM cc_state").fetchone()["n"] == 0


def test_the_site_ddl_makes_the_marker_table():
    assert "cc_gap_drives" in history.IMPORT_DDL


def test_a_drive_caught_already_moving_starts_where_the_car_was_parked(conn):
    """Parked overnight, the feed woke 0.6 mi into the morning drive at 40 mph: no window drive, the morning
    drive starts from the parked spot 54 s earlier and keeps what it had under its start time."""
    drive(conn, 0, 60, 2380.0, 2395.57)
    morning = drive(conn, 900, 920, 2396.17, 2405.0)
    conn.execute("INSERT INTO cc_positions (vin, at, latitude, longitude, odometer, speed) VALUES (%s, %s, 39.2, -89.2, 2396.17, 40)", (VIN, T0 + 900 * M))
    # a Lucid is still rolling in at its last reading, and parked half a minute later
    conn.execute("INSERT INTO cc_positions (vin, at, latitude, longitude, odometer, speed) VALUES (%s, %s, 39.1, -89.1, 2395.5, 7)", (VIN, T0 + 59.5 * M))
    conn.execute("INSERT INTO cc_trip_extras (vin, start_date, kwh) VALUES (%s, %s, 2.5)", (VIN, T0 + 900 * M))
    (g,) = history.fill_gaps(conn, VIN, T0 - DAY)
    assert g["late_start"] == morning
    rows = trips(conn)
    assert len(rows) == 2 and not any(r["gap"] for r in rows), "no drive of its own"
    start = T0 + 900 * M - timedelta(seconds=54)
    assert (rows[1]["start_date"], rows[1]["start_odometer"]) == (start, 2395.57)
    assert conn.execute("SELECT start_position_latitude FROM trips WHERE id = %s", (morning,)).fetchone()["start_position_latitude"] == 39.1, "the parked spot"
    assert conn.execute("SELECT kwh FROM cc_trip_extras WHERE vin = %s AND start_date = %s", (VIN, start)).fetchone()["kwh"] == 2.5
    assert conn.execute("SELECT old_start, old_odometer FROM cc_late_starts").fetchone() == {"old_start": T0 + 900 * M, "old_odometer": 2396.17}
    assert history.fill_gaps(conn, VIN, T0 - DAY) == [], "a rerun finds nothing"


def test_a_drive_whose_first_reading_is_stopped_or_too_far_is_still_a_window(conn):
    drive(conn, 0, 60, 2380.0, 2395.57)
    drive(conn, 900, 920, 2396.17, 2405.0)
    conn.execute("INSERT INTO cc_positions (vin, at, latitude, longitude, odometer, speed) VALUES (%s, %s, 39.2, -89.2, 2396.17, 0)", (VIN, T0 + 900 * M))
    (g,) = history.fill_gaps(conn, VIN, T0 - DAY, dry_run=True)
    assert g.get("late_start") is None and g["window"] is True, "stopped at its first reading: when it moved is unknown"
    conn.execute("UPDATE cc_positions SET speed = 20")
    conn.execute("UPDATE trips SET start_odometer = 2405.0, destination_odometer = 2410.0 WHERE start_date = %s", (T0 + 900 * M,))
    (g,) = history.fill_gaps(conn, VIN, T0 - DAY, dry_run=True)
    assert g.get("late_start") is None, "9.4 mi at 20 mph is not a missed minute"


def fix(conn, at, odo, speed, state, lat=39.1):
    conn.execute("INSERT INTO cc_positions (vin, at, latitude, longitude, odometer, speed, state) VALUES (%s, %s, %s, -89.1, %s, %s, %s)", (VIN, T0 + at * M, lat, odo, speed, state))


def test_a_drive_whose_signal_went_ends_where_the_car_was_next_heard_parked(conn):
    """2026-12-27: silent at 60 mph, next heard the morning after, asleep and 3 miles on. The drive ends there three
    minutes later, on the parked reading alone: no drive has followed it yet."""
    evening = drive(conn, 0, 10, 2380.0, 2385.0)
    fix(conn, 10, 2385.0, 60, "Driving")
    assert history.fill_gaps(conn, VIN, T0 - DAY) == [], "nothing heard since"
    fix(conn, 850, 2388.0, 0, "Sleeping", lat=39.14)
    conn.execute("INSERT INTO cc_trip_extras (vin, start_date, kwh) VALUES (%s, %s, 2.0)", (VIN, T0))
    (g,) = history.fill_gaps(conn, VIN, T0 - DAY)
    assert g["early_end"] == evening and "3.0 mi joins the drive before it" in nosignal.line(g, timezone.utc)
    (row,) = trips(conn)
    assert (row["id"], row["start_date"], row["destination_date"], row["destination_odometer"], row["gap"]) == (evening, T0, T0 + 13 * M, 2388.0, False)
    assert conn.execute("SELECT destination_position_latitude AS la FROM trips").fetchone()["la"] == 39.14
    assert conn.execute("SELECT kwh FROM cc_trip_extras").fetchone()["kwh"] == pytest.approx(3.2), "8 miles at what 5 took"
    assert conn.execute("SELECT old_end, old_odometer, new_end FROM cc_early_ends").fetchone() == {"old_end": T0 + 10 * M, "old_odometer": 2385.0, "new_end": T0 + 13 * M}
    drive(conn, 900, 920, 2388.0, 2396.0)
    assert history.fill_gaps(conn, VIN, T0 - DAY) == [], "and the drive that follows finds nothing left over"
    # the plugin closing its own trip late, put back by the rebuild: pushed on again, its energy not twice
    conn.execute("UPDATE trips SET destination_date = %s, destination_odometer = 2385.0 WHERE id = %s", (T0 + 10 * M, evening))
    assert len(history.fill_gaps(conn, VIN, T0 - DAY)) == 1
    assert trips(conn)[0]["destination_date"] == T0 + 13 * M
    assert conn.execute("SELECT kwh FROM cc_trip_extras").fetchone()["kwh"] == pytest.approx(3.2)


@pytest.mark.parametrize(
    "last, heard",
    [
        ((60, "Driving"), (2388.0, 0, "Driving")),  # stopped with the car on: a light, on the way out of the dead zone
        ((60, "Driving"), (2388.0, 30, None)),
        ((60, "Driving"), (2404.0, 0, "Sleeping")),  # 19 miles is not the last few minutes
        ((0, "Driving"), (2388.0, 0, "Sleeping")),  # it had stopped when last heard: a drive nobody saw
    ],
)
def test_a_silence_that_does_not_say_the_drive_went_on_there_leaves_it(conn, last, heard):
    drive(conn, 0, 10, 2380.0, 2385.0)
    fix(conn, 10, 2385.0, *last)
    fix(conn, 850, *heard)
    assert history.fill_gaps(conn, VIN, T0 - DAY) == [] and trips(conn)[0]["destination_date"] == T0 + 10 * M
    drive(conn, 900, 920, heard[0], heard[0] + 8)
    assert [g.get("window") for g in history.fill_gaps(conn, VIN, T0 - DAY)] == [True], "an Offline stretch, once a drive follows, as before"


def test_the_next_drive_starting_parked_says_where_the_last_one_ended(conn):
    """A Tesla's feed sends no parked reading: the next drive's first ones stand still where the car had been left."""
    drive(conn, 0, 10, 2380.0, 2385.0)
    drive(conn, 900, 920, 2388.0, 2396.0)
    fix(conn, 10, 2385.0, 60, None)
    fix(conn, 900, 2388.0, 0, None)
    (g,) = history.fill_gaps(conn, VIN, T0 - DAY)
    assert g["end"] == T0 + 13 * M and [r["gap"] for r in trips(conn)] == [False, False]


def test_a_charge_right_where_the_signal_went_is_not_driven_over(conn):
    drive(conn, 0, 10, 2380.0, 2385.0)
    fix(conn, 10, 2385.0, 60, "Driving")
    fix(conn, 850, 2388.0, 0, "Sleeping")
    conn.execute("INSERT INTO charging_sessions (vin, session_start_date, session_end_date) VALUES (%s, %s, %s)", (VIN, T0 + 11 * M, T0 + 60 * M))
    assert history.fill_gaps(conn, VIN, T0 - DAY) == []


def test_the_rebuild_leaves_a_pushed_on_end_alone(conn):
    """The rebuild works drives out from the readings, which stop where the signal did: run again and again, it keeps
    the end it was given, and the last thing heard was enough to give it."""
    conn.execute("CREATE TABLE states (id SERIAL PRIMARY KEY, vin VARCHAR, first_date TIMESTAMPTZ, last_date TIMESTAMPTZ, state VARCHAR)")
    conn.execute("INSERT INTO cc_state (key, value) VALUES (%s, %s)", (nosignal.LIVE_KEY, (T0 - DAY).isoformat()))
    conn.execute("INSERT INTO states (vin, first_date, last_date, state) VALUES (%s, %s, %s, 'DRIVING'), (%s, %s, %s, 'OFFLINE')", (VIN, T0, T0 + 850 * M, VIN, T0 + 850 * M, T0 + 870 * M))
    for i in range(11):
        fix(conn, i, 2380 + i * 0.5, 60, "Driving", lat=39.0 + i * 0.007)
    fix(conn, 850, 2388.0, 0, "Sleeping", lat=39.14)
    for later in (870, 875, 880):
        driverebuild.run(conn, VIN, T0 - DAY, now=T0 + later * M)
        (row,) = trips(conn)
        assert (row["destination_date"], row["destination_odometer"]) == (T0 + 13 * M, 2388.0)


def reimport(conn, *trips, rolling=False, readings=None):
    """The same file again: its drives as the source has them, over the whole span."""
    from test_driveedits_import import replay, trip

    rows = [trip(T0 + a * M, b - a, odo) for a, b, odo in trips]
    out = replay(T0 - DAY, T0 + 30 * DAY, rows)
    if readings:
        out["positions"] = readings
    history.write_history(conn, VIN, "Alpha", "Tesla", "model3", 100.0, out, "imp", "test", timezone.utc, rolling=rolling)


def test_a_late_started_drive_keeps_its_id_through_a_reimport_and_is_moved_again(importing):
    conn = importing
    reimport(conn, (0, 60, 100.0), (900, 920, 130.6))
    (g,) = history.fill_gaps(conn, VIN, T0 - DAY)
    morning, start = g["late_start"], g["start"]
    assert start < T0 + 900 * M
    for _ in range(2):  # and again: the second import finds what the first one moved
        reimport(conn, (0, 60, 100.0), (900, 920, 130.6))
        ids = [r[0] for r in conn.execute("SELECT id FROM trips ORDER BY start_date").fetchall()]
        assert len(ids) == 2 and ids[1] == morning, "its tag and its page are kept under the id"
        assert conn.execute("SELECT start_date FROM trips WHERE id = %s", (morning,)).fetchone()[0] == start, "moved again"
        assert conn.execute("SELECT trip_id, old_start FROM cc_late_starts").fetchall() == [(morning, T0 + 900 * M)]


def test_a_pushed_on_end_keeps_its_drive_through_a_reimport_and_is_pushed_on_again(importing):
    """The source's own readings: moving at the last one, 3 miles on and still the next time it was heard."""
    conn = importing
    heard = [(T0 + 60 * M, 39.1, -89.1, 0.0, 70.0, 130.0, 60.0, "Driving"), (T0 + 850 * M, 39.14, -89.1, 0.0, 68.0, 133.0, 0.0, "Sleeping")]
    reimport(conn, (0, 60, 100.0), (900, 920, 133.0), readings=heard)
    (g,) = history.fill_gaps(conn, VIN, T0 - DAY)
    ends = [(g["early_end"], T0 + 63 * M, 133.0)]
    for _ in range(3):
        assert conn.execute("SELECT id, destination_date, destination_odometer FROM trips ORDER BY start_date LIMIT 1").fetchall() == ends
        assert conn.execute("SELECT trip_id, old_end FROM cc_early_ends").fetchall() == [(g["early_end"], T0 + 60 * M)]
        reimport(conn, (0, 60, 100.0), (900, 920, 133.0), readings=heard)


def test_a_reimport_makes_its_old_no_signal_drives_again(importing):
    """The dead zone is older than the automatic fill looks back and was filled by hand; the same file loaded again
    removes it with the rest, and puts it back under its id."""
    conn = importing
    assert T0 < datetime.now(timezone.utc) - nosignal.RECENT
    reimport(conn, (0, 60, 100.0), (165, 180, 145.0))
    assert conn.execute("SELECT count(*) FROM cc_gap_drives").fetchone()[0] == 0, "nobody asked for it yet"
    history.fill_gaps(conn, VIN, T0 - DAY)
    before = conn.execute("SELECT t.id, t.start_date, t.destination_date FROM trips t JOIN cc_gap_drives g ON g.trip_id = t.id").fetchall()
    assert len(before) == 1
    conn.execute("UPDATE cc_gap_drives SET stops = %s", ('[{"name": "Lake", "lat": null, "lon": null, "at": null}]',))
    reimport(conn, (0, 60, 100.0), (165, 180, 145.0))
    assert conn.execute("SELECT stops FROM cc_gap_drives").fetchone()[0][0]["name"] == "Lake", "where its owner said it stopped stays with it"
    assert conn.execute("SELECT t.id, t.start_date, t.destination_date FROM trips t JOIN cc_gap_drives g ON g.trip_id = t.id").fetchall() == before


def test_a_drive_that_comes_out_of_the_dead_zone_moving_is_kept_whole(conn):
    """2026-12-27: silent from +7 to +128, already driving when the signal came back, parked at +133, then on again for a
    minute. The rebuild ran while that drive was still settling and filled its own readings as unseen miles."""
    conn.execute("CREATE TABLE states (id SERIAL PRIMARY KEY, vin VARCHAR, first_date TIMESTAMPTZ, last_date TIMESTAMPTZ, state VARCHAR)")
    conn.execute("INSERT INTO cc_state (key, value) VALUES (%s, %s)", (nosignal.LIVE_KEY, (T0 - DAY).isoformat()))
    for a, b, state in ((0, 133, "DRIVING"), (133, 138, "PARKED"), (138, 139, "IGNITION_ON"), (139, 160, "PARKED")):
        conn.execute("INSERT INTO states (vin, first_date, last_date, state) VALUES (%s, %s, %s, %s)", (VIN, T0 + a * M, T0 + b * M, state))
    moving = [(m, 3721.0 + m) for m in range(8)] + [(128, 3735.1), (129, 3735.2), (130, 3736.4), (131, 3736.9), (132, 3737.3), (133, 3737.7)]
    for m, odo in moving + [(138, 3737.7), (139, 3737.7)]:
        conn.execute(
            "INSERT INTO cc_positions (vin, at, latitude, longitude, odometer, level, speed, state) VALUES (%s, %s, %s, -89.0, %s, 90, %s, %s)",
            (VIN, T0 + m * M, 39.0 + (odo - 3721) / 69, odo, 45 if m < 133 else 0, "Driving" if m < 133 else "Idle"),
        )
    drive(conn, 0, 7, 3721.0, 3728.0)  # closed at its last fix while the car was silent
    drive(conn, 138, 139, 3737.7, 3737.7)
    driverebuild.run(conn, VIN, T0 - M, now=T0 + 142 * M)
    assert not [r for r in trips(conn) if r["gap"]], "the drive out of the dead zone has not settled: nothing is filled yet"
    driverebuild.run(conn, VIN, T0 - M, now=T0 + 160 * M)
    got = [(round((r["start_date"] - T0) / M), round((r["destination_date"] - T0) / M), r["gap"]) for r in trips(conn) if r["destination_odometer"] > r["start_odometer"]]
    assert got == [(0, 7, False), (7, 128, True), (128, 133, False)], "and no start is made up: the car was moving when it was last seen"
    assert sum(r["destination_odometer"] - r["start_odometer"] for r in trips(conn)) == pytest.approx(16.7), "every mile once"


def test_a_drive_that_went_on_through_the_dead_zone_is_one_drive_with_no_offline_stretch(conn):
    conn.execute("CREATE TABLE states (id SERIAL PRIMARY KEY, vin VARCHAR, first_date TIMESTAMPTZ, last_date TIMESTAMPTZ, state VARCHAR)")
    conn.execute("INSERT INTO cc_state (key, value) VALUES (%s, %s)", (nosignal.LIVE_KEY, (T0 - DAY).isoformat()))
    for a, b, state in ((0, 74, "DRIVING"), (74, 100, "PARKED")):
        conn.execute("INSERT INTO states (vin, first_date, last_date, state) VALUES (%s, %s, %s, %s)", (VIN, T0 + a * M, T0 + b * M, state))
    for m in [*range(21), *range(54, 75)]:  # 45 mph all the way, silent from +20 to +54
        conn.execute(
            "INSERT INTO cc_positions (vin, at, latitude, longitude, odometer, level, speed, state) VALUES (%s, %s, %s, -89.0, %s, 80, %s, 'Driving')",
            (VIN, T0 + m * M, 39.0 + m * 0.01, 1000 + m * 0.75, 45 if m < 74 else 0),
        )
    drive(conn, 0, 20, 1000.0, 1015.0)
    drive(conn, 54, 74, 1040.5, 1055.5)
    for _ in range(2):
        driverebuild.run(conn, VIN, T0 - M, now=T0 + 100 * M)
        got = trips(conn)
        assert [(round((r["start_date"] - T0) / M), round((r["destination_date"] - T0) / M), r["gap"]) for r in got] == [(0, 74, False)]
        assert got[0]["destination_odometer"] - got[0]["start_odometer"] == pytest.approx(55.5)
