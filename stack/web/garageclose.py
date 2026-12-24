"""Closing the garage behind its car (2026-10-20, reworked 2026-10-22): the door is read, the car's
own signals with it, and while the door stands open for the car to go the driveway camera watches
for it going out. The door closes behind this car only, never another car of the house (2026-11-25):
a vehicle seen pulling out closes it at once when the car had already shown it was going (unlocked, a
door opened, Ready, Driving), or as soon as the car reports moving within CONFIRM of the sighting.
Waking alone is no sign: the Lucid wakes for a phone nearby. Another car of the house reporting moving
then, with this one not, makes it that car's; so does no word from this car within CONFIRM. Either way
the camera goes on watching for this car.

What arms the camera. The door opening, briefly (DOOR_WATCH_S), for the car coming in too; then every sign of life from the car
while the door stands open, each for its own window (SIGNAL_WATCH_S) and each new one extends the
watch: the doors unlocking or opening, the car waking from offline, Ready (ignition on), Driving or
a speed; a sign from just before the door opened keeps its window from when it came; and the car
on in Park, a little at a time for as long as it stays so (READY_WATCH_S, up to READY_MAX). The watch
ends with the door closing or the car seen out.

Why it is shaped so (10-22 08:47 to 09:26): the door opened 08:47 for another car; the Lucid was
unlocked at 09:16, locked 09:18, offline until 09:26, and its first report after was already Driving
(its state from 09:26:21, read 09:26:58, the door closed by hand 09:26:26). Gear and door alone come
about a minute late; the unlock came ten minutes early (SIGNAL_WATCH_S["unlock"] reaches it). Yesterday
the camera saw the car out 146-191 s after the door opened, and the Lucid reported Driving 43 s after
the camera on 10-19 (Ready +112 s, Driving +248 s, camera +205 s): so the car's confirmation trails
the camera by up to a poll (60 s) and a little. CONFIRM is two polls either side of the sighting.

Why only this car (11-25 11:09): the door opened, the Lucid woke, and the Model Y parked in the drive
backed out at +94 s. The door was sent to close behind "the Lucid", which left 20 minutes later with
nothing watching for it.

Why the camera's word on the kind of car (12-19 17:15): the Lucid showed only waking, so the close waited
for its Driving report, 20 s after the camera saw it go, and the owner closed the door by hand. The camera
now says how much the car going out looks like the car's kind (a Lucid Gravity, against other kinds, LIKE):
that closes at the sighting, whatever the car itself has said. (Until 2026-12-22 it also wanted a sign of life
since the door opened: the Lucid read offline until 20 s after it had gone, and the owner closed the door on six
departures the camera had known, 0.99 and up.) On the 81 departures of the Lucid kept since October, 80 scored above LIKE; the four other cars seen pulling
out, the Model Y of 11-25 among them, 0.04 at most. Another car of the house reporting moving still vetoes, until
this car reports moving too.

Why a low score counts as well (12-24 08:41): the Lucid was unlocked and stayed parked, another car pulled out at
0.002, and the unlock closed the door behind it. At UNLIKE or below only this car's own moving report closes.

Pure: fed every few seconds, it says what to do; the site does it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

WAKE = timedelta(minutes=3)  # a sign of life this long before the door opened still belongs to this departure
ARRIVING = timedelta(minutes=5)  # the car away from home this recently, when the door opens: it is coming in
CONFIRM = timedelta(seconds=120)  # the car's moving report and the camera's sighting this close agree: two idle polls either side
DOOR_WATCH_S = 600.0  # the door opening alone arms ten minutes; the car's signs of life extend it
MOVING_WATCH_S = 60.0  # a car reporting a speed while the door is open
MIN_WATCH_S = 10.0  # less than this is not worth a request
MAX_WATCH_S = 600.0  # the camera's own ceiling for one watch; the next tick starts another while the wish holds
SIGNAL_WATCH_S = {
    "unlock": 720.0,  # unlocked 09:16:21, left 09:26:21: ten minutes, with the car locked and asleep between
    "doors": 720.0,
    "wake": 300.0,  # Ready to Driving took 136 s on 10-19
    "ignition": 300.0,
    "driving": 180.0,
}
# The car on and in Park at home with the door open keeps the camera going, a little at a time, for
# as long as it stays so (12-11 13:50: Ready at +116 s, loading the car, pulled out at +780 s, three
# minutes after the last window had run out), up to READY_MAX from the later of the door and Ready.
READY_WATCH_S = 120.0
READY_MAX = timedelta(minutes=30)
AWAKE = ("Ready", "Driving")
MODES = ("off", "watch", "close")
SIGNALS = ("unlock", "doors", "wake", "ignition", "driving")
GOING = ("unlock", "doors", "ignition", "driving")  # the signs that the car is the one going; waking is not
LIKE = 0.9  # the camera's kind score at or above this: this car going out
UNLIKE = 0.1  # at or below this: another car, whatever door of this one was opened; only its own moving report says otherwise


@dataclass
class Departure:
    door: str | None = None  # the door's state at the last step
    status: str | None = None  # the car's
    locked: bool | None = None  # last known; None only until it first says
    doors_open: bool | None = None
    moving: bool = False
    opened: datetime | None = None  # when the door was seen to open
    signals: dict[str, datetime] = field(default_factory=dict)  # the first of each sign of life since the door opened (the last, while it is closed)
    until: datetime | None = None  # the watch is wanted until this
    moved: datetime | None = None  # the car last seen moving
    seen: datetime | None = None  # the camera saw a vehicle go
    people: int = 0
    kind: float | None = None  # how much the car seen going looked like this car's kind
    pending: bool = False  # seen, and the car's word on it not in yet
    other: datetime | None = None  # a vehicle left and the car did not
    others_moved: datetime | None = None  # another car of the house last reported moving
    did: str | None = None  # what was done then
    watching: bool = False
    arriving: bool = False  # the door opened for the car driving in: no departure until it shows life again
    pulling_in: bool = False  # that drive, until the car stops: its Driving is no sign of leaving
    away: datetime | None = None  # the car last seen away from home
    home: bool | None = None
    ready_since: datetime | None = None  # the car on and in Park since

    def sighted(self, now: datetime, people: int = 0, kind: float | None = None) -> None:
        """The camera saw a vehicle go out (`kind`: how much it looked like this car's kind, None untold); the
        next step decides, on what the car says."""
        self.seen, self.people, self.kind, self.pending = now, people, kind, True

    def _arm(self, now: datetime, seconds: float) -> None:
        self.until = max(self.until or now, now + timedelta(seconds=seconds))

    def step(
        self,
        door: str | None,
        status: str | None,
        at_home: bool | None,
        now: datetime,
        *,
        locked: bool | None = None,
        doors_open: bool | None = None,
        speed: float | None = None,
        others_moving: bool = False,
    ) -> list[tuple[str, dict]]:
        """One look at the door ("open", "closed", ...; None unread) and the car (its status word,
        whether it is home, the doors' lock and open state, its speed; whether another car of the house
        reports moving). Events: ("watch", {"seconds"}) start the camera; ("stop", {}) end a watch the
        door closing made pointless; ("close", {...}) this car pulled out; ("other", {"seen"}) a vehicle
        that was not this car did; ("departure", {timings}) when the door closes on one."""
        out: list[tuple[str, dict]] = []
        if door is None:
            return out  # HA away: nothing is known, nothing changes
        was_closed, is_open = self.door == "closed", door != "closed"
        self.home = at_home
        if at_home is False:
            self.away = now
        if is_open and was_closed:
            # coming home, not going: in the garage, the car leaving is home throughout
            self.arriving = self.pulling_in = bool(self.away and now - self.away < ARRIVING)
            self.signals = {} if self.arriving else {k: t for k, t in self.signals.items() if now - t < WAKE}  # woken just before the door: the same departure
            self.opened, self.seen, self.did, self.pending, self.other, self.until = now, None, None, False, None, None
            # an arrival arms the camera too: the car may drop someone off and back straight out, still
            # reporting Driving (11-23 13:50). The car pulling in cannot be taken for one going: a pull-out
            # is a car first seen under the camera moving away from the garage.
            self._arm(now, DOOR_WATCH_S)
            for sign, t in self.signals.items():  # a sign from just before the door keeps its own window
                self.until = max(self.until, t + timedelta(seconds=SIGNAL_WATCH_S[sign]))
        if status not in AWAKE:
            self.pulling_in = False
        moving = status == "Driving" or (speed or 0) > 0
        found = []
        if self.locked is True and locked is False:
            found.append("unlock")
        if self.doors_open is False and doors_open is True:
            found.append("doors")
        if self.status == "Sleeping" and status not in (None, "Sleeping"):
            found.append("wake")
        if status == "Ready" and self.status != "Ready":
            found.append("ignition")
        if moving and not self.moving:
            found.append("driving")
        settled = not self.arriving or (self.opened is not None and now - self.opened >= ARRIVING)
        for sign in found:
            if sign in ("unlock", "doors") and not settled or sign not in ("unlock", "doors") and self.pulling_in:
                continue  # the owner getting out of the car that just came in
            if is_open:
                self.signals.setdefault(sign, now)
                self._arm(now, SIGNAL_WATCH_S[sign])
            else:
                self.signals[sign] = now
        if status == "Ready":
            self.ready_since = self.ready_since if self.status == "Ready" and self.ready_since else now
        else:
            self.ready_since = None
        if is_open and self.ready_since and not self.pulling_in and at_home is not False:
            if now - max(self.ready_since, self.opened or self.ready_since) < READY_MAX:
                self._arm(now, READY_WATCH_S)
        if moving:
            self.moved = now
            if is_open and not self.pulling_in:
                self._arm(now, MOVING_WATCH_S)
        if locked is not None:
            self.locked = locked
        if doors_open is not None:
            self.doors_open = doors_open
        self.moving = moving
        if others_moving:
            self.others_moved = now
        if self.pending and is_open:
            moved = bool(self.moved and abs(self.moved - self.seen) <= CONFIRM)
            theirs = bool(self.others_moved and abs(self.others_moved - self.seen) <= CONFIRM) and not moved
            going = any(k in self.signals for k in GOING) and not (self.kind is not None and self.kind <= UNLIKE)
            looks = self.kind is not None and self.kind >= LIKE
            if (moved or going or looks) and not theirs:
                self.pending, self.until = False, None
                out.append(("close", {"people": self.people, "seen": self.seen, "moved": self.moved, "car": True, "by": "moved" if moved else "going" if going else "kind"}))
            elif theirs and not looks or now - self.seen > CONFIRM:
                # not this car: noted, and the camera goes on watching for this one. One that looked like it while
                # another car moved is kept for this car's own word (12-23 10:45: Driving came 21 s after)
                out.append(("other", {"seen": self.seen, "theirs": theirs}))
                self.other, self.seen, self.pending = self.seen, None, False
        if door == "closed" and self.door not in (None, "closed") and (self.opened or self.seen):
            if self.pending and not self.did:
                self.did = "door closed before the car confirmed"
            if not (self.arriving and not self.seen and not self.signals):  # an arrival's door is the opener's to log
                out.append(("departure", self.timings(now)))
            if self.watching:
                out.append(("stop", {}))
            self.opened, self.signals, self.seen, self.did, self.arriving, self.pulling_in = None, {}, None, None, False, False
            self.until, self.pending, self.other, self.moved, self.others_moved = None, False, None, None, None
        self.door, self.status = door, status
        if not self.watching and (seconds := self.wanted(now)):
            self.watching = True
            out.append(("watch", {"seconds": seconds}))
        return out

    def wanted(self, now: datetime) -> float:
        """Seconds of camera still wanted, 0 for none: the door open, the car home, nothing seen yet
        and some signal's window not run out. A watch that times out asks again, so no gap opens
        between one watch and the next."""
        if self.door in (None, "closed") or self.home is False or self.pending or self.seen or not self.until:
            return 0.0
        seconds = min(MAX_WATCH_S, (self.until - now).total_seconds())
        return seconds if seconds >= MIN_WATCH_S else 0.0

    def timings(self, closed: datetime) -> dict:
        """Seconds from the door opening (when it was seen to) to each thing after: the measure of
        when each sign of life comes and the car goes, and of the camera against the owner's own close."""
        base = self.opened

        def s(t: datetime | None) -> int | None:
            return round((t - base).total_seconds()) if t and base else None

        return {
            "opened": base,
            **{f"{k}_s": s(self.signals.get(k)) for k in SIGNALS},
            "other_s": s(self.other),
            "seen_s": s(self.seen),
            "like": self.kind if self.seen else None,
            "closed_s": s(closed),
            "did": self.did,
        }
