"""Where a car stopped while it had no signal, as its owner says: kept on the stretch (cc_gap_drives.stops), oldest
first where a time is known, otherwise in the order added. Each is {"name", "lat", "lon", "at"}; the position is None for a
name nothing knows the place of, and `at` (ISO text) is None when no time was given, the usual case. Pure."""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

import places

MOST = 12
# What makes a stop likely (`likely`): long enough parked there before to be a stop, silence left over after the miles at a
# back-road speed, and miles the way through the place accounts for when the way straight on does not.
STAY = timedelta(minutes=20)
SPARE_H, SLOW_MPH = 0.5, 30.0
LEAST, MOST_OF, STRAIGHT = 0.6, 1.03, 0.8  # of the miles driven, as the crow flies
SAME_M = 300.0


def moment(text: str, start: datetime, end: datetime, tz) -> datetime | None:
    """A clock time ("17:30"), or a date and time, inside the stretch; None when it is not one or falls outside.
    A clock time is the first one after the signal went; one that comes twice, when the clocks go back, is the
    one inside the stretch."""
    try:
        if "T" in text:
            days = [datetime.fromisoformat(text)]
        else:
            day = start.astimezone(tz).date()
            days = [datetime.combine(day + timedelta(days=k), time.fromisoformat(text)) for k in (0, 1)]
    except ValueError:
        return None
    for d in days:
        for at in [d] if d.tzinfo else [d.replace(tzinfo=tz, fold=f) for f in (0, 1)]:
            utc = at.astimezone(timezone.utc)
            if not d.tzinfo and utc.astimezone(tz).replace(tzinfo=None) != d:
                continue  # skipped when the clocks went forward
            if start - timedelta(minutes=1) <= utc <= end:
                return at
    return None


def add(stops: list[dict] | None, name: str, lat: float | None, lon: float | None, at: datetime | None) -> list[dict]:
    """The stops with one more: before the first with a later time, else last."""
    out = list(stops or [])
    new = {"name": name, "lat": lat, "lon": lon, "at": at.isoformat() if at else None}
    k = next((i for i, s in enumerate(out) if at and s["at"] and datetime.fromisoformat(s["at"]) > at), len(out))
    out.insert(k, new)
    return out


def remove(stops: list[dict] | None, i: int, name: str) -> list[dict]:
    """The stops without the i-th, if it is still the one named (the page may be old)."""
    out = list(stops or [])
    if 0 <= i < len(out) and out[i]["name"] == name:
        del out[i]
    return out


def arrivals(vin: str, start: datetime, stops: list[dict] | None) -> list[tuple]:
    """The stops with a position, as app.place_arrivals gives a drive's end. How long the car stood is not known, so it
    leaves as it arrives; with no time it is put where the signal went."""
    out = []
    for s in stops or []:
        if s["lat"] is not None:
            at = datetime.fromisoformat(s["at"]) if s["at"] else start
            out.append((vin, s["lat"], s["lon"], at, at))
    return out


def likely(lost: tuple, back: tuple, miles: float | None, start: datetime, end: datetime, vin: str, ends: list[tuple]) -> dict | None:
    """The one place this car has parked at that explains a stretch: {"lat", "lon", "at": when it last parked there}. None
    when no place fits, or several do. `ends` is app.place_arrivals()."""
    if not miles or None in (*lost, *back) or (end - start).total_seconds() / 3600 - miles / SLOW_MPH < SPARE_H:
        return None
    ran = miles * 1609.344
    if places.distance_m(*lost, *back) > STRAIGHT * ran:
        return None
    fit = []
    for v, lat, lon, arrived, left in ends:
        if v != vin or None in (lat, lon, left) or left - arrived < STAY:
            continue
        there, on = places.distance_m(*lost, lat, lon), places.distance_m(lat, lon, *back)
        if min(there, on) < SAME_M or not LEAST * ran <= there + on <= MOST_OF * ran:
            continue
        fit.append((arrived, lat, lon))
    if not fit:
        return None
    at, lat, lon = max(fit)
    if any(places.distance_m(lat, lon, *f[1:]) > SAME_M for f in fit):
        return None
    return {"lat": lat, "lon": lon, "at": at}
