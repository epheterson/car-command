"""History import from the browser: TeslaFi exports uploaded to the site, or a TeslaMate database.

One job at a time, run on a thread of the web process and never on a request. The loaders are
the command-line ones (teslafi_load.parse/store, teslamate_load.write_car), so a file loads the
same either way and a second run replaces what the first wrote (the import id is the file's
hash, or `tm-<vin>` for TeslaMate) instead of doubling it.

State is one small JSON file beside the uploads, written on every change and read once at
start. A job found "running" at start was cut off by a restart: it is marked interrupted, and a
TeslaFi job can resume from the files still on disk. The TeslaMate address is held in memory
only, so that one is started again from the form.

Uploads stream to disk under CC_IMPORT_DIR (the data volume) in chunks, with a size cap; nothing
here holds a whole file in memory.
"""

from __future__ import annotations

import gzip
import io
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
import zlib
from datetime import datetime, timezone
from pathlib import Path

LOG = logging.getLogger("carcommand.importjob")

DEFAULT_DIR = "/data/imports"
MAX_FILE = int(float(os.environ.get("CC_IMPORT_MAX_MB", "1024")) * (1 << 20))  # per file, as uploaded
MAX_FILES = 8
MAX_STAGED = 4 * MAX_FILE
CHUNK = 1 << 20
NAME_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ \-]{0,118}\.(csv|csv\.gz|gz)", re.IGNORECASE)
# Columns a TeslaFi export always has; the first row of data must also carry a date we can read.
REQUIRED = ("Date", "battery_level")
STATES = ("running", "checked", "done", "failed", "interrupted")  # checked: compared, nothing written yet


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_name(raw: str | None) -> str | None:
    """The file name as kept: no path, no odd characters, a .csv, .csv.gz or .gz ending. None when it is not one."""
    name = os.path.basename((raw or "").replace("\\", "/")).strip()
    return name if NAME_OK.fullmatch(name) else None


def validate_teslafi(path: Path) -> tuple[bool, str]:
    """Is this a TeslaFi export? Reads the first 64 KB only (gunzipped, if it is gzip), so a
    wrong file is turned away before an import begins and a gzip bomb costs nothing."""
    try:
        with open(path, "rb") as fh:
            gz = fh.read(2) == b"\x1f\x8b"
        opener = gzip.open if gz else open
        with opener(path, "rb") as fh:
            head = fh.read(1 << 16)
    except (OSError, EOFError, gzip.BadGzipFile):
        return False, "Not a readable CSV or gzip file."
    text = head.decode("utf-8", errors="replace")
    if "\x00" in text:
        return False, "Not a text export."
    lines = text.splitlines()
    if len(lines) < 2:
        return False, "No data rows."
    import csv

    header = next(csv.reader([lines[0].lstrip("﻿")]), [])
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        return False, "Not a TeslaFi export: no " + ", ".join(missing) + " column."
    from teslafi_import import sample_from_row

    rows = csv.DictReader(io.StringIO("\n".join(lines[:60])))
    if not any(sample_from_row(r) is not None for r in rows):
        return False, "No row with a date this importer reads."
    return True, ""


class Upload:
    """One file being received: chunks in, a size cap, and a rename only once it is whole and valid."""

    def __init__(self, store: "Store", name: str, declared: int | None) -> None:
        self.store, self.name = store, name
        self.path = store.staged_dir / (name + ".part")
        self.size = 0
        self.fh = open(self.path, "wb")

    def write(self, chunk: bytes) -> str | None:
        """None while it fits; the reason once it does not (the caller aborts)."""
        self.size += len(chunk)
        if self.size > MAX_FILE:
            return f"Larger than the {MAX_FILE >> 20} MB limit per file."
        self.fh.write(chunk)
        return None

    def abort(self) -> None:
        self.fh.close()
        self.path.unlink(missing_ok=True)

    def finish(self) -> str | None:
        """None when kept; the reason when the file is turned away."""
        self.fh.close()
        if self.size == 0:
            self.path.unlink(missing_ok=True)
            return "The file is empty."
        ok, why = validate_teslafi(self.path)
        if not ok:
            self.path.unlink(missing_ok=True)
            return why
        return self.store.keep(self.name, self.path, self.size)


