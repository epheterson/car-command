"""Whether the services the site leans on still answer: Home Assistant, the driveway camera, maps,
the Tesla signing proxy, the Powerwall relay.

Each fails quietly where it is used (a door that is never read, a camera never asked, a command
that cannot be signed), so a moved address or a stopped container went unseen for a day. A worker
asks each one a minute apart; one that has not answered for DOWN_AFTER is said once, as an alert of
kind `service`, and said again when it is back. Nothing here runs on a page load.
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Callable
from urllib.parse import urlsplit

LOG = logging.getLogger("carcommand.links")
DOWN_AFTER = 600.0  # seconds without an answer before it is said: a restart or a deploy is not an outage
INTERVAL_S = 60


class Links:
    """When each service last answered, and which have been said to be down. Pure: the clock is passed in."""

    def __init__(self, started: float) -> None:
        self.started = started
        self.answered: dict[str, float] = {}
        self.told: set[str] = set()

    def seen(self, name: str, ok: bool, now: float) -> str | None:
        """What to say about `name` after one try, if anything."""
        if ok:
            self.answered[name] = now
            if name in self.told:
                self.told.discard(name)
                return f"{name[0].upper()}{name[1:]} is answering again."
            return None
        if name not in self.told and now - self.answered.get(name, self.started) >= DOWN_AFTER:
            self.told.add(name)
            return f"Car Command has not reached {name} for {int(DOWN_AFTER // 60)} minutes."
        return None


def answers_http(url: str, path: str = "", get=None) -> bool:
    """A GET that gets any answer below 500: the service is there."""
    import httpx

    try:
        return (get or httpx.get)(f"{url.rstrip('/')}{path}", timeout=5).status_code < 500
    except Exception:  # noqa: BLE001 - refused, timed out, unresolvable: not there
        return False


def answers_tcp(url: str, connect=None) -> bool:
    """The port takes a connection: for a service whose answer needs a client certificate."""
    parts = urlsplit(url if "//" in url else f"//{url}")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        (connect or socket.create_connection)((parts.hostname, port), timeout=5).close()
        return True
    except Exception:  # noqa: BLE001
        return False


class LinksWorker(threading.Thread):
    """Asks every configured service once a minute. `probes()` gives {name: () -> bool}, asked afresh
    each round, so a service set up or removed in Settings is picked up without a restart."""

    def __init__(self, probes: Callable[[], dict[str, Callable[[], bool]]], notify: Callable[[str, str], None], clock=time.monotonic, interval_s: int = INTERVAL_S) -> None:
        super().__init__(daemon=True, name="links")
        self.probes, self.notify, self.clock, self.interval_s = probes, notify, clock, interval_s
        self.links = Links(clock())
        self.stop = threading.Event()

    def round(self) -> list[str]:
        said = []
        for name, probe in self.probes().items():
            try:
                ok = bool(probe())
            except Exception:  # noqa: BLE001 - a probe that raises is a service that did not answer
                ok = False
            if text := self.links.seen(name, ok, self.clock()):
                self.notify(text, "service")
                said.append(text)
        return said

    def run(self) -> None:
        while not self.stop.wait(self.interval_s):
            try:
                self.round()
            except Exception as err:  # noqa: BLE001
                LOG.warning("service check failed: %s", err)
