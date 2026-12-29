"""Where a car stopped while it had no signal, as its owner says: kept on the stretch (cc_gap_drives.stops), oldest
first where a time is known, otherwise in the order added. Each is {"name", "lat", "lon", "at"}; the position is None for a
name nothing knows the place of, and `at` (ISO text) is None when no time was given, the usual case. Pure."""

from __future__ import annotations

from datetime import datetime, time, timedelta

MOST = 12


def moment(text: str, start: datetime, end: datetime, tz) -> datetime | None:
    """A clock time ("17:30"), or a date and time, inside the stretch; None when it is not one or falls outside.
    A clock time is the first one after the signal went."""
    try:
        if "T" in text:
            at = datetime.fromisoformat(text)
            at = at if at.tzinfo else at.replace(tzinfo=tz)
        else:
            lo = start.astimezone(tz)
            at = datetime.combine(lo.date(), time.fromisoformat(text), tzinfo=tz)
            if at < lo.replace(second=0, microsecond=0):
                at = datetime.combine(lo.date() + timedelta(days=1), at.time(), tzinfo=tz)
    except ValueError:
        return None
    return at if start - timedelta(minutes=1) <= at <= end else None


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