def active(job: dict | None) -> bool:
    return bool(job and job["state"] in ("running", "queued"))


class Store:
    """The staged files, the import section's job, a job for each connected source checked from its own row, and the
    thread that runs them: one at a time, the others queued in the order they were asked for.

    `loader(path, progress) -> dict` loads one TeslaFi file; `mate(url, car, progress)` loads one
    TeslaMate car and `tessie(token, car, progress)` one Tessie car; `missing(kind, source, car, progress, write)`
    compares any of them with what is held, or adds what is not (`write` is then called with the VIN and the import id of
    each stretch before it is written, so it can be undone after an error or a restart too), and `undo(vin, ids, back)` takes that out again or, with
    `back` false, lets go of what that needs; `after()` names the places at the end. All are injected, so
    the state machine is testable without a database."""

    def __init__(self, root: str | os.PathLike | None, loader=None, mate=None, after=None, threaded: bool = True, tessie=None, missing=None, undo=None) -> None:
        self.root = Path(root or os.environ.get("CC_IMPORT_DIR") or DEFAULT_DIR)
        self.staged_dir, self.job_dir = self.root / "staged", self.root / "job"
        self.loader, self.mate, self.tessie, self.missing, self.undoer, self.after, self.threaded = loader, mate, tessie, missing, undo, after, threaded
        self.lock = threading.RLock()
        self.secrets: dict[str, str] = {}  # job id -> its TeslaMate address or token, in memory only
        self.undoing: set[str] = set()  # job ids being taken out now
        self.queue: list[str] = []  # job ids waiting for the one that runs
        self.typed: str | None = None  # the address of a refused attempt, handed back to the form once, never saved
        self.saved_at = 0.0
        self.state: dict = {"staged": [], "job": None, "rows": {}, "notice": None}
        self.thread: threading.Thread | None = None

    # ---- the state file
    @property
    def file(self) -> Path:
        return self.root / "state.json"

    def recover(self) -> None:
        """At start: read the file; a job that was running was interrupted by the restart."""
        try:
            self.staged_dir.mkdir(parents=True, exist_ok=True)
            self.job_dir.mkdir(parents=True, exist_ok=True)
            for part in self.staged_dir.glob("*.part"):
                part.unlink(missing_ok=True)  # an upload the restart cut off
            self.state = {**self.state, **json.loads(self.file.read_text())}
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as err:
            LOG.warning("import state unreadable (%s); starting empty", type(err).__name__)
        cut = [j for j in self._jobs() if active(j)]
        for job in cut:
            job["step"] = "The site restarted while this was running." if job["state"] == "running" else "The site restarted before this began."
            job["state"], job["finished"] = "interrupted", now_iso()
            for it in job["items"]:
                if it["state"] == "running":
                    it["state"], it["detail"] = "pending", "Interrupted"
        if cut:
            self.save(force=True)
        # staged files that vanished from disk are not offered
        self.state["staged"] = [f for f in self.state.get("staged", []) if (self.staged_dir / f["name"]).is_file()]

    def save(self, force: bool = False) -> None:
        """Atomic, and at most once a second unless forced: progress ticks are cheap, state changes are not lost."""
        with self.lock:
            if not force and time.monotonic() - self.saved_at < 1.0:
                return
            self.saved_at = time.monotonic()
            try:
                self.root.mkdir(parents=True, exist_ok=True)
                tmp = self.file.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.state))
                os.replace(tmp, self.file)
            except OSError as err:
                LOG.warning("import state not saved: %s", type(err).__name__)

    def view(self) -> dict:
        """A copy for the page and the status endpoint."""
        with self.lock:
            return json.loads(json.dumps({**self.state, "max_mb": MAX_FILE >> 20, "busy": self.busy()}))

    def _jobs(self) -> list[dict]:
        return [j for j in (self.state.get("job"), *self.state["rows"].values()) if j]

    def busy(self) -> bool:
        """The import section's own job is running, waiting or being undone: its files and form are taken."""
        return self._taken(self.state.get("job"))

    def _taken(self, job: dict | None) -> bool:
        return active(job) or bool(job and job["id"] in self.undoing)

    def take_typed(self) -> str | None:
        """The address typed into a form that was refused, once: the form opens holding it."""
        with self.lock:
            typed, self.typed = self.typed, None
            return typed

    def say(self, kind: str, text: str, row: str | None = None) -> None:
        """A line for the page, under the connected source it is about (`row`) or in the import section."""
        with self.lock:
            self.state["notice"] = {"kind": kind, "text": text, "row": row}
            self.save(force=True)

    # ---- staging
    def begin(self, raw_name: str | None, declared: int | None) -> tuple[Upload | None, str | None]:
        name = clean_name(raw_name)
        with self.lock:
            if self.busy():
                return None, "An import is running; wait for it to finish."
            if name is None:
                return None, "A TeslaFi export is a .csv or .csv.gz file."
            if declared is not None and declared > MAX_FILE:
                return None, f"Larger than the {MAX_FILE >> 20} MB limit per file."
            others = [f for f in self.state["staged"] if f["name"] != name]
            if len(others) >= MAX_FILES:
                return None, f"At most {MAX_FILES} files at a time."
            if sum(f["size"] for f in others) + (declared or 0) > MAX_STAGED:
                return None, "Too much waiting to import; start these first."
            try:
                self.staged_dir.mkdir(parents=True, exist_ok=True)
                free = shutil.disk_usage(self.staged_dir).free
            except OSError as err:
                return None, f"No room to keep uploads here ({type(err).__name__})."
            if declared and declared * 2 > free:
                return None, "Not enough free disk space for this file."
            return Upload(self, name, declared), None

    def keep(self, name: str, part: Path, size: int) -> str | None:
        with self.lock:
            if self.busy():
                part.unlink(missing_ok=True)
                return "An import is running; wait for it to finish."
            os.replace(part, self.staged_dir / name)
            self.state["staged"] = [f for f in self.state["staged"] if f["name"] != name] + [{"name": name, "size": size}]
            self.state["notice"] = None
            self.save(force=True)
        return None

    def unstage(self, name: str | None = None) -> None:
        with self.lock:
            if self.busy():
                return
            gone = [f for f in self.state["staged"] if name is None or f["name"] == name]
            for f in gone:
                (self.staged_dir / f["name"]).unlink(missing_ok=True)
            self.state["staged"] = [f for f in self.state["staged"] if f not in gone]
            self.save(force=True)

    # ---- jobs
    def _new_job(self, kind: str, items: list[dict]) -> dict:
        return {
            "id": uuid.uuid4().hex[:12],
            "kind": kind,
            "state": "running",
            "started": now_iso(),
            "finished": None,
            "step": "Starting",
            "pct": 0,
            "items": items,
            "result": {"drives": 0, "new_drives": 0, "charges": 0, "days": 0, "positions": 0},
            "places": None,
            "error": None,
        }

    def _start(self, job: dict) -> None:
        """Run it, or queue it behind the one that runs. Called with the lock held."""
        idle = not any(j["state"] == "running" for j in self._jobs() if j is not job)
        job["state"] = "running" if idle else "queued"
        if not idle:
            self.queue.append(job["id"])
        self.save(force=True)
        if idle and self.threaded:
            self.thread = threading.Thread(target=self._run, args=(job["id"],), daemon=True, name="history-import")
            self.thread.start()
        elif idle:
            self._run(job["id"])

    def _next(self) -> str | None:
        """The job that has waited longest, now running; None when nothing waits or another already took its turn."""
        with self.lock:
            if any(j["state"] == "running" for j in self._jobs()):
                return None
            while self.queue:
                job = self._job(self.queue.pop(0))
                if job and job["state"] == "queued":
                    job["state"], job["started"] = "running", now_iso()
                    self.save(force=True)
                    return job["id"]
        return None

    def _clear_job_files(self) -> None:
        shutil.rmtree(self.job_dir, ignore_errors=True)
        self.job_dir.mkdir(parents=True, exist_ok=True)

    def start_teslafi(self, check: bool = False) -> str | None:
        """Turn the staged files into the job and run it: imported, or with `check` only compared with what is held. The reason when it cannot."""
        with self.lock:
            if self.busy():
                return "An import is already running."
            staged = list(self.state["staged"])
            if not staged:
                return "Upload a TeslaFi export first."
            self._clear_job_files()
            items = []
            for f in staged:
                os.replace(self.staged_dir / f["name"], self.job_dir / f["name"])
                items.append({"name": f["name"], "size": f["size"], "state": "pending", "detail": "", "pct": 0})
            self.state["staged"] = []
            self._replace({**self._new_job("teslafi", items), "mode": "check" if check else "import"}, None, None)
        return None

    def resume(self, restart: bool = False) -> str | None:
        """An interrupted (or failed) TeslaFi job again, from the files still on disk: the unfinished ones, or all of them."""
        with self.lock:
            job = self.state.get("job")
            if self.busy():
                return "An import is already running."
            if not job or job["kind"] != "teslafi" or job["state"] == "done":
                return "Nothing to resume."
            for it in job["items"]:
                if not (self.job_dir / it["name"]).is_file():
                    it["state"], it["detail"] = "skipped", "The uploaded file is gone; upload it again."
                elif restart or it["state"] != "done":
                    it["state"], it["detail"], it["pct"] = "pending", "", 0
            if restart and job.get("mode") != "add":  # what was added before still is
                job["result"] = {"drives": 0, "new_drives": 0, "charges": 0, "days": 0, "positions": 0}
            job.update(finished=None, error=None, step="Starting", places=None, undone=None)
            self._start(job)
        return None

    def start_cars(self, kind: str, secret: str, cars: list[dict], check: bool = False, row: str | None = None) -> str | None:
        """One item per car a TeslaMate database, a Tessie token or a followed TeslaFi token holds: imported, or with `check`
        only compared. The address or token stays in memory for the job and is never written to the state file.
        `row` is the connected source it was asked from: its job is kept and shown there, beside the others'."""
        with self.lock:
            if row and self._taken(self.state["rows"].get(row)):
                return None  # asked twice: the first is on its way
            if not row and self.busy():
                return "An import is already running."
            if not cars:
                return "That database has no cars." if kind == "teslamate" else "That token has no cars."
            if not row:
                self._clear_job_files()
            items = [{"name": c.get("name") or c["vin"][-6:], "vin": c["vin"], "size": 0, "state": "pending", "detail": "", "pct": 0, "car": c} for c in cars]
            self._replace({**self._new_job(kind, items), "mode": "check" if check else "import"}, row, secret)
        return None

    def _replace(self, job: dict, row: str | None, secret: str | None) -> None:
        """This job in place of the section's, or of the row's, and started. Called with the lock held."""
        self._let_go(self.state["rows"].get(row) if row else self.state.get("job"))
        if secret:
            self.secrets[job["id"]] = secret
        if row:
            self.state["rows"][row] = job
        else:
            self.state["job"] = job
        self.state["notice"] = None
        self._start(job)

    def add_missing(self, picked: list[int], row: str | None = None) -> str | None:
        """After a check: read these of its cars or files again, and write what is still missing."""
        with self.lock:
            job = self.state["rows"].get(row) if row else self.state.get("job")
            if self._taken(job):
                return "An import is already running."
            if not job or job["state"] != "checked":
                return "Check for missing history first."
            secret = self.secrets.get(job["id"])
            if not secret and job["kind"] != "teslafi":  # an export is still on disk
                return "The site restarted since that check. Check again, then add."
            items = [i for k, i in enumerate(job["items"]) if k in picked and i.get("found")]
            if not items:
                return "Tick something to add."
            items = [{**{k: v for k, v in i.items() if k != "found"}, "state": "pending", "detail": "", "pct": 0} for i in items]
            self._replace({**self._new_job(job["kind"], items), "mode": "add"}, row, secret)
        return None

    def _let_go(self, job: dict | None) -> None:
        """A job whose result is closed or replaced: its token goes, and what it added stays for good."""
        if not job:
            return
        self.secrets.pop(job["id"], None)
        for it in job["items"]:
            if it.get("undo") and self.undoer:
                try:
                    self.undoer(it["vin"], it["undo"], False)
                except Exception as err:  # noqa: BLE001 - only the way back is kept too long
                    LOG.warning("import: undo not cleared (%s)", type(err).__name__)

    def undo(self, row: str | None = None) -> str | None:
        """Take out what an Add missing wrote, as long as its result is open."""
        with self.lock:
            job = self.state["rows"].get(row) if row else self.state.get("job")
            if not job or self._taken(job) or not any(i.get("undo") for i in job["items"]):
                return "There is nothing to undo."
            self.undoing.add(job["id"])
        # not under the lock: it waits for the car's history, which an Add for the same car may hold while it notes an id
        gone = {"drives": 0, "charges": 0, "stay": 0}
        try:
            for it in job["items"]:
                if not it.get("undo"):
                    continue
                got = self.undoer(it["vin"], it["undo"], True)
                with self.lock:
                    it.pop("undo")
                    it["undone"] = not got["stay"]
                gone = {k: gone[k] + got[k] for k in gone}
            with self.lock:
                job["undone"], self.state["notice"] = gone, None
        except Exception as err:  # noqa: BLE001 - what was not taken out can be tried again
            LOG.warning("import: undo failed (%s)", type(err).__name__)
            return "Not all of it was undone. Try again."
        finally:
            with self.lock:
                self.undoing.discard(job["id"])
                self.save(force=True)
        return None

    def _note(self, it: dict, vin: str, iid: str) -> None:
        """On disk before the stretch is written: a restart in between leaves an id that undoes nothing."""
        with self.lock:
            it["vin"] = vin
            if iid not in it.setdefault("undo", []):
                it["undo"].append(iid)
            self.save(force=True)

    def dismiss(self, row: str | None = None) -> None:
        """Clear a job that ended, or one still waiting its turn."""
        with self.lock:
            job = self.state["rows"].get(row) if row else self.state.get("job")
            if job and (job["state"] == "running" or job["id"] in self.undoing):
                return
            self._let_go(job)
            self.state["notice"] = None
            if row:
                self.state["rows"].pop(row, None)
            else:
                self.state["job"] = None
                self._clear_job_files()
            self.save(force=True)

    # ---- running
    def _job(self, jid: str) -> dict | None:
        return next((j for j in self._jobs() if j["id"] == jid), None)

    def _progress(self, jid: str, item: dict, step: str, pct: float, n_done: int, n_total: int) -> None:
        with self.lock:
            job = self._job(jid)
            if not job:
                return
            item["pct"] = int(pct)
            job["step"] = step
            job["pct"] = int((n_done + pct / 100) * 100 / max(n_total, 1))
            self.save()

    def _add(self, job: dict, got: dict) -> None:
        for k in ("drives", "new_drives", "charges", "days", "positions"):
            # a loader that cannot tell new from replaced (TeslaMate's) counts every drive as new
            job["result"][k] = job["result"].get(k, 0) + int((got.get(k, got.get("drives")) if k == "new_drives" else got.get(k)) or 0)

    def _finish(self, jid: str, error: str | None = None) -> None:
        with self.lock:
            job = self._job(jid)
            if not job:
                return
            loaded, check = any(i["state"] == "done" for i in job["items"]), job.get("mode") == "check"
            job["error"] = error
            job["state"] = ("checked" if check else "done") if loaded and not error else "failed"
            if job["state"] == "failed" and not error:
                why = [i["detail"] for i in job["items"] if i["state"] == "skipped" and i.get("detail")]
                nothing = "Nothing was compared" if check else "Nothing was imported"
                if job["result"]["drives"] or job["result"]["charges"]:
                    nothing = "It stopped part way"
                job["error"] = f"{nothing}: {why[0]}" if len(why) == 1 else f"{nothing}; each {'file' if job['kind'] == 'teslafi' else 'car'} says why."
            job["pct"] = 100 if job["state"] in ("done", "checked") else job["pct"]
            job["step"] = "Done" if job["state"] in ("done", "checked") else "Stopped"
            job["finished"] = now_iso()
            if (self.state.get("job") or {}).get("id") == jid:
                self.state["notice"] = None  # "already running" was true only until now
            if job["state"] != "checked":  # adding what a check found reads the source again
                self.secrets.pop(jid, None)
            self.save(force=True)

    def _name_places(self, jid: str) -> None:
        if not self.after:
            return
        with self.lock:
            job = self._job(jid)
            if job:
                job["step"] = "Naming places"
                self.save(force=True)
        try:
            n = self.after()
        except Exception as err:  # noqa: BLE001 - the history is in; places can be named from the Places page
            LOG.warning("import: naming places failed (%s)", type(err).__name__)
            return
        with self.lock:
            job = self._job(jid)
            if job:
                job["places"] = n
                self.save(force=True)

    def _read(self, job: dict, it: dict, progress) -> dict:
        """One file or car, by what the job is for."""
        source = self.job_dir / it["name"] if job["kind"] == "teslafi" else self.secrets.get(job["id"])
        if job.get("mode") in ("check", "add"):
            return self.missing(job["kind"], source, it.get("car") or {}, progress, (lambda vin, iid: self._note(it, vin, iid)) if job["mode"] == "add" else None)
        if job["kind"] == "teslafi":
            return self.loader(source, progress)
        return (self.tessie if job["kind"] == "tessie" else self.mate)(source, it["car"], progress)

    def _run(self, jid: str | None) -> None:
        """This job, then every one that waits."""
        while jid:
            self._run_one(jid)
            jid = self._next()

    def _run_one(self, jid: str) -> None:
        """The job's files or cars, one after the other."""
        try:
            job = self._job(jid)
            check = job.get("mode") == "check"
            n_total = len(job["items"])
            for it in [i for i in job["items"] if i["state"] == "pending"]:
                n_done = sum(1 for i in job["items"] if i["state"] in ("done", "skipped"))
                with self.lock:
                    it["state"], it["detail"] = "running", ""
                    job["step"] = f"Reading {it['name']}"
                    self.save(force=True)
                try:
                    got = self._read(job, it, lambda pct, step=None, it=it, nd=n_done: self._progress(jid, it, step or f"Reading {it['name']}", pct, nd, n_total))
                except Skip as why:
                    with self.lock:
                        it["state"], it["detail"] = "skipped", str(why)
                except Exception as err:  # noqa: BLE001 - one bad file or car does not stop the others
                    LOG.warning("%s import of %s failed: %s", job["kind"], it["name"] if job["kind"] == "teslafi" else "one car", type(err).__name__)
                    with self.lock:
                        it["state"], it["detail"] = "skipped", explain(err)
                        if not check:
                            self._add(job, getattr(err, "so_far", {}))
                else:
                    with self.lock:
                        it.update(state="done", pct=100, detail=got.get("detail", ""))
                        if check:
                            it["found"] = got
                        else:
                            self._add(job, got)
                            if job["kind"] == "teslafi":
                                (self.job_dir / it["name"]).unlink(missing_ok=True)  # loaded: the upload is not kept
                with self.lock:
                    self.save(force=True)
            if not check and any(i["state"] == "done" for i in job["items"]):
                self._name_places(jid)
            self._finish(jid)
        except Exception as err:  # noqa: BLE001
            LOG.exception("history import crashed")
            self._finish(jid, explain(err))


