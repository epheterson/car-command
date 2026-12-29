"""Which charger a fast charge was at, and the price carried from the last time there."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import billed
import chargers
import chargestart
import facts
import lucidrecords

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
CHI = ZoneInfo("America/Chicago")
STATION = {"name": "EVgo", "kind": "charging station", "distance_m": 30}


def test_the_nearest_charger_is_the_one_and_a_supercharger_when_tesla_billed_it():
    sc = {"name": "Tesla Supercharger", "kind": "charging station", "distance_m": 45}
    shop = {"name": "Alpha Coffee", "kind": "cafe", "distance_m": 5}
    assert chargers.nearest([shop, sc, STATION]) == "EVgo"
    assert chargers.nearest([shop, sc, STATION], tesla=True) == "Tesla Supercharger"
    assert chargers.nearest([shop, {"name": "Rivian", "kind": "convenience", "distance_m": 22}]) == "Rivian", "filed under the shop beside it"
    assert chargers.nearest([shop, dict(STATION, distance_m=130)]) == "" and chargers.nearest([]) == ""
    assert chargers.nearest([{"name": "Tesla Destination Charger", "kind": "charging station", "distance_m": 3}]) == "", "not a fast one"


def test_an_amount_reads_as_typed():
    assert [chargers.amount(x, 1000) for x in ("26.98", "$26.98", " 26,98 ", "", None, "0")] == [26.98, 26.98, 26.98, None, None, 0.0]
    for bad in ("free", "-3", "5000", "nan", "1.234,56", "1.2.3"):
        with pytest.raises(ValueError):
            chargers.amount(bad, 1000)


pgserver = pytest.importorskip("pgserver")
psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

SCHEMA = """
CREATE TABLE charging_sessions (id INTEGER PRIMARY KEY, vin VARCHAR, session_start_date TIMESTAMPTZ, session_end_date TIMESTAMPTZ,
    session_position_latitude DOUBLE PRECISION, session_position_longitude DOUBLE PRECISION, real_charged DOUBLE PRECISION,
    charging_type VARCHAR, real_cost DOUBLE PRECISION, plug_disconnected_date TIMESTAMPTZ);
