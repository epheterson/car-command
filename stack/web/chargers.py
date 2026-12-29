"""Which charger a fast charge was at, and what it cost there last time.

The name comes from the owner's own map (the maps add-on's /candidates): the nearest charging
station to where the car stood, so no position leaves the house. No free source has a public
charger's price, so the price is what the owner paid: typed on the charge once, it prices the next
charge at the same charger as an estimate, until that one's own total is typed too.

Each charge is looked up once, when it is priced, and one the map had no charger for again at each start. Keyed by (vin, start_date) like
cc_charge_extras, so a re-import that renumbers the sessions keeps both the name and what was typed."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone

AWAY = 10  # lookups in a row with no answer: the map is not there
NEAR_M = 100.0  # the car's own position against the station's point on the map
# The map files some stations under the shop beside them, so a network's own name counts too
NETWORKS = ("tesla supercharger", "rivian", "electrify america", "evgo", "ionna", "chargepoint", "electrify canada", "ionity", "fastned", "mercedes-benz charging")
MAX_COST, MAX_KWH = 1000.0, 500.0

DDL = """
CREATE TABLE IF NOT EXISTS cc_chargers (
    vin        VARCHAR NOT NULL,
    start_date TIMESTAMPTZ NOT NULL,
    name       TEXT,              -- '' when the map has no charger there, NULL when not looked up yet
    paid       DOUBLE PRECISION,  -- the total typed in, and the charger's own kWh where given
    paid_kwh   DOUBLE PRECISION,
    PRIMARY KEY (vin, start_date)
);
"""


def nearest(found: list[dict], tesla: bool = False) -> str:
    """The charger a fast charge was at, from the places around the car; '' for none. `tesla`: Tesla
    billed it, so a Supercharger there is the one, whatever else stands closer."""
    near = []
    for p in found:
        name = " ".join((p.get("name") or "").split())
        low = name.lower()
        if "destination" in low or not (p.get("kind") == "charging station" or low.startswith(NETWORKS)):
            continue
        metres = p.get("distance_m")
        if metres is not None and metres <= NEAR_M:
            near.append((not (tesla and "supercharger" in low), metres, name))
    return min(near)[2] if near else ""


def _one(conn, sql: str, args: tuple):
    row = conn.execute(sql, args).fetchone()
    return tuple(row.values()) if isinstance(row, dict) else row


# The newest charge before this one at the same charger with a total typed in. The charger's kWh where
# it was given, else the charge's own.
LAST_PAID_SQL = """
    SELECT COALESCE(p.paid, c.real_cost) / COALESCE(p.paid_kwh, NULLIF(c.real_charged, 0), NULLIF(f.kwh, 0)) AS rate, c.session_start_date AS at
    FROM cc_chargers p JOIN charging_sessions c ON c.vin = p.vin AND c.session_start_date = p.start_date
    LEFT JOIN cc_charge_facts f ON f.session_id = c.id
    WHERE p.vin = %s AND p.name = %s AND p.start_date < %s AND COALESCE(p.paid, c.real_cost) IS NOT NULL
      AND COALESCE(p.paid_kwh, NULLIF(c.real_charged, 0), NULLIF(f.kwh, 0)) > 0
      AND abs(c.session_position_latitude - %s) < 0.003 AND abs(c.session_position_longitude - %s) < 0.004
    ORDER BY p.start_date DESC LIMIT 1"""


def learn(conn, vin: str, sessions: list[dict], find=None) -> int:
    """Name the charger of each fast charge in `sessions` not looked up yet, and give each session
    what pricing needs: real_cost where a total was typed, else `charger_rate` (rate, when, name).
    `find(lat, lon)` is the map's places around a point, None when it did not answer: the rest are
    then left for another time. Returns how many were named."""
    named = 0
    for s in sessions:
        lat, lon, start = s.get("session_position_latitude"), s.get("session_position_longitude"), s["session_start_date"]
        if (s.get("charging_type") or "").upper() != "DC":
            continue
        name, paid = _one(conn, "SELECT name, paid FROM cc_chargers WHERE vin = %s AND start_date = %s", (vin, start)) or (None, None)
        if not name and find and lat is not None and lon is not None:
            found = find(lat, lon)
            if found is None:
                find = None
            else:
                name = nearest(found, s.get("network") == "supercharger")
                conn.execute("INSERT INTO cc_chargers (vin, start_date, name) VALUES (%s, %s, %s) ON CONFLICT (vin, start_date) DO UPDATE SET name = EXCLUDED.name", (vin, start, name))
                named += bool(name)
        if paid is not None:
            s["real_cost"] = paid
        elif name and lat is not None and lon is not None:
            last = _one(conn, LAST_PAID_SQL, (vin, name, start, lat, lon))
            if last:
                s["charger_rate"] = (last[0], last[1], name)
    return named


def catch_up(conn, find) -> int:
    """The fast charges priced before chargers were named, while the map was away or before it had the charger: at start.
    Kept one by one, and no transaction is open while the map is asked. Its first answer after a start
    can be too slow to arrive, so one that did not is asked for again at the end; after AWAY in a row the
    map is away, and the rest wait for the next start."""
    rows = conn.execute("""SELECT c.vin, c.session_start_date, c.session_position_latitude, c.session_position_longitude, c.charging_type::text AS charging_type,
                  c.id, CASE WHEN x.network = 'supercharger' OR f.cost_source = 'billed' THEN 'supercharger' END AS network
           FROM charging_sessions c JOIN cc_charge_facts f ON f.session_id = c.id
           LEFT JOIN cc_charge_extras x ON x.vin = c.vin AND x.start_date = c.session_start_date
           LEFT JOIN cc_chargers p ON p.vin = c.vin AND p.start_date = c.session_start_date
           WHERE c.charging_type::text = 'DC' AND NOT f.at_home AND c.session_position_latitude IS NOT NULL AND c.session_position_longitude IS NOT NULL AND COALESCE(p.name, '') = ''
           ORDER BY c.session_start_date DESC""").fetchall()
    conn.commit()
    named, missed, left = [], 0, deque(rows)
    while left and missed < AWAY:
        s = left.popleft()
        found = find(s["session_position_latitude"], s["session_position_longitude"])
        if found is None:
            missed += 1
            left.append(s)
            continue
        missed = 0
        if learn(conn, s["vin"], [s], lambda _lat, _lon, found=found: found):
            named.append(s["id"])
        conn.commit()
    # priced before their chargers were known: worked out again, and so is every later charge at one of them
    conn.execute(
        """UPDATE cc_charge_facts f SET cost = NULL, plan = NULL, cost_source = NULL
           FROM charging_sessions c JOIN cc_chargers p ON p.vin = c.vin AND p.start_date = c.session_start_date
           WHERE c.id = f.session_id AND f.cost_source IN ('dc', 'none', 'charger') AND p.name <> '' AND EXISTS (
               SELECT 1 FROM charging_sessions n JOIN cc_chargers q ON q.vin = n.vin AND q.start_date = n.session_start_date
               WHERE n.id = ANY(%s) AND q.vin = p.vin AND q.name = p.name AND q.start_date <= p.start_date)""",
        (named,),
    )
    conn.commit()
    return len(named)


def amount(text, top: float) -> float | None:
    """A number typed in a form, "$26.98" and "26,98" too; None for blank. ValueError when it is not one."""
    text = str(text or "").strip().lstrip("$€£").replace(" ", "")
    if not text:
        return None
    if "," in text[text.find(".") :] and "." in text:
        raise ValueError(text)  # 1.234,56: which of the two is the decimal is a guess
    v = float(text.replace(",", "." if "." not in text and len(text.rpartition(",")[2]) <= 2 else ""))
    if not 0 <= v <= top:
        raise ValueError(text)
    return v


def pay(conn, session: dict, paid: float | None, kwh: float | None) -> None:
    """Keep the total typed on a charge (None takes it back), show it at once, and have the
    estimates made from it since worked out again."""
    vin, start = session["vin"], session["session_start_date"]
    conn.execute(
        "INSERT INTO cc_chargers (vin, start_date, paid, paid_kwh) VALUES (%s, %s, %s, %s) ON CONFLICT (vin, start_date) DO UPDATE SET paid = EXCLUDED.paid, paid_kwh = EXCLUDED.paid_kwh",
        (vin, start, paid, kwh if paid is not None else None),
    )
    fees = "session_fee = NULL, idle_fee = NULL, idle_min = NULL, congestion_fee = NULL"
    if paid is None:
        conn.execute(f"UPDATE cc_charge_facts SET cost = NULL, plan = NULL, cost_source = NULL, {fees} WHERE session_id = %s", (session["id"],))
    else:
        conn.execute(f"UPDATE cc_charge_facts SET cost = %s, plan = 'entered by hand', cost_source = 'hand', {fees} WHERE session_id = %s", (paid, session["id"]))
    conn.execute(
        """UPDATE cc_charge_facts f SET cost = NULL, plan = NULL, cost_source = NULL
           FROM charging_sessions c JOIN cc_chargers p ON p.vin = c.vin AND p.start_date = c.session_start_date
           WHERE f.session_id = c.id AND c.vin = %s AND c.session_start_date > %s AND f.cost_source IN ('charger', 'dc', 'none')
             AND p.name <> '' AND p.name = (SELECT name FROM cc_chargers WHERE vin = %s AND start_date = %s)""",
        (vin, start, vin, start),
    )


def shown(conn, session: dict) -> dict:
    """What a charge's page says of its charger: its name, what was typed, and the price per kWh."""
    if (session.get("charging_type") or "").upper() != "DC" or session.get("session_start_date") is None:
        return {}
    row = _one(
        conn,
        "SELECT p.name, p.paid, p.paid_kwh, c.real_charged FROM charging_sessions c LEFT JOIN cc_chargers p ON p.vin = c.vin AND p.start_date = c.session_start_date WHERE c.id = %s",
        (session["id"],),
    )
    name, paid, paid_kwh, metered = row or (None, None, None, None)
    if paid is None and session.get("cost_source") == "hand":  # typed with the charge itself
        paid, paid_kwh = session.get("cost"), metered
    kwh, cost = paid_kwh or metered or session.get("kwh"), session.get("cost")
    fee = sum(session.get(k) or 0 for k in ("session_fee", "idle_fee", "congestion_fee"))
    return {"name": name or None, "paid": paid, "paid_kwh": paid_kwh, "rate": (cost - fee) / kwh if cost is not None and kwh and (cost > fee or cost == 0) else None}


def label(rate: float, at: datetime, name: str, tz=timezone.utc) -> str:
    """Stored with the cost: what priced it."""
    return f"{name} at {rate:.2f}/kWh, what you paid there on {at.astimezone(tz):%b} {at.astimezone(tz).day}, {at.astimezone(tz).year}"