def explain(err: BaseException) -> str:
    """What stopped an import, in words a person can act on. The type name stays in the log."""
    state = getattr(err, "sqlstate", None)
    if state == "23505":
        return "Some of it overlaps history already held and the two could not be merged. Try again."
    if state or type(err).__name__ in ("OperationalError", "InterfaceError", "PoolTimeout"):
        return "The database did not answer. Try again in a minute."
    import httpx

    from tessie_import import TessieError

    if isinstance(err, httpx.HTTPStatusError) and err.response.status_code in (401, 403):
        return "TeslaFi refused the token. Remove the source and add it again with a new one."
    if isinstance(err, httpx.HTTPError):
        return "TeslaFi did not answer. Try again in a few minutes."
    if isinstance(err, TessieError):
        return str(err)  # written for a person, and never holds the token
    if isinstance(err, (EOFError, gzip.BadGzipFile, zlib.error)):
        return "The file ends early or is damaged. Download the export again and upload that."
    if isinstance(err, (UnicodeError, ValueError, KeyError)):
        return "This file is not a TeslaFi export that can be read. Download it again from TeslaFi."
    if isinstance(err, MemoryError):
        return "The file is too large for this machine to read in one go."
    if isinstance(err, OSError):
        return "The file could not be read or written; check the disk has room. Try again."
    return "It stopped on an unexpected error; the site's log has the details. Try again."


