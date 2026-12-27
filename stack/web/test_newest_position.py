"""A TeslaMate car's newest position is the car now until the levels and states, rebuilt every ten minutes, catch up."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from test_where_line import ALPHA, Rows, app  # noqa: F401


@pytest.fixture
def car(app, monkeypatch):  # noqa: F811
    now = datetime.now(timezone.utc)

    def at(pos_min, state, level=51.0, stored="OFFLINE", stored_min=480):
        class Db:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def execute(self, sql, *_a, **_k):
                text = " ".join(str(sql).lower().split())
                if "from vehicles where vin" in text:
                    return Rows({"vin": ALPHA, "name": "Alpha", "manufacturer": "Tesla", "model": "Model 3"})
                if "from cc_positions" in text:
                    return Rows({"at": now - timedelta(minutes=pos_min), "latitude": 39.8, "longitude": -89.65, "level": level, "odometer": 1000.0, "state": state})
                if "from drive_levels" in text:
                    return Rows({"level": 52.0, "last_date": now - timedelta(minutes=stored_min)})
                if "from states" in text:
                    return Rows({"s": stored, "last_date": now - timedelta(minutes=stored_min)})
                if "to_regclass" in text:
                    return Rows({"t": None})
                return Rows(None)

        monkeypatch.setattr(app, "db", Db)
        monkeypatch.setattr(app, "geocells", lambda: {})
        monkeypatch.setattr(app, "geotowns", lambda: {})
        got = app.stored_vehicle(ALPHA)
        return got["status"], got["soc"]

    return at


def test_a_car_that_just_woke_or_set_off_says_so(car):
    assert car(2, "PARKED") == ("Idle", 51.0)
    assert car(1, "DRIVING") == ("Driving", 51.0)


def test_once_the_rebuild_has_caught_up_it_has_the_say(car):
    assert car(12, "PARKED", stored="OFFLINE", stored_min=1) == ("Sleeping", 52.0)


def test_an_old_position_is_no_word_on_what_the_car_does_now(car):
    assert car(60, "DRIVING") == ("Sleeping", 51.0), "the level it last had is still the newest known"


def test_a_position_without_a_level_leaves_the_stored_one(car):
    assert car(2, "PARKED", level=None) == ("Idle", 52.0)


def test_a_level_no_battery_has_is_never_taken_from_a_position(car, app):  # noqa: F811
    assert car(2, "PARKED", level=255.0) == ("Idle", 52.0)
    assert "p.level <= 100.5" in app.car_levels_sql()
