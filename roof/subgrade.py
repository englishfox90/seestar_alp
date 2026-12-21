"""Sub grader: measure every sub the storage manager brings here, grade it, and move
the ones that failed out of the folder, so only good subs are kept and counted.

Each sub (a ``.fit`` in a ``<target>_sub`` folder of offload_dir) is measured once:

* sky: the background above the camera's bias, which jumps when cloud or haze lights up;
* noise: of the background;
* stars: how many stand clear of the noise, which falls when cloud passes;
* HFR: the half flux radius of the brightest stars, in pixels, which grows when the
  focus is off or the seeing is poor;
* elongation: how far the stars are from round, which grows when the mount trails;
* SNR: of a typical bright star.

A sub is judged two ways. Against its neighbours (the subs either side of it in the
same run) it catches what comes and goes: a cloud, a gust, a passing glow. Against the
target's reference (the median of the target's good subs so far) it catches what lasts
a whole run: soft focus, haze. It fails on any of:

* cloud: under half its neighbours' stars, or under 40% of the reference's;
* sky glow: a background half as bright again as its neighbours' (and 5 ADU more);
* soft focus: HFR 30% over the reference, or 20% over its neighbours;
* trailing: elongation over 0.62 (round stars here measure about 0.46);
* low SNR: under half the reference's.

These were set on 8,295 subs from 2026-12-03 to 12-16, where they failed 1.3%: the
clouded Ngc 7000 of 12-14, a soft IC 1805 night of 12-11, a passing cloud over NGC 6960
on 12-06. A target sinking towards the horizon fades slowly with its neighbours, so it
isn't failed for that alone.

A good sub is graded A, B or C on its HFR and SNR against the reference; a failed one F.

A failed sub and its pictures are moved (never deleted) to the same folder name under
the rejected folder, ``<offload_dir> Rejected`` unless set, and noted in its
rejected.log. A wrong call is undone by moving it back and setting its row's verdict to
'good'. The storage manager's record follows the move, so the scope's copy is still
checked against it and cleared as usual.

Each logged run then gets how many of its subs were graded and failed (``subs_graded``,
``subs_rejected``), and its counted time leaves the failed ones out (see
sessions.run_hours). Failed subs never make a whole run unusable: its good ones count.
"""

import hashlib
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, fields
from datetime import datetime, timezone

SUB_FOLDER = re.compile(r"^(?P<name>.+?)(?:_mosaic)?_sub$")
SKIP_PREFIX = "._"
PARTIAL = ".offload-partial"
FRESH_S = 120  # a file this new may still be being written by another copier
LOG_NAME = "rejected.log"

# Judging
LOCAL_SPAN = 7  # neighbours each side
SEGMENT_GAP_S = 3600  # subs further apart than this are separate runs
DECIDE_AFTER_S = 2 * 3600  # a sub still short of neighbours after this is judged anyway
MIN_LOCAL = 5  # fewer neighbours than this: judged on the reference alone
HISTORY_MIN = 50  # good subs needed before the reference is drawn from them alone



@dataclass(frozen=True)
class Rules:
    """The thresholds a sub is judged by. Each 0 turns its check off. Set on the
    Quality page ([roof] sub_* in config.toml); these defaults were fitted to the subs
    of 2026-12-03 to 12-16."""

    cloud_local: float = 0.5  # cloud: fewer stars than this share of its neighbours'
    cloud_ref: float = 0.4  # cloud: fewer stars than this share of the target's usual
    sky_jump: float = 1.5  # sky glow: a background this many times its neighbours' (and 5 ADU more)
    focus_ref: float = 1.3  # soft focus: HFR this many times the target's usual
    focus_local: float = 1.2  # soft focus: HFR this many times its neighbours'
    max_elongation: float = 0.62  # trailing: stars more drawn out than this (round is about 0.46)
    snr_ref: float = 0.5  # low SNR: under this share of the target's usual

    @classmethod
    def from_settings(cls, settings) -> "Rules":
        return cls(**{f.name: getattr(settings, f"sub_{f.name}", f.default) for f in fields(cls)})


RULES = Rules()
SKY_JUMP_ADU = 5.0  # a glow must also be this much brighter, so a nearly black sky's jitter doesn't count
MAX_ELONGATION = RULES.max_elongation

