"""A TeslaMate car nobody follows leaves the pages, and comes back when it is followed again."""

from __future__ import annotations

import re
from datetime import datetime, timezone

import pytest
from test_empty import bare  # noqa: F401

ALPHA, BRAVO, CHARLIE = "ALPHA0000000000001", "BRAVO0000000000002", "CHARLIE00000000003"
T0 = datetime(2026, 6, 1, tzinfo=timezone.utc)
NAMES = {ALPHA: "Alpha", BRAVO: "Bravo", CHARLIE: "Charlie"}


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


class Garage:
    """Three cars TeslaMate brought in; Charlie has a TeslaFi import too."""

    def __init__(self):
        self.asked = []
        self.imports = [(ALPHA, f"teslamate-live:{ALPHA}"), (BRAVO, f"teslamate-live:{BRAVO}"), (CHARLIE, f"teslafi:{CHARLIE}")]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, args=()):
        self.asked.append(sql)
        if "FROM cc_imports" in sql:
            left_out = [p.replace("%%", "") for p in re.findall(r"id NOT LIKE '([^']+)'", sql)]
            return Rows([{"vin": v} for v, i in self.imports if v in args[0] and not i.startswith(tuple(left_out))])
        if "FROM vehicles WHERE vin <> ALL" in sql:
            return Rows([{"vin": v} for v in NAMES if v not in args[0]])
        if "SELECT vin, name FROM vehicles" in sql:
            return Rows([{"vin": v, "name": n} for v, n in NAMES.items()])
        if "LEAD(start_date)" in sql:
            return Rows([{"vin": v, "lat": 39.8, "lon": -89.65, "arrived": None, "left_at": None} for v in NAMES])
        if "FROM cc_service s" in sql:
            return Rows([{"id": i, "vin": v, "car_name": n} for i, (v, n) in enumerate(NAMES.items())])
        if "FROM cc_car_on" in sql:
            return Rows([{"first_date": T0, "last_date": T0, "vin": v} for v in NAMES if args[0] in (None, v)])
        if "AS arrived" in sql and "LIMIT" in sql:
            self.traced = (sql, args)
        return Rows([])


@pytest.fixture
def three(bare, monkeypatch):  # noqa: F811
    conn = Garage()
    monkeypatch.setattr(bare, "db", lambda: conn)
    monkeypatch.setattr(bare, "garage", lambda: {})
    monkeypatch.setattr(bare, "UNFOLLOWED", set())
    monkeypatch.setattr(bare.teslafi, "use", lambda tokens: None)
    monkeypatch.setattr(bare.teslafi, "vin_for_token", {})
    monkeypatch.setattr(bare.teslamate, "use", lambda url, vins=None: None)
    monkeypatch.setattr(bare.tesla_stream_worker, "vins", [])

    def follow(*vins):
        config = {"vins": list(vins), "cars": [{"vin": v, "name": n} for v, n in NAMES.items()]}
        monkeypatch.setattr(bare.sources, "load", lambda conn, vault: [{"id": 1, "kind": "teslamate", "vin": None, "enabled": True, "plain": "postgresql://tm:pw@tm.lan/teslamate", "config": config}])
        bare.apply_sources()

    follow(*NAMES)
    return bare, conn, follow


def shown(app) -> set[str]:
    return {v["vin"] for v in app.all_vehicles()}


def test_an_unticked_car_leaves_and_comes_back_when_ticked_again(three):
    app, _, follow = three
    assert shown(app) == {ALPHA, BRAVO, CHARLIE}
    follow(ALPHA)
    assert shown(app) == {ALPHA, CHARLIE}, "Bravo is hidden; Charlie has an import of its own, so it stays"
    follow(ALPHA, BRAVO)
    assert shown(app) == {ALPHA, BRAVO, CHARLIE}


def test_what_check_for_missing_added_from_teslamate_keeps_no_car_shown(three):
    app, conn, follow = three
    conn.imports.append((BRAVO, f"fill:teslamate:{BRAVO}:2026-01-01T000000:2026-01-02T000000"))
    follow(ALPHA)
    assert shown(app) == {ALPHA, CHARLIE}
    app._cache.clear()
    conn.imports.append((BRAVO, f"fill:tessie:{BRAVO}:2026-01-01T000000:2026-01-02T000000"))
    assert shown(app) == {ALPHA, BRAVO, CHARLIE}, "what another source filled in does"


