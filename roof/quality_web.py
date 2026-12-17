"""The Quality page: the sub grader's rules, its results night by night, and a review
gate for the subs it failed (and the borderline ones it passed).

Nothing here commands the scope. Its actions move sub files between the copy folder and
the rejected folder (see roof.subgrade); none deletes anything.
"""

import io
import threading
from collections import OrderedDict
from urllib.parse import parse_qs, urlencode

import falcon

from roof import config as roof_config
from roof import subgrade
from roof.web import _Action, _form, _front, shell_context

PER_PAGE = 48
TABS = (
    ("waiting", "To review"),
    ("failed", "All failed"),
    ("borderline", "Borderline passes"),
    ("kept", "Kept by hand"),
)
BACK_KEYS = ("tab", "folder", "night", "page")


def _grader():
    from roof import automation

    return automation.sub_grader()


def _back(values) -> str:
    """The page's own filters, kept across an action. Only known keys go through."""
    qs = values if isinstance(values, dict) else parse_qs(values or "")
    clean = {}
    for key in BACK_KEYS:
        value = qs.get(key)
        if isinstance(value, list):
            value = value[0] if value else ""
        if value:
            clean[key] = str(value)[:120]
    return urlencode(clean)


def _rules_from(values, base: subgrade.Rules) -> tuple[subgrade.Rules, list[str]]:
    """Rules from a form or query, each checked against its range; base fills the gaps."""
    out, problems = {info["key"]: getattr(base, info["key"]) for info in subgrade.RULE_INFO}, []
    for info in subgrade.RULE_INFO:
        raw = values.get(info["key"])
        if isinstance(raw, list):
            raw = raw[0] if raw else None
        if raw in (None, ""):
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            problems.append(f"{info['label']}: enter a number")
            continue
        if not info["min"] <= value <= info["max"]:
            problems.append(f"{info['label']}: {value:g} is outside {info['min']:g} to {info['max']:g}")
            continue
        out[info["key"]] = value
    return subgrade.Rules(**out), problems


def _fmt(value, digits=2):
    return "–" if value is None else f"{value:.{digits}f}"


def _card(row, ref) -> dict:
    """One sub for the review gate: its numbers beside the target's usual."""
    reasons = [w for w in (row.get("reasons") or "").split(",") if w]
    return {
        "folder": row["folder"],
        "file": row["file"],
        "label": subgrade.label_of(row["folder"]),
        "night": subgrade.night_of(row["taken"]),
        "time": _front_time(row["taken"]),
        "verdict": row["verdict"],
        "grade": row.get("grade") or "",
        "reviewed": row.get("reviewed") or "",
        "reasons": [subgrade.REASONS.get(w, w) for w in reasons],
        "facts": [
            ("Stars", f"{row['stars'] or 0:,}", f"{ref['stars']:,.0f}" if ref.get("stars") else "–", "cloud" in reasons),
            ("HFR", _fmt(row.get("hfr")), _fmt(ref.get("hfr")), "focus" in reasons),
            ("SNR", _fmt(row.get("snr"), 0), _fmt(ref.get("snr"), 0), "snr" in reasons),
            ("Sky", _fmt(row.get("sky"), 0), _fmt(ref.get("sky"), 0), "sky" in reasons),
            ("Elongation", _fmt(row.get("ecc")), "", "trail" in reasons),
        ],
        "q": urlencode({"folder": row["folder"], "file": row["file"]}),
    }


def _front_time(taken):
    import time

    return time.strftime("%H:%M", time.localtime(taken or 0))


