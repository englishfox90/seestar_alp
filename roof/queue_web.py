"""The /targets page: the target list, progress, and what the planner would do.

Nothing here commands the scope, and it reads it only to import a plan. Running from
this list is chosen on the /roof page.
"""

import json
import os
import time
from datetime import datetime

import falcon
from astropy.coordinates import Angle

from roof import config as roof_config
from roof import forecast as roof_forecast
from roof import planner, schedule_tools
from roof import queue as target_queue
from roof import sky_window
from roof.automation import session_log
from roof.sessions import MIN_STACK_HOURS, MIN_STACKS
from roof.web import _Action, _form, _front, shell_context

# Nights planned ahead for the finish dates; only the first SHOWN_NIGHTS are listed.
FORECAST_NIGHTS = 28
SHOWN_NIGHTS = 14


def _base() -> str:
    from device.config import Config

    return os.path.dirname(Config.path_to_dat)


def _queue() -> target_queue.TargetQueue:
    return target_queue.TargetQueue(os.path.join(_base(), "roof_targets.json"))


def _estimates() -> target_queue.FramingEstimates:
    return target_queue.FramingEstimates(os.path.join(_base(), "roof_framing.json"))


def _short_of_estimate(min_session_hours, estimate) -> bool:
    return bool(estimate) and min_session_hours < estimate


def _clock(ts) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def _night_label(key: str) -> str:
    return datetime.fromisoformat(key).strftime("%a %b %-d")


def _framing(target) -> str:
    if target.framed:
        return f"Framed {target.mosaic_scale:g}x at {target.mosaic_angle:g}°"
    if target.mosaic:
        camera = ", wide angle" if target.camera == "wide" else ""
        return f"Mosaic {target.panels_ra} across by {target.panels_dec} up{camera}, {target.panel_overlap}% overlap"
    return {"wide": "Single frame, wide angle", "both": "Single frame, both cameras"}.get(
        target.camera, "Single frame"
    )


def _plan_row(plan, names) -> dict:
    return {
        "label": _night_label(plan.key),
        "dark": f"{_clock(plan.dark_start)} to {_clock(plan.dark_end)}" if plan.dark_start else None,
        "moon": round(plan.moon_percent),
        "roof": round(plan.open_chance * 100),
        "expected": round(sum(b.expected_hours for b in plan.blocks), 1),
        "blocks": [
            {
                "start": _clock(b.start),
                "end": _clock(b.end),
                "name": b.target.name,
                "framing": _framing(b.target),
                "wall": round((b.end - b.start) / 3600, 1),
                "expected": round(b.expected_hours, 1),
            }
            for b in plan.blocks
        ],
        "skipped": [
            {"name": names[target_id], "why": why}
            for target_id, why in plan.skipped.items()
            if target_id in names
        ],
    }


def _season_end(target, profile, key, cfg) -> str | None:
    """The last night a target is usable this season, if that's within about two
    months: soon enough for the planner to be pushing it."""
    season = planner.season_left(profile, key) if profile else None
    if not season or not season[0]:
        return None
    if (datetime.fromisoformat(season[1]) - datetime.fromisoformat(key)).days > 2 * planner.SEASON_URGENT_DAYS:
        return None
    last = planner.last_usable_night(target, cfg, season[1])
    return datetime.fromisoformat(last).strftime("%b %-d")


