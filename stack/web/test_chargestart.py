from datetime import datetime, timedelta, timezone

import chargestart

T = datetime(2026, 10, 16, 5, 0, tzinfo=timezone.utc)


def h(x):
    return T + timedelta(hours=x)


def session(i, start=None, end=None, plugged=None, locked=None, frm=None, to=None):
    return {"id": i, "session_start_date": start, "session_end_date": end, "plug_connected_date": plugged, "plug_locked_date": locked, "start_level": frm, "end_level": to}


def test_a_charge_with_an_end_and_no_start_starts_where_the_car_began_charging():
    s = [session(46, end=h(10), plugged=h(0.75), locked=h(0.8), frm=22.9, to=90.0)]
    charging = [{"first": h(-30), "last": h(-29)}, {"first": h(2.2), "last": h(3.1)}, {"first": h(3.15), "last": h(10)}]
    (f,) = chargestart.plan(s, charging)
    assert f["id"] == 46 and f["start"] == h(2.2), "the first CHARGING after the cable went in, not an older one"


def test_fragments_and_non_charges_are_left_alone():
    charging = [{"first": h(1), "last": h(4)}]
    counted = session(41, start=h(1), end=h(4), plugged=h(0.5), frm=74.5, to=90.0)
    fragment = session(42, end=h(4), plugged=h(2), frm=80.0, to=90.0)  # inside a charge already counted
    flat = session(45, end=h(4), plugged=h(0.5), frm=90.0, to=90.0)  # no rise
    unplugged = session(40, plugged=h(0.5))  # never charged: no end, no levels
    open_ = session(47, plugged=h(0.5), frm=20.0)  # still going
    assert chargestart.plan([counted, fragment, flat, unplugged, open_], charging) == []
    assert chargestart.plan([session(48, end=h(4), plugged=h(0.5), frm=20.0, to=60.0)], []) == [], "no CHARGING state: not filled"


class Conn:
    def __init__(self, sessions, charging):
        self.sessions, self.charging, self.sql = sessions, charging, []

    def execute(self, sql, args=()):
        self.sql.append((sql, args))
        rows = self.sessions if "FROM charging_sessions" in sql else self.charging if "FROM charging_states" in sql else []

        class Cur:
            description = [type("D", (), {"name": k}) for k in (rows[0] if rows else {})]

            def fetchall(self):
                return rows

        return Cur()

    def commit(self):
        pass


def test_run_writes_only_the_missing_start_and_a_dry_run_writes_nothing():
    s = [session(46, end=h(10), plugged=h(0.75), frm=22.9, to=90.0)]
    c = Conn(s, [{"first": h(2.2), "last": h(10)}])
    assert chargestart.run(c, "V1", h(-24), dry_run=True)[0]["start"] == h(2.2)
    assert not [q for q, _ in c.sql if q.startswith("UPDATE")]
    chargestart.run(c, "V1", h(-24))
    (upd,) = [(q, a) for q, a in c.sql if q.startswith("UPDATE")]
    assert "session_start_date IS NULL" in upd[0] and upd[1] == (h(2.2), 46)
    assert "charge 46: started" in chargestart.line(chargestart.plan(s, [{"first": h(2.2), "last": h(10)}])[0])


def reading(x, state, level, lat=39.78, lon=-89.65):
    return {"at": h(x), "state": state, "level": level, "latitude": lat, "longitude": lon}


def test_a_charge_the_plugin_never_saw_is_made_from_the_readings():
    """Nov 2026: the plugin was dead overnight; the recorder saw 26 to 90 %."""
    readings = [reading(-1, "Idle", 26.4), reading(0.3, "Charging", 26.4), reading(0.5, "Charging", 31.6), reading(5, "Charging", 69.8), reading(8, "Sleeping", 90.0)]
    (c,) = chargestart.unseen([], [], readings)
    assert (c["start"], c["end"], c["from"], c["to"]) == (h(0.3), h(8), 26.4, 90.0) and c["lat"] == 39.78


def test_a_charge_the_plugin_saw_or_counted_or_still_going_or_flat_is_not_made():
    readings = [reading(0.3, "Charging", 26.4), reading(5, "Charging", 69.8), reading(8, "Sleeping", 90.0)]
    assert chargestart.unseen([], [{"first": h(0.31), "last": h(7.9)}], readings) == [], "the plugin's own CHARGING state: its session is the record"
    assert chargestart.unseen([session(9, start=h(0.2), end=h(8))], [], readings) == [], "a counted session over it"
    assert chargestart.unseen([], [], readings[:2]) == [], "still charging: a later round makes it"
    flat = [reading(0.3, "Charging", 90.0), reading(1, "Idle", 90.0)]
    assert chargestart.unseen([], [], flat) == []


def facts_of(**kw):
    import facts

    s = {
        "id": 1,
        "session_start_date": h(0),
        "session_end_date": h(8),
        "session_position_latitude": None,
        "session_position_longitude": None,
        "real_charged": None,
        "charging_type": "AC",
        "real_cost": None,
        "network": None,
        **kw,
    }
    return facts.charge_facts([s], [], timezone.utc, lambda la, lo: False)[0]


def test_an_estimate_is_the_energy_only_where_nothing_measured_the_charge():
    assert facts_of(estimate_kwh=74.3)[1] == 74.3
    assert facts_of(estimate_kwh=74.3, live_meter=70.0)[1] == 70.0, "the car's meter wins"
    assert facts_of(estimate_kwh=74.3, real_charged=71.0)[1] == 71.0
    assert facts_of()[1] == 0, "no estimate, no energy: as before"


class Rows:
    def __init__(self, values):
        self.values = values
        self.description = [type("D", (), {"name": "r"})()]

    def execute(self, sql, args):
        return self

    def fetchall(self):
        return [(v,) for v in self.values]


def test_the_cars_kwh_per_percent_is_the_median_of_its_measured_charges():
    assert chargestart.per_pct(Rows([1.137, 1.168, 1.213]), "V1") == 1.168
    assert chargestart.per_pct(Rows([1.1, 1.2, 1.3, 1.4]), "V1") == 1.25
    assert chargestart.per_pct(Rows([1.1, 1.2]), "V1") is None, "too few to say"