# For the Quality page: each rule's words and the range it may be set in.
RULE_INFO = [
    {"key": "cloud_local", "reason": "cloud", "label": "Cloud, against the subs either side",
     "text": "Fails a sub with fewer stars than this share of its neighbours' (7 each side).", "min": 0, "max": 1, "step": 0.05},
    {"key": "cloud_ref", "reason": "cloud", "label": "Cloud, against the target's usual",
     "text": "Fails a sub with fewer stars than this share of the target's usual. Catches a run clouded throughout.", "min": 0, "max": 1, "step": 0.05},
    {"key": "sky_jump", "reason": "sky", "label": "Sky glow",
     "text": "Fails a sub whose background is this many times its neighbours' (and 5 ADU brighter).", "min": 0, "max": 5, "step": 0.1},
    {"key": "focus_ref", "reason": "focus", "label": "Soft focus, against the target's usual",
     "text": "Fails a sub whose HFR (star size) is this many times the target's usual. Catches a soft night.", "min": 0, "max": 3, "step": 0.05},
    {"key": "focus_local", "reason": "focus", "label": "Soft focus, against the subs either side",
     "text": "Fails a sub whose HFR is this many times its neighbours'. Catches a gust or a burst of bad seeing.", "min": 0, "max": 3, "step": 0.05},
    {"key": "max_elongation", "reason": "trail", "label": "Trailing",
     "text": "Fails a sub whose stars are more drawn out than this (0 is round; round stars here read about 0.46).", "min": 0, "max": 1, "step": 0.01},
    {"key": "snr_ref", "reason": "snr", "label": "Low SNR",
     "text": "Fails a sub whose typical star SNR is under this share of the target's usual.", "min": 0, "max": 1, "step": 0.05},
]  # fmt: skip

REASONS = {
    "cloud": "cloud",
    "sky": "sky glow",
    "focus": "soft focus",
    "trail": "trailing",
    "snr": "low SNR",
    "hand": "failed by hand",
}


# ---- measuring ---------------------------------------------------------------


def _green(raw, bayer: str):
    """Half-size green (luminance) plane of a raw frame."""
    import numpy as np

    raw = raw.astype(np.float32)
    h, w = raw.shape[0] // 2 * 2, raw.shape[1] // 2 * 2
    raw = raw[:h, :w]
    bayer = (bayer or "").strip().upper()
    if bayer in ("GRBG", "GBRG"):
        return 0.5 * (raw[0::2, 0::2] + raw[1::2, 1::2])
    if bayer in ("RGGB", "BGGR"):
        return 0.5 * (raw[0::2, 1::2] + raw[1::2, 0::2])
    return 0.25 * (raw[0::2, 0::2] + raw[0::2, 1::2] + raw[1::2, 0::2] + raw[1::2, 1::2])


def _local_max(a, size=5):
    import numpy as np

    r = size // 2
    out = a.copy()
    pad = np.pad(a, ((0, 0), (r, r)), mode="edge")
    for d in range(size):
        np.maximum(out, pad[:, d : d + a.shape[1]], out=out)
    pad = np.pad(out, ((r, r), (0, 0)), mode="edge")
    out2 = out.copy()
    for d in range(size):
        np.maximum(out2, pad[d : d + a.shape[0], :], out=out2)
    return out2


def measure(path: str) -> dict:
    """A sub's numbers. Raises on a file that can't be read as an image."""
    import numpy as np
    from astropy.io import fits

    with fits.open(path, memmap=False) as f:
        header = f[0].header
        data = f[0].data
    if data is None or data.ndim != 2:
        raise ValueError("not a 2-D image")
    g = _green(data, header.get("BAYERPAT", ""))
    g = g[20:-20, 20:-20]
    bg = float(np.median(g))
    noise = float(np.median(np.abs(g - bg))) * 1.4826 or 1.0
    peaks = (g == _local_max(g)) & (g > bg + 6 * noise) & (g < 60000)
    ys, xs = np.nonzero(peaks)
    r = 6
    inner = (ys >= r) & (xs >= r) & (ys < g.shape[0] - r) & (xs < g.shape[1] - r)
    ys, xs = ys[inner], xs[inner]
    brightest = np.argsort(-g[ys, xs])[:300]
    yy, xx = np.mgrid[-r : r + 1, -r : r + 1]
    aperture = np.hypot(yy, xx) <= 4
    root_n = float(np.sqrt(aperture.sum()))
    hfrs, elongs, snrs, stars = [], [], [], 0
    for y, x in zip(ys[brightest], xs[brightest]):
        cut = np.clip(g[y - r : y + r + 1, x - r : x + r + 1] - bg, 0, None)
        total = cut.sum()
        if total <= 0:
            continue
        cy, cx = (cut * yy).sum() / total, (cut * xx).sum() / total
        hfr = float((cut * np.hypot(yy - cy, xx - cx)).sum() / total)
        if hfr < 0.6:
            continue  # a hot pixel, not a star
        myy = (cut * (yy - cy) ** 2).sum() / total
        mxx = (cut * (xx - cx) ** 2).sum() / total
        mxy = (cut * (yy - cy) * (xx - cx)).sum() / total
        half = np.sqrt(((mxx - myy) / 2) ** 2 + mxy**2)
        major, minor = (mxx + myy) / 2 + half, (mxx + myy) / 2 - half
        if major > 0:
            elongs.append(float(np.sqrt(max(0.0, 1 - minor / major))))
        hfrs.append(hfr)
        snrs.append(float(cut[aperture].sum() / (noise * root_n)))
    hot = len(brightest) - len(hfrs)
    stars = max(0, int(peaks.sum()) - hot)
    return {
        "taken": _taken(header, path),
        "exposure": float(header.get("EXPTIME") or header.get("EXPOSURE") or 0),
        "wide": int(header.get("WIDECAM") or 0),
        "sky": round(bg - float(header.get("BIAS") or 0), 1),
        "noise": round(noise, 2),
        "stars": stars,
        "hfr": round(float(np.median(hfrs)), 3) if hfrs else None,
        "ecc": round(float(np.median(elongs)), 3) if elongs else None,
        "snr": round(float(np.median(snrs)), 1) if snrs else None,
    }


