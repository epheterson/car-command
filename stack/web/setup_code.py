"""Print the setup code, while no password is set.

The code is what the first password needs, except in the first hour from the machine itself or a device on the home
network. It also gates turning sign-in on from Settings and pinning Cloudflare Access. It is derived from the
site's signing key, so it is the same after a restart; once a password is set there is nothing for it to open, and
this prints a line saying so. Run as `make setup-code`."""

import os
import sys
import time

import psycopg

import auth


def code(conn) -> str | None:
    """The code; None once a password is set; "" while the site has not made its key."""
    if os.environ.get("CC_PASSWORD") or auth.store_get(conn, "password"):
        return None
    secret = os.environ.get("CC_SECRET") or auth.store_get(conn, "secret")
    return auth.setup_code(secret) if secret else ""


def main(connect=psycopg.connect, clock=time.monotonic, sleep=time.sleep, limit_s: float = 120) -> int:
    """Asked right after the first start, it waits for the site to have made its key."""
    t0 = clock()
    while True:
        try:
            with connect(os.environ["DATABASE_URL"], connect_timeout=5) as conn:
                found = code(conn)
        except psycopg.Error:
            found = ""  # the database is still starting
        if found != "":
            print(found or "no setup code: a password is already set")
            return 0
        if clock() - t0 >= limit_s:
            print("The site has not started yet. Its log says why: docker logs carcommand", file=sys.stderr)
            return 1
        sleep(1)


if __name__ == "__main__":
    sys.exit(main())
