"""Check for missing against a real Postgres (pgserver): what a TeslaMate database holds and Car Command does not."""

import pytest

import history
import missing
import teslamate_live

pytest.importorskip("pgserver")
from test_teslamate_past_sql import CAR, NOW, VIN, H, M, all_of_it, live, poller, rows, server  # noqa: E402, F401 - fixtures

ALPHA = {"vin": VIN, "name": "Alpha", "model": "Model 3", "capacity": None}
EVERYTHING = {
    "trips": "SELECT start_date, destination_date, start_odometer, destination_odometer FROM trips ORDER BY 1",
    "charges": "SELECT session_start_date, session_end_date, start_level, end_level FROM charging_sessions ORDER BY 1",
    "positions": "SELECT at, latitude, odometer FROM cc_positions ORDER BY 1",
    "states": "SELECT first_date, last_date, state FROM states ORDER BY 1",
}


def look(p, write=False, car=CAR):
    with p.mate() as tm:
        return missing.run(p.ours, missing.teslamate_windows(tm, car, NOW), ALPHA, "teslamate", teslamate_live.DEFAULT_TZ, write)


@pytest.fixture
def full(poller, monkeypatch):  # noqa: F811
    monkeypatch.setattr(missing, "fill_after_import", lambda *a: (0, 0))
    live(poller)
    all_of_it(poller)
    return poller


def everything(p):
    return {k: rows(p, sql) for k, sql in EVERYTHING.items()}


def test_nothing_is_missing_from_what_was_followed(full):
    got = look(full)
    assert (got["drives"], got["charges"], got["differ"], got["known"]) == (0, 0, 0, True)


def test_a_hole_is_counted_then_filled_and_the_rest_is_as_it_was(full):
    before = everything(full)
    trips, charges = before["trips"], before["charges"]
    a, b = trips[10], trips[20]
    with full.ours() as c:  # two drives and a charge that never came in: the logger had the car parked right through
        for t in (a, b):
            c.execute("DELETE FROM trips WHERE start_date = %s", (t["start_date"],))
            c.execute("DELETE FROM cc_positions WHERE at BETWEEN %s AND %s", (t["start_date"], t["destination_date"]))
        c.execute("DELETE FROM charging_sessions WHERE session_start_date = %s", (charges[4]["session_start_date"],))
    holed = everything(full)
    got = look(full)
    assert (got["drives"], got["charges"], got["differ"]) == (2, 1, 0) and 37 < got["miles"] < 38
    assert everything(full) == holed, "a check writes nothing"
    assert look(full, write=True)["drives"] == 2
    after = everything(full)
    assert after["trips"] == trips and after["charges"] == charges
    assert [p["at"] for p in after["positions"]] == [p["at"] for p in before["positions"]]
    assert look(full)["drives"] == look(full)["charges"] == 0, "a second look finds nothing"


def test_a_night_held_around_a_missing_drive_keeps_both_its_ends(full):
    t = rows(full, EVERYTHING["trips"])[10]
    lo, hi = t["start_date"] - 6 * H, t["destination_date"] + 6 * H
    with full.ours() as c:
        c.execute("DELETE FROM trips WHERE start_date = %s", (t["start_date"],))
        c.execute("DELETE FROM states WHERE last_date > %s AND first_date < %s", (lo, hi))
        c.execute("INSERT INTO states (vin, first_date, last_date, state) VALUES (%s, %s, %s, 'asleep')", (VIN, lo, hi))
        c.execute("INSERT INTO outside_temperatures (vin, first_date, last_date, outside_temperature) VALUES (%s, %s, %s, 50)", (VIN, lo, hi))
    assert look(full, write=True)["drives"] == 1
    states = rows(full, "SELECT first_date, last_date, state FROM states WHERE last_date > %s AND first_date < %s ORDER BY first_date", lo, hi)
    assert states[0]["first_date"] == lo and states[0]["last_date"] == t["start_date"] and states[0]["state"] == "asleep"
    assert states[-1]["last_date"] == hi and states[-1]["first_date"] == t["destination_date"] and states[-1]["state"] == "asleep"
    assert len(states) > 2
    temps = rows(full, "SELECT first_date, last_date FROM outside_temperatures WHERE outside_temperature = 50")
    assert [(r["first_date"], r["last_date"]) for r in temps] == [(lo, hi)], "TeslaMate had none here: the held one stays"


