"""Record of what actually got stacked, target by target.

Each stack run is one row, updated while it runs, so a crash loses at most a
minute. Its identity is (target, start time), and the start time comes from the
firmware's own stack clock, so an ALP restart continues the row instead of
counting the same frames twice.

Progress comes from frames stacked, not the schedule's time: on 2026-11-05 a
framed mosaic had stacked only 59% of its wall-clock time (253 of 345 frames kept
at 20 s, in 2.38 h).
"""

import json
import os
import re
import threading
from dataclasses import dataclass

SAVE_EVERY_S = 60
# A framed run is judged on its saved image once it has ended this long ago, to let the
# scope write it and the share sync it. After the give-up time it's judged on length.
# The give-up clock only runs while the MyWorks folder is connected: with the share
# unmounted, nothing could appear, so runs wait for it to come back.
COVERAGE_WAIT_S = 5 * 60
COVERAGE_GIVE_UP_S = 6 * 3600
# A run judged on length is looked at again for this long, in case its image turns up
# later (the share mounted after the give-up time, say).
COVERAGE_RECHECK_S = 3 * 86400
# Without an image to judge, a framed run counts once it has run this long.
UNJUDGED_MIN_S = 3600
# A framed run must also last one full cycle of its framing, the scope's own estimate
# for that size (roof_framing.json beside the log). A run that only swept the panels
# once comes out without black holes but too thin to stack with full ones: on
# 2026-11-19 a 27 min Sh2-171 run of a 1.025 h framing came out 1% black. The slack
# lets a run that stopped on the dot count.
CYCLE_SLACK = 0.95
# A run that drops more than this share of its frames was imaged through cloud. The
# [roof] cloud_max_dropped setting overrides it. Measured on 2026-12-01: clear runs drop
# 0-15%, the clouded Ngc 7000 of 2026-11-23 dropped 44%. Runs of fewer frames than
# CLOUD_MIN_FRAMES aren't judged on it.
CLOUD_MAX_DROPPED = 0.35
CLOUD_MIN_FRAMES = 20
# A single frame stacked for less than this is too thin to add to the others.
MIN_STACK_HOURS = 0.25
# Stacked images a target needs before they can be stacked together.
MIN_STACKS = 3
SAME_RUN_TOLERANCE_S = 300
_PANEL_SUFFIX = re.compile(r"_\d+$")


def base_name(view_target: str) -> str:
    """Target name without the _<ra><dec> panel suffix mosaics add."""
    return " ".join(_PANEL_SUFFIX.sub("", str(view_target)).lower().split())


def panel_of(view_target: str) -> str | None:
    """The two-digit panel a mosaic's stack name ends in, "21" for "M31_21"."""
    match = _PANEL_SUFFIX.search(str(view_target or ""))
    return match.group(0)[1:] if match and len(match.group(0)) == 3 else None


def camera_of(row) -> str:
    """Which camera a run was: "wide", or "main" for the telescope (older rows)."""
    return row.get("camera") or "main"


def counted_camera(target) -> str:
    """The camera whose stacks count toward a target: the wide angle camera for a
    wide target, otherwise the telescope (a "both" target is counted by it)."""
    return "wide" if getattr(target, "camera", "main") == "wide" and not target.framed else "main"


def good_frames(row) -> int:
    """Frames of a run that count: those stacked, less the subs the grader failed
    (roof.subgrade sets subs_rejected once it has looked at the run's subs)."""
    return max(0, row.get("stacked", 0) - (row.get("subs_rejected") or 0))


def run_hours(row) -> float:
    return good_frames(row) * (row.get("exposure_s") or 0) / 3600


def dropped_share(row) -> float:
    """Share of a run's frames lost: dropped by the scope, or stacked but failed by the grader."""
    stacked, dropped = row.get("stacked", 0), row.get("dropped") or 0
    lost = dropped + min(stacked, row.get("subs_rejected") or 0)
    return lost / (stacked + dropped) if stacked + dropped else 0.0


def unusable_reason(target, row, cycle_hours: float | None = None, max_dropped: float = CLOUD_MAX_DROPPED) -> str | None:
    """Why a run's stacked image can't be used toward its target's goal, or None if it can.

    Any run that dropped more than ``max_dropped`` of its frames was clouded. A single
    frame's needs MIN_STACK_HOURS stacked. A framed run's must be covered (with no image
    judged, once it ran an hour) and have run one full cycle of its framing,
    ``cycle_hours``, when the scope has estimated one."""
    if target is None:
        return None
    frames = row.get("stacked", 0) + (row.get("dropped") or 0)
    if max_dropped and frames >= CLOUD_MIN_FRAMES and dropped_share(row) > max_dropped:
        lost = "dropped or failed" if row.get("subs_rejected") else "dropped"
        return f"cloudy, {dropped_share(row):.0%} of frames {lost}"
    if not target.framed:
        if run_hours(row) < MIN_STACK_HOURS - 1e-9:
            return f"too thin, {run_hours(row) * 60:.0f} min stacked"
        return None
    wall_h = row.get("wall_s", 0) / 3600
    if cycle_hours and wall_h < cycle_hours * CYCLE_SLACK:
        return f"short of a full cycle, {wall_h:.2f} of {cycle_hours:g} h"
    covered = row.get("covered")
    if covered is None:
        return None if wall_h * 3600 >= UNJUDGED_MIN_S else "under an hour with no image to judge"
    return None if covered else f"holes in the framing, {row.get('black', 0):.0%} black"


