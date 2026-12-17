"""Storage manager: copy the scope's images to a folder on this computer, check each
copy, then clear them off the scope so its storage never fills.

The scope's MyWorks folder (stacks and, with frame saving on, the ``<target>_sub``
folders of subs) goes to ``offload_dir``, keeping its folder layout. The Rejected
folder beside it (stacks of unusable runs, see roof.rejects) is left alone: those
stacks aren't wanted here, and they are small.

A file on the scope is only removed when all of these hold:

* its copy was written here and read back, and the SHA-256 of the bytes read from the
  scope matches the SHA-256 of the copy as it sits on this disk;
* the file on the scope still has the size and modified time it had when it was copied
  (so a file the scope rewrote, like a stack it added to, is copied again first);
* the copy is still here, with the same size and hash, just before the removal;
* it is older than ``offload_keep_h``, so the Discord stack picture, the framing check
  and the reject mover (all of which read the share) have finished with it;
* the scope isn't imaging.

When the scope's free space falls below ``storage_alert_gb`` the hold time and the
imaging check give way, oldest files first, but never for a file written in the last
hour, so the run in progress is never touched.

A copy is never overwritten. When a file is already in the folder (copied by another
tool, say) with the same bytes it counts as copied; with different bytes it is left
alone and reported, and the scope's file stays.

What was copied is kept in a small SQLite file beside the other roof state. The
manager runs on a thread of its own: a share that stops answering holds up nothing else.
"""

import hashlib
import logging
import os
import shutil
import sqlite3
import threading
import time


PASS_EVERY_S = 15 * 60  # how often a pass starts, when nothing asks sooner
SETTLE_S = 10 * 60  # a file this recently written may still be being written
EMERGENCY_MIN_AGE_S = 3600  # with the scope nearly full, still never touch files newer than this
LOCAL_RESERVE_BYTES = 2 * 1024**3  # stop copying before this computer's disk gets this full
CHUNK = 4 * 1024 * 1024
PARTIAL = ".offload-partial"
SKIP_NAMES = {".DS_Store", "Thumbs.db", ".localized"}
IDLE_VIEW_STAGES = {"", "None", "ContinuousExposure"}

SHARE = "share"


def _skip(name: str) -> bool:
    return name in SKIP_NAMES or name.startswith("._") or name.endswith(PARTIAL)