def test_the_same_drive_by_another_clock_is_not_added_again(full):
    t = rows(full, EVERYTHING["trips"])[10]
    with full.ours() as c:
        c.execute("UPDATE trips SET start_date = start_date + interval '35 minutes', destination_date = destination_date + interval '35 minutes' WHERE start_date = %s", (t["start_date"],))
    assert look(full, write=True)["drives"] == 0


def test_a_drive_that_differs_is_counted_and_left(full):
    t = rows(full, EVERYTHING["trips"])[10]
    with full.ours() as c:
        c.execute("UPDATE trips SET destination_odometer = start_odometer + 5 WHERE start_date = %s", (t["start_date"],))
    held = everything(full)
    got = look(full, write=True)
    assert (got["drives"], got["differ"]) == (0, 1) and everything(full) == held


def test_a_car_never_followed_comes_in_whole_but_for_the_last_two_days(poller, monkeypatch):  # noqa: F811
    monkeypatch.setattr(missing, "fill_after_import", lambda *a: (0, 0))
    got = look(poller)
    assert got["known"] is False and got["drives"] == 34 and got["charges"] == 11
    look(poller, write=True)
    assert len(rows(poller, "SELECT 1 FROM trips")) == 34 and len(rows(poller, "SELECT 1 FROM charging_sessions")) == 11
    over = "SELECT COUNT(*) AS n FROM states a JOIN states b ON a.id < b.id AND a.first_date < b.last_date AND b.first_date < a.last_date"
    assert rows(poller, over)[0]["n"] == 0