class Skip(Exception):
    """A file or car that cannot be imported, with the reason to show."""


# ---- the real loaders (database writes); the Store takes any callable of the same shape
def load_teslafi_file(connect):
    """A loader for Store: parse the export with progress, then write it. `connect()` is a database connection."""

    def load(path: Path, progress) -> dict:
        import teslafi_load

        def on_read(read: int, total: int, newest) -> None:
            progress(read * 90 / total, f"Reading {path.name}: through {newest:%b %Y}")

        out = teslafi_load.parse(path, on_read)
        if not out["rows"]:
            raise Skip("No rows parsed; is this a TeslaFi export?")
        veh = out["vehicle"]
        vin = veh.get("vin")
        if not vin:
            raise Skip("No VIN in the file.")
        name = veh.get("name") or vin
        progress(92, f"Writing {name}")
        with connect() as conn:
            live = teslafi_load.live_since(conn, vin)
            if live and live <= out["first"]:
                raise Skip(f"{name} is logged live from {live:%b %-d, %Y}; this export holds nothing before that.")
            had = trips_held(conn, vin)
            counts = teslafi_load.store(path, out, vin, name, conn)
            counts["new_trips"] = max(0, trips_held(conn, vin) - had)
        if live and live < out["last"]:
            out = {**out, "last": live}  # the result counts the days the export added, not the ones the live source keeps
        return result_of(out, counts, name)

    return load