def sha256_of(path: str, progress=None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
            if progress:
                progress(len(chunk))
    return h.hexdigest()


def inside(path: str, root: str) -> bool:
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def check_destination(dest: str, sources: list[str]) -> str | None:
    """Why dest can't take the copies, or None if it can."""
    if not dest:
        return "no folder is set"
    if not os.path.isdir(dest):
        return f"{dest} isn't a folder on this computer"
    if not os.access(dest, os.W_OK):
        return f"{dest} can't be written to"
    for source in sources:
        if source and (inside(dest, source) or inside(source, dest)):
            return f"{dest} overlaps the scope's folder {source}"
    if dest.startswith("/Volumes/EMMC Images"):
        return f"{dest} is on the scope's own share"
    return None


class Manifest:
    """What has been copied and checked, and what has been cleared off the scope."""

    def __init__(self, path: str):
        self._path = path
        self._lock = threading.Lock()
        with self._db() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS files (
                    root TEXT NOT NULL, rel TEXT NOT NULL,
                    size INTEGER NOT NULL, mtime REAL NOT NULL,
                    sha256 TEXT, dest TEXT, copied_at REAL, deleted_at REAL,
                    conflict TEXT,
                    PRIMARY KEY (root, rel))"""
            )

    def _db(self):
        db = sqlite3.connect(self._path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def get(self, root, rel):
        with self._lock, self._db() as db:
            row = db.execute("SELECT * FROM files WHERE root=? AND rel=?", (root, rel)).fetchone()
            return dict(row) if row else None

    def put(self, root, rel, **values):
        cols = ["root", "rel", *values]
        with self._lock, self._db() as db:
            db.execute(
                f"INSERT OR REPLACE INTO files ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                (root, rel, *values.values()),
            )

    def relocate(self, old_dest, new_dest):
        """A copy was moved here (a failed sub, see roof.subgrade): follow it, so the
        scope's file is still checked against it and cleared, and not copied again."""
        with self._lock, self._db() as db:
            db.execute("UPDATE files SET dest=? WHERE dest=?", (new_dest, old_dest))

    def mark_deleted(self, root, rel, when):
        with self._lock, self._db() as db:
            db.execute("UPDATE files SET deleted_at=? WHERE root=? AND rel=?", (when, root, rel))

    def totals(self) -> dict:
        with self._lock, self._db() as db:
            row = db.execute(
                """SELECT
                    COUNT(*) FILTER (WHERE sha256 IS NOT NULL) AS copied,
                    COALESCE(SUM(size) FILTER (WHERE sha256 IS NOT NULL), 0) AS copied_bytes,
                    COUNT(*) FILTER (WHERE deleted_at IS NOT NULL) AS cleared,
                    COALESCE(SUM(size) FILTER (WHERE deleted_at IS NOT NULL), 0) AS cleared_bytes,
                    COUNT(*) FILTER (WHERE conflict IS NOT NULL AND deleted_at IS NULL) AS conflicts
                FROM files"""
            ).fetchone()
            return dict(row)


class Offloader:
    """One pass at a time over the scope's folders: copy, check, clear."""

    def __init__(self, manifest: Manifest, settings, folders, busy, free_gb=None, clock=time.time, logger=None, after_pass=None):
        self._manifest = manifest
        self._settings = settings  # -> roof.config.Settings
        self._folders = folders  # -> (MyWorks path where it's mounted now, or "")
        self._busy = busy  # -> True while the scope is imaging (or might be)
        self._free_gb = free_gb or _disk_free_gb
        self._clock = clock
        self._log = logger or logging.getLogger("roof")
        self._after_pass = after_pass  # run on this thread after each pass (the sub grader)
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._thread = None
        self._status = {"state": "off", "last_pass": None, "error": "", "run": {}}

    # ---- the thread -------------------------------------------------------

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="Offload", daemon=True)
            self._thread.start()

    def poke(self):
        self._wake.set()

    def _loop(self):
        while True:
            try:
                if self._settings().offload_enabled:
                    self.run_pass()
                else:
                    self._set(state="off")
            except Exception as e:  # never let the thread die
                self._log.warning("offload: pass failed: %s", e)
                self._set(state="error", error=str(e)[:200])
            if self._after_pass is not None:
                try:
                    self._after_pass()
                except Exception as e:
                    self._log.warning("offload: after the pass: %s", e)
            self._wake.wait(PASS_EVERY_S)
            self._wake.clear()

    def status(self) -> dict:
        with self._lock:
            out = dict(self._status)
            out["run"] = dict(out.get("run") or {})
        try:
            out["totals"] = self._manifest.totals()
        except Exception:
            out["totals"] = {}
        return out

    def _set(self, **values):
        with self._lock:
            self._status.update(values)

    def _count(self, key, n=1):
        with self._lock:
            p = self._status.setdefault("run", {})
            p[key] = p.get(key, 0) + n

    def _step(self, action="", rel="", size=0):
        """What the pass is doing to which file, for the page."""
        self._set(action=action, current=rel, current_size=size, current_bytes=0)

    def _progress(self, n, from_scope=False):
        """n more bytes of the current file read; from_scope counts toward the read speed."""
        with self._lock:
            self._status["current_bytes"] = self._status.get("current_bytes", 0) + n
            if from_scope:
                p = self._status.setdefault("run", {})
                p["read_bytes"] = p.get("read_bytes", 0) + n

    # ---- a pass -----------------------------------------------------------

    def pairs(self, s) -> list[tuple[str, str, str]]:
        """(root key, folder on the scope, folder here) for each folder handled."""
        share = self._folders() or ""
        dest = os.path.expanduser(s.offload_dir or "")
        if not share or not dest:
            return []
        return [(SHARE, share, dest)]

    def run_pass(self):
        s = self._settings()
        started = self._clock()
        self._set(state="listing", error="", run={"started": started, "found": 0})
        self._step()
        pairs = self.pairs(s)
        if not pairs:
            self._set(state="waiting", error="the scope's MyWorks folder or the destination isn't set")
            return
        problem = check_destination(pairs[0][2], [p[1] for p in pairs])
        if problem or not os.path.isdir(pairs[0][1]):
            self._set(state="waiting", error=problem or f"the scope's folder {pairs[0][1]} isn't connected")
            return
        share_free = self._free_gb(pairs[0][1])
        self._set(scope_free_gb=share_free, local_free_gb=self._free_gb(pairs[0][2]))
        low = share_free is not None and share_free < s.storage_alert_gb
        files = []
        for root, src, dest in pairs:
            if os.path.isdir(src):
                files += [(root, src, dest, *f) for f in self._list(src, lambda: self._count("found"))]
        files.sort(key=lambda f: f[5])  # oldest first: they're the first that may go
        with self._lock:
            run = self._status["run"]
            run.update(listed_at=self._clock(), files=len(files), bytes=sum(f[4] for f in files), done=0, done_bytes=0)
            self._status["state"] = "copying"
        for root, src, dest, rel, size, mtime in files:
            self._count("done")
            self._count("done_bytes", size)
            s = self._settings()
            if not s.offload_enabled:
                self._set(state="off")
                return
            now = self._clock()
            if now - mtime < SETTLE_S:
                self._count("settling")
                continue
            try:
                record = self._copy(root, src, dest, rel, size, mtime)
                if record and s.offload_delete:
                    busy = self._busy()
                    old_enough = now - mtime >= s.offload_keep_h * 3600
                    if low and now - mtime >= EMERGENCY_MIN_AGE_S:
                        self._clear(root, src, dest, rel, record)
                    elif old_enough and not busy:
                        self._clear(root, src, dest, rel, record)
                    else:
                        self._count("held")
            except OSError as e:
                self._count("failed")
                self._log.warning("offload: %s/%s: %s", root, rel, e)
                self._set(error=f"{rel}: {e}"[:200])
                if getattr(e, "errno", None) == 28:  # this disk is full
                    break
        self._step("tidying up")
        if s.offload_delete and not self._busy():
            for root, src, _ in pairs:
                _remove_empty_dirs(src)
        self._step()
        self._set(state="idle", last_pass=self._clock(), scope_free_gb=self._free_gb(pairs[0][1]))
        p = self.status()["run"]
        if p.get("copied") or p.get("cleared"):
            self._log.info(
                "offload: copied %d file(s), cleared %d off the scope (%.1f GB)",
                p.get("copied", 0), p.get("cleared", 0), p.get("cleared_bytes", 0) / 1024**3,
            )

    @staticmethod
    def _list(src, found=None):
        """(relative path, size, mtime) of every file under src. A big folder over SMB
        can list a name twice, so names are de-duplicated; any it misses come next pass."""
        seen = {}
        for dirpath, dirnames, filenames in os.walk(src):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for name in filenames:
                if _skip(name):
                    continue
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, src)
                if rel in seen:
                    continue
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                seen[rel] = (st.st_size, st.st_mtime)
                if found:
                    found()
        return [(rel, size, mtime) for rel, (size, mtime) in seen.items()]

    def _copy(self, root, src, dest, rel, size, mtime):
        """Make sure a checked copy of src/rel is in dest. The manifest record when it
        is, None when it isn't (yet)."""
        source, target = os.path.join(src, rel), os.path.join(dest, rel)
        record = self._manifest.get(root, rel)
        if (
            record
            and record["sha256"]
            and record["size"] == size
            and record["mtime"] == mtime
            and record["dest"]
            and _size(record["dest"]) == size
            and (record["dest"] == target or not os.path.exists(target))
        ):
            return record
        if record and record.get("conflict") and record["size"] == size and record["mtime"] == mtime:
            if record["conflict"] == f"{_size(target)}:{_mtime(target)}":
                self._count("conflicts")
                return None  # nothing changed since it was found to differ
        if os.path.exists(target):
            return self._adopt(root, source, target, rel, size, mtime)
        free = shutil.disk_usage(_existing_parent(target)).free
        if free < size + LOCAL_RESERVE_BYTES:
            raise OSError(28, f"only {free / 1024**3:.1f} GB free here")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        partial = target + PARTIAL
        self._step("copying", rel, size)
        h, written = hashlib.sha256(), 0
        try:
            with open(source, "rb") as fin, open(partial, "wb") as fout:
                while chunk := fin.read(CHUNK):
                    h.update(chunk)
                    fout.write(chunk)
                    written += len(chunk)
                    self._progress(len(chunk), from_scope=True)
                fout.flush()
                os.fsync(fout.fileno())
            st = os.stat(source)
            if written != size or st.st_size != size or st.st_mtime != mtime:
                self._count("changed")
                return None  # it changed under the copy; try again next pass
            digest = h.hexdigest()
            self._step("checking the copy", rel, size)
            if sha256_of(partial, self._progress) != digest:
                raise OSError(f"the copy of {rel} didn't read back the same")
            os.utime(partial, (mtime, mtime))
            if os.path.exists(target):
                return None  # something else put it there meanwhile; looked at next pass
            os.replace(partial, target)
        finally:
            if os.path.exists(partial):
                os.remove(partial)
            self._step()
        record = dict(size=size, mtime=mtime, sha256=digest, dest=target, copied_at=self._clock(), deleted_at=None, conflict=None)
        self._manifest.put(root, rel, **record)
        self._count("copied")
        self._count("copied_bytes", size)
        return record

    def _adopt(self, root, source, target, rel, size, mtime):
        """A file is already at the target: count it as copied if it has the same bytes."""
        if _size(target) == size:
            try:
                self._step("comparing with the copy already here", rel, size * 2)
                same = sha256_of(source, lambda n: self._progress(n, from_scope=True)) == (
                    digest := sha256_of(target, self._progress)
                )
                st = os.stat(source)
            finally:
                self._step()
            if same and st.st_size == size and st.st_mtime == mtime:
                record = dict(size=size, mtime=mtime, sha256=digest, dest=target, copied_at=self._clock(), deleted_at=None, conflict=None)
                self._manifest.put(root, rel, **record)
                self._count("matched")
                return record
        self._manifest.put(
            root, rel, size=size, mtime=mtime, sha256=None, dest=target, copied_at=None, deleted_at=None,
            conflict=f"{_size(target)}:{_mtime(target)}",
        )
        self._log.warning("offload: %s is already in %s with different contents; left on the scope", rel, os.path.dirname(target))
        self._count("conflicts")
        return None

    def _clear(self, root, src, dest, rel, record):
        """Remove a file from the scope once its copy checks out again."""
        source = os.path.join(src, rel)
        target = record["dest"]
        if not os.access(os.path.dirname(source), os.W_OK):
            self._count("held")
            return  # mounted read only by another app
        st = os.stat(source)
        if st.st_size != record["size"] or st.st_mtime != record["mtime"]:
            return  # it changed since the copy; copied again next pass
        self._step("checking the copy before clearing", rel, record["size"])
        if _size(target) != record["size"] or sha256_of(target, self._progress) != record["sha256"]:
            self._manifest.put(root, rel, size=st.st_size, mtime=st.st_mtime, sha256=None, dest=target,
                               copied_at=None, deleted_at=None, conflict=None)
            self._log.warning("offload: the copy of %s no longer matches; copying it again", rel)
            return
        self._step("clearing off the scope", rel)
        os.remove(source)
        self._step()
        self._manifest.mark_deleted(root, rel, self._clock())
        self._count("cleared")
        self._count("cleared_bytes", record["size"])


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return None


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def _existing_parent(path):
    path = os.path.dirname(os.path.abspath(path))
    while not os.path.isdir(path) and os.path.dirname(path) != path:
        path = os.path.dirname(path)
    return path