def _context() -> dict:
    settings = roof_config.load()
    targets = _queue().all()
    log = session_log()
    context = {
        "settings": settings,
        "roof_source": schedule_tools.label(settings.schedule),
        "uses_list": settings.schedule == schedule_tools.TARGET_LIST,
        "rows": [], 
        "tonight": None,
        "nights": [],
        "site_known": True,
        "weather_until": None,
        "typical_open": round(settings.typical_open_chance * 100),
        "min_stacks": MIN_STACKS,
        "min_stack_minutes": round(MIN_STACK_HOURS * 60),
        "cloud_percent": round(settings.cloud_max_dropped * 100),
    }
    if not (settings.lat or settings.lon):
        context["site_known"] = False
        return context
    now = time.time()
    chance = roof_forecast.open_chance(settings, _front().site_timezone(), now)
    if chance.forecast_until:
        context["weather_until"] = _night_label(datetime.fromtimestamp(chance.forecast_until).date().isoformat())
    plans = planner.forecast(
        targets, log, planner.config_from_settings(settings), now, FORECAST_NIGHTS, open_chance=chance
    )
    finished = planner.finish_nights(plans, targets, log)
    plan_cfg = planner.config_from_settings(settings)
    first_key = plans[0].key if plans else None
    seasons = planner.season_profile(targets, plan_cfg, first_key) if first_key else {}
    names = {t.id: t.name for t in targets}
    estimates = _estimates()
    for target in targets:
        progress = log.progress(target)
        estimate = estimates.hours(target.mosaic_scale) if target.framed else None
        have = target.prior_hours + progress.counted_hours
        panels = None
        stacks = progress.stacks
        if target.mosaic:
            # Per panel: the bar shows the panel furthest behind.
            panel_stacks = log.panel_stacks(target)
            panels = [
                {"name": name, "have": round(target.prior_hours + hours, 1), "stacks": panel_stacks.get(name, 0)}
                for name, hours in log.panel_hours(target).items()
            ]
            have = min(p["have"] for p in panels)
            stacks = min(p["stacks"] for p in panels)
        needed = target_queue.min_stacks(target)
        met = have >= target.goal_hours - 0.05 and stacks >= needed
        percent = min(100, round(100 * have / target.goal_hours)) if target.goal_hours else 100
        if stacks < needed:
            percent = min(percent, 99)  # not done until there are enough to stack together
        context["rows"].append(
            {
                "target": target,
                "framing": _framing(target),
                "estimate": estimate,
                "short": _short_of_estimate(target.min_session_hours, estimate),
                "have": round(have, 1),
                "partial": round(progress.partial_hours, 1),
                "percent": 100 if target.completed else percent,
                "sessions": progress.sessions,
                "stacks": stacks,
                "unusable": [
                    {
                        "night": _night_label(r.get("night", "")) if r.get("night") else "",
                        "hours": round(r["stacked"] * (r.get("exposure_s") or 0) / 3600, 2),
                        "reason": log.reason(target, r),
                        "moved": bool((r.get("rejected") or {}).get("files")),
                    }
                    for r in log.target_rows(target)
                    if log.reason(target, r)
                ],
                "stacks_short": stacks < needed,
                "min_stacks": needed,
                # "marked": marked complete by hand; "met": hours and stacks both reached.
                "status": "marked" if target.completed else "met" if met else None,
                "completed": _night_label(target.completed) if target.completed else None,
                "rate": round(progress.measured_rate * 100) if progress.measured_rate else None,
                "finish": _night_label(finished[target.id]) if target.id in finished else None,
                "season_end": _season_end(target, seasons.get(target.id), first_key, plan_cfg),
                "panels": panels,
                "stars": _stars_note(target, log),
                "stars_copy": target.framed
                and target.lp_filter
                and _key_listed(targets, target_queue.stars_name(target.name)) is None,
            }
        )
    rows = [_plan_row(plan, names) for plan in plans[:SHOWN_NIGHTS]]
    if rows:
        context["tonight"] = rows[0]
        context["nights"] = rows[1:]
    return context


def _key_listed(targets, name):
    key = " ".join(name.lower().split())
    return next((t for t in targets if " ".join(t.name.lower().split()) == key), None)


def _sky_targets() -> list[dict]:
    return [
        {
            "id": t.id,
            "name": t.name,
            "ra": t.ra * 15.0,
            "dec": t.dec,
            "scale": t.mosaic_scale,
            "angle": t.mosaic_angle,
            "camera": "main" if t.framed or (t.mosaic and t.camera != "wide") else t.camera,
            "panels_ra": t.panels_ra if t.mosaic else 1,
            "panels_dec": t.panels_dec if t.mosaic else 1,
            "overlap": t.panel_overlap,
        }
        for t in _queue().all()
    ]