def counts(target, row, cycle_hours: float | None = None, max_dropped: float = CLOUD_MAX_DROPPED) -> bool:
    """Whether a run's stacked image is usable toward its target's goal (see unusable_reason)."""
    return unusable_reason(target, row, cycle_hours, max_dropped) is None


@dataclass(frozen=True)
class Progress:
    counted_hours: float = 0.0
    partial_hours: float = 0.0  # runs too short to use: holes, part of a cycle, too thin
    sessions: int = 0
    stacks: int = 0  # runs whose stacked image is usable
    wall_hours: float = 0.0
    measured_rate: float | None = None  # stacked time / wall time


class SessionLog:
    def __init__(self, path: str, cycle_hours=None):
        """``cycle_hours(scale)`` is one full cycle of a framing that size, in hours, or
        None if unknown. By default it's the scope's estimates kept beside the log."""
        self._path = path
        if cycle_hours is None:
            from roof.queue import FramingEstimates

            cycle_hours = FramingEstimates(os.path.join(os.path.dirname(path) or ".", "roof_framing.json")).hours
        self._cycle_hours = cycle_hours
        # The automation sets this from [roof] cloud_max_dropped each tick.
        self.max_dropped = CLOUD_MAX_DROPPED
        self._lock = threading.Lock()
        self._rows = self._read()
        self._dirty_since = None

    def _read(self) -> list[dict]:
        try:
            with open(self._path) as f:
                rows = json.load(f)
        except FileNotFoundError:
            return []
        except ValueError:
            # Keep the damaged file: writing over it would lose every night's record.
            os.replace(self._path, f"{self._path}.damaged")
            return []
        return rows if isinstance(rows, list) else []

    def rows(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._rows]

    def observe(self, state, night: str, now: float) -> None:
        """Note the scope's current stack. Call once per automation tick."""
        with self._lock:
            stacking = (
                state.view_state == "working"
                and state.view_stage == "Stack"
                and state.view_target
                and state.stacked > 0
            )
            if stacking:
                self._note(state, night, now)
            wide = bool(getattr(state, "wide_target", "")) and getattr(state, "wide_stacked", 0) > 0
            if wide:
                self._note_wide(state, night, now)
            stacking = stacking or wide
            if self._dirty_since is not None and (
                not stacking or now - self._dirty_since >= SAVE_EVERY_S
            ):
                self._save()

    def _note(self, state, night, now):
        target = base_name(state.view_target)
        started = now - state.stack_lapse_s
        row = next(
            (
                r
                for r in reversed(self._rows[-20:])
                if r["target"] == target and abs(r["started"] - started) < SAME_RUN_TOLERANCE_S
            ),
            None,
        )
        if row is None:
            row = {"target": target, "name": state.view_target, "night": night, "started": started}
            self._rows.append(row)
        # Between exposures the firmware reports none, which mustn't wipe the run's hours.
        row["exposure_s"] = state.exposure_s or row.get("exposure_s", 0.0)
        row.update(
            stacked=state.stacked,
            dropped=state.dropped,
            wall_s=state.stack_lapse_s,
            scale=state.mosaic_scale or 1.0,
            last_seen=now,
        )
        if self._dirty_since is None:
            self._dirty_since = now

    # Without the firmware's elapsed time, a wide run is the same run while its
    # count keeps going and it was seen this recently.
    WIDE_GAP_S = 180

    def _note_wide(self, state, night, now):
        target, name = base_name(state.wide_target), state.wide_target
        lapse = state.wide_lapse_s
        row = None
        for r in reversed(self._rows[-20:]):
            if camera_of(r) != "wide" or r.get("name") != name:
                continue
            if lapse is not None:
                if abs(r["started"] - (now - lapse)) < SAME_RUN_TOLERANCE_S:
                    row = r
            elif now - r.get("last_seen", 0) <= self.WIDE_GAP_S and state.wide_stacked >= r.get("stacked", 0):
                row = r
            break
        if row is None:
            started = now - (lapse or 0.0)
            row = {"target": target, "name": name, "night": night, "started": started, "camera": "wide"}
            self._rows.append(row)
        row["exposure_s"] = state.wide_exposure_s or row.get("exposure_s", 0.0)
        row.update(
            stacked=state.wide_stacked,
            dropped=state.wide_dropped,
            wall_s=lapse if lapse is not None else now - row["started"],
            scale=1.0,
            last_seen=now,
        )
        if self._dirty_since is None:
            self._dirty_since = now

    def flush(self) -> None:
        with self._lock:
            if self._dirty_since is not None:
                self._save()

    def _save(self):
        tmp = f"{self._path}.tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(self._rows, f, indent=1)
            os.replace(tmp, self._path)
            self._dirty_since = None
        except OSError:
            pass  # retried on the next tick; never let this reach the automation loop

    def review(self, directory: str, now: float, find=None, measure=None, folder=None) -> int:
        """Judge ended framed runs by their saved image. Returns how many it judged.

        Done once per run, after it ends, and again for a run judged on length if its
        image turns up within COVERAGE_RECHECK_S. Slow only the first time it meets old
        runs. ``folder`` is the folder's state (see roof.alerts.folder_state); while it's
        "missing" or "empty" no run is given up on.
        """
        from roof import alerts, coverage

        find = find or coverage.run_stack
        measure = measure or coverage.black_share
        if folder is None:
            folder = alerts.folder_state(directory)
        if folder in ("missing", "empty", "unknown"):
            return 0  # the share isn't connected: wait for it rather than give up
        judged = 0
        with self._lock:
            for row in self._rows:
                if row.get("scale", 1.0) <= 1.0:
                    continue
                ended = row.get("last_seen", 0)
                again = "covered" in row
                if again and (
                    row["covered"] is not None
                    or "stack" in row
                    or not directory
                    or now - ended >= COVERAGE_RECHECK_S
                ):
                    continue
                if now - ended < COVERAGE_WAIT_S:
                    continue
                path = find(directory, row.get("name") or row["target"], ended) if directory else None
                if again and not path:
                    continue
                if path:
                    share = measure(path)
                    row["black"] = round(share, 3)
                    row["covered"] = share <= coverage.COVERED_MAX_BLACK
                    row["stack"] = os.path.basename(path)
                elif now - ended >= COVERAGE_GIVE_UP_S:
                    row["covered"] = None  # no image to judge: its length decides
                else:
                    continue
                judged += 1
            if judged:
                self._save()
        return judged

    def reason(self, target, row) -> str | None:
        """Why a run's stacked image doesn't count toward its target, or None if it does."""
        cycle = None
        if target is not None and target.framed:
            try:
                cycle = self._cycle_hours(row.get("scale") or target.mosaic_scale)
            except Exception:
                cycle = None
        return unusable_reason(target, row, cycle, self.max_dropped)

    def usable(self, target, row) -> bool:
        """Whether a run's stacked image counts toward its target (see unusable_reason)."""
        return self.reason(target, row) is None

    def target_rows(self, target) -> list[dict]:
        """A target's runs on the camera that counts for it, oldest first."""
        key, camera = base_name(target.name), counted_camera(target)
        rows = [r for r in self.rows() if r["target"] == key and camera_of(r) == camera]
        return sorted(rows, key=lambda r: r["started"])

    def mark(self, row, **changes) -> bool:
        """Set fields on the logged run ``row`` (a copy from rows()) and save. False if gone."""
        with self._lock:
            for r in self._rows:
                if r.get("started") == row.get("started") and r.get("name") == row.get("name") and camera_of(r) == camera_of(row):
                    r.update(changes)
                    self._save()
                    return True
        return False

    def _panel_rows(self, target):
        key = base_name(target.name)
        for row in self.rows():
            panel = panel_of(row.get("name"))
            if row["target"] == key and camera_of(row) == counted_camera(target) and self.usable(target, row):
                yield panel, row

    def panel_hours(self, target) -> dict:
        """Counted hours per panel of a mosaic target, every panel listed."""
        hours = {name: 0.0 for name in target.panel_names}
        for panel, row in self._panel_rows(target):
            if panel in hours:
                hours[panel] += run_hours(row)
        return hours

    def panel_stacks(self, target) -> dict:
        """Usable stacked images per panel of a mosaic target, every panel listed."""
        stacks = {name: 0 for name in target.panel_names}
        for panel, _row in self._panel_rows(target):
            if panel in stacks:
                stacks[panel] += 1
        return stacks

    def progress(self, target) -> Progress:
        """Totals for a target. Only usable runs count (see counts)."""
        key = base_name(target.name)
        counted = partial = wall = stacked_s = 0.0
        sessions = stacks = 0
        camera = counted_camera(target)
        for row in self.rows():
            if row["target"] != key or camera_of(row) != camera:
                continue
            hours = run_hours(row)
            wall += row.get("wall_s", 0)
            stacked_s += hours * 3600
            sessions += 1
            if self.usable(target, row):
                counted += hours
                stacks += 1
            else:
                partial += hours
        return Progress(
            counted_hours=counted,
            partial_hours=partial,
            sessions=sessions,
            stacks=stacks,
            wall_hours=wall / 3600,
            measured_rate=(stacked_s / wall) if wall >= 1800 else None,
        )
