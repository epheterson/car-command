"""The driveway camera, read only on demand: while a car of the house is on its way home, or leaving.

The site asks `POST /watch {"seconds": n, "car": name}` when its approach model says a car is about a minute
out, and `{"leaving": true}` while the garage stands open for its car to go (Leaver). Only then are frames pulled (ffmpeg, the newest each time the detector is free) and searched for cars (YOLOX, Apache 2.0).
The cars in view when the watch starts are the parked ones and never count; the first other car
seen moving answers the request, which is what starts the garage door. Outside a watch the stream
is not opened. `snapshot` writes one frame as JPEG to stdout.

DRIVEWAY_ZONE, from .env, is the driveway itself as a polygon of frame fractions ("x,y x,y ..."): a
car counts only once the bottom middle of its box, where it meets the ground, is inside it, so a car
on the street does not start the door until it turns in. Unset, the whole frame counts. DRIVEWAY_STREET, the same
way, is the stretch of street a car comes home along: a car moving in it toward the driveway counts there, seconds
before it turns in (the site asks only while its car is on its way). Unset, only the driveway counts.

The stream's address (with its login) is DRIVEWAY_RTSP, from .env; it is never logged or printed.
A watch that saw a car keeps its last KEPT frames under /data for DRIVEWAY_KEEP_DAYS (7; 0 keeps them all), to tune against;
each also keeps a frame every TRAIL_EVERY s of the TRAIL_S before, under street/: the car coming down the street or
getting ready to go. A watch that saw nothing keeps the same, with box.json null; and with no watch running, a frame
is taken at random every 30 min to 2 h into random/: the drive with no car coming, to tell the car from.
With DRIVEWAY_SAMPLES a day, the watcher also records SAMPLE_S of the street at random times with no car due,
looking for nothing (car.txt "sample"): the neighbours' cars going by, which a model tells the house's car from.
A real watch asked for meanwhile stops the sample, which then keeps nothing.

Asked `{"kind": true}`, the car answered with is scored for the kind of car it is (answer "kind", 0 to 1; Kind): the
site closes the door behind a car going out when it is the right kind (2026-12-19). An arrival's is scored after the
answer, for the record. (Until 2026-12-22 a model trained on the house's own car scored it too; nothing acted on it,
and it took a neighbour's car for ours at 0.89.)
Frames come at the camera's full size (HI times W x H); everything looks at them halved, and the car is cut from the
full frame to be scored: at the trigger it is a small car down the street, often blurred. Once the watch has answered, it follows the car FOLLOW_S more,
for the record only: every sight's size (match.json) and its cut at full size (after/), and the whole frame at full size
every TRAIL_EVERY s (after/frames/): every car in view, the turn-in from the street included. The answer never waits for it.
A car answered on the street is also timed to the driveway
(match.json "driveway_s", and "same" when it is the one answered with), and every answer says whether the camera was
in infrared ("ir"): every other car that answered so far did on the street, so this is what "at night only the
driveway counts" would cost, measured before anything acts on it.
The trail also keeps the street at full size (street/hi/, the band around DRIVEWAY_STREET in street/hi/band.json):
what a model of the car is retrained on, ours and the neighbours' alike.
"""

from __future__ import annotations

import io
import json
import math
import os
import random
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

W, H = 960, 540  # frames are halved to this before anything looks at them
HI = 2  # the frame as the camera sends it (1920 x 1080), what a car is cut from to be scored
FOLLOW_S = 15.0  # after the answer, the car is followed this long, for the record: every sight measured and cut, the full frame kept
IR_TINT = 4  # infrared: the car's box has no colour, its channels this close on average (0-255)
SIZE = 640  # the model's input
CARS = {2: "car", 5: "bus", 7: "truck"}  # COCO classes that are a vehicle in a driveway
PERSON = 0  # COCO: someone in the driveway stops a close
SCORE = 0.35
MOVED = 0.02  # a box's centre must move this share of the frame width between first and last sight
TOWARD = 0.01  # on the street: its ground point this share of the frame width nearer the driveway than first seen
SEEN_IN = 2  # frames a new car must be seen in before it counts
BASELINE_S = 1.0  # the first second of a watch is what is parked
CLEAR_Y = 0.9  # leaving: a car whose near edge is above this share of the frame height is all out of the garage
GARAGE_Y = 0.8  # leaving: a car first seen with its ground point this far down the frame came out of the garage, under the camera
KEPT = 50  # frames kept of a watch that saw a car, the last 10 s or so: the car turning in or pulling out, to train on
TRAIL_EVERY, TRAIL_S = 0.5, 120  # and a frame every half second of the 2 min before: it coming down the street, or getting ready to go
RANDOM_MIN_S, RANDOM_MAX_S = 1800, 7200  # between frames taken at random with no watch running: the drive as it usually is
SAMPLES_PER_DAY = float(os.environ.get("DRIVEWAY_SAMPLES") or 0)  # 0: off
SAMPLE_S = 120  # a sample records the street this long: its trail, TRAIL_S, is all of it
KEEP_DAYS = float(os.environ.get("DRIVEWAY_KEEP_DAYS") or 7)  # 0 keeps every watch: training data until the car is matched
MODEL = os.environ.get("DRIVEWAY_MODEL", "/app/yolox_s.onnx")
DATA = Path(os.environ.get("DRIVEWAY_DATA", "/data"))