def _scope_model(front, telescope_id) -> str:
    try:
        return front.planner_model_key(front.get_device_model(telescope_id)) or ""
    except Exception:
        return ""  # the page falls back to this rig's S30 Pro


class QueuePage:
    @staticmethod
    def on_get(req, resp, telescope_id=1):
        front = _front()
        context = dict(front.get_context(telescope_id, req))
        context["partial_path"] = "targets"
        front.render_template(
            req,
            resp,
            "target_list.html",
            priorities=target_queue.PRIORITIES,
            max_panels=target_queue.MAX_PANELS_PER_SIDE,
            import_schedules=[
                name
                for name in schedule_tools.list_schedules()
                if name != schedule_tools.PLAN_FILE
            ],
            sky_targets=_sky_targets(),
            sky_model=_scope_model(front, telescope_id),
            page_root=f"/{telescope_id}/targets",
            roof_url=f"/{telescope_id}/roof",
            **shell_context(context),
            **_context(),
            **context,
        )


class QueueSky:
    """The site's dark hours on a night, for the sky view's shading. Read-only."""

    @staticmethod
    def on_get(req, resp, telescope_id=1):
        days = req.get_param_as_int("days", default=0, min_value=0, max_value=sky_window.MAX_DAYS)
        tz = _front().site_timezone()
        reply = sky_window.sky_window(
            days, lambda when: datetime.fromtimestamp(when, tz).strftime("%H:%M")
        )
        resp.content_type = "application/json"
        resp.set_header("Cache-Control", "no-store")
        resp.text = json.dumps(reply)


# Seconds. The top matches the 90000 ms limit on ALP's Settings page.
MIN_EXPOSURE_S = 1.0
MAX_EXPOSURE_S = 90.0


class _QueueAction(_Action):
    redirect_to = "targets"


def _positive(form, key, default=None, maximum=None) -> float:
    try:
        value = float(form.get(key, default))
    except (TypeError, ValueError):
        raise falcon.HTTPBadRequest(description=f"{key} must be a number") from None
    if value <= 0 or (maximum is not None and value > maximum):
        raise falcon.HTTPBadRequest(description=f"{key} is out of range")
    return value


def _form_capture(form) -> dict:
    """Exposure and filter from a form; a field the form didn't send stays as it is."""
    changes = {}
    if "exposure_s" in form:
        exposure = _positive(form, "exposure_s", maximum=MAX_EXPOSURE_S)
        if exposure < MIN_EXPOSURE_S:
            raise falcon.HTTPBadRequest(description="exposure_s is out of range")
        changes["exposure_s"] = exposure
    if "lp_filter" in form:
        if form["lp_filter"] not in ("on", "off"):
            raise falcon.HTTPBadRequest(description="unknown filter")
        changes["lp_filter"] = form["lp_filter"] == "on"
    if "camera" in form:
        if form["camera"] not in target_queue.CAMERAS:
            raise falcon.HTTPBadRequest(description="unknown camera")
        changes["camera"] = form["camera"]
    changes.update(_form_stars(form))
    return changes


MAX_STAR_FRAMES = 200


def _form_stars(form) -> dict:
    """The RGB stars choice. The toggle sends nothing when off, so a form that shows
    it says so with rgb_stars_shown; a form without either leaves it as it is."""
    changes = {}
    if "rgb_stars_shown" in form or "rgb_stars" in form:
        changes["rgb_stars"] = form.get("rgb_stars") == "on"
    if "star_frames" in form:
        try:
            frames = int(form["star_frames"])
        except (TypeError, ValueError):
            raise falcon.HTTPBadRequest(description="star_frames must be a whole number") from None
        if not 1 <= frames <= MAX_STAR_FRAMES:
            raise falcon.HTTPBadRequest(description="star_frames is out of range")
        changes["star_frames"] = frames
    if "star_exposure_s" in form:
        exposure = _positive(form, "star_exposure_s", maximum=MAX_EXPOSURE_S)
        if exposure < MIN_EXPOSURE_S:
            raise falcon.HTTPBadRequest(description="star_exposure_s is out of range")
        changes["star_exposure_s"] = exposure
    return changes


