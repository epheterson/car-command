"""The slow work off the recorder's tick: order kept, nothing lost, nothing waited for."""

import threading
from datetime import datetime, timedelta, timezone

import recorder as rec
import workers

T = datetime(2026, 3, 1, 20, 0, tzinfo=timezone.utc)


class Conn:
    def __init__(self, sql):
        self.sql = sql

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, q, params=None):
        if not q.startswith("SELECT latitude"):  # the recorder's look at a car's last position: none yet
            self.sql.append((q, params))
        return self

    def fetchone(self):
        return None

    def commit(self):
        pass


CAR = {"vin": "V1", "name": "Alpha", "live": True, "lat": 39.78, "lon": -89.65, "status": "Driving"}


def test_a_slow_alert_channel_holds_up_neither_the_tick_nor_the_order(monkeypatch):
    gate, sent = threading.Event(), []

    def slow(url, text):
        gate.wait(5)
        sent.append(text)
        return True

    monkeypatch.setattr(rec, "send_discord", slow)
    r = rec.Recorder(fetch_live=lambda: CAR, connect=None, webhook_url="https://example.invalid/hook", log_connect=lambda: Conn([]))
    r.log_connect = None
    r.outbox.start()
    r.notify("one", "driving")
    r.notify("two", "parked")
    assert sent == [], "notify came back while the channel was still busy"
    r.webhook_url = ""  # removed a moment later: what was raised still goes where it was meant to
    gate.set()
    r.outbox.stop(5)
    assert sent == ["one", "two"], "sent once each, in order, and before the shutdown"


def test_a_position_is_stamped_when_read_and_garage_arrival_comes_first():
    sql, order, now = [], [], [T]

    def slow_events(car):
        order.append("events")
        now[0] += timedelta(minutes=3)
        raise RuntimeError("database away")

    r = rec.Recorder(fetch_live=lambda: CAR, connect=lambda: Conn(sql), webhook_url="")
    r.clock = lambda: now[0]
    r.watcher = type("W", (), {"events": staticmethod(slow_events)})
    r.on_fix = lambda car: order.append("garage")
    r.on_record = lambda car: order.append("record")
    r.on_snapshot = lambda car: order.append("chores")
    assert r.tick(), "the events failing does not lose the position"
    assert sql[-1][1][1] == T, "stamped when read, not after the work"
    assert order == ["garage", "events", "record", "chores"]


def test_one_failing_step_does_not_skip_the_rest():
    done = []

    def boom():
        raise RuntimeError("no")

    workers.steps(workers.LOG, ("a", boom), ("b", done.append, "b"))
    assert done == ["b"]


def test_work_slower_than_the_ticks_does_not_pile_up():
    began, gate, ran = threading.Event(), threading.Event(), []

    def job(n):
        began.set()
        gate.wait(5)
        ran.append(n)

    lane = workers.Lane("chores")
    lane.start()
    lane.submit(job, 1, key="V1")
    assert began.wait(5)
    for n in (2, 3, 4):
        lane.submit(job, n, key="V1")
    lane.submit(job, 9, key="V2")
    gate.set()
    lane.stop(5)
    assert ran == [1, 4, 9], "the newest of those waiting, and each car its own"


def test_a_lane_not_running_does_the_job_at_once():
    ran = []
    workers.Lane("x").submit(ran.append, 1, key="a")
    assert ran == [1]


def test_every_connector_car_gets_its_own_positions_and_record():
    sql, recorded = [], []
    cars = {
        "V1": dict(CAR, status="Idle"),
        "V2": dict(CAR, vin="V2", name="Bravo", status="Driving"),
    }
    r = rec.Recorder(fetch_live=lambda vin="V1": cars[vin], connect=lambda: Conn(sql), webhook_url="", interval_s=60, driving_interval_s=10)
    r.other_vins = lambda first: [v for v in cars if v != first]
    r.on_record = lambda car: recorded.append(car["vin"])
    r.tick()
    r.tick()
    assert [p[0] for _q, p in sql] == ["V1", "V2"], "each once: neither is compared with the other's fix"
    assert recorded == ["V1", "V2", "V1", "V2"]
    assert r.pace() == 10, "the second car is on the road"
    cars["V2"] = dict(cars["V2"], status="Idle")
    r.tick()
    assert r.pace() == 60


def test_the_garage_hears_of_every_connector_car():
    heard = []
    cars = {"V1": dict(CAR, status="Idle"), "V2": dict(CAR, vin="V2", name="Bravo")}
    r = rec.Recorder(fetch_live=lambda vin="V1": cars[vin], connect=lambda: Conn([]), webhook_url="")
    r.other_vins = lambda first: [v for v in cars if v != first]
    r.on_fix = lambda car: heard.append(car["vin"])
    r.tick()
    assert heard == ["V1", "V2"], "the opener's car can be the second one"


