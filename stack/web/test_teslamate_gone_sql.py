"""Drives and charges deleted in TeslaMate are hidden here, against a real Postgres (pgserver): never deleted, never
another source's or one changed here, and nothing when TeslaMate's database was lost or put back from a backup."""

import threading
from datetime import timezone

import pytest

import chargers
import driveedits
import teslamate_gone

pytest.importorskip("pgserver")
from test_teslamate_past_sql import CAR, H, M, NOW, VIN, all_of_it, drive_on, live, poller, rows, server  # noqa: E402, F401

STEP = 10 * M


@pytest.fixture
def held(poller):  # noqa: F811
    """All of TeslaMate's history here, listed, and `look(n)`: the nth look since."""
    with poller.ours() as c:
        c.execute("CREATE TABLE cc_drive_tags (trip_id INTEGER PRIMARY KEY, tag VARCHAR NOT NULL, note TEXT);" + chargers.DDL)
    with poller.mate() as tm:  # TeslaMate notes where the car is as a charge begins
        tm.execute("INSERT INTO positions (car_id, date, latitude, longitude, odometer, battery_level) SELECT 1, start_date + interval '5 seconds', 39.7, -89.6, 1000, 70 FROM charging_processes")
    live(poller)
    all_of_it(poller)
    poller.told = []
    poller.on_history = poller.told.append

    def look(n):
        with poller.mate() as tm:
            poller.look_for_gone(tm, VIN, 1, NOW + n * STEP)

    poller.look = look
    look(0)
    assert not rows(poller, "SELECT 1 FROM cc_hidden") and not poller.told, "the first look only makes the list"
    return poller


def delete(p, table: str, n: int = 1, offset: int = 10, readings: bool = False) -> list:
    """Delete some as TeslaMate's own instructions do; its foreign keys leave the readings without a drive."""
    with p.mate() as tm:
        got = tm.execute(f"SELECT id, start_date, end_date FROM {table} ORDER BY start_date OFFSET %s LIMIT %s", (offset, n)).fetchall()
        for r in got:
            if readings:
                tm.execute("DELETE FROM positions WHERE date BETWEEN %s AND %s", (r["start_date"] - H, r["end_date"] + H))
            if table == "drives":
                tm.execute("UPDATE positions SET drive_id = NULL WHERE drive_id = %s", (r["id"],))
            tm.execute(f"DELETE FROM {table} WHERE id = %s", (r["id"],))
    return got


def put_back(p, r) -> None:
    with p.mate() as tm:
        tm.execute("INSERT INTO drives (id, car_id, start_date, end_date) VALUES (%s, 1, %s, %s)", (r["id"], r["start_date"], r["end_date"]))


def hidden(p) -> list:
    sql = (
        "SELECT h.kind, COALESCE(t.start_date, c.session_start_date) AT TIME ZONE 'UTC' AS at FROM cc_hidden h"
        " LEFT JOIN trips t ON h.kind = 'drive' AND t.id = h.ref_id LEFT JOIN charging_sessions c ON h.kind = 'charge' AND c.id = h.ref_id ORDER BY at"
    )
    return [(r["kind"], r["at"]) for r in rows(p, sql)]


def test_a_deleted_drive_and_charge_are_hidden_at_the_second_look(held):
    n = rows(held, "SELECT COUNT(*) AS n FROM trips")[0]["n"]
    d, c = delete(held, "drives")[0], delete(held, "charging_processes", offset=6)[0]
    held.look(1)
    held.look(1.2)
    assert not hidden(held), "a database being restored is empty for a while, and looks can come a minute apart"
    held.look(2)
    assert sorted(hidden(held)) == [("charge", c["start_date"]), ("drive", d["start_date"])] and held.told == [VIN]
    assert rows(held, "SELECT COUNT(*) AS n FROM trips")[0]["n"] == n, "hidden, not deleted"