def test_a_failure_half_way_leaves_the_held_history_as_it_was(full, monkeypatch):
    t = rows(full, EVERYTHING["trips"])[10]
    with full.ours() as c:
        c.execute("DELETE FROM trips WHERE start_date = %s", (t["start_date"],))
    held = everything(full)
    monkeypatch.setattr(history, "real_software_changes", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        look(full, write=True)
    assert everything(full) == held


# ---- TeslaFi's summaries and exports, and Tessie
def bring(p, windows, source, write=False, detail=None):
    return missing.run(p.ours, windows, ALPHA, source, teslamate_live.DEFAULT_TZ, write, detail=detail)


@pytest.fixture
def held(poller, monkeypatch):  # noqa: F811
    monkeypatch.setattr(missing, "fill_after_import", lambda *a: (0, 0))
    with poller.ours() as c:
        c.execute("CREATE TABLE cc_trip_facts (trip_id INTEGER PRIMARY KEY, max_mph REAL, temp_f REAL); CREATE TABLE cc_drive_tags (trip_id INTEGER PRIMARY KEY, tag TEXT, note TEXT)")
    return poller


DAY = 24 * H


def summaries(days):
    """What TeslaFi's history answers: a 20 mile drive on each of these days ago, a charge three hours after it."""
    import test_teslafi_history as t

    def fetch(token, command, a, b):
        rows = []
        for d in days:
            at = NOW - d * DAY + (0 if command == "drives" else 3) * H
            if a <= at.date() <= b:
                odo = 50000 - 100 * d
                rows.append(t.drive(date=f"{at:%Y-%m-%d %H:%M:%S}", startOdo=str(odo), endOdo=str(odo + 20)) if command == "drives" else t.charge(date=f"{at:%Y-%m-%d %H:%M:%S}"))
        return rows

    return fetch


def test_teslafis_summaries_fill_only_the_days_that_are_not_held(held):
    look = lambda days, write=False: bring(held, missing.feed_windows("t", VIN, NOW, summaries(days), lambda s: None), "teslafi-feed", write)  # noqa: E731
    some, every = [5, 30, 92, 150], [1, 5, 20, 30, 92, 93, 150]
    assert look(some, write=True)["drives"] == 4
    before = everything(held)
    got = look(every)
    assert (got["drives"], got["charges"], got["differ"], round(got["miles"])) == (2, 2, 0, 40), "20 and 93 days ago; yesterday is too fresh"
    assert everything(held) == before
    look(every, write=True)
    after = everything(held)
    assert len(after["trips"]) == len(after["charges"]) == 6 and all(t in after["trips"] for t in before["trips"])
    assert look(every)["drives"] == look(every)["charges"] == 0
    kept = rows(held, "SELECT f.max_mph, g.tag FROM trips t JOIN cc_trip_facts f ON f.trip_id = t.id JOIN cc_drive_tags g ON g.trip_id = t.id")
    assert len(kept) == 6 and kept[0] == {"max_mph": 84, "tag": "Commute"}


def test_a_drive_across_the_edge_of_two_windows_is_found_once(held):
    edge = (missing.SETTLED + missing.QUARTER).total_seconds() / 86400
    at = edge + 10 / 1440  # twenty minutes long, ten of them on each side
    assert bring(held, missing.feed_windows("t", VIN, NOW, summaries([at]), lambda s: None), "teslafi-feed")["drives"] == 1


def test_tessies_lists_are_compared_first_and_only_the_missing_drives_routes_are_read(held, monkeypatch):
    import test_tessie_import as t

    route = t.route
    on = lambda start: (t.epoch(*start) - t.epoch(2026, 1, 1)) / 8640  # noqa: E731
    monkeypatch.setattr(t, "route", lambda start, *a: [{**r, "odometer": r["odometer"] + on(start)} for r in route(start, *a)])  # the car goes on between them

    stamp = lambda d, h=0: (NOW - d * DAY + h * H).timetuple()[:6]  # noqa: E731
    api = t.Tessie([t.drive(stamp(d), odometer_distance=6.0) for d in (4, 10, 40)], [t.charge(stamp(10, 2))])
    go = lambda write=False: bring(held, missing.tessie_windows(api, VIN, "Alpha", NOW), "tessie", write, missing.tessie_detail(api, VIN, "Alpha"))  # noqa: E731
    got = go()
    assert (got["drives"], got["charges"], got["miles"]) == (3, 1, 18.0) and not [a for a, _ in api.asked if a.endswith("/states")]
    go(write=True)
    assert len([a for a, _ in api.asked if a.endswith("/states")]) == 4 and len(everything(held)["positions"]) >= 15
    with held.ours() as c:
        c.execute("DELETE FROM trips WHERE start_date = %s", (NOW - 10 * DAY,))
        c.execute("DELETE FROM cc_positions WHERE at BETWEEN %s AND %s", (NOW - 10 * DAY, NOW - 10 * DAY + H))
    api.asked.clear()
    assert go(write=True)["drives"] == 1 and len([a for a, _ in api.asked if a.endswith("/states")]) == 1
    assert len(everything(held)["trips"]) == 3 and go()["drives"] == 0
    with held.ours() as c:  # the same miles, held on a day the list does not say
        c.execute("UPDATE trips SET start_date = start_date - interval '3 days', destination_date = destination_date - interval '3 days' WHERE start_date = %s", (NOW - 10 * DAY,))
    before = everything(held)["trips"]
    got = go(write=True)
    assert got["drives"] == 0 and got["differ"] >= 1 and everything(held)["trips"] == before


def test_a_source_that_stops_answering_half_way_through_a_month_writes_none_of_it(held):
    import test_tessie_import as t

    api = t.Tessie([t.drive((NOW - d * DAY).timetuple()[:6]) for d in (4, 4.5)])
    calls = []

    def detail(group):
        calls.append(group)
        if len(calls) > 1:
            raise ConnectionError
        return missing.tessie_detail(api, VIN, "Alpha")(group)

    with held.ours() as c:  # the car is held parked between them, so they are two stretches
        c.execute("INSERT INTO states (vin, first_date, last_date, state) VALUES (%s, %s, %s, 'parked')", (VIN, NOW - 4.4 * DAY, NOW - 4.1 * DAY))
    with pytest.raises(ConnectionError):
        bring(held, missing.tessie_windows(api, VIN, "Alpha", NOW), "tessie", True, detail)
    assert len(calls) == 2 and everything(held)["trips"] == []


def test_an_export_fills_a_hole_and_leaves_the_rest(held, tmp_path):
    import demo
    import teslafi_load

    demo.write(str(tmp_path / "Alpha.csv"), days=20)
    out = teslafi_load.parse(tmp_path / "Alpha.csv")
    late = max(out["last"], NOW) + 3 * DAY  # so that all of it has settled
    go = lambda write=False: bring(held, missing.file_windows(teslafi_load.parse(tmp_path / "Alpha.csv"), late), "teslafi", write)  # noqa: E731
    n = go()["drives"]
    assert n > 10
    go(write=True)
    whole = everything(held)
    t = whole["trips"][5]
    with held.ours() as c:
        c.execute("DELETE FROM trips WHERE start_date = %s", (t["start_date"],))
        c.execute("DELETE FROM cc_positions WHERE at BETWEEN %s AND %s", (t["start_date"], t["destination_date"]))
    assert go()["drives"] == 1 and go(write=True)["drives"] == 1
    after = everything(held)
    assert after["trips"] == whole["trips"] and after["charges"] == whole["charges"] and len(after["positions"]) == len(whole["positions"])
    assert go()["drives"] == go()["charges"] == go()["differ"] == 0


@pytest.fixture
def feed(held, monkeypatch):
    """A TeslaFi token just connected to an empty install, its live rows and last year (catch_up) not in yet."""
    import teslafi_history
    import teslafi_live

    monkeypatch.setattr(missing.time, "sleep", lambda s: None)
    monkeypatch.setattr(teslafi_history, "fill_after_import", lambda *a: (0, 0))

    def follow(days):
        asked = []
        answer = summaries(days)
        monkeypatch.setattr(teslafi_history, "http_fetch", lambda token, command, a, b: asked.append(b) or answer(token, command, a, b))
        p = teslafi_live.TeslaFiPoller([f"{VIN}:tok"], connect=held.ours)
        p.asked, p.told = asked, []
        p.on_history = p.told.append
        return p

    with held.ours() as c:
        c.execute("CREATE TABLE IF NOT EXISTS cc_state (key TEXT PRIMARY KEY, value TEXT)")
    return follow


def older(p, until=None, now=NOW):
    import time

    p.past(VIN, "tok", now, until or time.monotonic() + 60)


def test_connecting_teslafi_brings_all_it_logged_and_asks_once(held, feed):
    days = [5, 200, 400, 700, 1000]
    p = feed(days)
    older(p)
    assert len(rows(held, EVERYTHING["trips"])) == len(rows(held, EVERYTHING["charges"])) == 5 and p.told == [VIN]
    before, n = everything(held), len(p.asked)
    older(p)
    again = feed(days)
    older(again)
    assert len(p.asked) == n and not again.asked and everything(held) == before, "all in: not asked for again, nor after a restart"


def test_what_is_held_is_left_and_only_the_time_before_it_is_asked_for(held, feed):
    bring(held, missing.feed_windows("t", VIN, NOW, summaries([30, 100]), lambda s: None), "teslafi-feed", True)
    p = feed([5, 60, 100, 300])
    older(p)
    first = (NOW - 100 * DAY).date()
    assert max(p.asked) <= first + DAY
    starts = [r["start_date"].astimezone(NOW.tzinfo).date() for r in rows(held, EVERYTHING["trips"])]
    assert starts == [(NOW - d * DAY).date() for d in (300, 100, 30)], "a hole in what is held is for Check for missing"


def test_older_history_carries_on_where_it_stopped(held, feed, monkeypatch):
    import teslafi_history

    p = feed([50, 200, 400])
    answer = teslafi_history.http_fetch
    monkeypatch.setattr(teslafi_history, "http_fetch", lambda t, c, a, b: (_ for _ in ()).throw(ConnectionError("tok down")) if b < (NOW - 150 * DAY).date() else answer(t, c, a, b))
    older(p)
    assert len(rows(held, EVERYTHING["trips"])) == 1 and VIN not in p.past_done
    monkeypatch.setattr(teslafi_history, "http_fetch", answer)
    p.asked.clear()
    older(p)
    assert not p.asked, "it waits an hour after a failure"
    older(p, now=NOW + 2 * H)
    assert len(rows(held, EVERYTHING["trips"])) == 3 and max(p.asked) < (NOW - 80 * DAY).date(), "from where it got to, not from the top"


def test_a_car_another_source_writes_gets_none_of_it(held, feed):
    with held.ours() as c:
        c.execute("INSERT INTO cc_state (key, value) VALUES (%s, 'tesla')", (f"history_writer:{VIN}",))
    p = feed([5, 200])
    older(p)
    assert not p.asked and rows(held, EVERYTHING["trips"]) == []


def test_an_export_puts_its_routes_in_place_of_the_summaries(held, tmp_path, monkeypatch):
    import demo
    import teslafi_history
    import teslafi_load
    import test_teslafi_history as t

    monkeypatch.setattr(teslafi_history, "fill_after_import", lambda *a: (0, 0))
    monkeypatch.setattr(teslafi_load, "fill_after_import", lambda *a: (0, 0))
    path = tmp_path / "Alpha.csv"
    demo.write(str(path), days=20)
    out = teslafi_load.parse(path)
    listed = [
        t.drive(date=f"{d['start_date'].astimezone(teslafi_history.timezone.utc):%Y-%m-%d %H:%M:%S}", startOdo=str(d["start_odometer"]), endOdo=str(d["destination_odometer"])) for d in out["trips"]
    ]
    teslafi_history.backfill(held.ours, VIN, "t", out["first"].date(), out["last"].date(), fetch=lambda token, command, a, b: listed if command == "drives" else [])
    assert len(rows(held, EVERYTHING["trips"])) == len(listed) > 10 and not rows(held, EVERYTHING["positions"])
    with held.ours() as c:
        teslafi_load.store(path, teslafi_load.parse(path), VIN, "Alpha", c)
    after = everything(held)
    assert len(after["trips"]) == len(out["trips"]) and len(after["charges"]) == len(out["charging_sessions"]) and len(after["positions"]) == len(out["positions"]) > 100


# ---- nothing held is ever made worse
def test_a_drive_missing_between_two_held_to_the_second_is_added_and_they_stay(held):
    windows = lambda: missing.feed_windows("t", VIN, NOW, summaries([5]), lambda s: None)  # noqa: E731
    bring(held, windows(), "teslafi-feed", write=True)
    (it,) = everything(held)["trips"]
    a, b, x, y = it["start_date"], it["destination_date"], it["start_odometer"], it["destination_odometer"]
    with held.ours() as c:
        c.execute("DELETE FROM trips")
        for p, q, u, v in ((a - H, a, x - 30, x), (b, b + H, y, y + 30)):
            c.execute("INSERT INTO trips (vin, start_date, destination_date, start_odometer, destination_odometer) VALUES (%s, %s, %s, %s, %s)", (VIN, p, q, u, v))
    before = rows(held, "SELECT * FROM trips ORDER BY start_date")
    got = bring(held, windows(), "teslafi-feed", write=True)
    after = rows(held, "SELECT * FROM trips ORDER BY start_date")
    assert (got["drives"], got["differ"]) == (1, 0) and [after[0], after[2]] == before and (after[1]["start_date"], after[1]["destination_date"]) == (a, b)
    again = bring(held, windows(), "teslafi-feed")
    assert (again["drives"], again["differ"]) == (0, 0)


def test_a_charge_added_the_second_a_held_drive_ends_leaves_the_drive_alone(held):
    look = lambda write=False: bring(held, missing.feed_windows("t", VIN, NOW, summaries([5]), lambda s: None), "teslafi-feed", write)  # noqa: E731
    at = NOW - 5 * DAY + 3 * H  # the charge begins here
    with held.ours() as c:
        c.execute("INSERT INTO trips (vin, start_date, destination_date, start_odometer, destination_odometer) VALUES (%s, %s, %s, 49520, 49530)", (VIN, at - 20 * M, at))
        c.execute("INSERT INTO cc_trip_extras (vin, start_date, fsd_miles) VALUES (%s, %s, 7)", (VIN, at - 20 * M))
        c.execute("INSERT INTO states (vin, first_date, last_date, state) VALUES (%s, %s, %s, 'driving')", (VIN, at - 20 * M, at))
    kept = "SELECT id, start_date, destination_date FROM trips WHERE start_odometer = 49520"
    before = rows(held, kept)
    assert look(write=True)["charges"] == 1
    assert rows(held, kept) == before and rows(held, "SELECT fsd_miles FROM cc_trip_extras WHERE fsd_miles = 7")
    assert rows(held, "SELECT 1 FROM states WHERE first_date = %s AND last_date = %s AND state = 'driving'", at - 20 * M, at)


def undoable(p, windows, source, detail=None):
    ids = []
    return {**missing.run(p.ours, windows, ALPHA, source, teslamate_live.DEFAULT_TZ, True, detail=detail, undo=ids.append), "undo": ids}


def whole(p):
    """Every row of every table a fill can write, but for the ids it gives."""
    out = everything(p)
    for table, _key, _by, cols in history.RUN_TABLES:
        out[table] = rows(p, f"SELECT first_date, last_date, {', '.join(cols)} FROM {table} ORDER BY 1, 2")
    for table in ("cc_trip_extras", "cc_charge_extras"):
        out[table] = rows(p, f"SELECT * FROM {table} ORDER BY start_date")
    for table in ("cc_trip_facts", "cc_drive_tags"):
        if rows(p, f"SELECT to_regclass('{table}') IS NOT NULL AS there")[0]["there"]:
            out[table] = rows(p, f"SELECT * FROM {table} ORDER BY trip_id")
    out["imports"] = rows(p, "SELECT id FROM cc_imports ORDER BY id")
    return out


def test_whatever_is_missing_or_off_nothing_held_changes_and_undo_puts_it_all_back(full):
    import random

    for seed in range(12):
        rnd = random.Random(seed)
        with full.ours() as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS keep_trips AS TABLE trips; CREATE TABLE IF NOT EXISTS keep_charges AS TABLE charging_sessions; CREATE TABLE IF NOT EXISTS keep_states AS TABLE states"
            )
            c.execute("DELETE FROM trips; DELETE FROM charging_sessions; DELETE FROM states")
            c.execute("INSERT INTO trips SELECT * FROM keep_trips; INSERT INTO charging_sessions SELECT * FROM keep_charges; INSERT INTO states SELECT * FROM keep_states")
            trips = [r["id"] for r in c.execute("SELECT id FROM trips ORDER BY id").fetchall()]
            for i in rnd.sample(trips, 6):
                c.execute("DELETE FROM trips WHERE id = %s", (i,))
            for i in rnd.sample(trips, 6):  # a clock out, a different length, or ending where the next thing begins
                off = rnd.choice([1, -1, 20, 60, -60, 480])
                c.execute("UPDATE trips SET start_date = start_date + %s * interval '1 minute', destination_date = destination_date + %s * interval '1 minute' WHERE id = %s", (off, off, i))
            for i in rnd.sample(trips, 3):
                c.execute("UPDATE trips SET destination_odometer = destination_odometer - %s WHERE id = %s", (rnd.choice([1, 9, 25]), i))
            c.execute("DELETE FROM charging_sessions WHERE id = ANY(%s)", (rnd.sample([r["id"] for r in c.execute("SELECT id FROM charging_sessions").fetchall()], 4),))
            c.execute("DELETE FROM states WHERE id %% 5 = %s", (seed % 5,))
        before = whole(full)
        with full.mate() as tm:
            got = undoable(full, missing.teslamate_windows(tm, CAR, NOW), "teslamate")
        after = whole(full)
        assert got["drives"] + got["charges"] > 0
        for k in ("trips", "charges"):
            assert all(r in after[k] for r in before[k]) and len(after[k]) == len(before[k]) + got["drives" if k == "trips" else "charges"], seed
        twice = "SELECT a.id FROM trips a JOIN trips b ON a.id < b.id AND LEAST(a.destination_odometer, b.destination_odometer) - GREATEST(a.start_odometer, b.start_odometer) > 1"
        assert rows(full, twice) == [], f"{seed}: miles driven twice"
        again = look(full)
        assert (again["drives"], again["charges"]) == (0, 0), "a second look finds nothing"
        assert missing.take_out(full.ours, VIN, got["undo"]) == {"drives": got["drives"], "charges": got["charges"], "stay": 0}
        assert whole(full) == before, seed
        assert rows(full, "SELECT 1 FROM cc_fill_undo") == []