def _stars_note(target, log) -> str | None:
    """Where a target's RGB stars stand, for its row."""
    if target.framed:
        return None
    if not target.rgb_stars:
        return None
    if not target_queue.wants_stars(target):
        return "RGB stars are only taken with the LP filter on and the telescope camera."
    left = planner.star_panels(target, log)
    frames = f"{target.star_frames} × {target.star_exposure_s:g} s"
    if not left:
        return f"RGB stars captured ({frames})."
    if target.mosaic:
        done = target.panels - len(left)
        return f"RGB stars ({frames} a panel): {done} of {target.panels} panels done, taken as each panel is imaged."
    return f"RGB stars ({frames}) will be taken first, the next time it runs."


def _coordinate(text, unit, low, high) -> float:
    text = str(text or "").strip()
    try:
        value = float(text)
    except ValueError:
        try:
            angle = Angle(text, unit=unit)
        except Exception:
            raise falcon.HTTPBadRequest(description=f"cannot read coordinate {text!r}") from None
        value = angle.hour if unit == "hour" else angle.deg
    if not low <= value <= high:
        raise falcon.HTTPBadRequest(description=f"coordinate {text!r} is out of range")
    return round(float(value), 4)


def _form_panels(form, target) -> dict:
    """Panels across, up and overlap from a form; a field it didn't send stays as it is.
    More than one panel makes it a traditional mosaic, so it stops being framed."""
    if not any(k in form for k in ("panels_ra", "panels_dec", "panel_overlap")):
        return {}
    try:
        across = int(form.get("panels_ra", target.panels_ra) or 1)
        up = int(form.get("panels_dec", target.panels_dec) or 1)
        overlap = int(form.get("panel_overlap", target.panel_overlap) or 0)
    except (TypeError, ValueError):
        raise falcon.HTTPBadRequest(description="panels and overlap must be whole numbers") from None
    top = target_queue.MAX_PANELS_PER_SIDE
    if not (1 <= across <= top and 1 <= up <= top and 0 <= overlap <= 50):
        raise falcon.HTTPBadRequest(description="panels or overlap is out of range")
    changes = {"panels_ra": across, "panels_dec": up, "panel_overlap": overlap}
    if across * up > 1:
        # A mosaic is the telescope's or the wide angle camera's panels, never both.
        camera = form.get("camera", target.camera)
        changes.update(mosaic_scale=1.0, camera="wide" if camera == "wide" else "main")
        if not target.mosaic:
            changes["min_session_hours"] = target_queue.DEFAULT_MOSAIC_PANEL_HOURS * across * up
    return changes


def _form_camera(form, scale: float) -> str:
    """The camera a form chose. A framed target is a mosaic, which only the telescope images."""
    camera = form.get("camera", "main") or "main"
    if camera not in target_queue.CAMERAS:
        raise falcon.HTTPBadRequest(description="unknown camera")
    return camera if scale <= 1.0 else "main"


def _form_framing(form) -> tuple[float, float]:
    """Scale and angle from a form, in the ranges the firmware accepts."""
    try:
        scale = float(form.get("mosaic_scale", 1.0) or 1.0)
        angle = float(form.get("mosaic_angle", 0.0) or 0.0)
    except (TypeError, ValueError):
        raise falcon.HTTPBadRequest(description="scale and angle must be numbers") from None
    if not 1.0 <= scale <= 4.0 or not -90.0 <= angle <= 90.0:
        raise falcon.HTTPBadRequest(description="scale or angle is out of range")
    return round(scale, 2), round(angle, 2)