def page_context(params: dict) -> dict:
    settings = roof_config.load()
    grader, grades = _grader()
    status = grader.status() if grader else {}
    panel = subgrade.panel(settings, grades, status)
    tab = params.get("tab") if params.get("tab") in dict(TABS) else "waiting"
    folder = params.get("folder") or ""
    night = params.get("night") or ""
    try:
        page = max(1, int(params.get("page") or 1))
    except ValueError:
        page = 1
    rules = subgrade.Rules.from_settings(settings)
    cards, total, counts, folders, preview, preview_rules, problems = [], 0, {}, [], None, None, []
    if grades is not None:
        rows, total = grades.review_list(tab, folder, night, PER_PAGE, (page - 1) * PER_PAGE)
        refs = {}
        for row in rows:
            key = (row["folder"], row["wide"] or 0)
            if key not in refs:
                refs[key] = grader._reference(*key)
            cards.append(_card(row, refs[key]))
        counts = grades.review_counts()
        folders = [(f, subgrade.label_of(f)) for f in sorted(grades.folders())]
        if params.get("preview"):
            preview_rules, problems = _rules_from(params, rules)
            if not problems:
                preview = grader.preview(preview_rules)
    nights = sorted({r["night"] for r in panel["rows"]}, reverse=True)
    shown = preview_rules or rules
    return {
        "q": panel,
        "tabs": [(key, label, counts.get(key, 0)) for key, label in TABS],
        "tab": tab,
        "folder": folder,
        "night": night,
        "folders": folders,
        "nights": nights,
        "cards": cards,
        "total": total,
        "page": page,
        "pages": max(1, -(-total // PER_PAGE)),
        "back": _back({"tab": tab, "folder": folder, "night": night, "page": str(page)}),
        "filters": lambda **change: _back({"tab": tab, "folder": folder, "night": night, **change}),
        "rules": [
            {**info, "value": getattr(shown, info["key"]), "saved": getattr(rules, info["key"]),
             "default": getattr(subgrade.RULES, info["key"]), "reason_text": subgrade.REASONS[info["reason"]]}
            for info in subgrade.RULE_INFO
        ],  # fmt: skip
        "preview": preview,
        "preview_problems": problems,
        "totals": status.get("totals") or {},
    }


class QualityPage:
    @staticmethod
    def on_get(req, resp, telescope_id=1):
        front = _front()
        context = dict(front.get_context(telescope_id, req))
        context["partial_path"] = "quality"
        params = {k: v for k, v in req.params.items() if isinstance(v, str)}
        front.render_template(
            req,
            resp,
            "quality.html",
            page_root=f"/{telescope_id}/quality",
            roof_url=f"/{telescope_id}/roof",
            **page_context(params),
            **shell_context(context),
            **context,
        )


class QualityStatus:
    """The grader's live status line, for the page to refresh."""

    @staticmethod
    def on_get(req, resp, telescope_id=1):
        grader, grades = _grader()
        panel = subgrade.panel(roof_config.load(), grades, grader.status() if grader else {})
        _front().render_fragment(req, resp, "partials/quality_status.html", q=panel)


# ---- pictures ----------------------------------------------------------------

_cache: "OrderedDict[tuple, bytes]" = OrderedDict()
_cache_lock = threading.Lock()
CACHE_SIZE = 400
VIEW_WIDTH = 360
CROP = 300


def _stretch(im, strength: float = 20.0):
    """The scope's sub pictures are linear and nearly black: lift them so stars and
    cloud show. The sky's median goes to a dark grey, the brightest stars to white.
    The same for every sub, so subs can be compared side by side."""
    import numpy as np
    from PIL import Image

    a = np.asarray(im, dtype=np.float32)
    small = a[::4, ::4]
    lo = float(np.median(small))
    hi = float(np.percentile(small, 99.95))
    if hi - lo < 1:
        return im
    x = np.clip((a - lo) / (hi - lo), 0, 1)
    x = np.arcsinh(x * strength) / np.arcsinh(strength)  # lift the faint end, keep stars round
    x = 0.08 + 0.92 * x
    return Image.fromarray((x * 255).astype(np.uint8), mode=im.mode)


def _picture(path: str, kind: str) -> bytes:
    import os

    from PIL import Image

    key = (path, kind, os.path.getmtime(path))
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    with Image.open(path) as im:
        if kind == "crop":
            # The middle at full size, in grey (the colour noise hides the stars' shape),
            # stretched gently, to judge focus and trailing.
            w, h = im.size
            left, top = max(0, (w - CROP) // 2), max(0, (h - CROP) // 2)
            out = _stretch(im.convert("L").crop((left, top, left + CROP, top + CROP)), 4.0)
        else:
            out = _stretch(im.convert("RGB"))
            out.thumbnail((VIEW_WIDTH, VIEW_WIDTH * 2))
        buf = io.BytesIO()
        out.save(buf, "JPEG", quality=85)
    data = buf.getvalue()
    with _cache_lock:
        _cache[key] = data
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return data


class QualityImage:
    """A sub's picture: kind=view (small whole frame), crop (middle at full size), both
    stretched to be seen, or full (the scope's own picture, as it is)."""

    @staticmethod
    def on_get(req, resp, telescope_id=1):
        grader, _ = _grader()
        folder, file = req.get_param("folder") or "", req.get_param("file") or ""
        kind = req.get_param("kind") or "view"
        path = grader.image(folder, file, "thumb" if kind == "thumb" else "full") if grader else None
        if not path:
            raise falcon.HTTPNotFound(description="no picture for that sub")
        resp.content_type = "image/jpeg"
        resp.set_header("Cache-Control", "private, max-age=3600")
        if kind in ("view", "crop"):
            resp.data = _picture(path, kind)
        else:
            with open(path, "rb") as f:
                resp.data = f.read()


# ---- actions -----------------------------------------------------------------


class _QualityAction(_Action):
    redirect_to = "quality"

    @classmethod
    def destination(cls, req):
        back = _back(_form(req).get("back") or "")
        return f"quality?{back}" if back else "quality"


class QualityKeep(_QualityAction):
    """Put a failed sub back in its folder: it counts, and the rules leave it alone."""

    @staticmethod
    def act(req):
        form = _form(req)
        grader, _ = _grader()
        return grader.keep(form.get("folder", ""), form.get("file", ""))


class QualityFail(_QualityAction):
    """Fail a sub the rules passed."""

    @staticmethod
    def act(req):
        form = _form(req)
        grader, _ = _grader()
        return grader.fail(form.get("folder", ""), form.get("file", ""))


class QualityConfirm(_QualityAction):
    """Agree with the grader about one failed sub, or every one shown."""

    @staticmethod
    def act(req):
        form = _form(req)
        items = form.get("item") or []
        if isinstance(items, str):
            items = [items]
        pairs = [tuple(i.split("/", 1)) for i in items if "/" in i]
        grader, _ = _grader()
        n = grader.confirm(pairs)
        return f"Confirmed {n} failed sub{'s' if n != 1 else ''}." if n else "Nothing to confirm."


class QualityRules(_QualityAction):
    """Preview, save, or save and apply the grader's rules."""

    @classmethod
    def destination(cls, req):
        form = _form(req)
        if form.get("do") == "preview":
            rules, _ = _rules_from(form, subgrade.Rules.from_settings(roof_config.load()))
            values = {i["key"]: f"{getattr(rules, i['key']):g}" for i in subgrade.RULE_INFO}
            return "quality?" + urlencode({"preview": "1", **values}) + "#rules"
        return "quality#rules"

    @staticmethod
    def act(req):
        form = _form(req)
        do = form.get("do") or "save"
        if do == "reset":
            for info in subgrade.RULE_INFO:
                roof_config.save(f"sub_{info['key']}", getattr(subgrade.RULES, info["key"]))
            return "Rules back to their defaults. Only new subs are judged by them; use Apply to past subs to judge the rest again."
        rules, problems = _rules_from(form, subgrade.Rules.from_settings(roof_config.load()))
        if problems:
            return "Save failed: " + "; ".join(problems) + "."
        if do == "preview":
            return ""
        for info in subgrade.RULE_INFO:
            roof_config.save(f"sub_{info['key']}", getattr(rules, info["key"]))
        if do == "apply":
            grader, _ = _grader()
            threading.Thread(target=grader.rejudge, name="SubRejudge", daemon=True).start()
            return "Saved, and judging every graded sub again with these rules. Hand-reviewed subs are left alone."
        return "Saved. New subs are judged by these rules; use Apply to past subs to judge the rest again."


class QualitySettings(_QualityAction):
    """Whether subs are graded, and whether failed ones are moved out."""

    @classmethod
    def destination(cls, req):
        return "quality#settings"

    @staticmethod
    def act(req):
        from roof import automation

        form = _form(req)
        enabled = form.get("enabled") == "true"
        move = form.get("move") == "true"
        roof_config.save("subgrade_enabled", enabled)
        roof_config.save("subgrade_move", move)
        automation.offloader().poke()
        if not enabled:
            return "Saved: subs aren't graded, and every stacked frame counts."
        if move:
            return "Saved: subs are graded after each storage pass; failed ones are moved out and not counted."
        return "Saved: subs are graded and failed ones not counted, but left where they are."


PAGES = {
    "quality": QualityPage,
    "quality/status": QualityStatus,
    "quality/image": QualityImage,
    "quality/keep": QualityKeep,
    "quality/fail": QualityFail,
    "quality/confirm": QualityConfirm,
    "quality/rules": QualityRules,
    "quality/settings": QualitySettings,
}
