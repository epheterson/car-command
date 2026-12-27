"""Cars and sources names the newest reading, not the one the hourly check saw."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from test_empty import bare, client  # noqa: F401

ALPHA, BRAVO = "ALPHA0000000000001", "BRAVO0000000000002"
CHECKED = datetime(2026, 9, 28, 16, tzinfo=timezone.utc)


def test_the_card_shows_whichever_is_newer(bare, monkeypatch):  # noqa: F811
    import carspage

    seen = {}
    monkeypatch.setattr(bare, "all_vehicles", lambda: [{"vin": ALPHA, "name": "Alpha", "live": False}, {"vin": BRAVO, "name": "Bravo", "live": False}])
    monkeypatch.setattr(bare, "newest_readings", lambda: {ALPHA: CHECKED + timedelta(minutes=40), BRAVO: CHECKED - timedelta(days=1)})
    monkeypatch.setattr(bare, "source_of", lambda v: "teslamate")
    monkeypatch.setattr(bare, "look_options", lambda cards, vehicles: None)
    monkeypatch.setattr(carspage, "cards", lambda vehicles, makes, writer, status, newest, *a, **k: seen.update(newest) or [])
    checks = [{"vin": v, "facts": {"raw_newest": CHECKED}} for v in (ALPHA, BRAVO)] + [{"vin": "CHARLIE00000000003", "facts": {}}]
    bare.cars_context({"capacities": [], "sources": [], "env_sources": [], "token_file": False, "data_checks": checks})
    assert seen == {ALPHA: CHECKED + timedelta(minutes=40), BRAVO: CHECKED, "CHARLIE00000000003": None}


def test_the_lookup_is_kept_and_leaves_out_a_car_never_heard_from(bare, monkeypatch):  # noqa: F811
    asked = []

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, sql, *_):
            asked.append(sql)
            return self

        def fetchall(self):
            return [{"vin": ALPHA, "at": CHECKED}, {"vin": BRAVO, "at": None}]

    monkeypatch.setattr(bare, "db", Conn)
    assert bare.newest_readings() == bare.newest_readings() == {ALPHA: CHECKED}
    assert len(asked) == 1 and "LIMIT 1" in asked[0] and "MAX(" not in asked[0], "an indexed lookup a car, once in twenty seconds"