class QueueAdd(_QueueAction):
    @staticmethod
    def act(req):
        form = _form(req)
        name = " ".join(str(form.get("name", "")).split())
        if not name:
            raise falcon.HTTPBadRequest(description="a target needs a name")
        scale, angle = _form_framing(form)
        panels = _form_panels(form, target_queue.Target(id="", name=name, ra=0.0, dec=0.0))
        fields = target_queue.with_framing(
            {
                "name": name,
                "ra": _coordinate(form.get("ra"), "hour", 0.0, 24.0),
                "dec": _coordinate(form.get("dec"), "deg", -90.0, 90.0),
                "lp_filter": form.get("lp_filter") == "on",
                "camera": _form_camera(form, scale),
                "source": "added by hand",
            },
            {"scale": scale, "angle": angle},
        )
        if panels.get("panels_ra", 1) * panels.get("panels_dec", 1) > 1:
            fields.update(panels)  # a mosaic replaces any framing
            fields.pop("mosaic_star_map_angle", None)
            fields["mosaic_angle"] = 0.0
        added, _ = _queue().merge(
            target_queue.apply_estimates([fields], _estimates()),
            goal_hours=_positive(form, "goal_hours", target_queue.DEFAULT_GOAL_HOURS),
        )
        return f"Added {name}." if added else f"{name} was already listed; updated its coordinates."


class QueueImport(_QueueAction):
    @staticmethod
    def act(req):
        form = _form(req)
        goal = _positive(form, "goal_hours", target_queue.DEFAULT_GOAL_HOURS)
        source = form.get("source", "scope")
        if source == "scope":
            from device import telescope

            device = telescope.seestar_dev.get(roof_config.load().device_num)
            if device is None or not device.is_connected:
                return "Import failed: the scope is not connected."
            plan = schedule_tools.loaded_plan(device)
            if not plan:
                return (
                    "Import failed: the scope isn't holding a plan. It only has one "
                    "while the Seestar app has that plan loaded."
                )
            found = target_queue.targets_from_plan(plan, plan.get("plan_name") or "Seestar plan")
            label = plan.get("plan_name") or "the scope's plan"
        else:
            path = schedule_tools.resolve(source)
            if not path:
                raise falcon.HTTPBadRequest(description="unknown schedule")
            items, errors, _ = schedule_tools.load(path)
            if errors:
                return f"Import failed: {'; '.join(errors)}"
            found = target_queue.targets_from_schedule(items, source)
            label = source
        added, updated = _queue().merge(
            target_queue.apply_estimates(found, _estimates()), goal_hours=goal
        )
        return f"From {label}: added {added}, updated {updated}."


class QueueUpdate(_QueueAction):
    @staticmethod
    def act(req):
        form = _form(req)
        priority = form.get("priority", "normal")
        if priority not in target_queue.PRIORITIES:
            raise falcon.HTTPBadRequest(description="unknown priority")
        try:
            prior = float(form.get("prior_hours", 0) or 0)
        except ValueError:
            raise falcon.HTTPBadRequest(description="prior_hours must be a number") from None
        if prior < 0:
            raise falcon.HTTPBadRequest(description="prior_hours is out of range")
        minimum = _positive(form, "min_session_hours", maximum=14)
        listed = next((t for t in _queue().all() if t.id == form.get("id")), None)
        if listed is None:
            return "That target is no longer listed."
        panel_changes = _form_panels(form, listed)
        if "min_session_hours" in panel_changes and minimum == listed.min_session_hours:
            minimum = panel_changes.pop("min_session_hours")
        panel_changes.pop("min_session_hours", None)
        capture = _form_capture(form)
        if panel_changes.get("camera"):
            capture.pop("camera", None)
        changed = _queue().update(
            form.get("id", ""),
            goal_hours=_positive(form, "goal_hours"),
            min_session_hours=minimum,
            prior_hours=prior,
            priority=priority,
            enabled=form.get("enabled") == "on",
            **capture,
            **panel_changes,
        )
        if not changed:
            return "That target is no longer listed."
        target = next((t for t in _queue().all() if t.id == form.get("id")), None)
        estimate = _estimates().hours(target.mosaic_scale) if target and target.framed else None
        if _short_of_estimate(minimum, estimate):
            return f"Saved, but {minimum:g} h is under the scope's {estimate:g} h estimate for this framing."
        return "Saved."