def _disk_free_gb(path):
    try:
        return shutil.disk_usage(path).free / 1024**3
    except OSError:
        return None


def _remove_empty_dirs(root):
    """Remove folders left empty under root (never root itself)."""
    for dirpath, _, _ in sorted(os.walk(root), key=lambda w: -w[0].count(os.sep)):
        if os.path.realpath(dirpath) == os.path.realpath(root):
            continue
        try:
            names = [n for n in os.listdir(dirpath) if n not in SKIP_NAMES and not n.startswith("._")]
            if not names:
                for n in os.listdir(dirpath):
                    os.remove(os.path.join(dirpath, n))
                os.rmdir(dirpath)
        except OSError:
            pass


def busy_from(status: dict) -> bool:
    """Whether the automation's status says the scope is (or may be) imaging."""
    if status.get("phase", "idle") != "idle":
        return True
    return bool(status.get("connected")) and str(status.get("view_stage") or "") not in IDLE_VIEW_STAGES


def panel(settings, status: dict) -> dict:
    """What the Automation page's Storage manager section shows."""
    totals = status.get("totals") or {}
    p = status.get("run") or {}
    return {
        "enabled": settings.offload_enabled,
        "dir": settings.offload_dir,
        "delete": settings.offload_delete,
        "keep_h": settings.offload_keep_h,
        "floor_gb": settings.storage_alert_gb,
        "state": status.get("state", "off"),
        "current": status.get("current", ""),
        "action": status.get("action", ""),
        "progress": progress(status),
        "error": status.get("error", ""),
        "last_pass": time.strftime("%Y-%m-%d %H:%M", time.localtime(status["last_pass"])) if status.get("last_pass") else "",
        "scope_free_gb": status.get("scope_free_gb"),
        "local_free_gb": status.get("local_free_gb"),
        "run": p,
        "copied": totals.get("copied", 0),
        "copied_gb": totals.get("copied_bytes", 0) / 1024**3,
        "cleared": totals.get("cleared", 0),
        "cleared_gb": totals.get("cleared_bytes", 0) / 1024**3,
        "conflicts": totals.get("conflicts", 0),
    }


