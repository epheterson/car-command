"""Where a car stopped with no signal: the pure rules, and what the lists say of the stretch."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import daypage
import gapstops

TZ = ZoneInfo("America/Chicago")
START = datetime(2026, 3, 1, 22, 0, 40, tzinfo=timezone.utc)  # 4:00:40 PM
END = START + timedelta(hours=10)  # past midnight


def test_a_clock_time_is_read_inside_the_stretch_only():
    at = lambda text, end=END: gapstops.moment(text, START, end, TZ)  # noqa: E731
    assert at("17:30") == datetime(2026, 3, 1, 17, 30, tzinfo=TZ)
    assert at("16:00") is not None, "the minute the signal went"
    assert at("01:15") == datetime(2026, 3, 2, 1, 15, tzinfo=TZ), "after midnight is the next day"
    assert at("2026-03-01T18:00") == datetime(2026, 3, 1, 18, 0, tzinfo=TZ)
    assert at("15:00") is None and at("03:00") is None and at("soon") is None and at("2026-03-05T18:00") is None


def test_stops_keep_the_order_added_and_timed_ones_sort_among_themselves():
    t = lambda h: datetime(2026, 3, 1, h, 0, tzinfo=TZ)  # noqa: E731
    s = gapstops.add(None, "Lake", None, None, None)
    s = gapstops.add(s, "Dinner", 39.8, -89.6, t(19))
    s = gapstops.add(s, "Shop", 39.7, -89.6, t(17))
    s = gapstops.add(s, "Park", None, None, None)
    assert [x["name"] for x in s] == ["Lake", "Shop", "Dinner", "Park"]
    assert [x["name"] for x in gapstops.remove(s, 1, "Shop")] == ["Lake", "Dinner", "Park"]
    assert gapstops.remove(s, 1, "Lake") == s and gapstops.remove(s, 9, "Lake") == s, "an old page removes nothing else"
    assert gapstops.arrivals("ALPHA", START, s) == [("ALPHA", 39.7, -89.6, t(17), t(17)), ("ALPHA", 39.8, -89.6, t(19), t(19))]
    assert gapstops.arrivals("ALPHA", START, None) == []


def test_a_stretch_with_no_signal_reads_offline_with_its_stops():
    d = {"from": "Home", "to": "Work"}
    assert daypage.drive_title(d) == "Home → Work"
    assert daypage.drive_title(dict(d, no_signal=True, stops=None)) == "Offline"
    assert daypage.drive_title(dict(d, no_signal=True, stops=[{"name": "Lake"}, {"name": "Shop"}])) == "Offline · Lake, Shop"


def test_the_time_at_a_place_after_an_offline_stretch_is_at_the_place_the_signal_came_back():
    import day

    offline = {"kind": "drive", "title": "Offline · Lake", "from": "Home", "to": "Work", "no_signal": True, "start": START, "end": END}
    before = {"kind": "parked", "title": "", "start": START - timedelta(hours=2), "end": START}
    after = {"kind": "parked", "title": "", "start": END, "end": END + timedelta(hours=3)}
    said = str(day.time_at_places([before, offline, after], before["start"], after["end"]))
    assert "'Home'" in said and "'Work'" in said and "'Offline'" in said and "Driving" not in said and "Lake" not in said
    assert day.day_totals([dict(offline, miles=6.0), dict(offline, no_signal=False, miles=4.0)], None)["drives"] == 1


def test_an_offline_row_is_gray_and_a_drive_is_not():
    from pathlib import Path

    here = Path(__file__).parent
    for name in ("drives", "day", "timeline"):
        assert "offline=" in (here / "templates" / f"{name}.html").read_text()
    assert ".row-off .row-title" in (here / "static" / "style.css").read_text()


def test_only_an_offline_row_is_marked_off():
    import filters
    from jinja2 import Environment, FileSystemLoader
    from pathlib import Path

    env = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"))
    filters.register(env)
    row = env.from_string("{% import '_parts.html' as parts %}{{ parts.row('/drives/1', '5:00 PM', 'Alpha', [], '6 mi', '', kind='drive', offline=off) }}")
    assert "row-off" in row.render(off=True) and "row-off" not in row.render(off=False)


def test_a_time_that_comes_twice_is_the_one_inside_the_stretch():
    lo = datetime(2026, 11, 1, 7, 15, tzinfo=timezone.utc)  # 1:15 AM the second time, clocks just back
    for text in ("01:30", "2026-11-01T01:30"):
        assert gapstops.moment(text, lo, lo + timedelta(minutes=30), TZ).astimezone(timezone.utc) == lo + timedelta(minutes=15)
    first = gapstops.moment("01:30", lo - timedelta(hours=1), lo + timedelta(minutes=30), TZ)
    assert first.astimezone(timezone.utc) == lo - timedelta(minutes=45), "both inside: the first"


def test_a_time_the_clocks_skipped_is_not_one():
    start = datetime(2026, 3, 8, 7, 0, tzinfo=timezone.utc)  # 1:00 AM; 2:00 becomes 3:00
    for text in ("02:30", "2026-03-08T02:30"):
        assert gapstops.moment(text, start, start + timedelta(hours=4), TZ) is None
    assert gapstops.moment("03:30", start, start + timedelta(hours=4), TZ).astimezone(timezone.utc) == start + timedelta(minutes=90)


def test_a_place_it_parked_at_before_is_offered_only_when_it_alone_fits_the_miles():
    h = timedelta(hours=1)
    # about 2.1 miles north of where the signal went and 3.1 from where it came back
    lake = lambda k=0, stay=9: ("ALPHA", 39.83, -89.65, START - (k + 2) * 24 * h, START - (k + 2) * 24 * h + stay * h)  # noqa: E731
    lost, back = (39.80, -89.65), (39.80, -89.608)
    fit = lambda ends, miles=6.0, end=START + 18 * h, back=back: gapstops.likely(lost, back, miles, START, end, "ALPHA", ends)  # noqa: E731
    assert fit([lake()]) == {"lat": 39.83, "lon": -89.65, "at": lake()[3]}
    assert fit([lake(), lake(5)])["at"] == lake()[3], "two stays at one place are one place, by the newest"
    assert fit([lake(), ("ALPHA", 39.77, -89.65, START - 30 * h, START - 20 * h)]) is None, "two places fit: which is a guess"
    row = [("ALPHA", 39.83 + n * 0.002, -89.65, START - (30 - n) * h, START - (20 - n) * h) for n in range(3)]
    assert fit(row) is None and fit(row[::-1]) is None, "one place after another is not one place, in whatever order"
    assert fit([("BRAVO", *lake()[1:])]) is None, "another car's"
    assert fit([("ALPHA", 39.83, None, *lake()[3:]), lake()]) is not None, "half a position is none"
    assert fit([lake(stay=0)]) is None and fit([(*lake()[:4], None)]) is None, "it only passed through, or has not left"
    assert fit([(*lake()[:3], START + 40 * h, START + 50 * h)]) is not None, "a later stay says as much as an earlier one"
    assert fit([lake()], miles=4.0) is None and fit([lake()], miles=12.0) is None, "too far, too near"
    assert fit([lake()], end=START + timedelta(minutes=20)) is None, "no time to have stopped"
    assert fit([lake()], miles=2.4) is None, "the way there explains the miles"
    assert gapstops.likely((None, None), back, 6.0, START, START + 18 * h, "ALPHA", [lake()]) is None and fit([lake()], miles=None) is None