# ---- pure: boxes


def zone(text: str | None) -> list | None:
    """DRIVEWAY_ZONE ("x,y x,y x,y ...", fractions of the frame) as frame pixels; None for the whole frame."""
    points = [tuple(float(v) for v in p.split(",")) for p in (text or "").split()]
    if len(points) < 3 or any(len(p) != 2 or not (0 <= p[0] <= 1 and 0 <= p[1] <= 1) for p in points):
        return None
    return [(x * W, y * H) for x, y in points]


def inside(poly: list | None, x: float, y: float) -> bool:
    if poly is None:
        return True
    hit = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
    return hit


def gap(poly: list, x: float, y: float) -> float:
    """How far (x, y) is from the polygon's edge, in pixels: how near a car on the street is to the driveway."""
    best = math.inf
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        dx, dy = x2 - x1, y2 - y1
        k = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy or 1)))
        best = min(best, math.hypot(x - x1 - k * dx, y - y1 - k * dy))
    return best


def iou(a, b) -> float:
    x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def within(a, b) -> float:
    """The share of box a that lies inside box b."""
    x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    area = (a[2] - a[0]) * (a[3] - a[1])
    return max(0.0, x2 - x1) * max(0.0, y2 - y1) / area if area > 0 else 0.0


def nms(boxes: list, thresh: float = 0.45) -> list:
    out = []
    for b in sorted(boxes, key=lambda b: -b[4]):
        if all(iou(b, k) < thresh for k in out):
            out.append(b)
    return out


def decode(pred, scale: float):
    """YOLOX's raw output (1, N, 85) for a SIZE x SIZE input into vehicle and person boxes in frame
    pixels: [x1, y1, x2, y2, score, class]."""
    import numpy as np

    grids, strides = [], []
    for s in (8, 16, 32):
        n = SIZE // s
        yv, xv = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
        grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
        strides.append(np.full((n * n, 1), s))
    grid, stride = np.concatenate(grids), np.concatenate(strides)
    p = pred[0]
    xy = (p[:, :2] + grid) * stride
    wh = np.exp(p[:, 2:4]) * stride
    scores = p[:, 4:5] * p[:, 5:]
    out = []
    for cls in (*CARS, PERSON):
        keep = scores[:, cls] > SCORE
        for (cx, cy), (w, h), sc in zip(xy[keep], wh[keep], scores[keep, cls]):
            out.append([float((cx - w / 2) / scale), float((cy - h / 2) / scale), float((cx + w / 2) / scale), float((cy + h / 2) / scale), float(sc), cls])
    return nms(out)


class Tracker:
    """A watch's view of the cars: those of the first BASELINE_S are parked; a car not over one of
    them, seen in SEEN_IN frames and moved MOVED of the width since first seen, has arrived, once
    it stands in the zone (if there is one), or, with a street, once it comes TOWARD nearer along it."""

    def __init__(self, area: list | None = None, street: list | None = None) -> None:
        self.area, self.street = area, street if area else None
        self.street_from = -math.inf  # the street counts from this time: near when the car is expected, not before
        self.where: str | None = None  # where the car that answered was: "driveway" or "street"
        self.parked: list = []
        self.started: float | None = None
        self.tracks: list[dict] = []  # {box, first, n}

    def step(self, t: float, boxes: list) -> list | None:
        if self.started is None:
            self.started = t
        if t - self.started < BASELINE_S:
            self.parked += [b for b in boxes if b[5] in CARS and all(iou(b, p) < 0.5 for p in self.parked)]
            return None
        for b in boxes:
            if b[5] not in CARS or any(iou(b, p) > 0.5 for p in self.parked):
                continue
            track = max(self.tracks, key=lambda tr: iou(tr["box"], b), default=None)
            if track is None or iou(track["box"], b) < 0.2:
                self.tracks.append({"box": b, "first": b, "n": 1})
                continue
            track["box"], track["n"] = b, track["n"] + 1
            moved = abs((b[0] + b[2]) / 2 - (track["first"][0] + track["first"][2]) / 2) + abs((b[1] + b[3]) / 2 - (track["first"][1] + track["first"][3]) / 2)
            if track["n"] < SEEN_IN:
                continue
            if moved >= MOVED * W and inside(self.area, (b[0] + b[2]) / 2, b[3]):
                self.where = "driveway"
                return b
            f = track["first"]
            if (
                self.street
                and t >= self.street_from
                and inside(self.street, (b[0] + b[2]) / 2, b[3])
                and gap(self.area, (f[0] + f[2]) / 2, f[3]) - gap(self.area, (b[0] + b[2]) / 2, b[3]) >= TOWARD * W
            ):
                self.where = "street"
                return b
        return None