def trips_held(conn, vin: str) -> int:
    """The drives this car holds now: read either side of a write, the difference is what it added."""
    row = conn.execute("SELECT count(*) FROM trips WHERE vin = %s", (vin,)).fetchone()
    return int((row[0] if not isinstance(row, dict) else next(iter(row.values()))) or 0) if row else 0


def result_of(out: dict, counts: dict, name: str) -> dict:
    days = (out["last"].date() - out["first"].date()).days + 1
    return {
        "drives": counts.get("trips", 0),
        "new_drives": counts.get("new_trips", counts.get("trips", 0)),
        "charges": counts.get("charging_sessions", 0),
        "days": days,
        "positions": counts.get("cc_positions", 0),
        "detail": f"{name}, {out['first']:%b %Y} to {out['last']:%b %Y}",
    }


def load_teslamate_car(connect, tm_connect):
    """A `mate` for Store: read one car's whole history from TeslaMate's database, replay it, write it."""

    def run(url: str | None, car: dict, progress) -> dict:
        import teslamate_load
        from datetime import datetime as dt
        from teslafi_import import USABLE_KWH
        from teslamate_import import replay_tables
        from teslamate_live import FOREVER, TABLES, model_name

        if not url:
            raise Skip("The database address was not kept; start again.")
        since = dt(1970, 1, 1)
        name, vin = car.get("name") or car["vin"], car["vin"]
        tables = {}
        with tm_connect(url) as tm:
            for i, (table, sql) in enumerate(TABLES.items()):
                progress(i * 60 / len(TABLES), f"Reading {name}: {table.replace('_', ' ')}")
                tables[table] = [dict(r) for r in tm.execute(sql, (car["id"], since, FOREVER)).fetchall()]
        progress(65, f"Replaying {name}")
        out = replay_tables(tables, vin, name)
        del tables
        if not out["rows"]:
            raise Skip("No history for this car.")
        model = model_name(car)
        progress(85, f"Writing {name}")
        with connect() as conn:
            counts = teslamate_load.write_car(conn, out, vin, name, "Tesla", model, USABLE_KWH.get(model or ""), "teslamate import", say=lambda *_: None)
        return result_of(out, counts, name)

    return run


