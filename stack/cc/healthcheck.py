#!/usr/bin/env python3
"""Container healthcheck: CarConnectivity answers and its database plugin is alive and healthy.

The REST plugin's own /healthcheck answers 200 whatever the plugins are doing, and the database
plugin's thread once died for two days behind it (supervise.py). So this reads the plugin's
health from the REST tree: unhealthy when the plugin says so, or when it last said anything
more than BEAT_STALE_S ago."""

import base64
import json
import os
import sys
import time
import urllib.request
from datetime import datetime

BEAT_STALE_S = 120  # supervise.BEAT_STALE_S: the plugin sets its health every 10 s


def healthy(tree: dict, now: float) -> bool:
    beat = tree.get("healthy") or {}
    try:
        return beat.get("val") is True and now - datetime.fromisoformat(beat["upd"]).timestamp() <= BEAT_STALE_S
    except (KeyError, TypeError, ValueError):
        return False


def main() -> int:
    user, password = os.environ.get("REST_USER", ""), os.environ.get("REST_PASSWORD", "")
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    req = urllib.request.Request("http://127.0.0.1:40000/plugins/database", headers={"Authorization": f"Basic {token}"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 0 if resp.status == 200 and healthy(json.loads(resp.read()), time.time()) else 1
    except Exception:  # noqa: BLE001 - any failure is unhealthy
        return 1


if __name__ == "__main__":
    sys.exit(main())
