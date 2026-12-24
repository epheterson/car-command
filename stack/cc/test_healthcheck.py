"""The container is healthy only while the database plugin is alive and says it is healthy."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from healthcheck import healthy  # noqa: E402

NOW = 1794291813.0  # 2026-11-10 06:23:33 UTC
UPD = "2026-11-10T06:23:33+00:00"


def test_a_plugin_checking_in_and_healthy_is_healthy():
    assert healthy({"healthy": {"val": True, "upd": UPD}}, NOW + 30)


def test_a_plugin_that_stopped_checking_in_is_not():
    assert not healthy({"healthy": {"val": True, "upd": UPD}}, NOW + 200), "its thread died: the tree keeps its last word"


def test_a_plugin_that_says_unhealthy_or_says_nothing_is_not():
    assert not healthy({"healthy": {"val": False, "upd": UPD}}, NOW)
    assert not healthy({}, NOW) and not healthy({"healthy": {"val": True, "upd": "garbage"}}, NOW)