def test_a_car_another_live_source_reads_is_never_hidden(three, monkeypatch):
    app, _, follow = three
    follow(ALPHA)
    monkeypatch.setattr(app.tesla_stream_worker, "vins", [BRAVO])
    assert app.hidden_cars() == set()
    monkeypatch.setattr(app.tesla_stream_worker, "vins", [])
    monkeypatch.setattr(app.teslafi, "vin_for_token", {"tok-b": BRAVO})
    assert app.hidden_cars() == set()
    monkeypatch.setattr(app.teslafi, "vin_for_token", {})
    monkeypatch.setattr(app, "garage", lambda: {BRAVO: {}})
    assert app.hidden_cars() == set()


def test_all_cars_leaves_a_hidden_car_out_and_a_car_asked_for_by_name_is_answered(three):
    app, _, follow = three
    assert app._vin_clause(None) == ("", [])
    follow(ALPHA)
    assert app._vin_clause(None) == app._vin_clause("all") == (" AND t.vin <> ALL(%s)", [[BRAVO]])
    assert app._vin_clause(BRAVO) == (" AND t.vin = %s", [BRAVO])
    assert {r[0] for r in app.place_arrivals()} == {ALPHA, CHARLIE}, "a place's stays are the shown cars' own"


def test_the_first_car_shown_with_no_connector_is_not_a_hidden_one(three, monkeypatch):
    app, _, follow = three
    monkeypatch.setattr(app, "stored_vehicle", lambda vin: {"vin": vin})
    assert app.reported_vehicle()["vin"] == ALPHA
    follow(BRAVO)
    assert app.reported_vehicle()["vin"] == BRAVO


def test_nothing_is_asked_of_the_database_while_every_car_is_followed(three):
    app, conn, follow = three
    conn.asked.clear()
    assert app.hidden_cars() == set() and conn.asked == []
    follow(ALPHA)
    conn.asked.clear()
    app.hidden_cars(), app.hidden_cars()
    assert len(conn.asked) == 1, "kept a minute"


def test_the_service_log_the_timeline_and_a_places_traces_leave_a_hidden_car_out(three):
    app, conn, follow = three
    follow(ALPHA)
    assert {it["vin"] for it in app.service_items(None)} == {ALPHA, CHARLIE}
    assert {r[2] for r in app.car_on_rows(None, T0, T0)} == {ALPHA, CHARLIE}
    assert {r[2] for r in app.car_on_rows(BRAVO, T0, T0)} == {BRAVO}, "asked for by name, it is answered"
    app.place_traces({"latitude": 39.8, "longitude": -89.65, "radius_m": 100})
    sql, args = conn.traced
    assert "t.vin <> ALL(%s)" in sql and [BRAVO] in args and sql.count("%s") == len(args)


def test_a_car_shown_again_by_another_source_has_its_place_visits_at_once(three, monkeypatch):
    app, _, follow = three
    follow(ALPHA)
    monkeypatch.setattr(app, "places", lambda: [])
    monkeypatch.setattr(app.placespage, "stays", lambda arrivals, known, tz: {1: {a[0] for a in arrivals}})
    assert {r[0] for r in app.place_arrivals()} == app.place_stays()[1] == {ALPHA, CHARLIE}
    monkeypatch.setattr(app.tesla_stream_worker, "vins", [BRAVO])
    assert {r[0] for r in app.place_arrivals()} == app.place_stays()[1] == {ALPHA, BRAVO, CHARLIE}


def test_a_look_begun_before_follow_changed_does_not_answer_for_after_it(three):
    app, conn, follow = three
    follow(ALPHA, CHARLIE)
    ask = conn.execute

    def changed_meanwhile(sql, args=()):
        got = ask(sql, args)
        if "FROM cc_imports" in sql:
            conn.execute = ask
            follow(ALPHA, BRAVO)
        return got

    conn.execute = changed_meanwhile
    app.hidden_cars()
    assert app.hidden_cars() == set(), "Charlie, now the unticked one, has an import of its own"