def test_a_drive_changed_since_it_was_added_stays_when_the_rest_is_undone(held):
    with held.ours() as c:  # held parked between them, so each is its own stretch
        c.execute("INSERT INTO trips (vin, start_date, destination_date, start_odometer, destination_odometer) VALUES (%s, %s, %s, 10, 20)", (VIN, NOW - 900 * DAY, NOW - 900 * DAY + 20 * M))
        c.execute("INSERT INTO states (vin, first_date, last_date, state) VALUES (%s, %s, %s, 'parked')", (VIN, NOW - 20 * DAY, NOW - 10 * DAY))
    got = undoable(held, missing.feed_windows("t", VIN, NOW, summaries([5, 30]), lambda s: None), "teslafi-feed")
    assert (got["drives"], got["charges"]) == (2, 2)
    with held.ours() as c:
        c.execute("UPDATE trips SET destination_date = destination_date + interval '3 minutes' WHERE start_date = %s", (NOW - 30 * DAY,))
    gone = missing.take_out(held.ours, VIN, got["undo"])
    assert gone == {"drives": 1, "charges": 1, "stay": 1} and rows(held, "SELECT start_date FROM trips WHERE start_odometer > 100") == [{"start_date": NOW - 30 * DAY}]
    missing.keep(held.ours, got["undo"])
    assert rows(held, "SELECT 1 FROM cc_fill_undo") == [] and missing.take_out(held.ours, VIN, got["undo"])["drives"] == 0


