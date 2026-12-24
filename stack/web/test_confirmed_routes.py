"""What needs the owner and a fresh confirmation: alert channels, the Home Assistant link, the garage set to close,
place sharing, removing a car source, allowing an app. The pages ask before they post; the server refuses regardless."""

from pathlib import Path

import pytest

from test_alertchans import DISCORD, chans  # noqa: F401 - fixture
from test_empty import bare, client  # noqa: F401 - fixtures
from test_ha_routes import ha, start  # noqa: F401 - fixture
from test_settings_routes import form

HERE = Path(__file__).parent


@pytest.mark.parametrize(
    "path, fields",
    [
        ("/settings/alerts/channel/discord/add", DISCORD),
        ("/settings/alerts/channel/discord/remove", {}),
        ("/settings/alerts/ha/start", {"url": "ha.springfield.test:8123"}),
        ("/settings/alerts/ha/close", {"mode": "close"}),
        ("/settings/sources/1/remove", {}),
        ("/settings/tokens/abc/place", {"share_place": "on"}),
    ],
)
def test_without_a_confirmation_nothing_is_done_and_the_page_asks(bare, client, monkeypatch, path, fields):  # noqa: F811
    wrote = []
    monkeypatch.setattr(bare, "may_change_confirming", lambda request: False)
    monkeypatch.setattr(bare, "state_set", lambda key, value: wrote.append(key))
    monkeypatch.setattr(bare.alertchans, "save", lambda *a: wrote.append("save"))
    monkeypatch.setattr(bare.alertchans, "forget", lambda *a: wrote.append("forget"))
    monkeypatch.setattr(bare.sources, "remove", lambda *a: wrote.append("remove"))
    monkeypatch.setattr(bare.garagedoor, "configured", lambda: True)
    r = client.post(path, data=form(bare, fields))
    assert r.status_code == 409 and "data-cf-row" in r.text and wrote == []


def test_the_forms_ask_before_they_post():
    pages = {
        "settings_alerts.html": ('data-chan-add="{{ k }}" data-power="always"', '/remove" data-power="always" hidden', 'ha/close" data-power="close"'),
        "settings_data.html": ('ha/start" data-power="always"',),
        "settings_cars.html": ('/remove" data-power="always" hidden',),
        "settings_access.html": ('/place" data-power="share"',),
    }
    for page, marks in pages.items():
        text = (HERE / "templates" / page).read_text()
        for mark in marks:
            assert mark in text, (page, mark)
    js = (HERE / "static" / "confirm.js").read_text()
    assert "share: (f)" in js and "close: (f)" in js


def test_a_removed_channel_hears_of_it_before_it_goes(bare, chans, client, monkeypatch):  # noqa: F811
    sent = []
    monkeypatch.setattr(bare.recorder, "send", lambda channel, text, kind, conf=None, fields=None: sent.append((channel, text)) or True)
    bare.recorder.stored = {"discord": {"url": "https://discord.example/hook"}, "telegram": {"token": "t", "chat_id": "1"}}
    monkeypatch.setattr(bare.recorder, "routes", {"access": set(), "login": set()})  # no switch holds this one back
    r = client.post("/settings/alerts/channel/discord/remove", data=form(bare, {}))
    assert r.status_code == 303
    assert [c for c, _t in sent] == ["discord", "telegram"], "the one being removed, and the rest"
    assert all("The discord alert channel was removed." in text for _c, text in sent)


def test_linking_again_keeps_the_chosen_door_and_only_its_starter_can_finish(bare, ha, client, monkeypatch):  # noqa: F811
    import json

    store, _posted = ha
    store.state[bare.garagedoor.STATE_KEY] = json.dumps({"url": "http://ha.springfield.test:8123", "entity": "cover.chosen"})
    state, real = start(bare, client), bare.ha_starter
    monkeypatch.setattr(bare, "ha_starter", lambda request: "somebody-else")
    assert "ha_error" in client.get(f"/settings/alerts/ha/callback?code=c1&state={state}").headers["location"]
    monkeypatch.setattr(bare, "ha_starter", real)
    state = start(bare, client)
    assert "saved=" in client.get(f"/settings/alerts/ha/callback?code=c1&state={state}").headers["location"]
    assert json.loads(store.state[bare.garagedoor.STATE_KEY])["entity"] == "cover.chosen"


def test_strangers_failed_sign_ins_do_not_hold_back_a_known_browsers_step_up(bare, client, monkeypatch):  # noqa: F811
    import auth

    monkeypatch.setattr(bare, "FAILURES", auth.Failures())
    monkeypatch.setitem(bare.AUTH, "pin", auth.hash_password("246810", n=2**10))
    monkeypatch.setattr(bare, "step_who", lambda request: "me")
    for n in range(500):
        bare.FAILURES.record(f"stranger-{n}", bare.time.time())
    monkeypatch.setattr(bare, "known_device", lambda request: False)
    assert client.post("/commands/step-up", data=form(bare, {"password": "246810"})).status_code == 429
    monkeypatch.setattr(bare, "known_device", lambda request: True)
    assert client.post("/commands/step-up", data=form(bare, {"password": "246810"})).status_code == 200