class Leaver:
    """A departure: those of the first BASELINE_S are parked; a car first seen low in the frame, coming
    out of the garage under the camera, answers once seen SEEN_IN times, moved up, with its near edge
    (the box's bottom) above CLEAR_Y: the camera is over the door, so the whole car is out and the door
    can close, moving or stopped in the drive (the button in the car stops it
    if that was not wanted). The people standing in the zone at that moment go with the answer:
    someone in the driveway stops the close, someone on the sidewalk or the street does not, nor the
    driver seen through the glass."""

    def __init__(self, area: list) -> None:
        self.area = area
        self.parked: list = []
        self.started: float | None = None
        self.tracks: list[dict] = []

    def step(self, t: float, boxes: list) -> tuple[list, list] | None:
        if self.started is None:
            self.started = t
        cars = [b for b in boxes if b[5] in CARS]
        if t - self.started < BASELINE_S:
            self.parked += [b for b in cars if all(iou(b, p) < 0.5 for p in self.parked)]
            return None
        taken: list = []  # one box a frame for each track: a second is another car, not this one again
        for b in sorted(cars, key=lambda b: -max((iou(tr["box"], b) for tr in self.tracks), default=0.0)):
            if any(iou(b, p) > 0.5 or within(b, p) > 0.8 for p in self.parked):
                continue  # a parked car, or the part of it the car going out has not yet covered
            track = max((tr for tr in self.tracks if all(tr is not k for k in taken)), key=lambda tr: iou(tr["box"], b), default=None)
            if track is None or iou(track["box"], b) < 0.2:
                if b[3] >= GARAGE_Y * H:
                    self.tracks.append({"box": b, "first": b, "n": 1})
                continue
            track["box"], track["n"] = b, track["n"] + 1
            taken.append(track)
            if track["n"] >= SEEN_IN and track["first"][3] - b[3] >= MOVED * H and b[3] < CLEAR_Y * H:
                feet = [((p[0] + p[2]) / 2, p[3]) for p in boxes if p[5] == PERSON]
                people = [f for f in feet if inside(self.area, *f) and not (b[0] <= f[0] <= b[2] and b[1] <= f[1] <= b[3])]
                return b, people
        return None


# ---- the camera


def url() -> str:
    u = os.environ.get("DRIVEWAY_RTSP")
    if not u:
        raise SystemExit("DRIVEWAY_RTSP is not set")
    return u


def quiet(text: str) -> str:
    """ffmpeg names the URL in its errors: never with its login."""
    return text.replace(os.environ.get("DRIVEWAY_RTSP") or "\0", "rtsp://…")


def snapshot(timeout: int = 20) -> bytes:
    run = subprocess.run(
        ["ffmpeg", "-v", "error", "-rtsp_transport", "tcp", "-i", url(), "-frames:v", "1", "-f", "image2", "-vcodec", "mjpeg", "-q:v", "3", "-"], capture_output=True, timeout=timeout, check=False
    )
    if run.returncode or not run.stdout:
        raise SystemExit(f"no frame (ffmpeg exit {run.returncode}): " + quiet(run.stderr.decode(errors="replace"))[-200:])
    return run.stdout