def _taken(header, path) -> float:
    """When the exposure started, as a Unix time. DATE-OBS is UTC."""
    value = str(header.get("DATE-OBS") or "").strip()
    if value:
        try:
            return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            pass
    return os.path.getmtime(path)


# ---- judging -----------------------------------------------------------------


def _median(values):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def reference(subs: list[dict]) -> dict:
    """Median stars, HFR, SNR and sky of a set of subs."""
    return {k: _median([s.get(k) for s in subs]) for k in ("stars", "hfr", "snr", "sky")}


def failures(sub: dict, ref: dict, local: dict | None, rules: Rules = RULES) -> list[str]:
    """Why a sub fails, as keys of REASONS; empty when it passes."""
    why = []
    stars, hfr = sub.get("stars") or 0, sub.get("hfr")
    if (rules.cloud_local and local and local["stars"] and stars < rules.cloud_local * local["stars"]) or (
        rules.cloud_ref and ref["stars"] and stars < rules.cloud_ref * ref["stars"]
    ):
        why.append("cloud")
    if rules.sky_jump and local and local["sky"] is not None and sub.get("sky") is not None:
        if sub["sky"] > rules.sky_jump * max(local["sky"], 1.0) + SKY_JUMP_ADU:
            why.append("sky")
    if hfr is None:
        if "cloud" not in why:
            why.append("cloud")  # no stars at all to measure
    elif (rules.focus_ref and ref["hfr"] and hfr > rules.focus_ref * ref["hfr"]) or (
        rules.focus_local and local and local["hfr"] and hfr > rules.focus_local * local["hfr"]
    ):
        why.append("focus")
    if rules.max_elongation and (sub.get("ecc") or 0) > rules.max_elongation:
        why.append("trail")
    if rules.snr_ref and ref["snr"] and (sub.get("snr") or 0) < rules.snr_ref * ref["snr"]:
        why.append("snr")
    return why


def letter(sub: dict, ref: dict) -> tuple[str, int]:
    """A good sub's grade and score (100 is the reference; higher is better)."""
    hfr_ratio = (ref["hfr"] / sub["hfr"]) if ref.get("hfr") and sub.get("hfr") else 1.0
    snr_ratio = (sub["snr"] / ref["snr"]) if ref.get("snr") and sub.get("snr") else 1.0
    score = int(round(100 * hfr_ratio**2 * snr_ratio))
    if hfr_ratio >= 1 / 1.05 and snr_ratio >= 0.9:
        return "A", score
    if hfr_ratio >= 1 / 1.15 and snr_ratio >= 0.75:
        return "B", score
    return "C", score


def _segments(subs: list[dict]) -> list[list[dict]]:
    """Subs (sorted by time) split into runs."""
    out = []
    for sub in subs:
        if out and sub["taken"] - out[-1][-1]["taken"] <= SEGMENT_GAP_S:
            out[-1].append(sub)
        else:
            out.append([sub])
    return out


def decide(subs: list[dict], history: list[dict], now: float, rules: Rules = RULES) -> list[tuple[dict, str, list[str], str, int]]:
    """Judge the pending subs of one folder and camera.

    ``subs`` is every measured sub of it (pending or not), ``history`` its good ones.
    Returns (sub, verdict, reasons, grade, score) for each pending sub ready to judge."""
    measured = [s for s in subs if s.get("verdict") != "unreadable"]
    ref = reference(history if len(history) >= HISTORY_MIN else measured)
    out = []
    for segment in _segments(sorted(measured, key=lambda s: s["taken"])):
        for i, sub in enumerate(segment):
            if sub.get("verdict") != "pending":
                continue
            after = len(segment) - 1 - i
            if after < LOCAL_SPAN and now - sub["taken"] < DECIDE_AFTER_S:
                continue  # wait for the subs after it
            near = segment[max(0, i - LOCAL_SPAN) : i] + segment[i + 1 : i + 1 + LOCAL_SPAN]
            local = reference(near) if len(near) >= MIN_LOCAL else None
            why = failures(sub, ref, local, rules)
            if why:
                out.append((sub, "rejected", why, "F", 0))
            else:
                grade, score = letter(sub, ref)
                out.append((sub, "good", [], grade, score))
    return out


# ---- where subs belong -------------------------------------------------------


def folder_target(folder: str) -> str | None:
    """The session log's target key for a sub folder, "ngc 7000" for "Ngc 7000_mosaic_sub"."""
    from roof.sessions import base_name

    m = SUB_FOLDER.match(folder)
    return base_name(m.group("name")) if m else None