def undo_source(connect, changed=lambda vin: None):
    """An `undo` for Store."""

    def run(vin: str, ids: list[str], back: bool) -> dict | None:
        import missing

        if not back:
            return missing.keep(connect, ids)
        got = missing.take_out(connect, vin, ids)
        changed(vin)
        return got

    return run


def compare_source(connect, tm_connect, tz, changed=lambda vin: None):
    """A `missing` for Store: one car of a source (or one TeslaFi export) compared with what is held, or its missing drives
    and charges added. `changed(vin)` is told when any were."""

    def run(kind: str, source, car: dict, progress, write) -> dict:
        from contextlib import nullcontext

        import clockfmt
        import missing
        from teslafi_import import USABLE_KWH, model_from_vin
        from teslamate_live import model_name

        if not source:
            raise Skip("The address or token was not kept; start again.")
        now, out, detail = datetime.now(timezone.utc), None, None
        if kind == "teslafi":
            import teslafi_load

            out = teslafi_load.parse(source, lambda read, total, newest: progress(read * 90 / total, f"Reading {source.name}: through {newest:%b %Y}"))
            if not out["rows"] or not out["vehicle"].get("vin"):
                raise Skip("No rows parsed; is this a TeslaFi export?" if not out["rows"] else "No VIN in the file.")
            car = {**out["vehicle"], "make": teslafi_load.make_of_export(out["vehicle"]["vin"])}
        vin, name = car["vin"], car.get("name") or car["vin"]
        model = model_name(car) if kind == "teslamate" else car.get("model") or model_from_vin(vin)
        ours = {"vin": vin, "name": name, "make": car.get("make"), "model": model, "capacity": USABLE_KWH.get(model or "")}
        with tm_connect(source) if kind == "teslamate" else nullcontext() as tm:
            if kind == "teslamate":
                windows = missing.teslamate_windows(tm, car, now)
            elif kind == "teslafi":
                windows = missing.file_windows(out, now)
            elif kind == "teslafi-feed":
                windows = missing.feed_windows(source, vin, now)
            else:
                import tessie_import as ti

                fetch = ti.http_fetcher(source)
                windows, detail = missing.tessie_windows(fetch, vin, name, now), missing.tessie_detail(fetch, vin, name)
            try:
                got = missing.run(connect, windows, ours, kind, tz, bool(write), progress, detail, undo=write and (lambda iid: write(vin, iid)))
            finally:
                if write:
                    changed(vin)
        a, b = got.pop("first"), got.pop("last")
        when = "" if a is None else f"{a:%b %Y}" if f"{a:%b %Y}" == f"{b:%b %Y}" else f"{a:%b %Y} to {b:%b %Y}"
        for n in got["list"]:
            n["at"] = clockfmt.tied(clockfmt.text(datetime.fromisoformat(n["at"]).astimezone(tz), "%b %-d, %Y, %-I:%M %p"))
        return {**got, "vin": vin, "miles": round(got["miles"]), "detail": ", ".join(x for x in (name if kind == "teslafi" else "", when) if x)}

    return run


def load_tessie_car(connect, tz):
    """A `tessie` runner for Store: one car's history from Tessie, month by month, through the writer."""

    def run(token: str | None, car: dict, progress) -> dict:
        import tessie_import as ti

        if not token:
            raise Skip("The token was not kept; start again.")
        name = car.get("name") or car["vin"]
        with connect() as conn:
            got = ti.import_car(conn, ti.http_fetcher(token), car["vin"], name, tz, progress=progress, say=lambda *_: None)
        if got["first"] is None:
            raise Skip("Nothing to add: Tessie holds no history for this car that another source does not already have, or it is all loaded.")
        return result_of(got, {"trips": got["trips"], "charging_sessions": got["charging_sessions"], "cc_positions": got["cc_positions"]}, name)

    return run
