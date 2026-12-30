"""What another source holds that is not held here: how one drive is told from another, and how a hole is filled."""

from datetime import datetime, timedelta, timezone

import pytest

import history
import missing

T = datetime(2026, 5, 1, 9, tzinfo=timezone.utc)
M = timedelta(minutes=1)


def span(a, b, x=None, y=None):
    return (T + a * M, T + b * M, x, y)


def told(one, have, miles=None):
    """What a source's one drive is, beside those held."""
    gone, differ = missing.compare({"trips": [{**trip(*one, *(None,) * (4 - len(one))), "miles": miles}]}, {"drives": have, "charges": []})
    return "missing" if gone else "differs" if differ else "same"


@pytest.mark.parametrize(
    "have,is_",
    [
        ([], "missing"),
        ([span(1, 29, 100.2, 119.9)], "same"),
        ([span(0, 14, 100, 110), span(16, 30, 110, 120)], "same"),  # one source saw a stop in it
        ([span(1, 29, None, None)], "same"),
        ([span(0, 30, 100, 104)], "differs"),
        ([span(28, 60, 119, 140)], "differs"),  # touches it: another drive, but nothing may be written over it
        ([span(35, 65, 100, 120)], "same"),  # the other clock is late: the same miles
        ([span(-40, -5, 80, 100)], "missing"),  # the drive before it
        ([span(31, 50, 120, 131)], "missing"),  # the one after
        ([span(-40, 0, 80, 100), span(30, 50, 120, 131)], "missing"),  # both, to the second
        ([span(-90, 0, 40, 100), span(0, 30, 100, 120), span(30, 90, 120, 160)], "same"),  # held, between two stretches with no signal
        ([span(90, 120, 100, 120)], "same"),  # hours off, but a car drives its miles once
        ([span(-5000, -4970, 95, 112)], "same"),  # most of its miles, on another day
        ([span(-60, -30, 80, 103)], "differs"),  # the drive before it ends further on than this one starts
        ([span(60, 90, 117, 140)], "differs"),  # and the one after starts before this one ends
    ],
)
def test_one_drive_against_those_held(have, is_):
    assert told((0, 30, 100, 120), have) == is_


def test_a_drive_with_no_miles_known_is_never_added():
    assert told((0, 30), [span(2, 28, 100, 120)]) == "same"
    assert told((0, 30), []) == "same"


@pytest.mark.parametrize(
    "off,miles,is_",
    [
        (60, 12.0, "same"),  # summer time ended that night
        (-8 * 60, 12.0, "same"),  # the import read another time zone
        (5 * 60 + 30, 12.1, "same"),  # India's
        (60, 14.0, "missing"),
        (67, 12.0, "missing"),  # no clock is seven minutes out
        (15 * 60, 12.0, "missing"),
    ],
)
def test_a_drive_known_only_by_its_length_is_told_from_one_whose_clock_is_out(off, miles, is_):
    assert told((0, 30), [span(off, off + 30, 500, 500 + miles)], miles=12.0) == is_


def charge(a, b, x, y, kwh=None):
    return {"session_start_date": T + a * M, "session_end_date": T + b * M, "start_level": x, "end_level": y, "real_charged": kwh}


@pytest.mark.parametrize(
    "one,have,drives,is_",
    [
        ((0, 60, 40, 80, 30), [], [], "missing"),
        ((0, 1, 80, 80, 0.21), [span(-60, -58, 80, 80)], [], "same"),  # held at the first 1:44 of the night the clocks went back
        ((0, 22, 89, 90, 1.05), [span(-60, -38, 89, 90)], [], "same"),
        ((0, 4, 13.4, 13, None), [], [], "same"),  # plugged in, nothing came
        ((0, 1, 44.8, 45, 0.0), [], [], "same"),
        ((0, 1, 80, 80, 0.21), [], [], "missing"),
        ((0, 60, 40, 80, 30), [], [span(-20, 0, 100, 110)], "missing"),  # plugged in the second the drive ended
        ((0, 60, 40, 80, 30), [], [span(-20, 1, 100, 110)], "missing"),  # a minute's rounding
        ((0, 60, 40, 80, 30), [], [span(10, 40, 100, 130)], "differs"),  # it was driving then
    ],
)
def test_one_charge_against_what_is_held(one, have, drives, is_):
    gone, differ = missing.compare({"charging_sessions": [charge(*one)]}, {"drives": drives, "charges": have})
    assert ("missing" if gone else "differs" if differ else "same") == is_


def test_what_never_happened_is_not_missing():
    still = {**trip(0, 1, 100, 100.12), "max_mph": 0.0}
    fast = trip(0, 1, 100, 160)
    back = trip(0, 30, 100, 90)
    ends = trip(30, 0, 100, 110)
    for one, left in ((still, 0), (fast, 1), (back, 0), (ends, 0)):
        assert missing.compare({"trips": [one]}, {"drives": [], "charges": []}) == ([], left)


def trip(a, b, x, y):
    return {"start_date": T + a * M, "destination_date": T + b * M, "start_odometer": x, "destination_odometer": y}


def test_a_shuffle_in_the_driveway_is_not_a_missing_drive():
    out = {"trips": [trip(0, 1, 100, 100.02), trip(10, 40, 100, 120)]}
    gone, differ = missing.compare(out, {"drives": [], "charges": []})
    assert [g[0] for g in gone] == [T + 10 * M] and differ == 0


def test_missing_drives_are_written_together_only_when_nothing_is_held_between():
    gone = [(T, T + 10 * M, "trips", {}), (T + 60 * M, T + 70 * M, "trips", {})]
    none = {"drives": [], "charges": [], "states": []}
    assert len(missing.stretches(gone, none)) == 1
    assert len(missing.stretches(gone, {**none, "states": [(T + 20 * M, T + 30 * M)]})) == 2, "the car was logged parked there"
    assert len(missing.stretches(gone, {**none, "states": [(T - 90 * M, T + 5 * M)]})) == 1, "a state that ends before the gap is not in it"


@pytest.mark.parametrize(
    "rows,held,want",
    [
        ([(2, 3, "on")], [(0, 9, "off")], [(0, 2, "off"), (2, 3, "on"), (3, 9, "off")]),  # one night, a drive in it
        ([(2, 3, "off")], [(0, 9, "off")], [(0, 9, "off")]),
        ([], [(0, 9, "off")], [(0, 9, "off")]),  # the source has nothing for this table
        ([(2, 3, "on")], [(2.2, 2.8, "off")], [(2, 3, "on")]),
        ([(2, 3, "on")], [(0, 2, "off"), (3, 9, "off")], [(0, 2, "off"), (2, 3, "on"), (3, 9, "off")]),
        ([(2.5, 2.7, "on")], [(0, 9, "off")], [(0, 2, "off"), (2.5, 2.7, "on"), (3, 9, "off")]),
    ],
)
def test_what_is_held_around_a_hole_stays_whole(rows, held, want):
    assert history.keep_around(rows, held, 2, 3) == want