def companions(fit_path: str) -> list[str]:
    """A sub and the pictures the scope saves beside it, those that exist."""
    stem = fit_path[: -len(".fit")] if fit_path.endswith(".fit") else os.path.splitext(fit_path)[0]
    return [p for p in (fit_path, f"{stem}.jpg", f"{stem}_thn.jpg") if os.path.exists(p)]


def night_of(taken: float) -> str:
    """The night a sub belongs to, by the evening's date here."""
    return time.strftime("%Y-%m-%d", time.localtime((taken or 0) - 12 * 3600))


def label_of(folder: str) -> str:
    m = SUB_FOLDER.match(folder)
    return m.group("name") if m else folder


def default_rejected_dir(offload_dir: str) -> str:
    offload_dir = os.path.expanduser(offload_dir or "").rstrip("/")
    return f"{offload_dir} Rejected" if offload_dir else ""


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(4 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


# ---- the record --------------------------------------------------------------


COLUMNS = ("taken", "exposure", "wide", "sky", "noise", "stars", "hfr", "ecc", "snr")


class Grades:
    """Every sub measured, and what was decided about it."""

    def __init__(self, path: str):
        self._path = path
        self._lock = threading.Lock()
        with self._db() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS subs (
                    folder TEXT NOT NULL, file TEXT NOT NULL,
                    size INTEGER, taken REAL, exposure REAL, wide INTEGER,
                    sky REAL, noise REAL, stars INTEGER, hfr REAL, ecc REAL, snr REAL,
                    measured_at REAL, verdict TEXT NOT NULL DEFAULT 'pending',
                    grade TEXT, score INTEGER, reasons TEXT, decided_at REAL,
                    moved_to TEXT, sha256 TEXT, error TEXT,
                    PRIMARY KEY (folder, file))"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS subs_taken ON subs (folder, taken)")
            have = {r[1] for r in db.execute("PRAGMA table_info(subs)")}
            # A person's call on the Quality page: 'confirmed' (failed, rightly), 'kept'
            # (failed, put back) or 'failed' (failed by hand). Never undone by the rules.
            for col, kind in (("reviewed", "TEXT"), ("reviewed_at", "REAL")):
                if col not in have:
                    db.execute(f"ALTER TABLE subs ADD COLUMN {col} {kind}")

    def _db(self):
        db = sqlite3.connect(self._path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def known(self) -> dict:
        """(folder, file) -> (verdict, moved_to, size, sha256) of every sub recorded."""
        with self._lock, self._db() as db:
            return {
                (r["folder"], r["file"]): (r["verdict"], r["moved_to"], r["size"], r["sha256"])
                for r in db.execute("SELECT folder, file, verdict, moved_to, size, sha256 FROM subs")
            }

    def add(self, folder, file, size, values: dict, when):
        cols = ["folder", "file", "size", "measured_at", *values]
        with self._lock, self._db() as db:
            db.execute(
                f"INSERT OR REPLACE INTO subs ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                (folder, file, size, when, *values.values()),
            )

    def folder(self, folder) -> list[dict]:
        with self._lock, self._db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM subs WHERE folder=? ORDER BY taken", (folder,))]

    def folders(self) -> list[str]:
        with self._lock, self._db() as db:
            return [r[0] for r in db.execute("SELECT DISTINCT folder FROM subs")]

    def folders_pending(self) -> list[str]:
        with self._lock, self._db() as db:
            return [r[0] for r in db.execute("SELECT DISTINCT folder FROM subs WHERE verdict='pending'")]

    def set(self, folder, file, **values):
        with self._lock, self._db() as db:
            db.execute(
                f"UPDATE subs SET {','.join(f'{k}=?' for k in values)} WHERE folder=? AND file=?",
                (*values.values(), folder, file),
            )

    def counts_between(self, folders, wide: int, start: float, end: float) -> dict:
        """Verdicts of the subs of these folders taken between start and end."""
        if not folders:
            return {}
        marks = ",".join("?" * len(folders))
        with self._lock, self._db() as db:
            return {
                r[0]: r[1]
                for r in db.execute(
                    f"SELECT verdict, COUNT(*) FROM subs WHERE folder IN ({marks}) AND wide=? AND taken BETWEEN ? AND ? GROUP BY verdict",
                    (*folders, wide, start, end),
                )
            }

    def summary(self, since: float = 0.0) -> list[dict]:
        """Per folder and night: counts by verdict and grade, failures by reason, median HFR."""
        with self._lock, self._db() as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM subs WHERE taken >= ? ORDER BY folder, taken", (since,))]
        groups = {}
        for r in rows:
            night = night_of(r["taken"])
            g = groups.setdefault((r["folder"], night), {"folder": r["folder"], "night": night, "subs": 0, "good": 0,
                                                          "rejected": 0, "pending": 0, "grades": {}, "reasons": {}, "hfr": []})
            g["subs"] += 1
            verdict = r["verdict"]
            if verdict in ("good", "rejected", "pending"):
                g[verdict] += 1
            if r["grade"]:
                g["grades"][r["grade"]] = g["grades"].get(r["grade"], 0) + 1
            for why in (r["reasons"] or "").split(","):
                if why:
                    g["reasons"][why] = g["reasons"].get(why, 0) + 1
            if verdict == "good" and r["hfr"]:
                g["hfr"].append(r["hfr"])
        out = []
        for g in groups.values():
            g["hfr"] = _median(g["hfr"])
            out.append(g)
        return sorted(out, key=lambda g: (g["night"], g["folder"]), reverse=True)

    def totals(self) -> dict:
        with self._lock, self._db() as db:
            return {r[0]: r[1] for r in db.execute("SELECT verdict, COUNT(*) FROM subs GROUP BY verdict")}

    def get(self, folder, file) -> dict | None:
        with self._lock, self._db() as db:
            row = db.execute("SELECT * FROM subs WHERE folder=? AND file=?", (folder, file)).fetchone()
            return dict(row) if row else None

    def all(self) -> list[dict]:
        with self._lock, self._db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM subs ORDER BY folder, taken")]

    def review_counts(self) -> dict:
        with self._lock, self._db() as db:
            row = db.execute(
                """SELECT
                    COUNT(*) FILTER (WHERE verdict='rejected' AND reviewed IS NULL) AS waiting,
                    COUNT(*) FILTER (WHERE verdict='rejected') AS failed,
                    COUNT(*) FILTER (WHERE reviewed='kept') AS kept,
                    COUNT(*) FILTER (WHERE verdict='good' AND grade='C' AND reviewed IS NULL) AS borderline
                FROM subs"""
            ).fetchone()
            return dict(row)

    def review_list(self, kind: str, folder: str = "", night: str = "", limit: int = 48, offset: int = 0):
        """Subs for the review gate, newest first, and how many there are in all.

        kind: 'waiting' (failed, not yet looked at), 'failed', 'kept' (put back by hand)
        or 'borderline' (passed with a C)."""
        where = {
            "waiting": "verdict='rejected' AND reviewed IS NULL",
            "failed": "verdict='rejected'",
            "kept": "reviewed='kept'",
            "borderline": "verdict='good' AND grade='C' AND reviewed IS NULL",
        }.get(kind, "verdict='rejected' AND reviewed IS NULL")
        args = []
        if folder:
            where += " AND folder=?"
            args.append(folder)
        with self._lock, self._db() as db:
            rows = [dict(r) for r in db.execute(f"SELECT * FROM subs WHERE {where} ORDER BY taken DESC", args)]
        if night:
            rows = [r for r in rows if night_of(r["taken"]) == night]
        return rows[offset : offset + limit], len(rows)


# ---- the grader --------------------------------------------------------------


class SubGrader:
    """One grading pass at a time, run after each storage manager pass."""

    def __init__(self, grades: Grades, settings, session_log=None, manifest=None, clock=time.time,
                 logger=None, workers: int = 4, measure_fn=None):
        self._grades = grades
        self._settings = settings  # -> roof.config.Settings
        self._session_log = session_log
        self._manifest = manifest  # roof.offload.Manifest, to follow moved copies
        self._clock = clock
        self._log = logger or logging.getLogger("roof")
        self._workers = workers
        self._measure = measure_fn or measure
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()  # one pass, re-judge or review action at a time
        self._status = {"state": "off", "measured": 0, "to_measure": 0, "rejected": 0, "last_pass": None, "error": ""}

    def status(self) -> dict:
        with self._lock:
            out = dict(self._status)
        try:
            out["totals"] = self._grades.totals()
        except Exception:
            out["totals"] = {}
        return out

    def _set(self, **values):
        with self._lock:
            self._status.update(values)

    def _roots(self, s):
        root = os.path.expanduser(s.offload_dir or "")
        return root, os.path.expanduser(s.sub_rejected_dir or "") or default_rejected_dir(root)

    def run(self) -> dict:
        """Measure new subs, judge them, move the failures, count them against their runs."""
        with self._run_lock:
            return self._run()

    def _run(self) -> dict:
        s = self._settings()
        root = os.path.expanduser(s.offload_dir or "")
        if not s.subgrade_enabled or not root or not os.path.isdir(root):
            self._set(state="off")
            return {}
        rejected_root = os.path.expanduser(s.sub_rejected_dir or "") or default_rejected_dir(root)
        self._set(state="measuring", measured=0, to_measure=0, rejected=0, error="")
        done = {"measured": 0, "rejected": 0, "good": 0, "duplicates": 0}
        try:
            new = self._find_new(root, rejected_root, done)
            self._set(to_measure=len(new))
            self._measure_all(root, new, done)
            self._set(state="judging")
            self._judge(root, rejected_root, s.subgrade_move, done, Rules.from_settings(s))
            self._count_runs()
        except Exception as e:
            self._log.warning("subgrade: pass failed: %s", e)
            self._set(state="error", error=str(e)[:200])
            return done
        self._set(state="idle", last_pass=self._clock())
        if done["measured"] or done["rejected"]:
            self._log.info("subgrade: measured %d sub(s); %d good, %d failed", done["measured"], done["good"], done["rejected"])
        return done

    def _find_new(self, root, rejected_root, done) -> list[tuple[str, str, int]]:
        known = self._grades.known()
        now = self._clock()
        new = []
        for folder in sorted(os.listdir(root)):
            path = os.path.join(root, folder)
            if not SUB_FOLDER.match(folder) or not os.path.isdir(path):
                continue
            for name in os.listdir(path):
                if not name.endswith(".fit") or name.startswith(SKIP_PREFIX) or name.endswith(PARTIAL):
                    continue
                full = os.path.join(path, name)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                if now - st.st_mtime < FRESH_S:
                    continue
                record = known.get((folder, name))
                if record is None:
                    new.append((folder, name, st.st_size))
                elif record[0] == "rejected" and record[1] and os.path.exists(record[1]):
                    self._drop_duplicate(full, record, done)
        return new

    def _drop_duplicate(self, path, record, done):
        """A failed sub copied back in (by another copier): remove it if it's the same bytes."""
        _, moved_to, size, digest = record
        try:
            if os.path.getsize(path) == size and digest and _sha256(path) == digest:
                for p in companions(path):
                    os.remove(p)
                    # The storage manager may have been the one to copy it back: point its
                    # record at the moved copy again, or it copies it in every pass.
                    kept = os.path.join(os.path.dirname(moved_to), os.path.basename(p))
                    if self._manifest is not None and os.path.exists(kept):
                        self._manifest.relocate(p, kept)
                done["duplicates"] += 1
        except OSError as e:
            self._log.warning("subgrade: could not remove the copy of failed %s: %s", path, e)

    def _measure_all(self, root, new, done):
        def one(item):
            folder, name, size = item
            try:
                return item, self._measure(os.path.join(root, folder, name)), None
            except Exception as e:
                return item, None, str(e)[:200]

        with ThreadPoolExecutor(max_workers=self._workers) as pool:
            for (folder, name, size), values, error in pool.map(one, new):
                now = self._clock()
                if values is None:
                    self._grades.add(folder, name, size, {"verdict": "unreadable", "error": error}, now)
                    self._log.warning("subgrade: could not read %s/%s: %s", folder, name, error)
                else:
                    self._grades.add(folder, name, size, {**values, "verdict": "pending"}, now)
                done["measured"] += 1
                with self._lock:
                    self._status["measured"] += 1

    def _judge(self, root, rejected_root, move, done, rules=RULES):
        now = self._clock()
        for folder in self._grades.folders_pending():
            subs = self._grades.folder(folder)
            for wide in sorted({s["wide"] or 0 for s in subs}):
                mine = [s for s in subs if (s["wide"] or 0) == wide and s["taken"] is not None]
                history = [s for s in mine if s["verdict"] == "good"]
                for sub, verdict, why, grade, score in decide(mine, history, now, rules):
                    values = dict(verdict=verdict, grade=grade, score=score, reasons=",".join(why), decided_at=now)
                    if verdict == "rejected":
                        done["rejected"] += 1
                        with self._lock:
                            self._status["rejected"] += 1
                        if move:
                            values.update(self._move(root, rejected_root, folder, sub["file"], why, now))
                    else:
                        done["good"] += 1
                    self._grades.set(folder, sub["file"], **values)

    def _move(self, root, rejected_root, folder, file, why, now) -> dict:
        source = os.path.join(root, folder, file)
        if not os.path.exists(source):
            return {}
        dest_dir = os.path.join(rejected_root, folder)
        os.makedirs(dest_dir, exist_ok=True)
        digest = _sha256(source)
        moved = None
        for path in companions(source):
            dest = os.path.join(dest_dir, os.path.basename(path))
            if os.path.exists(dest):
                continue  # never overwrite
            shutil.move(path, dest)
            if path == source:
                moved = dest
            if self._manifest is not None:
                try:
                    self._manifest.relocate(path, dest)
                except Exception as e:
                    self._log.warning("subgrade: could not update the storage record for %s: %s", path, e)
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
        try:
            with open(os.path.join(rejected_root, LOG_NAME), "a") as f:
                f.write(f"{stamp}  {folder}/{file}  {', '.join(REASONS.get(w, w) for w in why)}\n")
        except OSError:
            pass
        return {"moved_to": moved, "sha256": digest} if moved else {}

    def _note(self, rejected_root, line):
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(self._clock()))
        try:
            os.makedirs(rejected_root, exist_ok=True)
            with open(os.path.join(rejected_root, LOG_NAME), "a") as f:
                f.write(f"{stamp}  {line}\n")
        except OSError:
            pass

    def _restore(self, root, folder, row) -> bool:
        """Move a failed sub and its pictures back into the folder. False if it can't."""
        moved = row.get("moved_to")
        if not moved:
            return os.path.exists(os.path.join(root, folder, row["file"]))
        if not os.path.exists(moved):
            return os.path.exists(os.path.join(root, folder, row["file"]))
        dest_dir = os.path.join(root, folder)
        os.makedirs(dest_dir, exist_ok=True)
        for path in companions(moved):
            dest = os.path.join(dest_dir, os.path.basename(path))
            if os.path.exists(dest):
                continue  # already back (copied in again); never overwrite
            shutil.move(path, dest)
            if self._manifest is not None:
                try:
                    self._manifest.relocate(path, dest)
                except Exception as e:
                    self._log.warning("subgrade: could not update the storage record for %s: %s", path, e)
        return True

    def _reference(self, folder, wide) -> dict:
        subs = [s for s in self._grades.folder(folder) if (s["wide"] or 0) == (wide or 0) and s["verdict"] != "unreadable"]
        good = [s for s in subs if s["verdict"] == "good"]
        return reference(good if len(good) >= HISTORY_MIN else subs)

    def keep(self, folder, file) -> str:
        """Put a failed sub back: it counts, and the rules never fail it again."""
        with self._run_lock:
            row = self._grades.get(folder, file)
            if row is None or row["verdict"] != "rejected":
                return f"{file} isn't a failed sub."
            root, rejected_root = self._roots(self._settings())
            if not self._restore(root, folder, row):
                return f"{file} isn't in {rejected_root} any more, so it can't be put back."
            grade, score = letter(row, self._reference(folder, row["wide"]))
            self._grades.set(folder, file, verdict="good", grade=grade, score=score, moved_to=None,
                             reviewed="kept", reviewed_at=self._clock())  # fmt: skip
            self._note(rejected_root, f"{folder}/{file}  kept by hand (was {', '.join(REASONS.get(w, w) for w in (row['reasons'] or '').split(',') if w)})")
            self._count_runs()
            return f"Kept {file}: it's back in {folder} and counts."

    def fail(self, folder, file) -> str:
        """Fail a sub the rules passed."""
        with self._run_lock:
            row = self._grades.get(folder, file)
            if row is None or row["verdict"] != "good":
                return f"{file} isn't a passed sub."
            s = self._settings()
            root, rejected_root = self._roots(s)
            values = dict(verdict="rejected", grade="F", score=0, reasons="hand", reviewed="failed", reviewed_at=self._clock())
            if s.subgrade_move:
                values.update(self._move(root, rejected_root, folder, file, ["hand"], self._clock()))
            self._grades.set(folder, file, **values)
            self._count_runs()
            return f"Failed {file}" + (f" and moved it to {rejected_root}." if values.get("moved_to") else ".")

    def confirm(self, items) -> int:
        """Mark failed subs as looked at and rightly failed. Returns how many."""
        n = 0
        with self._run_lock:
            for folder, file in items:
                row = self._grades.get(folder, file)
                if row and row["verdict"] == "rejected" and not row.get("reviewed"):
                    self._grades.set(folder, file, reviewed="confirmed", reviewed_at=self._clock())
                    n += 1
        return n

    def _rejudged(self, rules: Rules) -> list[tuple[dict, str, list[str], str, int]]:
        """Every decided sub not reviewed by hand, judged again with these rules."""
        out = []
        subs = [s for s in self._grades.all() if s["verdict"] != "unreadable" and s["taken"] is not None]
        groups = {}
        for s in subs:
            groups.setdefault((s["folder"], s["wide"] or 0), []).append(s)
        for mine in groups.values():
            again = []
            for s in mine:
                s = dict(s, was=s["verdict"])
                # Only decided subs not reviewed by hand are judged; the rest stay as they are.
                s["verdict"] = "pending" if s["was"] in ("good", "rejected") and not s.get("reviewed") else "wait"
                again.append(s)
            out += decide(again, [], float("inf"), rules)
        return out

    def preview(self, rules: Rules) -> dict:
        """What these rules would do to the subs graded so far, without doing it."""
        newly_failed, back, failed, by_reason = [], [], 0, {}
        for sub, verdict, why, _, _ in self._rejudged(rules):
            if verdict == "rejected":
                failed += 1
                for w in why:
                    by_reason[w] = by_reason.get(w, 0) + 1
                if sub["was"] == "good":
                    newly_failed.append(sub)
            elif sub["was"] == "rejected":
                back.append(sub)
        hand = sum(1 for s in self._grades.all() if s.get("reviewed") in ("kept", "failed"))
        return {
            "failed": failed,
            "newly_failed": len(newly_failed),
            "back": len(back),
            "by_reason": {REASONS[k]: n for k, n in sorted(by_reason.items(), key=lambda kv: -kv[1])},
            "hand": hand,
        }

    def rejudge(self) -> dict:
        """Judge every graded sub again with the rules as saved, moving subs either way."""
        with self._run_lock:
            s = self._settings()
            root, rejected_root = self._roots(s)
            rules = Rules.from_settings(s)
            self._set(state="judging")
            done = {"failed": 0, "back": 0, "unchanged": 0}
            now = self._clock()
            try:
                for sub, verdict, why, grade, score in self._rejudged(rules):
                    folder, file = sub["folder"], sub["file"]
                    values = dict(verdict=verdict, grade=grade, score=score, reasons=",".join(why), decided_at=now)
                    if verdict == "rejected" and sub["was"] == "good":
                        if s.subgrade_move:
                            values.update(self._move(root, rejected_root, folder, file, why, now))
                        done["failed"] += 1
                    elif verdict == "rejected" and s.subgrade_move and not sub.get("moved_to"):
                        values.update(self._move(root, rejected_root, folder, file, why, now))
                    elif verdict == "good" and sub["was"] == "rejected":
                        if not self._restore(root, folder, sub):
                            continue  # its file is gone; leave it failed
                        values["moved_to"] = None
                        self._note(rejected_root, f"{folder}/{file}  passes the rules as changed")
                        done["back"] += 1
                    else:
                        done["unchanged"] += 1
                    self._grades.set(folder, file, **values)
                self._count_runs()
            except Exception as e:
                self._log.warning("subgrade: re-judging failed: %s", e)
                self._set(state="error", error=str(e)[:200])
                return done
            self._set(state="idle", last_pass=self._clock())
            self._log.info("subgrade: re-judged with changed rules: %d newly failed, %d back", done["failed"], done["back"])
            return done

    def image(self, folder, file, kind="view"):
        """A sub's saved picture (the scope's .jpg, or its thumbnail), wherever it is now."""
        row = self._grades.get(folder, file)
        if row is None:
            return None
        root, _ = self._roots(self._settings())
        fit = row.get("moved_to") if row.get("moved_to") and os.path.exists(row["moved_to"]) else os.path.join(root, folder, file)
        stem = fit[: -len(".fit")]
        path = f"{stem}_thn.jpg" if kind == "thumb" else f"{stem}.jpg"
        return path if os.path.exists(path) else None

    def _count_runs(self):
        """Note on each logged run how many of its subs were graded, and failed."""
        log = self._session_log
        if log is None:
            return
        folders = {}
        for folder in self._grades.folders():
            key = folder_target(folder)
            if key:
                folders.setdefault(key, []).append(folder)
        for row in log.rows():
            mine = folders.get(row.get("target"))
            if not mine or "started" not in row:
                continue
            wide = 1 if row.get("camera") == "wide" else 0
            end = row.get("last_seen", row["started"]) + (row.get("exposure_s") or 0) + 120
            counts = self._grades.counts_between(mine, wide, row["started"] - 120, end)
            graded = counts.get("good", 0) + counts.get("rejected", 0)
            if not graded:
                continue
            rejected = counts.get("rejected", 0)
            if row.get("subs_graded") != graded or row.get("subs_rejected") != rejected:
                log.mark(row, subs_graded=graded, subs_rejected=rejected)


