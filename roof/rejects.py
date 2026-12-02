"""Move the stacks of unusable runs out of the share, so the mirror never copies them.

A run graded unusable (see sessions.unusable_reason) can't go into a stack of the
nights, and its saved stack only clutters what gets processed. Its stack (the .fit,
the .jpg and the thumbnail) is moved out of the scope's MyWorks folder into a Rejected
folder beside it, and the same files out of the local mirror if it already copied them.
Files are only ever moved, never deleted, so a wrong grade is undone by moving them back.

Only runs in the session log, of a listed target, and ended long enough ago for their
grade to be final, are touched. A file another, usable run also claims is left alone.
"""

import os
import shutil
import time

from roof import coverage
from roof.sessions import COVERAGE_GIVE_UP_S, COVERAGE_WAIT_S, base_name, camera_of, counted_camera

LOG_NAME = "rejected.log"


def default_rejected_dir(image_dir: str) -> str:
    """A Rejected folder beside the share's MyWorks folder."""
    image_dir = os.path.expanduser(image_dir or "").rstrip("/")
    return os.path.join(os.path.dirname(image_dir), "Rejected") if image_dir else ""


def default_mirror_rejected_dir(mirror_dir: str) -> str:
    mirror_dir = os.path.expanduser(mirror_dir or "").rstrip("/")
    return f"{mirror_dir} Rejected" if mirror_dir else ""


def stack_files(jpg_path: str) -> list[str]:
    """A saved stack's files: the .jpg, its .fit and its thumbnail, those that exist."""
    stem = jpg_path[: -len(".jpg")] if jpg_path.endswith(".jpg") else os.path.splitext(jpg_path)[0]
    return [p for p in (f"{stem}.fit", f"{stem}.jpg", f"{stem}_thn.jpg") if os.path.exists(p)]


def _move(files: list[str], dest_root: str) -> list[str]:
    """Move files into dest_root/<their folder name>/. Returns what moved."""
    moved = []
    for path in files:
        dest_dir = os.path.join(dest_root, os.path.basename(os.path.dirname(path)))
        dest = os.path.join(dest_dir, os.path.basename(path))
        if os.path.exists(dest):
            continue  # never overwrite; leave it for a look by hand
        os.makedirs(dest_dir, exist_ok=True)
        shutil.move(path, dest)
        moved.append(dest)
    return moved


def _note(dest_root: str, line: str) -> None:
    try:
        with open(os.path.join(dest_root, LOG_NAME), "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _final(target, row, now) -> bool:
    """Whether a run's grade won't change: it ended a while ago, and a framed run has
    been judged on its image (or given up on)."""
    ended = row.get("last_seen", 0)
    if now - ended < COVERAGE_WAIT_S:
        return False
    if target.framed and row.get("scale", 1.0) > 1.0 and "covered" not in row:
        return now - ended >= COVERAGE_GIVE_UP_S
    return True


def plan(log, targets, image_dir: str, mirror_dir: str = "", now: float | None = None, find=None) -> list[dict]:
    """What reject() would move: one entry per unusable run with a stack still in place.

    Each is {"row", "target", "reason", "share": [paths], "mirror": [paths]}."""
    now = time.time() if now is None else now
    find = find or coverage.run_stack
    listed = {base_name(t.name): t for t in targets}
    usable_paths, candidates = set(), []
    for row in log.rows():
        target = listed.get(row["target"])
        if target is None or camera_of(row) != counted_camera(target):
            continue
        ended = row.get("last_seen", 0)
        name = row.get("name") or row["target"]
        reason = log.reason(target, row)
        if reason is None:
            for root in (image_dir, mirror_dir):
                path = find(root, name, ended) if root else None
                if path:
                    usable_paths.add(os.path.basename(path))
            continue
        if "rejected" in row or not _final(target, row, now):
            continue
        share = find(image_dir, name, ended) if image_dir else None
        mirror = find(mirror_dir, name, ended) if mirror_dir else None
        candidates.append({"row": row, "target": target, "reason": reason, "share": share, "mirror": mirror})
    out = []
    for c in candidates:
        files = {}
        for where in ("share", "mirror"):
            path = c[where]
            files[where] = [] if not path or os.path.basename(path) in usable_paths else stack_files(path)
        out.append({**c, **files})
    return out


def reject(log, targets, image_dir: str, rejected_dir: str = "", mirror_dir: str = "",
           mirror_rejected_dir: str = "", now: float | None = None, find=None) -> list[dict]:
    """Move unusable runs' stacks out of the share and the mirror. Returns what was done.

    A run whose stack isn't found is marked done once the share has had its give-up
    time to show it, so it isn't looked for forever."""
    now = time.time() if now is None else now
    rejected_dir = rejected_dir or default_rejected_dir(image_dir)
    mirror_rejected_dir = mirror_rejected_dir or default_mirror_rejected_dir(mirror_dir)
    done = []
    for item in plan(log, targets, image_dir, mirror_dir, now, find):
        row = item["row"]
        moved = []
        if item["share"] and rejected_dir:
            moved += _move(item["share"], rejected_dir)
        if item["mirror"] and mirror_rejected_dir:
            moved += _move(item["mirror"], mirror_rejected_dir)
        if not moved and now - row.get("last_seen", 0) < COVERAGE_GIVE_UP_S:
            continue  # its stack may not have been saved or synced yet
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
        for root, files in ((rejected_dir, item["share"]), (mirror_rejected_dir, item["mirror"])):
            if files and root:
                _note(root, f"{stamp}  {row.get('night')}  {row.get('name')}  {os.path.basename(files[0])}  {item['reason']}")
        log.mark(row, rejected={"reason": item["reason"], "at": now, "files": [os.path.basename(p) for p in moved]})
        done.append({**item, "moved": moved})
    return done