class Newest:
    """The newest whole frame from a byte stream, read as fast as it comes. A frame the detector had no
    time for is dropped, never queued: queued frames put what it looks at seconds behind the camera
    (2026-10-19: the trigger frame was 5 s old after a 2-minute watch at 4.9 of 5 fps)."""

    def __init__(self, stream, size: int) -> None:
        self.stream, self.size = stream, size
        self.ready = threading.Condition()
        self.frame: tuple[float, bytes] | None = None
        self.ended = False
        self.dropped = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        while True:
            raw = self.stream.read(self.size)
            with self.ready:
                if len(raw) < self.size:
                    self.ended = True
                else:
                    self.dropped += self.frame is not None
                    self.frame = (time.time(), raw)
                self.ready.notify_all()
            if self.ended:
                return

    def take(self, stop: threading.Event) -> tuple[float, bytes] | None:
        """The newest frame not yet taken (waiting for one), or None once the stream ends or stop is set."""
        with self.ready:
            while self.frame is None and not self.ended and not stop.is_set():
                self.ready.wait(0.5)
            frame, self.frame = self.frame, None
            return frame


def frames(stop: threading.Event):
    """(time, RGB frame as numpy H x W x 3), the newest of the stream each time, until stop is set or the stream ends.
    Every frame the camera sends is decoded and the detector takes the newest: an fps filter held frames back
    (measured on the Eufy's clock 2026-10-20: 4.3 s behind with fps=5, 2.3 s without, the camera's own).
    Each comes as (time, the frame halved, the frame at full size)."""
    import numpy as np
    from PIL import Image

    proc = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-rtsp_transport", "tcp", "-fflags", "nobuffer", "-flags", "low_delay", "-an", "-i", url()]
        + ["-fps_mode", "passthrough", "-vf", f"scale={W * HI}:{H * HI}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    newest = Newest(proc.stdout, W * H * HI * HI * 3)
    try:
        while not stop.is_set():
            got = newest.take(stop)
            if got is None:
                return
            full = np.frombuffer(got[1], np.uint8).reshape(H * HI, W * HI, 3)
            yield got[0], np.asarray(Image.fromarray(full).reduce(HI)), full
    finally:
        proc.kill()


class Detector:
    def __init__(self) -> None:
        import onnxruntime

        self.session = onnxruntime.InferenceSession(MODEL, providers=["CPUExecutionProvider"])
        self.name = self.session.get_inputs()[0].name

    def boxes(self, frame) -> list:
        import numpy as np
        from PIL import Image

        scale = SIZE / max(frame.shape[0], frame.shape[1])
        img = Image.fromarray(frame).resize((int(frame.shape[1] * scale), int(frame.shape[0] * scale)))
        canvas = np.full((SIZE, SIZE, 3), 114, np.uint8)
        canvas[: img.height, : img.width] = np.asarray(img)[:, :, ::-1]  # YOLOX was trained on BGR
        x = canvas.transpose(2, 0, 1)[None].astype(np.float32)
        return decode(self.session.run(None, {self.name: x})[0], scale)


def square(frame, box: list):
    """The car in `box` with a little around it, square, as the kind model sees it."""
    from PIL import Image

    x0, y0, x1, y1 = box[:4]
    side = max(x1 - x0, y1 - y0) * 1.15
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return Image.fromarray(frame).crop((int(cx - side / 2), int(cy - side / 2), int(cx + side / 2), int(cy + side / 2))).convert("RGB")


class Kind:
    """How much a car seen looks like the kind of car asked for ("a Lucid Gravity") against other kinds, with no
    training on the house's frames: the softmax share of the first of fixed text classes over an image-text model's
    features (DATA/match/kind.onnx, the image tower; kind.npz: text, scale, size, mean, std). Loaded as a watch that
    asks for it starts (a few seconds, while nothing has come yet) and dropped as it ends: 2 GB is not kept for a few
    watches a day. No model, not loaded yet, or any failure, is no score."""

    def __init__(self) -> None:
        self.model, self.wanted = None, False

    def load(self) -> None:
        import numpy as np

        self.wanted = True
        if self.model is not None or not (DATA / "match" / "kind.onnx").exists():
            return
        try:
            import onnxruntime

            with np.load(DATA / "match" / "kind.npz") as t:
                fixed = (t["text"], float(t["scale"]), int(t["size"]), t["mean"], t["std"])
            session = onnxruntime.InferenceSession(str(DATA / "match" / "kind.onnx"), providers=["CPUExecutionProvider"])
            if self.wanted:  # the watch may have ended while it loaded
                self.model = (session, session.get_inputs()[0].name, *fixed)
        except Exception as err:  # noqa: BLE001 - a score the site can do without
            print(json.dumps({"kind model": f"{type(err).__name__}: {quiet(str(err))[:120]}"}), flush=True)

    def drop(self) -> None:
        self.model, self.wanted = None, False

    def score(self, frame, box: list) -> float | None:
        import numpy as np
        from PIL import Image

        if (model := self.model) is None:
            return None
        session, name, text, scale, size, mean, std = model
        try:
            x = ((np.asarray(square(frame, box).resize((size, size), Image.BICUBIC), np.float32) / 255 - mean) / std).transpose(2, 0, 1)[None]
            f = session.run(None, {name: x})[0][0]
            logits = text @ (f / np.linalg.norm(f)) * scale
            p = np.exp(logits - logits.max())
            return float(p[0] / p.sum())
        except Exception:  # noqa: BLE001 - a score is never a reason for the watch to fail
            return None


KIND = Kind()


def sharpness(crop) -> float:
    """How sharp a cut of a car is: the variance of its Laplacian at 96 x 96, low for a blur."""
    import numpy as np

    g = np.asarray(crop.convert("L").resize((96, 96)), np.float32)
    return round(float((4 * g[1:-1, 1:-1] - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]).var()), 1)