def test_a_channel_that_stops_taking_alerts_is_told_on_the_others_once(monkeypatch):
    sent, up = [], [False]
    monkeypatch.setattr(rec, "send_discord", lambda url, text: sent.append(text) or True)
    monkeypatch.setattr(rec, "send_webhook", lambda url, token, text, kind="other", fields=None: up[0])
    r = rec.Recorder(fetch_live=lambda: CAR, connect=None, webhook_url="https://example.invalid/hook")
    r.hook = ("https://example.invalid/alert", None)
    r.routes = {"driving": {"webhook"}}
    r.notify("one", "driving")
    assert sent == [] and r.failing() == set(), "once can be a blip"
    for text in ("two", "three", "four"):
        r.notify(text, "driving")
    assert sent == ["Alerts are not getting through on Webhook. Check it in Settings › Alerts."] and r.failing() == {"webhook"}
    up[0] = True
    r.notify("five", "driving")
    assert sent[1:] == ["Alerts are getting through on Webhook again."] and r.failing() == set()


def test_with_every_channel_dead_nothing_goes_round_in_circles(monkeypatch):
    tried = []
    monkeypatch.setattr(rec, "send_discord", lambda url, text: tried.append(text) or False)
    monkeypatch.setattr(rec, "send_webhook", lambda url, token, text, kind="other", fields=None: tried.append(text) or False)
    r = rec.Recorder(fetch_live=lambda: CAR, connect=None, webhook_url="https://example.invalid/hook")
    r.hook = ("https://example.invalid/alert", None)
    for _ in range(5):
        r.notify("x", "driving")
    assert r.failing() == {"discord", "webhook"} and len(tried) <= 12


def test_a_dead_database_is_named_and_the_connector_is_not_blamed():
    sent, now, up = [], [T], [False]

    def fetch():
        if not up[0]:
            raise RuntimeError("pool timeout")
        return {"vin": "V1", "live": False}

    r = rec.Recorder(fetch_live=fetch, connect=None, webhook_url="")
    r.clock = lambda: now[0]
    r.answered_at = T
    r.database_ok = lambda: up[0]
    r.notify = lambda text, *kind: sent.append(text)
    for _ in range(15):
        now[0] += timedelta(minutes=1)
        try:
            r.tick()
        except RuntimeError:
            pass
    assert sent == ["Car Command has not reached its database for 10 minutes, so nothing is being recorded."]
    up[0] = True
    r.tick()
    assert sent[1:] == ["Car Command's database is back."]


def test_health_says_when_the_database_or_the_recorder_is_not_going(monkeypatch):
    import app

    monkeypatch.setattr(app, "database_answers", lambda: True)
    monkeypatch.setattr(app.recorder, "ticked", None)
    assert app.health() == {"ok": True}
    monkeypatch.setattr(app.recorder, "ticked", rec.time.monotonic() - 3600)
    assert app.health().status_code == 503, "the recorder stopped going round"
    monkeypatch.setattr(app.recorder, "ticked", rec.time.monotonic())
    monkeypatch.setattr(app, "database_answers", lambda: False)
    r = app.health()
    assert r.status_code == 503 and b'"database":false' in r.body


def test_the_connector_is_asked_once_a_moment_and_afresh_when_it_matters(monkeypatch):
    import app

    asked = []

    class Answer:
        def raise_for_status(self):
            pass

        def json(self):
            return {"V1": {"n": {"val": len(asked)}}}

    monkeypatch.setattr(app, "_cache", {})
    monkeypatch.setattr(app.httpx, "get", lambda url, **kw: asked.append(url) or Answer())
    first = app.garage()
    assert app.garage() == first and len(asked) == 1
    app.forget_garage()
    assert app.garage() != first and len(asked) == 2
    monkeypatch.setattr(app, "live_vehicle", lambda vin=None: app.garage())
    app.recorder_read()
    assert len(asked) == 3, "the recorder's read is never a kept one"


def test_places_are_read_once_until_one_is_edited(monkeypatch):
    import app

    reads = []

    class Rows(Conn):
        def execute(self, q, params=None):
            reads.append(q)
            return type("R", (), {"fetchall": lambda s: [{"id": 1, "name": "Springfield"}]})()

    monkeypatch.setattr(app, "_cache", {})
    monkeypatch.setattr(app, "db", lambda *a, **k: Rows([]))
    app.place_rows()[0]["name"] = "changed by a caller"
    assert app.place_rows()[0]["name"] == "Springfield" and len(reads) == 1
    app.forget_places()
    app.place_rows()
    assert len(reads) == 2


THREADED = ("service_files_add", "password_change", "source_add", "tesla_callback", "source_test", "source_move", "ha_callback", "ha_door", "ha_forget", "admin_source_test")


def test_form_routes_that_query_the_database_run_off_the_event_loop():
    import inspect

    import app

    for name in ("charge_by_hand", "drive_by_hand", "software_add", "tread_add", "settings_save", "car_rename", "source_remove", "channel_add", "channel_remove", *THREADED):
        assert not inspect.iscoroutinefunction(getattr(app, name)), name