def test_a_stretch_that_would_change_what_is_held_is_not_written(held, monkeypatch):
    with held.ours() as c:
        c.execute("INSERT INTO trips (vin, start_date, destination_date, start_odometer, destination_odometer) VALUES (%s, %s, %s, 40000, 40010)", (VIN, NOW - 60 * DAY, NOW - 60 * DAY + 20 * M))
    before = whole(held)
    clear = history._clear_fill

    def careless(conn, vin, *a):
        clear(conn, vin, *a)
        conn.execute("UPDATE trips SET destination_odometer = 40011 WHERE vin = %s", (vin,))

    monkeypatch.setattr(history, "_clear_fill", careless)
    got = undoable(held, missing.feed_windows("t", VIN, NOW, summaries([5]), lambda s: None), "teslafi-feed")
    assert (got["drives"], got["charges"]) == (0, 0) and got["differ"] >= 1 and whole(held) == before
    assert missing.take_out(held.ours, VIN, got["undo"]) == {"drives": 0, "charges": 0, "stay": 0} and whole(held) == before


def test_readings_held_inside_a_hole_are_kept_over_the_sources(full):
    t = rows(full, EVERYTHING["trips"])[10]
    mid = t["start_date"] + 5 * M
    with full.ours() as c:
        c.execute("DELETE FROM trips WHERE start_date = %s", (t["start_date"],))
        c.execute("DELETE FROM outside_temperatures")
        c.execute("INSERT INTO outside_temperatures (vin, first_date, last_date, outside_temperature) VALUES (%s, %s, %s, 61)", (VIN, mid, mid + 5 * M))
    assert look(full, write=True)["drives"] == 1
    assert [(r["first_date"], r["last_date"]) for r in rows(full, "SELECT first_date, last_date FROM outside_temperatures")] == [(mid, mid + 5 * M)]