def look(frame, full, box: list) -> tuple[dict, object]:
    """One sight of a car: how wide it is in the full frame, whether the frame's edge cuts it off, how sharp it is;
    with its cut from the full frame (None if it failed)."""
    src, s = (frame, 1) if full is None else (full, HI)
    big = [v * s for v in box[:4]]
    sight: dict = {"px": round(big[2] - big[0]), "edge": box[0] <= 2 or box[1] <= 2 or box[2] >= W - 2 or box[3] >= H - 2}
    crop = None
    try:
        crop = square(src, big)
        sight["sharp"] = sharpness(crop)
    except Exception:  # noqa: BLE001 - a sight is only for the record
        pass
    return sight, crop


def infrared(img, box: list, scale: int = 1) -> bool | None:
    """Whether the camera was in infrared at the car: no colour in its box. None with no image to tell by."""
    if not hasattr(img, "shape") or len(img.shape) != 3:
        return None
    import numpy as np

    x0, y0, x1, y1 = (max(0, int(v * scale)) for v in box[:4])
    part = np.asarray(img[y0:y1, x0:x1], np.float32)
    return bool(np.abs(np.diff(part, axis=2)).mean() < IR_TINT) if part.size else None


def reached(after: dict, boxes: list, parked: list, area: list, s: float) -> None:
    """Answered on the street: the first car with its wheels in the driveway, s seconds after the answer, for the record."""
    cars = [b for b in boxes if b[5] in CARS and all(iou(b, p) <= 0.5 for p in parked) and inside(area, (b[0] + b[2]) / 2, b[3])]
    if cars:
        after["driveway_s"] = round(s, 2)
        after["same"] = any(iou(b, after["box"]) > 0.3 for b in cars)


def follow(after: dict, boxes: list, parked: list, t: float, frame, full) -> None:
    """After the answer: the car answered with, found again by overlap or a near centre, and looked at once more."""
    prev = after["box"]
    cars = [b for b in boxes if b[5] in CARS and all(iou(b, p) <= 0.5 for p in parked)]
    best = max(cars, key=lambda b: iou(b, prev), default=None)
    if best is None or (iou(best, prev) < 0.1 and abs(best[0] + best[2] - prev[0] - prev[2]) / 2 > prev[2] - prev[0]):
        return
    after["box"] = best
    sight, crop = look(frame, full, best)
    after["sights"].append({"s": round(t - after["at"], 2), "box": [round(v) for v in best[:4]], **sight})
    after["crops"].append(crop)


def band(street: list | None) -> list | None:
    """The part of the frame around the street (DRIVEWAY_STREET, a fifth of the width and a tenth of the height more
    each way) kept at full size in the trail: a car down the street at a size it can be told by."""
    if not street:
        return None
    xs, ys = [p[0] for p in street], [p[1] for p in street]
    return [max(0, int(min(xs) - W / 5)), max(0, int(min(ys) - H / 10)), min(W, int(max(xs) + W / 5)), min(H, int(max(ys) + H / 10))]


def cut(full, near: list | None) -> bytes | None:
    if full is None or near is None:
        return None
    return jpeg(full[near[1] * HI : near[3] * HI, near[0] * HI : near[2] * HI])


def jpeg(frame) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(frame).save(buf, "JPEG", quality=80)
    return buf.getvalue()