class QueueFraming(_QueueAction):
    """Save a listed target's position and framing, keeping its goal and progress."""

    @staticmethod
    def act(req):
        form = _form(req)
        target = next((t for t in _queue().all() if t.id == form.get("id")), None)
        if target is None:
            return "That target is no longer listed."
        scale, angle = _form_framing(form)
        changes = {
            "ra": _coordinate(form.get("ra"), "hour", 0.0, 24.0),
            "dec": _coordinate(form.get("dec"), "deg", -90.0, 90.0),
            "mosaic_scale": scale,
            "mosaic_angle": angle,
        }
        panels = _form_panels(form, target)
        if "camera" in form or scale > 1.0:
            changes["camera"] = _form_camera(form, scale)
            if not panels and target.mosaic and scale <= 1.0:
                changes["camera"] = "main"  # a form without panels leaves a mosaic one
        if target.mosaic_star_map_angle is not None:
            # The app's star map angle tracks the framing angle at a fixed offset.
            changes["mosaic_star_map_angle"] = target.mosaic_star_map_angle + angle - target.mosaic_angle
        estimate = _estimates().hours(scale) if scale > 1.0 else None
        if scale > 1.0 and not target.framed:
            changes["min_session_hours"] = estimate or target_queue.DEFAULT_FRAMED_SESSION_HOURS
        if scale > 1.0 and target.mosaic:
            changes.update(panels_ra=1, panels_dec=1)  # framing replaces the panels
        becomes_mosaic = panels.get("panels_ra", 1) * panels.get("panels_dec", 1) > 1
        if panels and not (scale > 1.0 and not becomes_mosaic):
            changes.update(panels)
        if becomes_mosaic:
            changes["mosaic_angle"] = 0.0
            changes.pop("mosaic_star_map_angle", None)
            estimate = None
        _queue().update(target.id, **changes)
        minimum = changes.get("min_session_hours", target.min_session_hours)
        if _short_of_estimate(minimum, estimate):
            return (
                f"Saved {target.name}, but its {minimum:g} h shortest run is under "
                f"the scope's {estimate:g} h estimate for this framing."
            )
        if becomes_mosaic:
            return (
                f"Saved {target.name} as a {changes['panels_ra']} across by {changes['panels_dec']} up "
                f"mosaic. Its goal is now per panel. It applies from the next start."
            )
        return f"Saved {target.name}'s framing. It applies from the next start."


class QueueStarsCopy(_QueueAction):
    """Add a framed target's RGB stars as a target of its own: the same framing with
    no filter and short subs, for one run long enough to cover it."""

    @staticmethod
    def act(req):
        target = next((t for t in _queue().all() if t.id == _form(req).get("id")), None)
        if target is None:
            return "That target is no longer listed."
        if not target.framed:
            return f"{target.name} isn't framed; switch on RGB stars in its settings instead."
        fields = target_queue.stars_copy(target, _estimates().hours(target.mosaic_scale))
        added, _ = _queue().merge([fields])
        if not added:
            return f"{fields['name']} is already listed."
        return (
            f"Added {fields['name']}: the same framing, no filter, {fields['exposure_s']:g} s subs, "
            f"one {fields['goal_hours']:g} h run."
        )


class QueueComplete(_QueueAction):
    """Mark a target complete, so it's no longer planned, or open it again."""

    @staticmethod
    def act(req):
        form = _form(req)
        listed = next((t for t in _queue().all() if t.id == form.get("id")), None)
        if listed is None:
            return "That target is no longer listed."
        if form.get("complete") == "1":
            day = datetime.now(_front().site_timezone()).date().isoformat()
            _queue().update(listed.id, completed=day)
            return f"{listed.name} is marked complete and won't be planned. Its sessions are kept."
        _queue().update(listed.id, completed=None)
        return f"{listed.name} is open again and back in the plan."


class QueueRemove(_QueueAction):
    @staticmethod
    def act(req):
        removed = _queue().remove(_form(req).get("id", ""))
        return "Removed. Its recorded sessions are kept." if removed else "That target is no longer listed."


PAGES = {
    "targets": QueuePage,
    "targets/add": QueueAdd,
    "targets/sky.json": QueueSky,
    "targets/import": QueueImport,
    "targets/update": QueueUpdate,
    "targets/framing": QueueFraming,
    "targets/remove": QueueRemove,
    "targets/complete": QueueComplete,
    "targets/stars-copy": QueueStarsCopy,
}