def test_an_unhide_stands_and_one_back_in_teslamate_shows_again(held):
    a, b = delete(held, "drives", 2)
    held.look(1), held.look(2)
    with held.ours() as c:
        c.execute("DELETE FROM cc_hidden WHERE ref_id = (SELECT id FROM trips WHERE start_date AT TIME ZONE 'UTC' = %s)", (a["start_date"],))
    held.look(3)
    assert hidden(held) == [("drive", b["start_date"])], "the one unhidden is not hidden again"
    put_back(held, b)
    held.look(4)
    assert not hidden(held)


def test_one_hidden_by_hand_stays_hidden_when_it_is_back(held):
    r = delete(held, "drives")[0]
    with held.ours() as c:
        c.execute("INSERT INTO cc_hidden (kind, ref_id) SELECT 'drive', id FROM trips WHERE start_date AT TIME ZONE 'UTC' = %s", (r["start_date"],))
    held.look(1), held.look(2)
    put_back(held, r)
    held.look(3)
    assert hidden(held) == [("drive", r["start_date"])]


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO cc_drive_tags SELECT id, 'work', 'the tow' FROM trips WHERE start_date = %(a)s",
        "INSERT INTO cc_drive_tags SELECT id, 'work', NULL FROM trips WHERE start_date = %(a)s",
        "INSERT INTO cc_drive_excluded (vin, at) VALUES (%(vin)s, %(a)s)",
        "INSERT INTO cc_drive_edits (vin, kind, a_start, b_start, a_id) SELECT vin, 'split', start_date, start_date, id FROM trips WHERE start_date = %(a)s",
        "UPDATE cc_positions SET import_id = NULL WHERE at = %(a)s",
        "INSERT INTO cc_imports (id, vin, filename, rows, first_at, last_at) VALUES ('export', %(vin)s, 'x.csv', 1, %(a)s, %(a)s)",
    ],
    ids=["note", "tag", "reading left out", "edit", "another source's reading", "another source's import"],
)
def test_a_drive_changed_here_or_held_by_another_source_stays(held, sql):
    r = delete(held, "drives")[0]
    with held.ours() as c:
        c.execute(sql, {"vin": VIN, "a": r["start_date"].replace(tzinfo=timezone.utc)})
    held.look(1), held.look(2)
    assert not hidden(held)


def test_a_charge_with_its_cost_entered_stays(held):
    r = delete(held, "charging_processes", offset=6)[0]
    with held.ours() as c:
        c.execute("INSERT INTO cc_chargers (vin, start_date, paid) VALUES (%s, %s, 12.5)", (VIN, r["start_date"].replace(tzinfo=timezone.utc)))
    held.look(1), held.look(2)
    assert not hidden(held)


def test_a_lost_or_older_database_hides_nothing(held):
    delete(held, "drives", 3, readings=True)
    held.look(1), held.look(2)
    assert not hidden(held), "their readings are gone with them"
    with held.mate() as tm:
        tm.execute("DELETE FROM drives; DELETE FROM charging_processes; DELETE FROM charges; DELETE FROM positions; DELETE FROM states")
    held.look(3), held.look(4)
    assert not hidden(held) and teslamate_gone.asked(held.ours(), NOW + 9 * STEP) == []


def test_many_at_once_wait_for_an_answer(held):
    gone = delete(held, "drives", 6)
    held.look(1), held.look(2), held.look(3)
    at = NOW + 3 * STEP
    assert not hidden(held)
    with held.ours() as c:
        assert teslamate_gone.asked(c, at) == [{"vin": VIN, "drives": 6, "charges": 0}]
        assert teslamate_gone.answer(c, VIN, True, at) and teslamate_gone.asked(c, at) == []
    assert [a for _, a in hidden(held)] == [r["start_date"] for r in gone]


def test_kept_ones_are_not_asked_about_again(held):
    delete(held, "drives", 6)
    held.look(1), held.look(2)
    with held.ours() as c:
        assert teslamate_gone.answer(c, VIN, False, NOW + 2 * STEP) is False
    held.look(3), held.look(4)
    assert not hidden(held) and teslamate_gone.asked(held.ours(), NOW + 9 * STEP) == []