CREATE TABLE trips (id INTEGER PRIMARY KEY, vin VARCHAR, start_date TIMESTAMPTZ);
CREATE TABLE charging_powers (vin VARCHAR, first_date TIMESTAMPTZ, last_date TIMESTAMPTZ, power DOUBLE PRECISION);
CREATE TABLE cc_charging_electrics (vin VARCHAR, first_date TIMESTAMPTZ, last_date TIMESTAMPTZ, volts DOUBLE PRECISION, amps DOUBLE PRECISION);
"""


@pytest.fixture
def conn(tmp_path):
    srv = pgserver.get_server(str(tmp_path / "pg"), cleanup_mode="delete")
    with psycopg.connect(srv.get_uri(), row_factory=dict_row) as c:
        c.execute(SCHEMA)
        c.execute(facts.DDL[facts.DDL.index("CREATE TABLE IF NOT EXISTS cc_charge_facts") :])
        for ddl in (billed.DDL, chargestart.DDL, lucidrecords.DDL):
            c.execute(ddl)
        yield c
    srv.cleanup()


def add(conn, sid, day, kwh=40.0, lat=39.8, paid=None):
    start = T0 + timedelta(days=day)
    conn.execute(
        "INSERT INTO charging_sessions VALUES (%s, 'ALPHA', %s, %s, %s, -89.65, %s, 'DC', %s)",
        (sid, start, start + timedelta(minutes=30), lat, kwh, paid),
    )


def fill(conn, find=lambda lat, lon: [STATION], **kw):
    return facts.fill_charge_facts(conn, "ALPHA", CHI, lambda lat, lon: False, charger_of=find, **kw)


def cost(conn, sid):
    r = conn.execute("SELECT cost, cost_source, plan FROM cc_charge_facts WHERE session_id = %s", (sid,)).fetchone()
    return r["cost"], r["cost_source"], r["plan"]


def session(conn, sid):
    return conn.execute(
        "SELECT c.id, c.vin, c.session_start_date, c.charging_type, f.kwh, f.cost, f.cost_source FROM charging_sessions c JOIN cc_charge_facts f ON f.session_id = c.id WHERE c.id = %s", (sid,)
    ).fetchone()


def test_what_was_paid_once_prices_the_next_charge_at_the_same_charger(conn):
    add(conn, 1, 0)
    fill(conn)
    assert cost(conn, 1)[:2] == (None, "none"), "no source has a public charger's price"
    chargers.pay(conn, session(conn, 1), 23.2, 46.4)
    assert cost(conn, 1)[:2] == (23.2, "hand"), "shown at once"
    assert chargers.shown(conn, session(conn, 1)) == {"name": "EVgo", "paid": 23.2, "paid_kwh": 46.4, "rate": 0.5}
    add(conn, 2, 5, kwh=20.0)
    add(conn, 3, 6, kwh=20.0, lat=39.9)  # the same network, another station
    fill(conn, dc_price=0.7)
    assert cost(conn, 2) == (10.0, "charger", "EVgo at 0.50/kWh, what you paid there on Mar 1, 2026")
    assert cost(conn, 3)[:2] == (14.0, "dc"), "another station has its own price"
    chargers.pay(conn, session(conn, 1), 27.84, 46.4)  # a typo put right
    fill(conn, dc_price=0.7)
    assert cost(conn, 2)[0] == pytest.approx(12.0) and cost(conn, 3)[0] == 14.0
    chargers.pay(conn, session(conn, 1), None, None)
    fill(conn)
    assert cost(conn, 1)[1] == cost(conn, 2)[1] == "none", "taken back, and nothing is left to go by"


def test_a_map_that_does_not_answer_is_asked_again_and_a_typed_total_outlives_a_reimport(conn):
    asked = []
    away = lambda lat, lon: asked.append(lat)  # noqa: E731
    add(conn, 1, 0)
    add(conn, 2, 1)
    fill(conn, find=away)
    assert len(asked) == 1 and conn.execute("SELECT 1 FROM cc_chargers").fetchone() is None, "one try, nothing written down"
    slow = lambda lat, lon: asked.append(lat) or ([STATION] if len(asked) > 2 else None)  # noqa: E731
    assert chargers.catch_up(conn, slow) == 2, "the first answer was too slow: asked again after the rest"
    assert chargers.catch_up(conn, lambda lat, lon: [STATION]) == 0, "each once"
    chargers.pay(conn, session(conn, 2), 18.0, None)
    conn.execute("DELETE FROM cc_charge_facts")
    conn.execute("UPDATE charging_sessions SET id = id + 100")
    fill(conn)
    assert cost(conn, 102)[:2] == (18.0, "hand") and cost(conn, 101)[1] == "none", "an earlier charge is not priced by a later one"


def test_a_total_that_came_with_the_charge_counts_too(conn):
    add(conn, 1, 0, kwh=46.5, paid=27.9)
    add(conn, 2, 3, kwh=10.0)
    fill(conn)
    assert cost(conn, 2)[0] == pytest.approx(6.0)
    assert chargers.shown(conn, session(conn, 1))["rate"] == pytest.approx(0.6)


def test_a_map_that_is_away_is_not_asked_about_every_charge(conn):
    for i in range(chargers.AWAY + 5):
        add(conn, i + 1, i)
    fill(conn, find=None)
    asked = []

    def away(lat, lon):
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE, "nothing is held open while the map is asked"
        asked.append(lat)

    assert chargers.catch_up(conn, away) == 0 and len(asked) == chargers.AWAY


def test_a_free_charge_has_a_rate(conn):
    add(conn, 1, 0, paid=0)
    s = {"id": 1, "charging_type": "DC", "session_start_date": T0, "kwh": 40.0, "cost": 0.0}
    assert chargers.shown(conn, s)["rate"] == 0
    assert chargers.shown(conn, dict(s, cost=None))["rate"] is None and chargers.shown(conn, dict(s, cost=5.0, session_fee=5.0))["rate"] is None


def test_a_charger_the_map_learns_of_later_prices_the_charge(conn):
    add(conn, 1, 0, kwh=40.0)
    add(conn, 2, 3, kwh=20.0)
    fill(conn, find=lambda lat, lon: [])
    chargers.pay(conn, session(conn, 1), 20.0, None)
    fill(conn)
    assert cost(conn, 2)[1] == "none", "no charger there, so nothing to go by"
    assert chargers.catch_up(conn, lambda lat, lon: [STATION]) == 2
    fill(conn)
    assert cost(conn, 2)[:2] == (pytest.approx(10.0), "charger") and cost(conn, 1)[1] == "hand"


def test_a_later_charge_already_named_is_priced_by_an_earlier_one_named_since(conn):
    add(conn, 1, 0, kwh=40.0)
    fill(conn, find=lambda lat, lon: [])
    chargers.pay(conn, session(conn, 1), 20.0, None)
    add(conn, 2, 3, kwh=20.0)
    fill(conn, find=lambda lat, lon: [STATION])
    assert cost(conn, 2)[1] == "none", "the first charge has no charger yet"
    assert chargers.catch_up(conn, lambda lat, lon: [STATION]) == 1
    fill(conn)
    assert cost(conn, 2)[:2] == (pytest.approx(10.0), "charger")