def test_what_is_missing_is_named(held):
    got = bring(held, missing.feed_windows("t", VIN, NOW, summaries([5, 30]), lambda s: None), "teslafi-feed")
    assert [("miles" in n, "kwh" in n) for n in got["list"]] == [(False, True), (True, False)] * 2 and got["list"][1]["miles"] == 20
    assert got["list"][0]["at"] > got["list"][-1]["at"], "the newest first"


def parked_between(p):
    with p.ours() as c:  # held parked between them, so each is its own stretch
        c.execute("INSERT INTO trips (vin, start_date, destination_date, start_odometer, destination_odometer) VALUES (%s, %s, %s, 10, 20)", (VIN, NOW - 900 * DAY, NOW - 900 * DAY + 20 * M))
        c.execute("INSERT INTO states (vin, first_date, last_date, state) VALUES (%s, %s, %s, 'parked')", (VIN, NOW - 20 * DAY, NOW - 10 * DAY))


def test_what_was_added_before_an_error_can_be_taken_out(held, monkeypatch):
    parked_between(held)
    before, ids, write = whole(held), [], missing.write_history

    def fails_second(*a, **k):
        if len(ids) == 2:
            raise ConnectionError
        return write(*a, **k)

    monkeypatch.setattr(missing, "write_history", fails_second)
    with pytest.raises(ConnectionError) as err:
        missing.run(held.ours, missing.feed_windows("t", VIN, NOW, summaries([5, 30]), lambda s: None), ALPHA, "teslafi-feed", teslamate_live.DEFAULT_TZ, True, undo=ids.append)
    assert (err.value.so_far["drives"], err.value.so_far["charges"]) == (1, 1) and len(ids) == 2 and whole(held) != before
    assert missing.take_out(held.ours, VIN, ids) == {"drives": 1, "charges": 1, "stay": 0} and whole(held) == before