def test_a_start_teslamate_put_right_is_the_same_drive(held):
    with held.mate() as tm:
        tm.execute("UPDATE drives SET start_date = start_date + interval '5 minutes' WHERE id = 11")
    held.look(1), held.look(2)
    assert not hidden(held)


def recent(p) -> list[int]:
    """Three drives today, with today's gaps filled as they come."""
    with p.ours() as c:
        c.execute("INSERT INTO cc_state (key, value) VALUES ('nosignal_live_since', '2020-01-01T00:00:00+00:00') ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value")
    ids = []
    with p.mate() as tm:
        for h, odo in ((9, 6000), (6, 6040), (3, 6080)):
            a = NOW.replace(tzinfo=None) - h * H
            ids.append(tm.execute("INSERT INTO drives (car_id, start_date, end_date) VALUES (1, %s, %s) RETURNING id", (a, a + 10 * M)).fetchone()["id"])
            for i in range(11):
                drive_on(tm, ids[-1], a + i * M, odo + 4 * i)
    return ids


def test_a_drive_deleted_today_does_not_come_back_as_one_with_no_signal(poller):  # noqa: F811
    poller.tick()
    ids = recent(poller)
    again = lambda: (poller.last_rebuild.clear(), poller.tick())  # noqa: E731
    today = lambda: [r["at"] for r in rows(poller, "SELECT start_date AT TIME ZONE 'UTC' AS at FROM trips WHERE start_date > %s ORDER BY 1", NOW - 12 * H)]  # noqa: E731
    again()
    was = today()
    assert len(was) == 3
    with poller.mate() as tm:
        tm.execute("UPDATE positions SET drive_id = NULL WHERE drive_id = %s", (ids[1],))
        tm.execute("DELETE FROM drives WHERE id = %s", (ids[1],))
    again(), again()
    assert today() == [was[0], was[2]] and not rows(poller, "SELECT 1 FROM cc_gap_drives g JOIN trips t ON t.id = g.trip_id WHERE t.start_date > %s", was[0].replace(tzinfo=timezone.utc))


def test_of_very_many_gone_a_few_speak_for_all(held, monkeypatch):
    monkeypatch.setattr("teslamate_live.LOOKUPS", 4)
    gone = [r["start_date"].replace(tzinfo=timezone.utc) for r in delete(held, "drives", 20)]
    with held.mate() as tm:
        assert held.with_readings(tm, 1, gone) == set(range(20))
        assert held.with_readings(tm, 1, gone[:4]) == set(range(4)), "up to that many, each is looked for"
        tm.execute("DELETE FROM positions WHERE date < %s", (gone[7].replace(tzinfo=None),))
        assert held.with_readings(tm, 1, gone) == set(), "a database that lost some is not one things were deleted from"


def test_an_error_while_looking_does_not_stop_the_rebuild(poller, monkeypatch):  # noqa: F811
    monkeypatch.setattr(poller, "held_there", lambda tm, car_id: tm.execute("SELECT nothing FROM drives"))
    poller.tick()
    assert rows(poller, "SELECT 1 FROM trips")


def test_an_older_backup_that_ends_just_before_a_drive_hides_nothing(held):
    r = delete(held, "drives", readings=True)[0]
    with held.mate() as tm:
        tm.execute("INSERT INTO positions (car_id, date, latitude, longitude, odometer, battery_level) VALUES (1, %s, 39.7, -89.6, 1000, 70)", (r["start_date"] - 10 * M,))
    held.look(1), held.look(2)
    assert not hidden(held), "that reading is not the drive's"


def test_one_hidden_by_hand_after_an_unhide_is_theirs(held):
    r = delete(held, "drives")[0]
    held.look(1), held.look(2)
    with held.ours() as c:
        i = c.execute("SELECT ref_id FROM cc_hidden").fetchone()["ref_id"]
        teslamate_gone.by_hand(c, "drive", i)  # unhidden, then hidden again: app.set_hidden
    put_back(held, r)
    held.look(3)
    assert hidden(held) == [("drive", r["start_date"])]


