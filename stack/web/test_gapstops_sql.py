"""An offline stretch in a real Postgres (pgserver; skipped without it): out of the drive counts, in the miles, and its stops
added, shown and removed through the site."""

import json
import re

import pytest

pytest.importorskip("pgserver")
from fastapi.testclient import TestClient  # noqa: E402
from test_totals_sql import H, T0, VIN, car, drive, server  # noqa: E402, F401 - fixtures

READINGS = """
CREATE TABLE drive_levels (drive_id INTEGER, first_date TIMESTAMPTZ, last_date TIMESTAMPTZ, level DOUBLE PRECISION);
CREATE TABLE drive_ranges (drive_id INTEGER, first_date TIMESTAMPTZ, last_date TIMESTAMPTZ, range DOUBLE PRECISION);
CREATE TABLE drive_ranges_estimated_full (drive_id INTEGER, first_date TIMESTAMPTZ, last_date TIMESTAMPTZ, range_estimated_full DOUBLE PRECISION);
CREATE TABLE outside_temperatures (vin VARCHAR, first_date TIMESTAMPTZ, last_date TIMESTAMPTZ, outside_temperature DOUBLE PRECISION);
CREATE TABLE charging_powers (vin VARCHAR, charging_session_id INTEGER, first_date TIMESTAMPTZ, last_date TIMESTAMPTZ, power DOUBLE PRECISION);
CREATE TABLE states (vin VARCHAR, first_date TIMESTAMPTZ, last_date TIMESTAMPTZ, state VARCHAR);
"""


@pytest.fixture
def stretch(car, monkeypatch):  # noqa: F811
    app, conn = car
    conn.execute(READINGS)
    drive(conn, 0, 10)
    tid = drive(conn, 2, 6)
    conn.execute("INSERT INTO cc_gap_drives (trip_id, vin, window_only) VALUES (%s, %s, TRUE)", (tid, VIN))
    conn.commit()
    lake = {"id": 1, "name": "Alpha Lake", "latitude": 39.8, "longitude": -89.65, "radius_m": 150, "icon": None}
    monkeypatch.setattr(app, "places", lambda: app.PlaceIndex([lake]))
    monkeypatch.setattr(app, "places_detail", lambda: [dict(lake, auto=False)])
    for k, v in {"enabled": False, "secret": "test", "password": None}.items():
        monkeypatch.setitem(app.AUTH, k, v)
    web = TestClient(app.app, follow_redirects=False)
    token = re.search(r'name="csrf_token" value="([^"]+)"', web.get(f"/drives/{tid}").text).group(1)
    return app, conn, tid, web, lambda path, **f: web.post(f"/drives/{path}", data={"csrf_token": token, **f})


def kept(conn, tid):
    return conn.execute("SELECT stops FROM cc_gap_drives WHERE trip_id = %s", (tid,)).fetchone()["stops"]


def test_an_offline_stretch_is_miles_and_not_a_drive(stretch):
    app, conn, tid = stretch[:3]
    row = app.summarize_sql(None, "month", None)[0]
    assert row["drives"] == 1 and round(row["miles"]) == 16
    by_id = {d["id"]: d for d in app.drives(VIN)}
    assert by_id[tid]["no_signal"] and by_id[tid]["stops"] is None and len(by_id) == 2


def test_stops_are_added_shown_counted_as_visits_and_removed(stretch):
    app, conn, tid, web, post = stretch
    add = lambda **f: post(f"{tid}/stops", **f)  # noqa: E731
    assert add(place="alpha lake").status_code == 303
    assert kept(conn, tid) == [{"name": "Alpha Lake", "lat": 39.8, "lon": -89.65, "at": None}], "a saved place brings its own name and position"
    assert add(place="Some shop", at_lat="39.7", at_lon="-89.6", time=(T0 + 2.25 * H).astimezone(app.TZ).strftime("%H:%M")).status_code == 303
    assert add(place="  Nowhere   known ", at_lat="nan").status_code == 303
    assert [(s["name"], s["lat"]) for s in kept(conn, tid)] == [("Alpha Lake", 39.8), ("Some shop", 39.7), ("Nowhere known", None)]
    app._cache.clear()
    assert len(app.place_visits(app.place_named("Alpha Lake"), list(app.places()), None)) == 1
    page = web.get(f"/drives/{tid}")
    assert page.status_code == 200 and "<h1>Offline</h1>" in page.text and "Another stop?" in page.text and "Nowhere known" in page.text
    assert "said=stoptime" in add(place="Late", time="03:00").headers["location"] and "said=nostop" in add(place=" ").headers["location"]
    assert post(f"{tid}/stops/remove", i="0", name="Some shop").status_code == 303 and len(kept(conn, tid)) == 3
    for name in ("Alpha Lake", "Some shop", "Nowhere known"):
        post(f"{tid}/stops/remove", i="0", name=name)
    assert kept(conn, tid) is None


def test_the_suggestion_picked_wins_over_a_saved_place_of_that_name(stretch):
    _app, conn, tid, _web, post = stretch
    assert post(f"{tid}/stops", place="Alpha Lake", at_lat="39.5", at_lon="-89.5").status_code == 303
    assert (kept(conn, tid)[0]["lat"], kept(conn, tid)[0]["lon"]) == (39.5, -89.5)


def test_a_drive_with_signal_takes_no_stops(stretch):
    _, conn, tid, web, post = stretch
    assert "said=signal" in post(f"{tid - 1}/stops", place="Alpha Lake").headers["location"]
    assert "Stopped somewhere?" not in web.get(f"/drives/{tid - 1}").text and "Stopped somewhere?" in web.get(f"/drives/{tid}").text


def test_saved_places_are_suggested_first_when_asked_for(stretch):
    web = stretch[3]
    assert [r["label"] for r in web.get("/places/search?q=lake&mine=1").json()["results"]][:1] == ["Alpha Lake"]
    assert "Alpha Lake" not in json.dumps(web.get("/places/search?q=lake").json())


def test_the_one_place_that_fits_is_offered_with_one_tap_and_goes_once_answered(stretch):
    app, conn, tid, web, post = stretch
    before = drive(conn, -30, 10)
    conn.execute("UPDATE trips SET destination_position_latitude = 39.83, destination_position_longitude = -89.65 WHERE id = %s", (before,))
    conn.execute(
        "UPDATE trips SET start_position_latitude = 39.80, start_position_longitude = -89.65, destination_position_latitude = 39.80, destination_position_longitude = -89.608, destination_date = start_date + interval '18 hours' WHERE id = %s",
        (tid,),
    )
    conn.commit()
    app._cache.clear()
    page = web.get(f"/drives/{tid}").text
    form = re.search(r"<form[^>]*data-likely.*?</form>", page, re.S).group(0)
    f = dict(re.findall(r'name="(place|at_lat|at_lon)" value="([^"]*)"', form))
    assert f["place"].startswith("Where it parked") and float(f["at_lat"]) == 39.83
    assert post(f"{tid}/stops", **f).status_code == 303
    assert [(s["name"], s["lat"], s["lon"]) for s in kept(conn, tid)] == [(f["place"], 39.83, -89.65)]
    assert "data-likely" not in web.get(f"/drives/{tid}").text