def test_an_import_still_writing_is_waited_for_and_its_drives_are_not_added_twice(held):
    import threading
    import time

    import driveedits

    windows = lambda: missing.feed_windows("t", VIN, NOW, summaries([5]), lambda s: None)  # noqa: E731
    want = bring(held, windows(), "teslafi-feed")
    assert want["drives"] == 1
    got = {}
    with held.ours() as c:
        driveedits.lock(c, VIN)  # as write_history does for an import, which has not committed
        c.execute(
            "INSERT INTO trips (vin, start_date, destination_date, start_odometer, destination_odometer) VALUES (%s, %s, %s, 100, 110)", (VIN, NOW - 5 * DAY + 20 * H / 3600, NOW - 5 * DAY + 20 * M)
        )
        t = threading.Thread(target=lambda: got.update(bring(held, windows(), "teslafi-feed", write=True)))
        t.start()
        time.sleep(1.5)
        assert t.is_alive(), "it waits"
        c.commit()
    t.join(20)
    assert len(rows(held, "SELECT id FROM trips")) == 1 and got["drives"] == 0


def test_what_the_owner_wrote_on_an_added_drive_or_charge_keeps_it(held):
    parked_between(held)
    before = whole(held)
    got = undoable(held, missing.feed_windows("t", VIN, NOW, summaries([5, 30]), lambda s: None), "teslafi-feed")
    with held.ours() as c:
        c.execute("CREATE TABLE cc_chargers (vin VARCHAR, start_date TIMESTAMPTZ, paid REAL)")
        c.execute("INSERT INTO cc_drive_tags SELECT id, 'Work', 'client visit' FROM trips WHERE start_date = %s ON CONFLICT (trip_id) DO UPDATE SET note = 'client visit'", (NOW - 30 * DAY,))
        c.execute("INSERT INTO cc_chargers SELECT vin, session_start_date, 12 FROM charging_sessions WHERE session_start_date > %s", (NOW - 10 * DAY,))
    assert missing.take_out(held.ours, VIN, got["undo"]) == {"drives": 0, "charges": 0, "stay": 2}
    with held.ours() as c:
        c.execute("UPDATE cc_drive_tags SET note = NULL; DELETE FROM cc_chargers")
    assert missing.take_out(held.ours, VIN, got["undo"])["stay"] == 0 and whole(held) == before