def keep(frames_seen: list, box: list | None, car: str | None = None, way: str | None = None, trail: list | None = None, name: str | None = None, near: list | None = None) -> str:
    """The last KEPT frames of a watch that saw a car, for tuning, with the car the site was watching for
    (car.txt): what the car is told apart from other cars by, and way.txt "out" for one leaving. `trail` is the
    (time, JPEG) frames of the approach, kept under street/ named by seconds before the car was seen: what the car
    is found down the street by. `box` None is a watch that saw nothing (box.json null): what it was watching for
    did not come, or not where it looked. A trail frame may carry the street at full size (`near`, the band it was
    cut from), kept under street/hi/. `name`: the watch's folder, when its answer already gave it. Older watches are deleted."""
    now = datetime.now(timezone.utc)
    for old in DATA.glob("2*/") if KEEP_DAYS > 0 else ():
        try:
            if now - datetime.fromisoformat(old.name) > timedelta(days=KEEP_DAYS):
                shutil.rmtree(old)
        except (ValueError, OSError):
            continue
    where = DATA / (name or stamp(now))
    where.mkdir(parents=True, exist_ok=True)
    for i, (t, frame) in enumerate(frames_seen[-KEPT:]):
        (where / f"{i}.jpg").write_bytes(jpeg(frame))
    if trail:
        (where / "street").mkdir(exist_ok=True)
        last = frames_seen[-1][0] if frames_seen else trail[-1][0]
        for t, data, *hi in trail:
            (where / "street" / f"{max(0.0, last - t):06.1f}.jpg").write_bytes(data)
            if hi and hi[0]:
                (where / "street" / "hi").mkdir(exist_ok=True)
                (where / "street" / "hi" / f"{max(0.0, last - t):06.1f}.jpg").write_bytes(hi[0])
        if near and (where / "street" / "hi").exists():
            (where / "street" / "hi" / "band.json").write_text(json.dumps({"band": near, "scale": HI}))
    (where / "box.json").write_text(json.dumps(box))
    if car:
        (where / "car.txt").write_text(car)
    if way:
        (where / "way.txt").write_text(way)
    return where.name


