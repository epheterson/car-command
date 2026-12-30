"""The routes for importing history in Settings › Cars and sources › Add a source (see importjob.py).

Every write answers with a redirect back to the section, which shows the job's state; the
upload and the status poll answer in JSON. The page itself is rendered by settings_render."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

BACK = "/settings/cars#import"


def row_id(kind: str, vin: str | None) -> str:
    """A connected source's row on the page, which its check is shown under (settings_cars.html makes the same)."""
    return f"check-{kind}" + (f"-{vin[-6:]}" if kind == "teslafi" and vin else "")


def cars_of(url: str, tm_connect) -> tuple[list[dict], str | None]:
    """A TeslaMate database's cars (with their ids, which the import reads by), or the reason it cannot be read."""
    from sources import scrub
    from teslamate_live import list_cars

    url = (url or "").strip()
    if not url.startswith(("postgresql://", "postgres://")):
        return [], "A TeslaMate database address starts with postgresql://"
    try:
        with tm_connect(url) as tm:
            return list_cars(tm), None
    except Exception as err:  # noqa: BLE001 - say what failed, never the password
        first = str(err).strip().splitlines()[0] if str(err).strip() else type(err).__name__
        return [], scrub(f"Could not read that database: {first}", url)[:200]


def tessie_cars_of(token: str) -> tuple[list[dict], str | None]:
    """The cars on a Tessie token, or the reason it cannot be used (never the token itself)."""
    import tessie_import as ti

    token = (token or "").strip()
    if not token:
        return [], "A Tessie token is needed. Make one at dash.tessie.com/settings/api."
    try:
        return ti.vehicles(ti.http_fetcher(token, tries=2)), None
    except ti.TessieError as err:
        return [], str(err)


def build(store, to_site, tm_connect, connected, tessie_cars=tessie_cars_of) -> APIRouter:
    """`connected(kind, vin)` is the address or token a source is followed with, or None, and its car's name."""
    r = APIRouter()

    def back(request: Request, row: str | None = None):
        return to_site(request, f"/settings/cars#{row}" if row else BACK)

    def asked_from(form) -> tuple[str | None, str | None]:
        """The row a form was sent from, and the same only when a job is held for it (what a redirect may carry)."""
        row = form.get("row") or None
        return row, row if row in store.view()["rows"] else None

    @r.post("/settings/import/upload")
    async def upload(request: Request, name: str = ""):
        """One file as the raw body, written to disk as it arrives (the page sends it with fetch, so there is no multipart to buffer)."""
        length = request.headers.get("content-length")
        up, why = store.begin(name, int(length) if (length or "").isdigit() else None)
        if up is None:
            return JSONResponse({"ok": False, "error": why}, status_code=413 if "limit" in why else 400)
        try:
            async for chunk in request.stream():
                why = await asyncio.to_thread(up.write, chunk)
                if why:
                    break
            if not why:
                why = await asyncio.to_thread(up.finish)
            else:
                up.abort()
        except BaseException:
            up.abort()
            raise
        if why:
            return JSONResponse({"ok": False, "error": why}, status_code=413 if "limit" in why else 400)
        return {"ok": True, "name": up.name}

    @r.post("/settings/import/start")
    async def start(request: Request):
        form = await request.form()
        why = await asyncio.to_thread(store.start_teslafi, bool(form.get("check")))
        if why:
            store.say("err", why)
        return back(request)

    @r.post("/settings/import/remove")
    async def remove(request: Request):
        form = await request.form()
        store.unstage(form.get("name") or None)
        return back(request)

    @r.post("/settings/import/teslamate")
    async def teslamate(request: Request):
        form = await request.form()
        url = (form.get("url") or "").strip()
        if not url:
            store.say("err", "A TeslaMate database address is needed.")
            return back(request)
        cars, why = await asyncio.to_thread(cars_of, url, tm_connect)
        why = why or await asyncio.to_thread(store.start_cars, "teslamate", url, cars, bool(form.get("check")))
        if why:
            store.say("err", why)
            store.typed = url
        return back(request)

    @r.post("/settings/import/connected")
    async def check_connected(request: Request):
        """Check a source that is followed already: its address or token is known, so nothing is asked for."""
        form = await request.form()
        kind, vin = form.get("kind"), form.get("vin")
        secret, name = await asyncio.to_thread(connected, kind, vin)
        row = row_id("teslamate" if kind == "teslamate" else "teslafi", vin)
        if not secret:
            store.say("err", "That source is not connected any more.")
            return back(request)
        cars, why = await asyncio.to_thread(cars_of, secret, tm_connect) if kind == "teslamate" else ([{"vin": vin, "name": name}], None)
        why = why or await asyncio.to_thread(store.start_cars, "teslamate" if kind == "teslamate" else "teslafi-feed", secret, cars, True, row)
        if why:
            store.say("err", why, row)
        return back(request, row)

    @r.post("/settings/import/add")
    async def add(request: Request):
        form = await request.form()
        row, known = asked_from(form)
        why = await asyncio.to_thread(store.add_missing, [int(k[4:]) for k in form if k.startswith("add_") and k[4:].isdigit()], row)
        if why:
            store.say("err", why, known)
        return back(request, known)

    @r.post("/settings/import/tessie")
    async def tessie(request: Request):
        form = await request.form()
        cars, why = await asyncio.to_thread(tessie_cars, form.get("token") or "")
        why = why or await asyncio.to_thread(store.start_cars, "tessie", (form.get("token") or "").strip(), cars, bool(form.get("check")))
        if why:
            store.say("err", why)
        return back(request)

    @r.post("/settings/import/resume")
    async def resume(request: Request):
        form = await request.form()
        why = await asyncio.to_thread(store.resume, form.get("restart") == "1")
        if why:
            store.say("err", why)
        return back(request)

    @r.post("/settings/import/dismiss")
    async def dismiss(request: Request):
        row, known = asked_from(await request.form())
        await asyncio.to_thread(store.dismiss, row)
        return back(request, known)

    @r.post("/settings/import/undo")
    async def undo(request: Request):
        row, known = asked_from(await request.form())
        why = await asyncio.to_thread(store.undo, row)
        if why:
            store.say("err", why, known)
        return back(request, known)

    @r.get("/settings/import/status")
    async def status():
        return JSONResponse(store.view(), headers={"Cache-Control": "no-store"})

    return r