def _gb(n):
    return f"{(n or 0) / 1024**3:.1f}"


def progress(status: dict, now: float | None = None) -> dict:
    """The running pass in words and fractions, for the page's progress bars."""
    now = time.time() if now is None else now
    run = status.get("run") or {}
    state = status.get("state", "off")
    out = {"running": state in ("listing", "copying"), "headline": "", "fraction": None,
           "detail": "", "file": "", "file_fraction": None, "counts": ""}
    if state == "listing":
        out["headline"] = f"Listing the scope's files: {run.get('found', 0):,} found so far"
        out["detail"] = "Each file is a round trip to the scope, so this takes a few minutes."
    elif state == "copying":
        files, done = run.get("files", 0), run.get("done", 0)
        total, done_bytes = run.get("bytes", 0), run.get("done_bytes", 0)
        out["headline"] = f"File {done:,} of {files:,} ({_gb(done_bytes)} of {_gb(total)} GB)"
        out["fraction"] = (done_bytes / total) if total else None
        listed_at = run.get("listed_at")
        elapsed = now - listed_at if listed_at is not None else 0
        read = run.get("read_bytes", 0)
        if elapsed > 5 and read:
            out["detail"] = f"Reading from the scope at {read / elapsed / 1024**2:.1f} MB/s"
        if status.get("current"):
            size, got = status.get("current_size") or 0, status.get("current_bytes") or 0
            out["file"] = f"{(status.get('action') or 'working on').capitalize()}: {status['current']}"
            if size:
                out["file_fraction"] = min(1.0, got / size)
        elif status.get("action"):
            out["file"] = status["action"].capitalize()
    names = (("copied", "copied"), ("matched", "already here and identical"), ("cleared", "cleared off the scope"),
             ("held", "copied, waiting to clear"), ("settling", "too new to touch"),
             ("conflicts", "differ from the copy here"), ("failed", "failed"))
    counts = [f"{run[k]:,} {label}" for k, label in names if run.get(k)]
    out["counts"] = ("This pass: " + ", ".join(counts) + ".") if counts else ""
    return out