def test_hiding_by_hand_waits_for_a_look_under_way(held):
    delete(held, "drives")
    held.look(1), held.look(2)
    i = rows(held, "SELECT ref_id FROM cc_hidden")[0]["ref_id"]

    def by_hand():
        with held.ours() as c:
            teslamate_gone.by_hand(c, "drive", i)

    with held.ours() as c:
        driveedits.lock(c, VIN)  # a look has begun, and has read what it hid
        t = threading.Thread(target=by_hand)
        t.start()
        t.join(0.5)
        assert t.is_alive(), "or the look would show again what was just hidden"
        c.commit()
    t.join(10)
    assert not t.is_alive() and rows(held, "SELECT hid FROM cc_teslamate_rows WHERE settled")[0]["hid"] == []


def test_a_drive_whose_missed_start_was_filled_in_is_still_the_same_one(held):
    r = delete(held, "drives")[0]
    with held.ours() as c:
        c.execute("INSERT INTO cc_late_starts (trip_id, vin, old_start) SELECT id, vin, start_date FROM trips WHERE start_date AT TIME ZONE 'UTC' = %s", (r["start_date"],))
        c.execute("UPDATE trips SET start_date = start_date - interval '20 minutes' WHERE start_date AT TIME ZONE 'UTC' = %s", (r["start_date"],))
    held.look(1), held.look(2)
    assert hidden(held) == [("drive", r["start_date"] - 20 * M)]


def test_many_charges_answered_are_hidden_too(held):
    with held.mate() as tm:
        n = tm.execute("SELECT COUNT(*) AS n FROM charging_processes").fetchone()["n"]
    gone = delete(held, "charging_processes", 7, offset=0)
    assert n > 7
    held.look(1), held.look(2)
    with held.ours() as c:
        assert teslamate_gone.asked(c, NOW + 2 * STEP) == [{"vin": VIN, "drives": 0, "charges": 7}] and teslamate_gone.answer(c, VIN, True, NOW + 2 * STEP)
    assert hidden(held) == [("charge", r["start_date"]) for r in gone]


def gone_today(p, n: int, end: bool = True) -> None:
    """Today's drives, then `n` of them deleted once they are in; `end`: TeslaMate had closed them."""
    p.tick()
    ids = recent(p)[:n] if n > 1 else [recent(p)[1]]
    if not end:
        with p.mate() as tm:
            tm.execute("UPDATE drives SET end_date = NULL WHERE id = ANY(%s)", (ids,))
    p.last_rebuild.clear(), p.tick()
    p.last_rebuild.clear(), p.tick()
    with p.mate() as tm:
        tm.execute("UPDATE positions SET drive_id = NULL WHERE drive_id = ANY(%s)", (ids,))
        tm.execute("DELETE FROM drives WHERE id = ANY(%s)", (ids,))
    p.last_rebuild.clear(), p.tick()


def test_a_drive_teslamate_left_open_does_not_come_back_with_no_signal(poller):  # noqa: F811
    gone_today(poller, 1, end=False)
    got = rows(poller, "SELECT t.id FROM trips t WHERE start_date > %s ORDER BY start_date", NOW - 10 * H)
    assert len(got) == 2, "the two beside it"


def test_what_the_live_window_took_out_is_not_asked_about(poller, monkeypatch):  # noqa: F811
    monkeypatch.setattr(teslamate_gone, "LIMIT", 1)
    gone_today(poller, 2)
    with poller.mate() as tm:
        poller.look_for_gone(tm, VIN, 1, NOW + 2 * STEP)
    assert teslamate_gone.asked(poller.ours(), NOW + 9 * STEP) == []
    assert rows(poller, "SELECT COUNT(*) AS n FROM cc_teslamate_rows WHERE settled")[0]["n"] == 2, "kept, so that their miles do not come back"
