"""Which stretches with no signal are a drive deleted in TeslaMate, without a database."""

from datetime import datetime, timedelta, timezone

import teslamate_gone

T0 = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
at = lambda m: T0 + timedelta(minutes=m)  # noqa: E731


class Conn:
    def __init__(self, gone, late=()):
        self.gone, self.late = gone, late

    def execute(self, sql, args=()):
        self.got = self.late if "cc_late_starts" in sql else self.gone
        return self

    def fetchall(self):
        return list(self.got)


def drive(i, a, b):
    return {"id": i, "start": at(a), "end": at(b)}


HELD = [drive(1, 0, 10), drive(2, 200, 210), drive(3, 400, 410)]


def left(conn, *spans, trips=HELD):
    found = [{"start": at(a), "end": at(b)} for a, b in spans]
    return [(a, b) for (a, b), g in zip(spans, found) if g in teslamate_gone.not_gone(conn, "V", found, trips)]


def test_the_hole_a_deleted_drive_leaves_is_not_filled_and_the_others_are():
    gone = [(at(100), at(120))]
    assert left(Conn(gone), (10, 30), (180, 200), (210, 230)) == [(210, 230)], "wherever in the hole its miles were put"
    assert left(Conn([]), (10, 30)) == [(10, 30)]


def test_one_still_held_here_leaves_no_hole():
    assert left(Conn([(at(200), at(210))]), (180, 200), (210, 230)) == [(180, 200), (210, 230)]
    moved = [HELD[0], drive(2, 180, 210), HELD[2]]
    assert left(Conn([(at(200), at(210))], late=[(2, at(200))]), (210, 230), trips=moved) == [(210, 230)], "nor when its missed start was filled in"