def test_a_car_with_only_charges_can_have_an_addition_undone(held):
    with held.ours() as c:
        c.execute("INSERT INTO charging_sessions (vin, session_start_date, session_end_date) VALUES (%s, %s, %s)", (VIN, NOW - 900 * DAY, NOW - 900 * DAY + H))
    got = undoable(held, missing.feed_windows("t", VIN, NOW, summaries([5]), lambda s: None), "teslafi-feed")
    assert got["known"] and got["drives"] == 1
    assert missing.take_out(held.ours, VIN, got["undo"]) == {"drives": 1, "charges": 1, "stay": 0} and len(rows(held, "SELECT id FROM charging_sessions")) == 1


def test_an_import_over_an_addition_makes_it_the_imports(held):
    import teslafi_history as th

    got = undoable_after(held)
    source, days = summaries([5]), ((NOW - 9 * DAY).date(), NOW.date())
    out = th.build(source("t", "drives", *days), source("t", "charges", *days), VIN, None)
    out["trips"][0]["destination_odometer"] += 1
    with held.ours() as c:
        history.write_history(c, VIN, "Alpha", "Tesla", None, None, out, "file:1", "Alpha.csv", teslamate_live.DEFAULT_TZ)
    before = everything(held)
    assert missing.take_out(held.ours, VIN, got["undo"]) == {"drives": 0, "charges": 0, "stay": 1} and everything(held) == before


def undoable_after(p):
    with p.ours() as c:
        c.execute("INSERT INTO trips (vin, start_date, destination_date, start_odometer, destination_odometer) VALUES (%s, %s, %s, 10, 20)", (VIN, NOW - 900 * DAY, NOW - 900 * DAY + 20 * M))
    return undoable(p, missing.feed_windows("t", VIN, NOW, summaries([5]), lambda s: None), "teslafi-feed")


def test_a_drive_under_way_at_the_mark_is_brought_in_after_a_restart(held, feed):
    at = NOW - 200 * DAY
    with held.ours() as c:
        c.execute("INSERT INTO cc_state (key, value) VALUES (%s, %s)", (f"teslafi_past:{VIN}", (at + 5 * M).isoformat()))
    older(feed([200]))
    assert [r["start_date"] for r in rows(held, "SELECT start_date FROM trips")] == [at]


def test_older_history_stops_when_another_source_is_chosen_meanwhile(held, feed, monkeypatch):
    p = feed([5, 200])
    real = missing.held

    def chosen(conn, vin, lo, hi):
        conn.execute("INSERT INTO cc_state (key, value) VALUES (%s, 'tesla') ON CONFLICT DO NOTHING", (f"history_writer:{VIN}",))
        return real(conn, vin, lo, hi)

    monkeypatch.setattr(missing, "held", chosen)
    older(p)
    assert rows(held, "SELECT id FROM trips") == [] and not rows(held, "SELECT value FROM cc_state WHERE key = 'teslafi_past:" + VIN + "'") and VIN not in p.past_done


def test_an_export_added_after_a_check_keeps_the_cars_maker(held, tmp_path):
    import demo
    import importjob

    path = tmp_path / "Alpha.csv"
    demo.write(str(path), days=20)
    run = importjob.compare_source(held.ours, None, teslamate_live.DEFAULT_TZ)
    assert run("teslafi", path, {}, lambda pct, text: None, lambda vin, iid: None)["drives"] > 5
    assert rows(held, "SELECT manufacturer FROM vehicles WHERE vin = '" + demo.VIN + "'") == [{"manufacturer": "Lucid"}]