def stamp(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat()


def record(after: dict, name: str | None) -> None:
    """The car followed after the answer, for the record: a line in the log, and with the kept frames match.json
    and after/<seconds after>.jpg, each sight cut from the full frame, and after/frames/<seconds after>.jpg, the full frames."""
    out = {"car": after["car"], "on": after.get("on"), "ir": after.get("ir")}
    if after.get("on") == "street":
        out.update(driveway_s=after.get("driveway_s"), same=after.get("same"))
    if after.get("kind"):
        src, s = (after["frame"], 1) if after.get("full") is None else (after["full"], HI)
        out["kind"] = KIND.score(src, [v * s for v in after["hit"][:4]])
    print(json.dumps({"after": name, **out, "px": [s["px"] for s in after["sights"]]}), flush=True)
    out["sights"] = after["sights"]
    if not name:
        return
    (DATA / name / "match.json").write_text(json.dumps(out))
    for sight, crop in zip(after["sights"], after["crops"]):
        if crop is not None:
            (DATA / name / "after").mkdir(exist_ok=True)
            buf = io.BytesIO()
            crop.save(buf, "JPEG", quality=90)
            (DATA / name / "after" / f"{sight['s']:04.2f}.jpg").write_bytes(buf.getvalue())
    if after.get("full") is not None:
        after["frames"].insert(0, (0.0, jpeg(after.pop("full"))))
    for s, data in after.get("frames", []):
        (DATA / name / "after" / "frames").mkdir(parents=True, exist_ok=True)
        (DATA / name / "after" / "frames" / f"{s:05.2f}.jpg").write_bytes(data)


class Watch:
    """One watch at a time; a second request while one runs waits on the same answer."""

    def __init__(self, detector_factory=Detector, frame_source=frames) -> None:
        self.lock = threading.Lock()
        self.detector_factory, self.frame_source = detector_factory, frame_source
        self.detector = None
        self.running: dict | None = None

    def run(self, seconds: float, store: bool = True, car: str | None = None, leaving: bool = False, street_after: float = 0.0, sample: bool = False, kind: bool = False) -> dict:
        """Watch, or wait on the watch already running (its frames are kept under the car it was first asked for).
        `leaving`: for a car going out, not coming in; a watch the other way already running answers busy.
        `street_after`: seconds from now before a car on the street counts (the driveway counts at once).
        `sample`: record the street, looking for nothing; it gives way to any real watch, and answers busy to none.
        `kind`: score the car answered with for the kind of car (Kind, answer "kind")."""
        while True:
            with self.lock:
                now = self.running
                if now is not None and now["sample"] and not sample:
                    now["stop"].set()  # a car of the house is coming or going: the sample gives way
                elif now is not None and (sample or now["leaving"] != leaving):
                    return {"seen": False, "why": "busy", "frames": 0}
                elif now is not None and now["done"].is_set():
                    pass  # answered, and following its car a moment more for the record: a new watch starts after it
                else:
                    if now is None:
                        self.running = {
                            "done": threading.Event(),
                            "over": threading.Event(),
                            "stop": threading.Event(),
                            "answer": None,
                            "car": car,
                            "leaving": leaving,
                            "street_from": time.time() + street_after,
                            "sample": sample,
                            "kind": kind,
                        }
                        threading.Thread(target=self._watch, args=(self.running, seconds, store), daemon=True).start()
                    mine = self.running
                    break
            now["over"].wait(30)
        mine["done"].wait(seconds + 30)
        return mine["answer"] or {"seen": False, "why": "no answer"}

    def stop(self) -> None:
        with self.lock:
            if self.running:
                self.running["stop"].set()

    def _watch(self, w: dict, seconds: float, store: bool) -> None:
        t0, n, answer, recent, trail, timed_out, after, kept = time.time(), 0, None, [], [], False, None, None
        try:
            self.detector = self.detector or self.detector_factory()
            area, street = zone(os.environ.get("DRIVEWAY_ZONE")), zone(os.environ.get("DRIVEWAY_STREET"))
            if w["leaving"] and area is None:
                raise ValueError("a car leaving needs DRIVEWAY_ZONE")
            tracker = Leaver(area) if w["leaving"] else Tracker(area, street)
            if not w["leaving"]:
                tracker.street_from = w["street_from"]
            near = band(street if area else None)
            if w.get("kind"):
                threading.Thread(target=KIND.load, daemon=True).start()  # ready long before a car comes; until then, no score
            for t, frame, *hi in self.frame_source(w["stop"]):
                full = hi[0] if hi else None
                if after is not None:  # answered: the car followed a moment more, for the record only
                    s = t - after["at"]
                    if s > FOLLOW_S:
                        break
                    boxes = self.detector.boxes(frame)
                    follow(after, boxes, tracker.parked, t, frame, full)
                    if after["on"] == "street" and area is not None and "driveway_s" not in after:
                        reached(after, boxes, tracker.parked, area, s)
                    if store and full is not None and s - after["frames_at"] >= TRAIL_EVERY:
                        after["frames"].append((round(s, 2), jpeg(full)))
                        after["frames_at"] = s
                    continue
                n += 1
                recent = (recent + [(t, frame)])[-KEPT:]
                if store and (not trail or t - trail[-1][0] >= TRAIL_EVERY):
                    trail = (trail + [(t, jpeg(frame), cut(full, near))])[-int(TRAIL_S / TRAIL_EVERY) :]
                hit = None if w["sample"] else tracker.step(t, self.detector.boxes(frame))
                if w["leaving"] and hit:
                    hit, people = hit
                if hit:
                    answer = {
                        "seen": True,
                        "at": datetime.fromtimestamp(t, timezone.utc).isoformat(),
                        "box": [round(v) for v in hit[:4]],
                        "score": round(hit[4], 2),
                        "frames": n,
                        "parked": len(tracker.parked),
                    }
                    if w.get("kind") and w["leaving"]:  # about a second at the Mini's CPU, before the answer: what the close waits on
                        src, s = (frame, 1) if full is None else (full, HI)
                        if (kind := KIND.score(src, [v * s for v in hit[:4]])) is not None:
                            answer["kind"] = round(kind, 3)
                    if w["leaving"]:
                        answer.update(leaving=True, people=len(people))
                    else:
                        answer["on"] = tracker.where
                        sight, crop = look(frame, full, hit)
                        ir = infrared(full, hit, HI) if full is not None else infrared(frame, hit)
                        after = {
                            "at": t,
                            "box": hit,
                            "hit": hit,
                            "frame": frame,
                            "car": w.get("car"),
                            "kind": w.get("kind"),  # scored after the answer, for the record: an arrival's door never waits on it
                            "on": tracker.where,
                            "ir": ir,
                            "sights": [{"s": 0.0, "box": answer["box"], **sight}],
                            "crops": [crop],
                            "full": full if store else None,  # the answer's own full frame, made a JPEG after the answer is out
                            "frames": [],
                            "frames_at": 0.0,
                        }
                    if store:
                        answer["kept"] = stamp()
                        kept = (recent, answer["box"], w.get("car"), "out" if w["leaving"] else None, trail, answer["kept"], near)
                    self._answer(w, answer, t0, n)  # the door goes now: keeping and following come after
                    if after is None:
                        break
                    continue
                if time.time() - t0 > seconds:
                    timed_out = True
                    break
            why = "stopped" if w["stop"].is_set() else "timed out" if timed_out else "stream ended" if n else "no frames"
            if answer is None and store and n and not w["stop"].is_set():
                kept = (recent, None, w.get("car"), "out" if w["leaving"] else None, trail, None, near)
            answer = answer or {"seen": False, "why": why, "frames": n, "parked": len(tracker.parked)}
        except Exception as err:  # noqa: BLE001 - the site falls back; the answer says why
            answer = answer or {"seen": False, "why": f"{type(err).__name__}: {quiet(str(err))[:120]}", "frames": n}
        if not w["done"].is_set():
            self._answer(w, answer, t0, n)
        try:
            if kept:
                keep(*kept)
            if after is not None:
                record(after, answer.get("kept"))
        except Exception as err:  # noqa: BLE001 - the record is never a reason to stop watching
            print(json.dumps({"keep failed": f"{type(err).__name__}: {quiet(str(err))[:120]}"}), flush=True)
        with self.lock:
            if w.get("kind"):
                KIND.drop()
            self.running = None
        w["over"].set()

    def _answer(self, w: dict, answer: dict, t0: float, n: int) -> None:
        answer["fps"] = round(n / max(0.1, time.time() - t0), 1)
        with self.lock:
            w["answer"] = answer
        w["done"].set()


WATCH = Watch()


def random_frames(stop: threading.Event, wait=random.uniform, grab=snapshot) -> None:
    """Now and then, at a random time with no watch running, one frame of the drive into DATA/random/: what it
    looks like with no car coming or going, the rejects a model learns the car apart from. Never deleted by age."""
    while not stop.wait(wait(RANDOM_MIN_S, RANDOM_MAX_S)):
        if WATCH.running is not None:
            continue
        try:
            data = grab()
        except BaseException:  # noqa: BLE001 - snapshot exits on no frame; a missed sample is nothing
            continue
        (DATA / "random").mkdir(parents=True, exist_ok=True)
        (DATA / "random" / f"{datetime.now(timezone.utc).replace(microsecond=0).isoformat()}.jpg").write_bytes(data)


def sample_watches(stop: threading.Event, watch: Watch | None = None, wait=random.uniform) -> None:
    """SAMPLES_PER_DAY times a day on average, at random, with no watch running: SAMPLE_S of the street kept as a sample."""
    while SAMPLES_PER_DAY > 0 and not stop.wait(wait(0.5, 1.5) * 86400 / SAMPLES_PER_DAY):
        watch = watch or WATCH
        if watch.running is None:
            watch.run(SAMPLE_S, car="sample", sample=True)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:  # noqa: N802
        if self.path == "/watch":
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                leaving = body.get("leaving") is True
                seconds = min(600.0 if leaving else 300.0, max(5.0, float(body.get("seconds") or 90)))
                street_after = min(seconds, max(0.0, float(body.get("street_after") or 0)))
            except (ValueError, TypeError):
                return self._send(400, {"error": "seconds"})
            car = str(body.get("car") or "")[:40] or None
            return self._send(200, WATCH.run(seconds, car=car, leaving=leaving, street_after=street_after, kind=body.get("kind") is True))
        if self.path == "/stop":
            WATCH.stop()
            return self._send(200, {"ok": True})
        self._send(404, {"error": "no such path"})

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            return self._send(200, {"ok": True, "watching": WATCH.running is not None})
        self._send(404, {"error": "no such path"})

    def log_message(self, *args) -> None:  # requests carry nothing worth a line, and never the stream
        pass


if __name__ == "__main__":
    arg = sys.argv[1:2]
    if arg == ["snapshot"]:
        sys.stdout.buffer.write(snapshot())
    elif arg == ["boxes"]:  # the vehicles in one frame, and how long the model took
        stop = threading.Event()
        t, frame, _ = next(frames(stop))
        stop.set()
        d = Detector()
        t0 = time.time()
        found = d.boxes(frame)
        print(json.dumps({"ms": round((time.time() - t0) * 1000), "boxes": [[round(v) for v in b[:4]] + [round(b[4], 2), CARS[b[5]]] for b in found]}))
    elif arg == ["try"]:  # watch for N seconds from the command line, keeping nothing
        print(json.dumps(Watch().run(float(sys.argv[2]) if len(sys.argv) > 2 else 20, store=False)))
    elif arg == ["serve"] or not arg:
        threading.Thread(target=random_frames, args=(threading.Event(),), daemon=True).start()
        threading.Thread(target=sample_watches, args=(threading.Event(),), daemon=True).start()
        ThreadingHTTPServer(("0.0.0.0", 8090), Handler).serve_forever()
    else:
        raise SystemExit("usage: driveway.py [serve | snapshot | try SECONDS]")
