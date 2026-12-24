import links
from links import DOWN_AFTER, Links, LinksWorker, answers_http, answers_tcp


def test_a_service_is_said_down_once_after_ten_minutes_and_said_back_once():
    k = Links(started=0.0)
    assert k.seen("Home Assistant", True, 10.0) is None
    assert k.seen("Home Assistant", False, 20.0) is None
    assert k.seen("Home Assistant", False, 10.0 + DOWN_AFTER - 1) is None  # a restart is not an outage
    assert k.seen("Home Assistant", False, 10.0 + DOWN_AFTER) == "Car Command has not reached Home Assistant for 10 minutes."
    assert k.seen("Home Assistant", False, 10.0 + DOWN_AFTER * 3) is None  # said once
    assert k.seen("Home Assistant", True, 10.0 + DOWN_AFTER * 4) == "Home Assistant is answering again."
    assert k.seen("Home Assistant", True, 10.0 + DOWN_AFTER * 5) is None


def test_a_service_that_never_answered_is_timed_from_the_start():
    k = Links(started=100.0)
    assert k.seen("Maps", False, 100.0 + DOWN_AFTER - 1) is None
    assert k.seen("Maps", False, 100.0 + DOWN_AFTER) is not None


def test_each_service_is_kept_apart():
    k = Links(started=0.0)
    k.seen("Maps", True, 0.0)
    assert k.seen("Driveway camera", False, DOWN_AFTER) is not None
    assert k.seen("Maps", True, DOWN_AFTER) is None


def test_the_worker_says_what_changed_and_a_probe_that_raises_is_down():
    now = [0.0]
    sent = []

    def broken():
        raise RuntimeError("LinkError")

    w = LinksWorker(lambda: {"Home Assistant": broken, "Maps": lambda: True}, lambda text, kind: sent.append((kind, text)), clock=lambda: now[0])
    assert w.round() == []
    now[0] = DOWN_AFTER
    w.round()
    assert sent == [("service", "Car Command has not reached Home Assistant for 10 minutes.")]


class Answer:
    def __init__(self, code):
        self.status_code = code


def test_any_answer_below_500_is_there_and_a_refusal_is_not():
    def refused(url, timeout):
        raise OSError("refused")

    assert answers_http("http://maps:8002/", "/status", get=lambda url, timeout: Answer(404))
    assert not answers_http("http://maps:8002", get=lambda url, timeout: Answer(503))
    assert not answers_http("http://maps:8002", get=refused)
    asked = []
    answers_http("http://maps:8002/", "/status", get=lambda url, timeout: asked.append(url) or Answer(200))
    assert asked == ["http://maps:8002/status"]


def test_a_port_is_asked_at_its_host_with_the_scheme_default():
    asked = []

    class Conn:
        def close(self):
            pass

    assert answers_tcp("https://tesla-proxy:4443", connect=lambda addr, timeout: asked.append(addr) or Conn())
    assert answers_tcp("https://relay.example", connect=lambda addr, timeout: asked.append(addr) or Conn())
    assert asked == [("tesla-proxy", 4443), ("relay.example", 443)]

    def refused(addr, timeout):
        raise OSError("refused")

    assert not links.answers_tcp("http://relay:80", connect=refused)