def panel(settings, grades: Grades | None, status: dict, nights: int = 7, now: float | None = None) -> dict:
    """What the Quality page (and the Automation page's summary) shows of the grader."""
    now = time.time() if now is None else now
    rows = []
    if grades is not None:
        try:
            rows = grades.summary(since=now - nights * 86400)
        except Exception:
            rows = []
    for r in rows:
        r["label"] = SUB_FOLDER.match(r["folder"]).group("name") if SUB_FOLDER.match(r["folder"]) else r["folder"]
        r["reason_text"] = ", ".join(f"{n} {REASONS.get(k, k)}" for k, n in sorted(r["reasons"].items(), key=lambda kv: -kv[1]))
        r["grade_text"] = " ".join(f"{g}:{r['grades'][g]}" for g in "ABC" if r["grades"].get(g))
    totals = status.get("totals") or {}
    waiting = 0
    if grades is not None:
        try:
            waiting = grades.review_counts().get("waiting", 0)
        except Exception:
            pass
    state = status.get("state", "off")
    if state == "measuring" and status.get("to_measure"):
        headline = f"Measuring subs: {status.get('measured', 0):,} of {status['to_measure']:,}"
    elif state == "judging":
        headline = "Judging the subs just measured"
    elif state == "error":
        headline = "Stopped by an error"
    elif not settings.subgrade_enabled:
        headline = "Off. Subs are kept as they come."
    else:
        headline = "Up to date" + (
            f". Last graded {time.strftime('%Y-%m-%d %H:%M', time.localtime(status['last_pass']))}" if status.get("last_pass") else ""
        )
    return {
        "enabled": settings.subgrade_enabled,
        "move": settings.subgrade_move,
        "rejected_dir": os.path.expanduser(settings.sub_rejected_dir or "") or default_rejected_dir(settings.offload_dir),
        "headline": headline,
        "error": status.get("error", ""),
        "good": totals.get("good", 0),
        "rejected": totals.get("rejected", 0),
        "pending": totals.get("pending", 0),
        "unreadable": totals.get("unreadable", 0),
        "waiting": waiting,
        "rows": rows,
    }
