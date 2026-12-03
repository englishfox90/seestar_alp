"""Target list, session record and planner."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import ephem
import pytest

from roof import planner, schedule_tools
from roof import queue as target_queue
from roof.planner import PlanConfig, moon_required_separation, plan_night, to_schedule
from roof.queue import (
    FramingEstimates,
    Target,
    TargetQueue,
    apply_estimates,
    targets_from_plan,
    targets_from_schedule,
)
from roof.scope import RealScope, ScopeState
from roof.automation import IDLE, IMAGING
from roof.sentinel import SafetyReading
from roof.sessions import SessionLog
from roof.sun import night_key

SAFE = SafetyReading(True, True, True, "safe")
UNSAFE = SafetyReading(False, True, False, "IsSafe is not true")
CFG = PlanConfig(lat=31.0, lon=-99.0)
NIGHT = "2026-11-05"  # moon about 11%, dark about 19:10 to 05:30 CST


def single(name="NGC 1499", ra=4.0, dec=36.4, **kw):
    return Target(id=name, name=name, ra=ra, dec=dec, **kw)


def framed(name="NGC 6960", ra=20.87, dec=30.48, **kw):
    kw.setdefault("min_session_hours", 4.0)
    return Target(id=name, name=name, ra=ra, dec=dec, mosaic_scale=1.7, mosaic_angle=10.0, **kw)


def remaining(*targets):
    return {t.id: t.goal_hours for t in targets}


def stacking(target="NGC 6960", stacked=100, lapse=3600.0, exposure=20.0, dropped=0, scale=None):
    return ScopeState(
        mosaic_scale=scale,
        view_state="working",
        view_stage="Stack",
        view_target=target,
        stacked=stacked,
        dropped=dropped,
        exposure_s=exposure,
        stack_lapse_s=lapse,
    )


# ---- moon ------------------------------------------------------------------


def test_moon_separation_is_full_at_full_moon_and_small_at_new():
    assert moon_required_separation(14.75, 120, 14) == pytest.approx(120)
    assert moon_required_separation(1.0, 120, 14) < 70


def test_target_beside_a_full_moon_is_refused_with_the_reason():
    key = "2026-11-24"
    observer = ephem.Moon(datetime(2026, 11, 25, 6, tzinfo=timezone.utc).replace(tzinfo=None))
    beside = single(
        "Beside moon",
        ra=float(observer.a_ra) * 12 / ephem.pi,
        dec=float(observer.a_dec) * 180 / ephem.pi,
    )
    plan = plan_night([beside], remaining(beside), key, CFG)
    assert plan.moon_percent > 90
    assert not plan.blocks
    assert plan.skipped[beside.id]  # moon or a window it cut short


# ---- planning --------------------------------------------------------------


def test_plan_stays_in_the_dark_and_above_the_limit():
    target = single()
    plan = plan_night([target], remaining(target), NIGHT, CFG)
    assert plan.blocks
    assert plan.blocks[0].start >= plan.dark_start
    assert plan.blocks[-1].end <= plan.dark_end
    altitude = ephem.Observer()
    altitude.lat, altitude.lon, altitude.pressure = str(CFG.lat), str(CFG.lon), 0
    body = ephem.FixedBody()
    body._ra, body._dec, body._epoch = ephem.hours("4:00"), ephem.degrees("36.4"), ephem.J2000
    altitude.date = ephem.Date(datetime.fromtimestamp(plan.blocks[0].start, timezone.utc).replace(tzinfo=None))
    body.compute(altitude)
    assert body.alt * 180 / ephem.pi >= CFG.min_alt_deg


def test_framed_target_gets_its_whole_minimum_in_one_run():
    target = framed()
    plan = plan_night([target], remaining(target), NIGHT, CFG)
    assert len(plan.blocks) == 1
    assert plan.blocks[0].stack_s >= 4 * 3600


def test_framed_target_is_skipped_when_no_window_is_long_enough():
    target = framed(min_session_hours=12.0)
    plan = plan_night([target], remaining(target), NIGHT, CFG)
    assert not plan.blocks
    assert "12 h framed run" in plan.skipped[target.id]


def test_skip_reason_is_about_what_is_left_of_the_night():
    target = framed()
    whole = plan_night([target], remaining(target), NIGHT, CFG)
    late = whole.dark_end - 3 * 3600
    plan = plan_night([target], remaining(target), NIGHT, CFG, start=late)
    assert "scored higher" not in plan.skipped[target.id]


def test_framed_run_finishes_even_when_less_than_its_minimum_is_left():
    target = framed(goal_hours=1.0)
    plan = plan_night([target], remaining(target), NIGHT, CFG)
    assert plan.blocks[0].stack_s >= 4 * 3600


def test_singles_cannot_eat_a_framed_targets_only_window():
    # NGC 6960 sets early, so its window shrinks with every hour spent elsewhere.
    wide = framed()
    others = [single(f"Single {n}", ra=4.0 + n / 10, dec=36.0, priority="high") for n in range(3)]
    targets = others + [wide]
    plan = plan_night(targets, remaining(*targets), NIGHT, CFG)
    runs = [b for b in plan.blocks if b.target is wide]
    assert runs and runs[0].stack_s >= 4 * 3600


def test_finished_and_disabled_targets_are_left_out():
    done, off = single("Done"), single("Off", enabled=False)
    rem = {done.id: 0.0, off.id: 5.0}
    plan = plan_night([done, off], rem, NIGHT, CFG)
    assert not plan.blocks
    assert plan.skipped == {done.id: "goal reached", off.id: "disabled"}


def test_stops_when_the_goal_is_met_and_moves_on():
    first = single("First", goal_hours=1.0, priority="high", min_session_hours=1.0)
    second = single("Second", ra=4.2, goal_hours=20.0)
    plan = plan_night([first, second], remaining(first, second), NIGHT, CFG)
    assert [b.target.name for b in plan.blocks][:2] == ["First", "Second"]


def test_planning_spends_down_remaining_hours():
    target = single(goal_hours=2.0)
    rem = remaining(target)
    plan_night([target], rem, NIGHT, CFG)
    assert rem[target.id] <= 0


def test_starting_late_plans_only_what_is_left():
    target = single()
    whole = plan_night([target], remaining(target), NIGHT, CFG)
    late = whole.blocks[0].start + 2 * 3600
    plan = plan_night([target], remaining(target), NIGHT, CFG, start=late)
    assert plan.blocks[0].start >= late


def test_measured_rate_replaces_the_assumed_one():
    target = single()
    assumed = plan_night([target], remaining(target), NIGHT, CFG)
    measured = plan_night([target], remaining(target), NIGHT, CFG, rates={target.id: 0.25})
    assert measured.blocks[0].expected_hours < assumed.blocks[0].expected_hours


def test_forecast_carries_progress_between_nights(tmp_path):
    target = single(goal_hours=12.0)
    log = SessionLog(str(tmp_path / "s.json"))
    now = datetime(2026, 11, 5, 18, tzinfo=timezone.utc).timestamp()
    plans = planner.forecast([target], log, CFG, now, nights=5)
    finished = planner.finish_nights(plans, [target], log)
    assert target.id in finished
    assert finished[target.id] > plans[0].key
    assert not plans[-1].blocks


def test_hours_the_roof_is_likely_closed_are_not_planned():
    target = single()
    clear = plan_night([target], remaining(target), NIGHT, CFG)
    cut = clear.blocks[0].start + 3 * 3600
    plan = plan_night([target], remaining(target), NIGHT, CFG, open_chance=lambda t: 1.0 if t < cut else 0.0)
    assert plan.blocks and all(b.end <= cut for b in plan.blocks)
    assert plan.open_chance < 1.0


def test_a_maybe_night_is_expected_to_stack_less():
    target = single()
    clear = plan_night([target], remaining(target), NIGHT, CFG)
    maybe = plan_night([target], remaining(target), NIGHT, CFG, open_chance=lambda t: 0.5)
    assert sum(b.expected_hours for b in maybe.blocks) == pytest.approx(
        0.5 * sum(b.expected_hours for b in clear.blocks), rel=0.05
    )


def test_a_run_longer_than_the_roof_is_expected_open_gives_way_to_a_short_one():
    long = framed("Long", ra=4.0, dec=36.4, priority="high", goal_hours=20.0)
    short = single("Short", ra=4.0, dec=36.4, min_session_hours=0.5, goal_hours=20.0)
    clear = plan_night([long, short], remaining(long, short), NIGHT, CFG)
    assert clear.blocks[0].target is long
    maybe = plan_night([long, short], remaining(long, short), NIGHT, CFG, open_chance=lambda t: 0.5)
    assert maybe.blocks[0].target is short
    assert maybe.skipped[long.id].startswith("roof expected open only")


def test_a_typical_chance_doesnt_shorten_the_roofs_expected_opening():
    long = framed("Long", ra=4.0, dec=36.4, priority="high", goal_hours=20.0)
    short = single("Short", ra=4.0, dec=36.4, min_session_hours=0.5, goal_hours=20.0)

    def typical(t):
        return 0.5

    typical.staying_open = lambda t: 1.0
    plan = plan_night([long, short], remaining(long, short), NIGHT, CFG, open_chance=typical)
    assert plan.blocks[0].target is long


def test_roof_shortfall_is_the_share_past_the_expected_opening():
    assert planner.roof_shortfall(4 * 3600, 2 * 3600) == pytest.approx(0.5)
    assert planner.roof_shortfall(3600, 2 * 3600) == 0.0
    assert planner.roof_shortfall(0, 0) == 0.0


def test_a_closed_roof_is_the_reason_given():
    target = single()
    plan = plan_night([target], remaining(target), NIGHT, CFG, open_chance=lambda t: 0.0)
    assert not plan.blocks
    assert plan.skipped[target.id] == "roof likely closed while it's up"


def test_roof_chance_pushes_the_finish_later_and_targets_still_share(tmp_path):
    first = single("First", goal_hours=12.0)
    second = single("Second", ra=4.2, goal_hours=12.0)
    log = SessionLog(str(tmp_path / "s.json"))
    now = datetime(2026, 11, 5, 18, tzinfo=timezone.utc).timestamp()
    clear = planner.finish_nights(planner.forecast([first, second], log, CFG, now, nights=14), [first, second], log)
    cloudy = planner.finish_nights(
        planner.forecast([first, second], log, CFG, now, nights=14, open_chance=lambda t: 0.5), [first, second], log
    )
    assert set(clear) == {"First", "Second"}
    # Sharing the nights, the second waits on the first even when every night is clear.
    assert clear["Second"] > clear["First"]
    assert cloudy.get("First", "9999") > clear["First"]


def test_a_setting_season_presses_harder_than_one_with_room():
    # Nov 14: NGC 6960 (Cygnus) leaves the evening sky in December; M 42 is just rising.
    cygnus, orion = framed(goal_hours=40.0, min_session_hours=1.0), single("M 42", ra=5.59, dec=-5.39, goal_hours=40.0)
    key = "2026-11-14"
    seasons = planner.season_profile([cygnus, orion], CFG, key)
    setting = planner.season_left(seasons[cygnus.id], key)
    assert setting is not None and setting[1] < "2027-01-01"
    assert planner.season_pressure(40.0, setting, key, CFG) > 0.25
    assert planner.season_pressure(40.0, planner.season_left(seasons[orion.id], key), key, CFG) < 0.1


def test_last_usable_night_is_exact_not_the_sample():
    cygnus = framed(min_session_hours=1.0)
    key = "2026-11-14"
    sampled = planner.season_left(planner.season_profile([cygnus], CFG, key)[cygnus.id], key)[1]
    last = planner.last_usable_night(cygnus, CFG, sampled)
    day = lambda key, n: (datetime.fromisoformat(key) + timedelta(days=n)).date().isoformat()  # noqa: E731
    assert sampled <= last < day(sampled, planner.SEASON_STRIDE)
    assert planner._usable_s(planner._Night(day(last, 1), CFG), cygnus, CFG) == 0


def test_pressure_fades_when_the_season_ends_far_off():
    cfg = replace(CFG, typical_open_chance=1.0)
    key = "2026-11-14"
    soon = planner.season_pressure(10.0, (20.0, "2026-11-30"), key, cfg)
    later = planner.season_pressure(10.0, (20.0, "2027-01-29"), key, cfg)
    assert soon == pytest.approx(0.5)
    assert later == pytest.approx(soon * planner.SEASON_URGENT_DAYS / 81)
    assert planner.season_pressure(10.0, None, key, cfg) == 0.0
    assert planner.season_pressure(0.0, (20.0, "2026-11-30"), key, cfg) == 0.0


def test_season_pressure_wins_the_shared_evening(tmp_path):
    key = "2026-11-14"
    cygnus = framed(goal_hours=40.0, min_session_hours=1.0)
    andromeda = single("M 31", ra=0.71, dec=41.27, goal_hours=40.0, priority="high")
    seasons = planner.season_profile([cygnus, andromeda], CFG, key)
    calm = plan_night([cygnus, andromeda], remaining(cygnus, andromeda), key, CFG)
    pushed = plan_night([cygnus, andromeda], remaining(cygnus, andromeda), key, CFG, season=seasons)
    hours = lambda plan, t: sum(b.expected_hours for b in plan.blocks if b.target is t)  # noqa: E731
    assert hours(pushed, cygnus) > hours(calm, cygnus)


# ---- schedules -------------------------------------------------------------


def test_plan_converts_to_a_schedule_the_automation_accepts():
    first, second = framed(exposure_s=20.0), single(exposure_s=30.0)
    plan = plan_night([first, second], remaining(first, second), NIGHT, CFG)
    doc = to_schedule(plan)
    errors, _ = schedule_tools.validate_items(doc["list"])
    assert not errors
    actions = [i["action"] for i in doc["list"]]
    assert "start_framed_mosaic" in actions and "start_mosaic" in actions
    item = next(i for i in doc["list"] if i["action"] == "start_framed_mosaic")
    assert item["params"]["mosaic_scale"] == 1.7
    assert item["params"]["panel_time_sec"] == plan.blocks[0].stack_s


# ---- importing -------------------------------------------------------------

PLAN = {
    "plan_name": "Cygnus",
    "list": [
        {
            "target_name": "NGC 6960",
            "target_ra_dec": [20.872814, 30.481741],
            "lp_filter": True,
            "mosaic": {"scale": 1.7, "angle": 190.0, "star_map_angle": 12.05},
        },
        {"target_name": "M 42", "target_ra_dec": [5.5881, -5.39], "lp_filter": False},
        {"target_name": "here", "target_ra_dec": [-1.0, -1.0]},
    ],
}


def test_each_target_runs_at_its_own_exposure_and_filter():
    first, second = framed(exposure_s=20.0, lp_filter=False), single(exposure_s=60.0, lp_filter=True)
    plan = plan_night([first, second], remaining(first, second), NIGHT, CFG)
    items = to_schedule(plan)["list"]
    exposure = None
    seen = {}
    for item in items:
        if item["action"] == "set_setting":
            exposure = item["params"]["exp_ms"]["stack_l"]
        elif item["action"] in ("start_mosaic", "start_framed_mosaic"):
            seen[item["params"]["target_name"]] = (exposure, item["params"]["is_use_lp_filter"])
    assert seen[first.name] == (20000, False)
    assert seen[second.name] == (60000, True)


def test_app_plan_keeps_its_framing_and_asks_for_a_long_run():
    found = targets_from_plan(PLAN)
    assert [t["name"] for t in found] == ["NGC 6960", "M 42"]
    assert found[0]["mosaic_scale"] == 1.7
    assert found[0]["mosaic_angle"] == 10.0
    assert found[0]["mosaic_star_map_angle"] == 12.05
    assert found[0]["min_session_hours"] == 4.0
    assert "mosaic_scale" not in found[1]


def test_stored_schedule_imports_with_its_exposure():
    found = targets_from_schedule(
        schedule_tools.plan_to_schedule(PLAN)["list"]
        + [{"action": "start_mosaic", "params": {"target_name": "x", "ra": -1, "dec": -1}}],
        "Cygnus.json",
    )
    assert [t["name"] for t in found] == ["NGC 6960", "M 42"]
    assert found[0]["exposure_s"] == 30.0
    assert found[0]["mosaic_scale"] == 1.7


def test_reimport_updates_framing_but_keeps_goal_and_settings(tmp_path):
    queue = TargetQueue(str(tmp_path / "t.json"))
    assert queue.merge(targets_from_plan(PLAN), goal_hours=12.0) == (2, 0)
    first = queue.all()[0]
    queue.update(first.id, goal_hours=30.0, priority="high")
    changed = json.loads(json.dumps(PLAN))
    changed["list"][0]["mosaic"]["angle"] = 45.0
    changed["list"][0]["target_name"] = "ngc  6960"
    assert queue.merge(targets_from_plan(changed), goal_hours=5.0) == (0, 2)
    again = queue.all()[0]
    assert again.goal_hours == 30.0 and again.priority == "high"
    assert again.mosaic_angle == 45.0 and again.name == "NGC 6960"


def test_unreadable_target_list_is_not_overwritten(tmp_path):
    path = tmp_path / "t.json"
    path.write_text("{broken")
    queue = TargetQueue(str(path))
    with pytest.raises(RuntimeError):
        queue.merge(targets_from_plan(PLAN))
    assert path.read_text() == "{broken"


class _Device:
    def __init__(self, **replies):
        self.replies, self.asked = replies, []

    def send_message_param_sync(self, data):
        self.asked.append(data["method"])
        return self.replies.get(data["method"], {"error": "method not found", "code": 103})


def test_loaded_plan_reads_app_state():
    device = _Device(iscope_get_app_state={"result": {"ViewPlan": {"plan": PLAN}}})
    assert schedule_tools.loaded_plan(device) is PLAN


def test_loaded_plan_is_none_when_the_scope_holds_none():
    device = _Device(iscope_get_app_state={"result": {"View": {}}})
    assert schedule_tools.loaded_plan(device) is None
    assert device.asked == ["iscope_get_app_state", "get_view_plan"]


def test_loaded_plan_falls_back_for_other_firmware():
    device = _Device(iscope_get_app_state={"result": {}}, get_view_plan={"result": PLAN})
    assert schedule_tools.loaded_plan(device) is PLAN


# ---- session record --------------------------------------------------------


def test_a_run_is_one_row_however_often_it_is_seen(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking(stacked=10, lapse=600), "n", 1000)
    log.observe(stacking(stacked=20, lapse=1200), "n", 1600)
    rows = log.rows()
    assert len(rows) == 1 and rows[0]["stacked"] == 20


def test_a_reading_between_exposures_keeps_the_hours(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking("M 42", stacked=100, lapse=1100, exposure=10), "n", 1000)
    log.observe(stacking("M 42", stacked=101, lapse=1110, exposure=0.0), "n", 1010)
    assert log.progress(single("M 42")).counted_hours == pytest.approx(101 * 10 / 3600)


def test_a_restart_of_alp_continues_the_run(tmp_path):
    path = str(tmp_path / "s.json")
    first = SessionLog(path)
    first.observe(stacking(stacked=10, lapse=600), "n", 1000)
    first.flush()
    second = SessionLog(path)
    second.observe(stacking(stacked=30, lapse=1800), "n", 2200)
    rows = second.rows()
    assert len(rows) == 1 and rows[0]["stacked"] == 30


def test_a_new_stack_of_the_same_target_is_a_new_run(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking(stacked=100, lapse=3600), "n", 10000)
    log.observe(stacking(stacked=5, lapse=100), "n", 20000)
    assert len(log.rows()) == 2


def test_only_real_stacking_is_recorded(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(ScopeState(view_state="working", view_stage="AutoGoto", view_target="M 42"), "n", 1)
    log.observe(stacking(stacked=0), "n", 2)
    assert log.rows() == []


def test_progress_saved_within_a_minute_and_when_stacking_ends(tmp_path):
    path = tmp_path / "s.json"
    log = SessionLog(str(path))
    log.observe(stacking(stacked=1), "n", 1000)
    assert not path.exists()
    log.observe(stacking(stacked=2), "n", 1061)
    assert json.loads(path.read_text())[0]["stacked"] == 2
    log.observe(stacking(stacked=3), "n", 1070)
    log.observe(ScopeState(), "n", 1080)
    assert json.loads(path.read_text())[0]["stacked"] == 3


def test_unjudged_framed_run_counts_once_it_ran_an_hour(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    target = framed()
    log.observe(stacking(stacked=90, lapse=1800, exposure=20, scale=1.7), "n", 10000)
    short = log.progress(target)
    assert short.counted_hours == 0 and short.partial_hours == pytest.approx(0.5)
    log.observe(stacking(stacked=720, lapse=4 * 3600, exposure=20, scale=1.7), "n", 90000)
    full = log.progress(target)
    assert full.counted_hours == pytest.approx(4.0)
    assert full.sessions == 2


def _ended_run(log, lapse, stacked=74, exposure=30.0, at=10000):
    log.observe(stacking(stacked=stacked, lapse=lapse, exposure=exposure, scale=2.3), "n", at)
    log.observe(ScopeState(), "n", at + 10)


def test_a_covered_framing_short_of_a_full_cycle_does_not_count(tmp_path):
    # 2026-11-19: a 27 min Sh2-171 run of a 1.025 h framing came out 1% black.
    log = SessionLog(str(tmp_path / "s.json"), cycle_hours=lambda scale: 1.0)
    _ended_run(log, lapse=1620)
    log.review("share", 10000 + 600, folder="ok", find=lambda d, n, e: "/x/Stacked_74.jpg", measure=lambda p: 0.01)
    progress = log.progress(framed())
    assert progress.counted_hours == 0 and progress.stacks == 0
    assert progress.partial_hours == pytest.approx(74 * 30 / 3600)


def test_a_covered_framing_of_a_full_cycle_counts(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"), cycle_hours=lambda scale: 1.0)
    _ended_run(log, lapse=3600)
    log.review("share", 10000 + 600, folder="ok", find=lambda d, n, e: "/x/Stacked_74.jpg", measure=lambda p: 0.01)
    progress = log.progress(framed())
    assert progress.counted_hours == pytest.approx(74 * 30 / 3600) and progress.stacks == 1


def test_the_cycle_comes_from_the_scopes_estimate_beside_the_log(tmp_path):
    (tmp_path / "roof_framing.json").write_text('{"2.30": 2.125}')
    log = SessionLog(str(tmp_path / "s.json"))
    _ended_run(log, lapse=2 * 3600)  # covered, but short of 2.125 h
    log.review("share", 10000 + 600, folder="ok", find=lambda d, n, e: "/x/s.jpg", measure=lambda p: 0.0)
    assert log.progress(framed()).counted_hours == 0


def test_a_target_short_of_three_stacks_still_wants_runs(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking("M 42", stacked=720, lapse=7300, exposure=10), "n", 10_000)
    target = single("M 42", goal_hours=1.0, min_session_hours=1.5)
    # 2 h is past the 1 h goal, but one stack can't be stacked with others: two more runs.
    assert planner.remaining_hours([target], log)[target.id] == pytest.approx(2 * 1.5)
    for n in range(2):
        log.observe(stacking("M 42", stacked=720, lapse=7300, exposure=10), "n", 30_000 + n * 20_000)
    assert planner.remaining_hours([target], log)[target.id] == 0


def test_an_rgb_stars_target_is_done_with_one_stack(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking("M 42 RGB stars", stacked=720, lapse=7300, exposure=10), "n", 10_000)
    target = single("M 42 RGB stars", goal_hours=1.0, min_session_hours=1.5)
    # A single stack is enough to pull the stars out.
    assert target_queue.min_stacks(target) == 1
    assert planner.remaining_hours([target], log)[target.id] == 0


def test_a_target_marked_complete_is_not_planned(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    target = single("M 42", goal_hours=10.0, completed="2026-12-01")
    remaining = planner.remaining_hours([target], log)
    assert remaining[target.id] == 0
    plan = plan_night([target], remaining, NIGHT, CFG)
    assert not plan.blocks and plan.skipped[target.id] == "marked complete"


def test_a_covered_framing_counts_without_a_known_cycle(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    _ended_run(log, lapse=1200)
    judged = log.review("share", 10000 + 600, folder="ok", find=lambda d, n, e: "/x/Stacked_74.jpg", measure=lambda p: 0.07)
    assert judged == 1
    progress = log.progress(framed())
    assert progress.counted_hours == pytest.approx(74 * 30 / 3600) and progress.partial_hours == 0
    assert log.rows()[0]["stack"] == "Stacked_74.jpg"


def test_a_framing_with_holes_does_not_count_however_long(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    _ended_run(log, lapse=5 * 3600)
    log.review("share", 10000 + 600, folder="ok", find=lambda d, n, e: "/x/s.jpg", measure=lambda p: 0.83)
    progress = log.progress(framed())
    assert progress.counted_hours == 0 and progress.partial_hours > 0


def test_review_waits_for_the_file_then_falls_back_to_length(tmp_path):
    from roof.sessions import COVERAGE_GIVE_UP_S, COVERAGE_WAIT_S

    log = SessionLog(str(tmp_path / "s.json"))
    _ended_run(log, lapse=2 * 3600)
    ended = log.rows()[0]["last_seen"]
    none = lambda d, n, e: None  # noqa: E731
    assert log.review("share", ended + COVERAGE_WAIT_S - 1, folder="ok", find=none) == 0  # too soon
    assert log.review("share", ended + COVERAGE_WAIT_S, folder="ok", find=none) == 0  # not saved yet
    assert "covered" not in log.rows()[0]
    assert log.review("share", ended + COVERAGE_GIVE_UP_S, folder="ok", find=none) == 1
    assert log.rows()[0]["covered"] is None
    assert log.progress(framed()).counted_hours > 0  # two hours, so its length counts


def test_review_leaves_single_frames_and_judged_runs_alone(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking("M 42", stacked=60, lapse=600, exposure=10), "n", 1000)
    log.observe(ScopeState(), "n", 1010)
    _ended_run(log, lapse=1200, at=20000)
    seen = []
    log.review("share", 30000, folder="ok", find=lambda d, n, e: seen.append(n) or "/x/s.jpg", measure=lambda p: 0.1)
    log.review("share", 40000, folder="ok", find=lambda d, n, e: seen.append(n) or "/x/s.jpg", measure=lambda p: 0.1)
    assert len(seen) == 1


def test_black_share_reads_a_real_jpeg(tmp_path):
    from PIL import Image

    from roof.coverage import black_share

    image = Image.new("RGB", (400, 200), (40, 30, 30))
    image.paste((0, 0, 0), (0, 0, 100, 200))  # a quarter with no data
    path = tmp_path / "Stacked_1.jpg"
    image.save(path)
    assert black_share(str(path)) == pytest.approx(0.25, abs=0.02)


def test_a_single_frame_stack_too_thin_to_use_does_not_count(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking("M 42", stacked=60, lapse=600, exposure=10), "n", 1000)
    progress = log.progress(single("M 42"))
    assert progress.counted_hours == 0.0 and progress.stacks == 0
    assert progress.partial_hours == pytest.approx(60 * 10 / 3600)


def test_a_single_frame_stack_of_a_quarter_hour_counts(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking("M 42", stacked=90, lapse=1000, exposure=10), "n", 1000)
    progress = log.progress(single("M 42"))
    assert progress.counted_hours == pytest.approx(0.25) and progress.stacks == 1


def test_mosaic_panel_suffix_counts_for_its_target(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking("M 42_11", stacked=60, lapse=600, exposure=10), "n", 1000)
    assert log.progress(single("M 42")).sessions == 1


def test_damaged_record_is_kept_aside(tmp_path):
    path = tmp_path / "s.json"
    path.write_text("[{broken")
    log = SessionLog(str(path))
    assert log.rows() == []
    assert (tmp_path / "s.json.damaged").read_text() == "[{broken"


def test_scope_read_carries_the_stack_counters():
    app_state = {
        "View": {
            "state": "working",
            "stage": "Stack",
            "target_name": "NGC 6960",
            "Stack": {
                "lapse_ms": 8584319,
                "stacked_frame": 253,
                "dropped_frame": 92,
                "Exposure": {"exp_ms": 20000.0},
            },
        }
    }
    device = SimpleNamespace(
        is_connected=True,
        device_name="scope",
        schedule={"state": "working", "list": [], "item_number": 0},
        scheduler_thread=None,
        send_message_param_sync=lambda data: {
            "result": app_state if data["method"] == "iscope_get_app_state" else {}
        },
    )
    state = RealScope(lambda: device).read()
    assert (state.view_target, state.stacked, state.dropped) == ("NGC 6960", 253, 92)
    assert state.exposure_s == 20.0
    assert state.stack_lapse_s == pytest.approx(8584.319)


# ---- page ------------------------------------------------------------------


@pytest.fixture
def page(monkeypatch, tmp_path):
    import falcon
    import falcon.testing

    from roof import queue_web
    from roof import web as roof_web
    from roof.config import Settings

    class Fake:
        requests = []

        def request(self, command):
            self.requests.append(command)

        def status(self):
            return {}

    log = SessionLog(str(tmp_path / "s.json"))
    monkeypatch.setattr(roof_web, "get_automation", Fake)
    monkeypatch.setattr(queue_web, "session_log", lambda: log)
    monkeypatch.setattr(queue_web, "_base", lambda: str(tmp_path))
    monkeypatch.setattr(roof_web.focus, "listen", lambda: None)
    monkeypatch.setattr(
        queue_web.roof_config,
        "load",
        lambda: Settings(lat=31.0, lon=-99.0, min_target_alt_deg=20.0),
    )
    monkeypatch.setattr(queue_web.planner, "config_from_settings", lambda s: CFG)
    monkeypatch.chdir(tmp_path)
    app = falcon.App()
    app.req_options.auto_parse_form_urlencoded = False
    for path, resource in queue_web.PAGES.items():
        app.add_route(f"/{path}", resource())
    return falcon.testing.TestClient(app), queue_web, tmp_path


FORM = {"Content-Type": "application/x-www-form-urlencoded"}


def test_page_actions_edit_the_list(page, monkeypatch):
    client, queue_web, _ = page
    monkeypatch.setattr(queue_web, "_front", lambda: _NoPage(), raising=False)
    import roof.web

    monkeypatch.setattr(roof.web, "_front", lambda: _NoPage())
    body = "name=M+42&ra=5h35m17s&dec=-5d23m&goal_hours=6&lp_filter=on"
    assert client.simulate_post("/targets/add", headers=FORM, body=body).status_code == 302
    target = queue_web._queue().all()[0]
    assert target.goal_hours == 6.0 and target.lp_filter
    assert target.ra == pytest.approx(5.5881, abs=0.001)

    body = f"id={target.id}&goal_hours=9&min_session_hours=2&prior_hours=1.5&priority=high&enabled=on"
    client.simulate_post("/targets/update", headers=FORM, body=body)
    target = queue_web._queue().all()[0]
    assert (target.goal_hours, target.min_session_hours, target.prior_hours) == (9.0, 2.0, 1.5)
    assert target.priority == "high" and target.enabled

    client.simulate_post("/targets/remove", headers=FORM, body=f"id={target.id}")
    assert queue_web._queue().all() == []


@pytest.mark.parametrize(
    "body",
    [
        "name=&ra=1&dec=1",
        "name=x&ra=25&dec=1",
        "name=x&ra=1&dec=91",
        "name=x&ra=nonsense&dec=1",
        "name=x&ra=1&dec=1&goal_hours=-1",
    ],
)
def test_bad_targets_are_refused(page, monkeypatch, body):
    client, queue_web, _ = page
    import roof.web

    monkeypatch.setattr(roof.web, "_front", lambda: _NoPage())
    assert client.simulate_post("/targets/add", headers=FORM, body=body).status_code == 400
    assert queue_web._queue().all() == []


def test_cross_origin_post_to_the_list_is_refused(page):
    client, _, _ = page
    result = client.simulate_post(
        "/targets/remove",
        headers={"Origin": "http://evil.example", "Host": "localhost:5432"},
    )
    assert result.status_code == 403


def test_context_reports_progress_and_tonight(page, monkeypatch):
    _, queue_web, _ = page
    monkeypatch.setattr(
        queue_web.time, "time", lambda: datetime(2026, 11, 6, 2, tzinfo=timezone.utc).timestamp()
    )
    queue_web._queue().merge(targets_from_plan(PLAN), goal_hours=4.0)
    context = queue_web._context()
    assert {r["target"].name for r in context["rows"]} == {"NGC 6960", "M 42"}
    assert context["tonight"]["blocks"]
    assert len(context["nights"]) == queue_web.SHOWN_NIGHTS - 1


class _NoPage:
    def flash(self, resp, message):
        self.message = message

    def redirect(self, location):
        import falcon

        raise falcon.HTTPFound(location)


def test_nav_lists_the_page_first_under_plan():
    import front.app as front_app

    html = front_app.fetch_template("ssc/nav.html").render(root="/1", telescope={}, partial_path="targets")
    assert '<a class="ssc-widenav__item" href="/1/targets" aria-current="true">Plan</a>' in html
    assert 'href="/1/targets" aria-current="page">Targets</a>' in html


# ---- writing the night's plan ----------------------------------------------

SETTINGS = SimpleNamespace(lat=CFG.lat, lon=CFG.lon, sun_max_deg=-18.0, min_target_alt_deg=20.0)
DUSK = datetime(2026, 11, 6, 1, 15, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def plain_config(monkeypatch):
    monkeypatch.setattr(planner, "config_from_settings", lambda s: CFG)


def test_writes_a_valid_plan_when_a_target_is_ready(tmp_path, plain_config):
    log = SessionLog(str(tmp_path / "s.json"))
    ready, why = planner.write_night_plan(SETTINGS, [framed()], log, DUSK, str(tmp_path))
    assert ready and not why
    items, errors, _ = schedule_tools.load(str(tmp_path / schedule_tools.PLAN_FILE))
    assert items and not errors


def test_not_ready_while_the_first_target_is_hours_away(tmp_path, plain_config):
    log = SessionLog(str(tmp_path / "s.json"))
    late = single("M 42", ra=5.59, dec=-5.39)
    ready, why = planner.write_night_plan(SETTINGS, [late], log, DUSK, str(tmp_path))
    assert not ready and "M 42" in why
    assert not (tmp_path / schedule_tools.PLAN_FILE).exists()


def test_not_ready_when_nothing_can_be_imaged(tmp_path, plain_config):
    log = SessionLog(str(tmp_path / "s.json"))
    ready, why = planner.write_night_plan(SETTINGS, [], log, DUSK, str(tmp_path))
    assert not ready and "rest of this night" in why


def test_schedule_ends_at_a_gap_worth_parking_for():
    early = single("A", ra=20.87, dec=30.48, goal_hours=1.0)
    late = single("B", ra=6.0, dec=-5.0, goal_hours=1.0)
    plan = plan_night([early, late], remaining(early, late), NIGHT, CFG)
    assert plan.blocks[1].start - plan.blocks[0].end >= planner.PARK_GAP_S
    names = [i["params"]["target_name"] for i in to_schedule(plan)["list"] if "target_name" in i["params"]]
    assert names == ["A"]


def test_short_gap_waits_with_the_arm_open():
    early = single("A")
    plan = planner.NightPlan(key=NIGHT, dark_start=0, dark_end=9000)
    plan.blocks = [
        planner.Block(early, 0, 3600, 180, 1.0),
        planner.Block(early, 4200, 7800, 180, 1.0),
    ]
    actions = [i["action"] for i in to_schedule(plan)["list"]]
    assert actions.count("start_mosaic") == 2 and actions.count("wait_for") == 1


# ---- automation running from the list --------------------------------------


class _ListRig:
    """The roof test rig, selecting the target list with a scripted planner."""

    def __init__(self, tmp_path):
        from tests.test_roof import Rig

        self.rig = Rig(tmp_path)
        self.rig.settings = replace(self.rig.settings, schedule=schedule_tools.TARGET_LIST)
        self.answer = (True, "")
        self.plans = 0
        self.panel_time = 3600
        self.rig.auto._plan_targets = self._plan

    def _plan(self, s, now, exclude=()):
        self.plans += 1
        self.excluded = set(exclude)
        if self.answer[0]:
            self.rig.write(
                schedule_tools.PLAN_FILE,
                [
                    {
                        "action": "start_mosaic",
                        "params": {"target_name": f"run {self.plans}", "panel_time_sec": self.panel_time},
                    }
                ],
            )
        return self.answer

    def finish_schedule(self, after):
        self.rig.set_scope(sched_state="complete")
        self.rig.tick(after)
        self.rig.set_scope(parked=True, sched_state="stopped")
        self.rig.tick(10)


@pytest.fixture
def list_rig(tmp_path):
    return _ListRig(tmp_path)


def test_waits_with_the_arm_closed_until_a_target_is_due(list_rig):
    rig = list_rig.rig
    list_rig.answer = (False, "next target is M 42 at 23:05")
    rig.tick()
    rig.tick(121)
    assert "open_arm" not in str(rig.scope.calls)
    assert rig.auto.phase == IDLE
    assert "M 42" in rig.auto.status()["note"]


def test_a_failing_planner_only_delays_the_start(list_rig):
    rig = list_rig.rig

    def broken(s, now, exclude=()):
        raise RuntimeError("target list unreadable")

    rig.auto._plan_targets = broken
    rig.tick()
    rig.tick(121)
    assert rig.auto.phase == IDLE
    assert "unreadable" in rig.auto.status()["note"]


def test_starts_the_plan_from_its_first_item(list_rig):
    rig = list_rig.rig
    rig.settle_and_start()
    assert ("start_scheduler", 1) in rig.scope.calls


def test_reopening_the_roof_replans_instead_of_resuming(list_rig):
    rig = list_rig.rig
    rig.settle_and_start()
    before = list_rig.plans
    rig.safety = UNSAFE
    rig.tick()
    rig.tick(31)
    rig.set_scope(parked=True, sched_state="stopped")
    rig.tick(10)
    assert rig.auto.status()["resume_item"] is None
    rig.safety = SAFE
    rig.tick()
    rig.tick(121)
    assert list_rig.plans > before


def test_a_finished_plan_parks_then_plans_again(list_rig):
    rig = list_rig.rig
    rig.settle_and_start()
    list_rig.answer = (False, "no target on the list can be imaged for the rest of this night")
    list_rig.finish_schedule(after=3600)
    assert rig.auto.status()["completed"] is False
    assert "park" in rig.scope.calls
    before = list_rig.plans
    rig.tick(10)
    assert list_rig.plans > before
    assert "rest of this night" in rig.auto.status()["note"]


def _failed_name(rig):
    (name,) = rig.auto._failed_targets
    return name


def _fail_target(list_rig, after=60):
    """The scope reaches the plan's target, never stacks it, and the schedule ends."""
    rig = list_rig.rig
    rig.set_scope(sched_state="working", item_number=1, view_stage="AutoGoto")
    rig.tick(10)
    list_rig.finish_schedule(after=after)


def test_a_target_that_never_stacks_is_left_out_and_the_night_replanned(list_rig):
    rig = list_rig.rig
    rig.settle_and_start()
    _fail_target(list_rig)
    status = rig.auto.status()
    assert status["completed"] is False
    assert "ended well before" not in status["alarm"]
    assert "park" in rig.scope.calls
    name = _failed_name(rig)
    assert any(f"{name} failed" in line and "one more try" in line for line in status["log"])
    rig.tick(10)
    assert list_rig.excluded == {name}


def test_a_failed_target_gets_one_more_try_later_then_waits_for_tomorrow(list_rig):
    from roof.automation import FAILED_RETRY_S

    rig = list_rig.rig
    rig.settle_and_start()
    _fail_target(list_rig)
    rig.tick(FAILED_RETRY_S)
    assert list_rig.excluded == set()  # its second chance
    auto = rig.auto
    name = _failed_name(rig)
    # It fails again on that second run.
    auto._active_items = [{"action": "start_mosaic", "params": {"target_name": name, "panel_time_sec": 3600}}]
    auto._launched_at = rig.now
    auto.phase = IMAGING
    rig.set_scope(parked=False)
    _fail_target(list_rig)
    assert auto._failed_targets[name]["count"] == 2
    rig.tick(FAILED_RETRY_S * 3)
    assert list_rig.excluded == {name}


def test_a_target_skipped_for_altitude_is_not_a_failure(list_rig):
    rig = list_rig.rig
    rig.settle_and_start()
    rig.settings = replace(rig.settings, min_target_alt_deg=20.0)
    rig.alts.update({f"run {n}": 5.0 for n in range(1, 5)})
    rig.set_scope(sched_state="working", item_number=1, view_stage="AutoGoto")
    rig.tick(10)
    list_rig.finish_schedule(after=60)
    status = rig.auto.status()
    assert status["completed"] is True and "ended well before" in status["alarm"]


def test_failures_survive_a_restart(list_rig):
    rig = list_rig.rig
    rig.settle_and_start()
    _fail_target(list_rig)
    rig.auto = rig.build()
    rig.auto._plan_targets = list_rig._plan
    rig.tick()
    rig.tick(121)
    assert list_rig.excluded == {_failed_name(rig)}


def test_a_plan_ending_early_stops_for_the_night_with_an_alarm(list_rig):
    rig = list_rig.rig
    rig.settle_and_start()
    # It stacked, so there's no failed target to leave out and replanning would repeat it.
    rig.set_scope(sched_state="working", item_number=1, view_stage="Stack")
    rig.tick(10)
    list_rig.finish_schedule(after=60)
    status = rig.auto.status()
    assert status["completed"] is True
    assert "ended well before" in status["alarm"]
    before = list_rig.plans
    rig.tick(10)
    assert list_rig.plans == before


def test_runs_a_night_are_capped(list_rig):
    from roof.automation import MAX_LIST_RUNS

    rig = list_rig.rig
    rig.settle_and_start()
    auto = rig.auto
    auto._list_runs_night = night_key(rig.now, rig.settings.lon)
    auto._list_runs = MAX_LIST_RUNS - 1
    list_rig.finish_schedule(after=3600)
    assert auto.status()["completed"] is True


def test_a_schedule_file_still_finishes_the_night(tmp_path):
    from tests.test_roof import Rig, _target

    rig = Rig(tmp_path)
    rig.write("Plan.json", [_target("A")])
    rig.settings = replace(rig.settings, schedule="Plan.json")
    rig.settle_and_start()
    rig.set_scope(sched_state="complete")
    rig.tick(3600)
    assert rig.auto.status()["completed"] is True


def test_roof_page_accepts_the_target_list_choice(monkeypatch):
    import falcon
    import falcon.testing

    from roof import web as roof_web

    saved = {}
    monkeypatch.setattr(roof_web.roof_config, "save", lambda k, v: saved.update({k: v}))
    monkeypatch.setattr(roof_web, "get_automation", lambda: SimpleNamespace(request=lambda c: None))
    monkeypatch.setattr(roof_web, "_front", lambda: _NoPage())
    app = falcon.App()
    app.req_options.auto_parse_form_urlencoded = False
    app.add_route("/roof/select", roof_web.RoofSelect())
    client = falcon.testing.TestClient(app)
    body = f"schedule={schedule_tools.TARGET_LIST}"
    assert client.simulate_post("/roof/select", headers=FORM, body=body).status_code == 302
    assert saved == {"schedule": schedule_tools.TARGET_LIST}


# ---- the scope's estimate for a framing -------------------------------------


def test_known_framing_size_needs_no_learning(tmp_path):
    estimates = FramingEstimates(str(tmp_path / "f.json"))
    assert estimates.hours(1.7) == 1.375
    assert estimates.hours(2.2) is None


def test_estimates_are_learned_and_kept(tmp_path):
    path = str(tmp_path / "f.json")
    assert FramingEstimates(path).note(2.2, 3.0) is True
    assert FramingEstimates(path).note(2.2, 3.0) is False
    assert FramingEstimates(path).hours(2.2) == 3.0
    assert FramingEstimates(path).hours(1.7) == 1.375


def test_damaged_estimates_fall_back_to_the_known_ones(tmp_path):
    path = tmp_path / "f.json"
    path.write_text("{broken")
    assert FramingEstimates(str(path)).hours(1.7) == 1.375


def test_new_framed_targets_start_at_the_estimate(tmp_path):
    found = apply_estimates(targets_from_plan(PLAN), FramingEstimates(str(tmp_path / "f.json")))
    assert found[0]["min_session_hours"] == 1.375
    assert "min_session_hours" not in found[1]


def test_unknown_size_keeps_the_fallback(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["list"][0]["mosaic"]["scale"] = 2.5
    found = apply_estimates(targets_from_plan(plan), FramingEstimates(str(tmp_path / "f.json")))
    assert found[0]["min_session_hours"] == 4.0


def test_reimport_does_not_change_a_chosen_shortest_run(tmp_path):
    queue = TargetQueue(str(tmp_path / "t.json"))
    estimates = FramingEstimates(str(tmp_path / "f.json"))
    queue.merge(apply_estimates(targets_from_plan(PLAN), estimates))
    first = queue.all()[0]
    queue.update(first.id, min_session_hours=6.0)
    queue.merge(apply_estimates(targets_from_plan(PLAN), estimates))
    assert queue.all()[0].min_session_hours == 6.0


def test_page_flags_a_shortest_run_under_the_estimate(page, monkeypatch):
    _, queue_web, _ = page
    monkeypatch.setattr(
        queue_web.time, "time", lambda: datetime(2026, 11, 6, 2, tzinfo=timezone.utc).timestamp()
    )
    queue_web._queue().merge(targets_from_plan(PLAN))
    target = queue_web._queue().all()[0]
    queue_web._queue().update(target.id, min_session_hours=1.0)
    rows = {r["target"].name: r for r in queue_web._context()["rows"]}
    assert rows["NGC 6960"]["short"] is True and rows["NGC 6960"]["estimate"] == 1.375
    assert rows["M 42"]["short"] is False and rows["M 42"]["estimate"] is None
    queue_web._queue().update(target.id, min_session_hours=1.375)
    assert queue_web._context()["rows"][0]["short"] is False


def test_saving_under_the_estimate_warns(page, monkeypatch):
    client, queue_web, _ = page
    import roof.web

    shown = _NoPage()
    monkeypatch.setattr(roof.web, "_front", lambda: shown)
    queue_web._queue().merge(targets_from_plan(PLAN))
    target = queue_web._queue().all()[0]
    body = f"id={target.id}&goal_hours=9&min_session_hours=1&prior_hours=0&priority=normal&enabled=on"
    client.simulate_post("/targets/update", headers=FORM, body=body)
    assert "1.375 h estimate" in shown.message


def test_automation_learns_the_estimate_only_while_stacking(tmp_path):
    from tests.test_roof import Rig

    rig = Rig(tmp_path)
    estimates = FramingEstimates(str(tmp_path / "f.json"))
    rig.auto._framing_estimates = estimates
    rig.auto._session_log = SessionLog(str(tmp_path / "s.json"))
    rig.set_scope(view_state="working", view_stage="AutoGoto", mosaic_scale=2.2, mosaic_estimate_h=3.0)
    rig.tick()
    assert estimates.hours(2.2) is None
    rig.set_scope(view_stage="Stack")
    rig.tick(10)
    assert estimates.hours(2.2) == 3.0


def test_scope_read_carries_the_framing_estimate():
    reply = {"setting": {"mosaic": {"scale": 1.7, "estimated_hours": 1.375}}}
    device = SimpleNamespace(
        is_connected=True,
        device_name="scope",
        schedule={"state": "stopped", "list": [], "item_number": 0},
        scheduler_thread=None,
        send_message_param_sync=lambda data: {
            "result": reply if data["method"] == "get_device_state" else {}
        },
    )
    state = RealScope(lambda: device).read()
    assert (state.mosaic_scale, state.mosaic_estimate_h) == (1.7, 1.375)


# ---- dashboard -------------------------------------------------------------


def _running_status(**kw):
    return {"uses_target_list": True, "sched_state": "working", "target_index": 1, **kw}


def _dash():
    from roof import dashboard

    return dashboard


def _no_altitude(block, settings, now):
    return 50.0


LATE = datetime(2026, 11, 6, 4, tzinfo=timezone.utc).timestamp()


def test_written_plan_times_are_read_back_for_that_night_only(tmp_path, plain_config):
    log = SessionLog(str(tmp_path / "s.json"))
    assert planner.write_night_plan(SETTINGS, [framed()], log, DUSK, str(tmp_path))[0]
    assert schedule_tools.PLAN_TIMES_FILE not in schedule_tools.list_schedules(str(tmp_path))
    times = planner.read_plan_times(str(tmp_path), NIGHT)
    assert times["blocks"][0]["name"] == "NGC 6960"
    assert planner.read_plan_times(str(tmp_path), "2026-11-06") is None


def test_running_plan_shows_its_saved_times_and_progress(tmp_path, plain_config, monkeypatch):
    dash = _dash()
    log = SessionLog(str(tmp_path / "s.json"))
    first, second = framed(priority="high", goal_hours=3.0), single(goal_hours=20.0)
    assert planner.write_night_plan(SETTINGS, [first, second], log, DUSK, str(tmp_path))[0]
    monkeypatch.setattr(schedule_tools, "schedule_dir", lambda: str(tmp_path))
    details = dash.target_list_plan(
        _running_status(target_index=2), {}, [first, second], log, SETTINGS, LATE, _no_altitude
    )
    assert [r["progress"] for r in details["rows"]] == ["done", "now"]
    assert details["rows"][0]["goal"] == "0.0 of 3 h"
    assert " to " in details["rows"][0]["when"]


def test_parked_plan_is_worked_out_live(tmp_path, plain_config, monkeypatch):
    dash = _dash()
    log = SessionLog(str(tmp_path / "s.json"))
    monkeypatch.setattr(schedule_tools, "schedule_dir", lambda: str(tmp_path))
    target = single()
    details = dash.target_list_plan(
        {"uses_target_list": True, "sched_state": "stopped"}, {}, [target], log, SETTINGS, LATE, _no_altitude
    )
    assert details["rows"][0]["name"] == target.name
    assert details["rows"][0]["progress"] is None


def test_parked_plan_explains_targets_left_out(tmp_path, plain_config, monkeypatch):
    dash = _dash()
    log = SessionLog(str(tmp_path / "s.json"))
    monkeypatch.setattr(schedule_tools, "schedule_dir", lambda: str(tmp_path))
    target = framed(min_session_hours=12.0)
    details = dash.target_list_plan(
        {"uses_target_list": True, "sched_state": "stopped"}, {}, [target], log, SETTINGS, DUSK, _no_altitude
    )
    assert details["rows"] == []
    assert details["skipped"][0]["name"] == "NGC 6960"
    assert "12 h framed run" in details["skipped"][0]["why"]


def test_goal_text_leaves_out_framed_runs_with_holes(tmp_path):
    dash = _dash()
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking(stacked=180, lapse=3600, exposure=20, scale=1.7), "n", 10000)
    log.observe(ScopeState(), "n", 10010)
    log.review("share", 11000, folder="ok", find=lambda d, n, e: "/x/s.jpg", measure=lambda p: 0.8)
    assert dash.goal_text(framed(goal_hours=15.0), log) == "0.0 of 15 h, plus 1.0 h not counted, runs not usable"
    assert dash.goal_text(framed(goal_hours=15.0, prior_hours=2.0), log).startswith("2.0 of 15 h")


def test_session_goal_finds_the_current_target(tmp_path):
    dash = _dash()
    log = SessionLog(str(tmp_path / "s.json"))
    target = single("M 42", goal_hours=6.0)
    assert dash.session_goal({"target": "m 42"}, [target], log) == "0.0 of 6 h"
    assert dash.session_goal({"target": "Other"}, [target], log) is None
    assert dash.session_goal({}, [target], log) is None


def test_schedule_files_get_no_list_details():
    assert _dash().list_details({"uses_target_list": False}, {}) == {}


def test_a_target_list_problem_never_breaks_the_dashboard(monkeypatch):
    dash = _dash()

    def broken():
        raise RuntimeError("unreadable")

    monkeypatch.setattr(dash, "target_queue", broken)
    details = dash.list_details({"uses_target_list": True}, {})
    assert "unreadable" in details["error"] and "rows" not in details


def test_a_run_is_matched_to_its_own_stack_not_a_later_one(tmp_path):
    import os

    from roof.coverage import run_stack

    folder = tmp_path / "Ngc 7000_mosaic"
    folder.mkdir()
    for name, when in (("Stacked_1_a.jpg", 1000), ("Stacked_1_a_thn.jpg", 1000), ("Stacked_74_b.jpg", 5000)):
        (folder / name).write_bytes(b"x")
        os.utime(folder / name, (when, when))
    assert run_stack(str(tmp_path), "Ngc 7000", 990).endswith("Stacked_1_a.jpg")
    assert run_stack(str(tmp_path), "Ngc 7000", 4990).endswith("Stacked_74_b.jpg")
    assert run_stack(str(tmp_path), "Ngc 7000", 9000) is None



# ---- camera choice -----------------------------------------------------------


def test_plan_carries_the_camera_for_single_frames_only():
    wide, both = single(name="Wide one", camera="wide"), single(name="Both one", ra=5.0, camera="both")
    big = framed(camera="both")  # a framed target always uses the telescope
    plan = plan_night([wide, both, big], remaining(wide, both, big), NIGHT, CFG)
    doc = to_schedule(plan)
    errors, _ = schedule_tools.validate_items(doc["list"])
    assert not errors
    by_name = {i["params"]["target_name"]: i for i in doc["list"] if "target_name" in i.get("params", {})}
    planned = {b.target.name for b in plan.blocks}
    if "Wide one" in planned:
        assert by_name["Wide one"]["params"]["camera"] == "wide"
    if "Both one" in planned:
        assert by_name["Both one"]["params"]["camera"] == "both"
    if big.name in planned:
        assert "camera" not in by_name[big.name]["params"]
    assert planned & {"Wide one", "Both one"}


def test_target_item_leaves_telescope_only_items_unchanged():
    item = schedule_tools.target_item({"target_name": "M 31", "target_ra_dec": [0.7, 41.3], "camera": "main"})
    assert item["action"] == "start_mosaic" and "camera" not in item["params"]
    item = schedule_tools.target_item({"target_name": "M 31", "target_ra_dec": [0.7, 41.3], "camera": "both"})
    assert item["params"]["camera"] == "both"
    assert schedule_tools.describe_target(item) == "Single frame, both cameras"


def test_page_saves_a_targets_camera(page, monkeypatch):
    client, queue_web, _ = page
    import roof.web

    monkeypatch.setattr(roof.web, "_front", lambda: _NoPage())
    body = "name=M+42&ra=5h35m17s&dec=-5d23m&goal_hours=6&lp_filter=on"
    client.simulate_post("/targets/add", headers=FORM, body=body)
    target = queue_web._queue().all()[0]
    assert target.camera == "main"

    base = f"id={target.id}&goal_hours=6&min_session_hours=2&prior_hours=0&priority=normal&enabled=on"
    client.simulate_post("/targets/update", headers=FORM, body=base + "&camera=both")
    assert queue_web._queue().all()[0].camera == "both"

    result = client.simulate_post("/targets/update", headers=FORM, body=base + "&camera=infrared")
    assert result.status_code == 400
    assert queue_web._queue().all()[0].camera == "both"


# ---- traditional mosaics ---------------------------------------------------


def mosaic(name="Sadr", ra=20.37, dec=40.26, across=2, up=2, **kw):
    kw.setdefault("goal_hours", 4.0)
    kw.setdefault("min_session_hours", 2.0)
    return Target(id=name, name=name, ra=ra, dec=dec, panels_ra=across, panels_dec=up, **kw)


def test_a_mosaic_names_its_panels_as_the_firmware_does():
    target = mosaic(across=3, up=2)
    assert target.mosaic and target.panels == 6
    assert target.panel_names == ["11", "21", "31", "12", "22", "32"]
    # Framing wins: a framed target is one stack, whatever its panel counts say.
    assert not replace(target, mosaic_scale=1.5).mosaic
    assert single().panel_names == []


def test_panel_hours_come_from_each_panels_stack(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking("Sadr_11", stacked=360, lapse=3700, exposure=10), "n", 10_000)
    log.observe(stacking("Sadr_21", stacked=180, lapse=1900, exposure=10), "n", 20_000)
    hours = log.panel_hours(mosaic())
    assert hours == {"11": pytest.approx(1.0), "21": pytest.approx(0.5), "12": 0.0, "22": 0.0}


def test_a_mosaics_goal_is_per_panel(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking("Sadr_11", stacked=360, lapse=3700, exposure=10), "n", 10_000)
    target = mosaic(goal_hours=4.0, prior_hours=0.5)
    # Panel 11 is short 2.5 h, the other three 3.5 h each.
    assert planner.remaining_hours([target], log)[target.id] == pytest.approx(2.5 + 3 * 3.5)
    assert planner.goal_total(target) == 16.0


def test_a_night_shoots_the_panels_furthest_behind(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking("Sadr_11", stacked=720, lapse=7300, exposure=10), "n", 10_000)
    log.observe(stacking("Sadr_21", stacked=90, lapse=1000, exposure=10), "n", 20_000)
    target = mosaic(goal_hours=4.0)
    assert planner.panels_to_shoot(target, log) == ["21", "12", "22"]
    done = mosaic(goal_hours=0.2)
    log.observe(stacking("Sadr_12", stacked=90, lapse=1000, exposure=10), "n", 30_000)
    log.observe(stacking("Sadr_22", stacked=90, lapse=1000, exposure=10), "n", 40_000)
    # Every panel has its hours, but one stack each can't be stacked together.
    assert planner.panels_to_shoot(done, log) == ["21", "12", "22"]
    for n, panel in enumerate(["11", "21", "12", "22"] * 2):
        log.observe(stacking(f"Sadr_{panel}", stacked=90, lapse=1000, exposure=10), "n", 50_000 + n * 10_000)
    assert planner.panels_to_shoot(done, log) == []


def test_a_mosaic_pays_a_slew_solve_and_focus_per_panel():
    target = mosaic()
    plan = plan_night([target], remaining(target), NIGHT, CFG)
    assert plan.blocks[0].overhead_s == 4 * CFG.switch_overhead_s


def test_a_mosaics_centre_must_clear_the_horizon_by_its_spread():
    wide = mosaic(across=3, up=3, panel_overlap=10)
    alone = single("Sadr", ra=wide.ra, dec=wide.dec)
    night = planner._Night(NIGHT, CFG)
    assert sum(night.masks(wide)[0]) < sum(night.masks(alone)[0])
    assert len(planner.panel_centres(wide, CFG)) == 9
    assert planner.panel_centres(alone, CFG) == []


def test_a_mosaic_block_becomes_a_start_mosaic_with_its_panels():
    target = mosaic(panel_overlap=15)
    plan = planner.NightPlan(key=NIGHT, dark_start=0, dark_end=9000)
    plan.blocks.append(planner.Block(target, 0, 4 * 3600, 4 * 180, 1.0))
    item = next(i for i in to_schedule(plan)["list"] if i["action"] == "start_mosaic")
    params = item["params"]
    assert (params["ra_num"], params["dec_num"], params["panel_overlap_percent"]) == (2, 2, 15)
    assert "selected_panels" not in params and "camera" not in params
    assert params["panel_time_sec"] == (4 * 3600 - 4 * 180) // 4
    assert schedule_tools.item_seconds(item) == 4 * params["panel_time_sec"]

    some = to_schedule(plan, {target.id: ["21", "22"]})["list"]
    params = next(i for i in some if i["action"] == "start_mosaic")["params"]
    assert params["selected_panels"] == "21;22"
    assert params["panel_time_sec"] == (4 * 3600 - 2 * 180) // 2
    assert schedule_tools.validate_items(some)[0] == []


def test_a_stored_mosaic_imports_with_its_panels():
    items = [
        {
            "action": "start_mosaic",
            "params": {"target_name": "Sadr", "ra": 20.37, "dec": 40.26, "ra_num": 3, "dec_num": 2,
                       "panel_overlap_percent": 25, "panel_time_sec": 600},
        }
    ]  # fmt: skip
    (found,) = targets_from_schedule(items, "test")
    assert (found["panels_ra"], found["panels_dec"], found["panel_overlap"]) == (3, 2, 25)
    assert found["min_session_hours"] == 3.0


def test_the_page_turns_a_target_into_a_mosaic_and_back(page, monkeypatch):
    client, queue_web, _ = page
    import roof.web

    monkeypatch.setattr(queue_web, "_front", lambda: _NoPage(), raising=False)
    monkeypatch.setattr(roof.web, "_front", lambda: _NoPage())
    client.simulate_post("/targets/add", headers=FORM, body="name=Sadr&ra=20.37&dec=40.26&goal_hours=4")
    target = queue_web._queue().all()[0]
    base = f"id={target.id}&goal_hours=4&min_session_hours={target.min_session_hours}&prior_hours=0&priority=normal&enabled=on"
    client.simulate_post("/targets/update", headers=FORM, body=base + "&camera=both&panels_ra=2&panels_dec=3&panel_overlap=15")
    target = queue_web._queue().all()[0]
    assert (target.panels_ra, target.panels_dec, target.panel_overlap) == (2, 3, 15)
    assert target.mosaic and target.camera == "main"  # never both: the telescope's panels
    assert target.min_session_hours == pytest.approx(3.0)  # untouched, so a mosaic's default

    framing = f"id={target.id}&ra=20.37&dec=40.26&mosaic_scale=1.5&mosaic_angle=0"
    client.simulate_post("/targets/framing", headers=FORM, body=framing)
    target = queue_web._queue().all()[0]
    assert target.framed and not target.mosaic


@pytest.mark.parametrize("panels", ["panels_ra=0&panels_dec=1", "panels_ra=6&panels_dec=1", "panels_ra=2&panels_dec=2&panel_overlap=80"])
def test_impossible_panels_are_refused(page, monkeypatch, panels):
    client, queue_web, _ = page
    import roof.web

    monkeypatch.setattr(queue_web, "_front", lambda: _NoPage(), raising=False)
    monkeypatch.setattr(roof.web, "_front", lambda: _NoPage())
    client.simulate_post("/targets/add", headers=FORM, body="name=Sadr&ra=20.37&dec=40.26&goal_hours=4")
    target = queue_web._queue().all()[0]
    body = f"id={target.id}&goal_hours=4&min_session_hours=1&prior_hours=0&priority=normal&enabled=on&{panels}"
    assert client.simulate_post("/targets/update", headers=FORM, body=body).status_code == 400
    assert not queue_web._queue().all()[0].mosaic


def _sky_page(page, monkeypatch):
    client, queue_web, _ = page
    import roof.web

    monkeypatch.setattr(queue_web, "_front", lambda: _NoPage(), raising=False)
    monkeypatch.setattr(roof.web, "_front", lambda: _NoPage())
    return client, queue_web


def test_the_sky_view_frames_a_listed_target_as_a_mosaic_and_back(page, monkeypatch):
    client, queue_web = _sky_page(page, monkeypatch)
    client.simulate_post("/targets/add", headers=FORM, body="name=Sadr&ra=20.37&dec=40.26&goal_hours=4&mosaic_scale=2&mosaic_angle=30")
    target = queue_web._queue().all()[0]
    assert target.framed
    sky = f"id={target.id}&ra=20.37&dec=40.26&mosaic_scale=1.0&mosaic_angle=0&camera=main"
    reply = client.simulate_post("/targets/framing", headers=FORM, body=sky + "&panels_ra=3&panels_dec=2&panel_overlap=25")
    assert reply.status_code == 302
    target = queue_web._queue().all()[0]
    assert target.mosaic and not target.framed
    assert (target.panels_ra, target.panels_dec, target.panel_overlap, target.mosaic_angle) == (3, 2, 25, 0.0)
    assert target.min_session_hours == pytest.approx(3.0)  # the framed 4 h no longer fits

    # Framed again, as the sky view sends it: one panel and a scale.
    framed_again = f"id={target.id}&ra=20.37&dec=40.26&mosaic_scale=1.5&mosaic_angle=10&camera=main"
    client.simulate_post("/targets/framing", headers=FORM, body=framed_again + "&panels_ra=1&panels_dec=1&panel_overlap=25")
    target = queue_web._queue().all()[0]
    assert target.framed and not target.mosaic and target.mosaic_angle == 10.0


def test_the_sky_view_adds_a_new_mosaic(page, monkeypatch):
    client, queue_web = _sky_page(page, monkeypatch)
    body = "name=Veil&ra=20.8&dec=31&goal_hours=3&mosaic_scale=1.0&mosaic_angle=0&camera=main&panels_ra=2&panels_dec=3&panel_overlap=20"
    assert client.simulate_post("/targets/add", headers=FORM, body=body).status_code == 302
    target = queue_web._queue().all()[0]
    assert target.mosaic and (target.panels_ra, target.panels_dec) == (2, 3)
    assert target.goal_hours == 3.0 and target.min_session_hours == pytest.approx(3.0)


def test_a_single_frame_from_the_sky_view_stays_one(page, monkeypatch):
    client, queue_web = _sky_page(page, monkeypatch)
    body = "name=M42&ra=5.59&dec=-5.39&goal_hours=3&mosaic_scale=1.0&mosaic_angle=0&camera=wide&panels_ra=1&panels_dec=1&panel_overlap=20"
    client.simulate_post("/targets/add", headers=FORM, body=body)
    target = queue_web._queue().all()[0]
    assert not target.mosaic and not target.framed and target.camera == "wide"


# ---- wide angle mosaics ----------------------------------------------------


def wide_state(name="Core_21", stacked=30, lapse=None, exposure=10.0, **kw):
    return ScopeState(wide_target=name, wide_stacked=stacked, wide_lapse_s=lapse, wide_exposure_s=exposure, **kw)


def test_a_wide_mosaic_keeps_its_camera_from_the_page(page, monkeypatch):
    client, queue_web = _sky_page(page, monkeypatch)
    body = "name=Core&ra=17.76&dec=-29&goal_hours=2&mosaic_scale=1.0&mosaic_angle=0&camera=wide&panels_ra=2&panels_dec=1&panel_overlap=20"
    client.simulate_post("/targets/add", headers=FORM, body=body)
    target = queue_web._queue().all()[0]
    assert target.mosaic and target.camera == "wide"
    assert "wide angle" in queue_web._framing(target)


def test_wide_stacks_are_their_own_runs_and_count_only_for_a_wide_target(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    # The telescope and the wide camera stacking the same panel at once.
    both = replace(
        stacking("Core_21", stacked=100, lapse=1200, exposure=10),
        wide_target="Core_21", wide_stacked=90, wide_exposure_s=10.0,
    )
    log.observe(both, "n", 10_000)
    rows = log.rows()
    assert sorted(r.get("camera", "main") for r in rows) == ["main", "wide"]
    wide = mosaic("Core", across=2, up=1, camera="wide")
    tele = mosaic("Core", across=2, up=1)
    assert log.panel_hours(wide)["21"] == pytest.approx(90 * 10 / 3600)
    assert log.panel_hours(tele)["21"] == pytest.approx(100 * 10 / 3600)


def test_a_wide_run_without_elapsed_time_continues_while_it_counts_up(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(wide_state(stacked=10), "n", 1_000)
    log.observe(wide_state(stacked=20), "n", 1_060)
    log.observe(wide_state(stacked=30), "n", 1_120)
    (row,) = log.rows()
    assert row["stacked"] == 30 and row["wall_s"] == 120 and row["camera"] == "wide"
    log.observe(wide_state(stacked=5), "n", 1_180)  # counted from zero again: a new run
    log.observe(wide_state("Core_11", stacked=5), "n", 1_240)  # the next panel
    assert len(log.rows()) == 3


def test_a_wide_mosaics_panels_spread_by_the_wide_field():
    tele = mosaic("Core", across=2, up=1)
    wide = replace(tele, camera="wide")
    gap = lambda t: abs(planner.panel_centres(t, CFG)[1][0] - planner.panel_centres(t, CFG)[0][0]) * 15  # noqa: E731
    assert gap(wide) > 10 * gap(tele)


@pytest.mark.parametrize("across, up, camera", [(2, 2, "main"), (3, 2, "main"), (2, 1, "wide"), (1, 3, "wide")])
def test_planner_panels_sit_where_the_device_points(across, up, camera):
    from device.seestar_util import Util

    cfg = replace(CFG, fov_deg=Util.model_fov_deg("S30 Pro"), wide_fov_deg=Util.model_wide_fov_deg("S30 Pro"))
    target = mosaic("Core", ra=17.76, dec=-29.0, across=across, up=up, camera=camera, panel_overlap=20)
    fov = cfg.wide_fov_deg if camera == "wide" else cfg.fov_deg
    # The device's own stepping, as mosaic_thread_fn does it.
    d_ra, d_dec = Util.mosaic_next_center_spacing(target.ra, target.dec, 20, fov)
    ra = target.ra + (d_ra / 2 if across % 2 == 0 else 0)
    dec = target.dec + (d_dec / 2 if up % 2 == 0 else 0)
    expected, cur_dec = [], dec - (up // 2) * d_dec
    for _ in range(up):
        step = Util.mosaic_next_center_spacing(ra, cur_dec, 20, fov)[0]
        cur_ra = ra - (across // 2) * step
        for _ in range(across):
            expected.append((cur_ra % 24, cur_dec))
            cur_ra += step
        cur_dec += d_dec
    got = planner.panel_centres(target, cfg)
    assert [v for p in got for v in p] == pytest.approx([v for p in expected for v in p])


def test_a_wide_mosaic_is_scheduled_on_the_wide_camera():
    target = mosaic("Core", across=2, up=1, camera="wide")
    plan = planner.NightPlan(key=NIGHT, dark_start=0, dark_end=9000)
    plan.blocks.append(planner.Block(target, 0, 2 * 3600, 2 * 180, 1.0))
    params = next(i for i in to_schedule(plan)["list"] if i["action"] == "start_mosaic")["params"]
    assert params["camera"] == "wide" and params["ra_num"] == 2


def test_the_scope_reads_the_wide_stack_with_its_panel():
    class Dev:
        is_connected = True
        device_name = "x"
        schedule = {
            "state": "working",
            "item_number": 1,
            "list": [{"action": "start_mosaic", "params": {"target_name": "Core", "ra_num": 2, "dec_num": 1}}],
        }
        scheduler_thread = None
        framing_status = None
        imaging_camera = "wide"
        event_state = {
            "WideStack": {"Event": "Stack", "stacked_frame": 42, "dropped_frame": 3},
            "scheduler": {"cur_scheduler_item": {"cur_ra_panel_num": 2, "cur_dec_panel_num": 1}},
        }

        def send_message_param_sync(self, data):
            if data["method"] == "get_device_state":
                return {"result": {"setting": {"second_camera": {"exp_ms": {"stack_l": 10000}}}}}
            return {"result": {}}

    state = RealScope(lambda: Dev()).read()
    assert (state.wide_target, state.wide_stacked, state.wide_dropped) == ("Core_21", 42, 3)
    assert state.wide_exposure_s == 10.0 and state.wide_lapse_s is None


# ---- RGB stars ---------------------------------------------------------------


def _starred(**kw):
    kw.setdefault("rgb_stars", True)
    return single("NGC 7000", lp_filter=True, exposure_s=30.0, **kw)


def _one_block(target, hours=2.0, overhead=180):
    plan = planner.NightPlan(key=NIGHT, dark_start=0, dark_end=9000)
    plan.blocks.append(planner.Block(target, 0, int(hours * 3600), overhead * max(1, target.panels), 1.0))
    return plan


def _imaging(items):
    return [i for i in items if i["action"] == "start_mosaic"]


def test_rgb_stars_run_first_with_no_filter_and_short_subs(tmp_path):
    target = _starred()
    log = SessionLog(str(tmp_path / "s.json"))
    assert planner.star_panels(target, log) == [""]
    items = to_schedule(_one_block(target), stars={target.id: [""]})["list"]
    exposures = [i["params"]["exp_ms"]["stack_l"] for i in items if i["action"] == "set_setting"]
    assert exposures == [10000, 30000]  # the stars' subs, then the target's own
    stars, main = _imaging(items)
    assert items.index(stars) < items.index(main)
    assert stars["params"]["target_name"] == "NGC 7000 RGB stars"
    assert stars["params"]["is_use_lp_filter"] is False and main["params"]["is_use_lp_filter"] is True
    assert stars["params"]["panel_time_sec"] == planner.star_panel_s(target) == 390  # 30 x 10 s, with slack
    assert main["params"]["panel_time_sec"] == 2 * 3600 - 180 - (390 + 180)  # stars come out of the block
    assert schedule_tools.validate_items(items)[0] == []


def test_rgb_stars_are_taken_once(tmp_path):
    target = _starred()
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking(target="NGC 7000 RGB stars", stacked=12, lapse=200, exposure=10), "n", 1000)
    log.observe(ScopeState(), "n", 1010)
    assert planner.star_panels(target, log) == [""]  # cut short: taken again
    log.observe(stacking(target="NGC 7000 RGB stars", stacked=28, lapse=380, exposure=10), "n", 5000)
    log.observe(ScopeState(), "n", 5010)
    assert planner.star_panels(target, log) == []
    assert log.progress(target).counted_hours == 0  # star frames never count toward the goal
    items = to_schedule(_one_block(target), stars={target.id: []})["list"]
    assert [i["params"]["target_name"] for i in _imaging(items)] == ["NGC 7000"]


def test_rgb_stars_only_with_the_lp_filter_and_the_telescope(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    assert planner.star_panels(_starred(rgb_stars=False), log) == []
    assert planner.star_panels(replace(_starred(), lp_filter=False), log) == []
    assert planner.star_panels(replace(_starred(), camera="wide"), log) == []
    assert planner.star_panels(framed(lp_filter=True, rgb_stars=True), log) == []


def test_a_mosaic_takes_rgb_stars_for_the_panels_it_shoots_tonight(tmp_path):
    target = mosaic(lp_filter=True, rgb_stars=True)
    log = SessionLog(str(tmp_path / "s.json"))
    log.observe(stacking(target="Sadr RGB stars_11", stacked=30, lapse=390, exposure=10), "n", 1000)
    log.observe(ScopeState(), "n", 1010)
    left = planner.star_panels(target, log)
    assert left == ["21", "12", "22"]
    plan = _one_block(target, hours=4.0)
    items = to_schedule(plan, {target.id: ["11", "21"]}, {target.id: left})["list"]
    stars, main = _imaging(items)
    assert stars["params"]["target_name"] == "Sadr RGB stars"
    assert stars["params"]["selected_panels"] == "21"  # 11 has its stars; 12 and 22 aren't shot tonight
    assert main["params"]["selected_panels"] == "11;21"
    assert main["params"]["panel_time_sec"] == (4 * 3600 - (390 + 180) - 2 * 180) // 2


def test_rgb_stars_wait_when_the_block_is_too_short(tmp_path):
    target = _starred()
    items = to_schedule(_one_block(target, hours=0.25), stars={target.id: [""]})["list"]
    assert [i["params"]["target_name"] for i in _imaging(items)] == ["NGC 7000"]
    assert _imaging(items)[0]["params"]["panel_time_sec"] == int(0.25 * 3600) - 180


def test_rgb_stars_are_taken_in_the_first_block_only():
    target = _starred()
    plan = planner.NightPlan(key=NIGHT, dark_start=0, dark_end=9000)
    plan.blocks = [planner.Block(target, 0, 3600, 180, 1.0), planner.Block(target, 4200, 7800, 180, 1.0)]
    items = to_schedule(plan, stars={target.id: [""]})["list"]
    assert [i["params"]["target_name"] for i in _imaging(items)] == ["NGC 7000 RGB stars", "NGC 7000", "NGC 7000"]


def test_page_switches_rgb_stars_and_copies_a_framed_target(page, monkeypatch):
    client, queue_web, _ = page
    import roof.web

    monkeypatch.setattr(queue_web, "_front", lambda: _NoPage(), raising=False)
    monkeypatch.setattr(roof.web, "_front", lambda: _NoPage())
    queue = queue_web._queue()
    queue.merge([{"name": "NGC 7000", "ra": 20.98, "dec": 44.3, "lp_filter": True}])
    target = queue.all()[0]
    base = f"id={target.id}&goal_hours=10&min_session_hours=1&prior_hours=0&priority=normal&enabled=on"
    client.simulate_post(
        "/targets/update", headers=FORM, body=f"{base}&rgb_stars_shown=1&rgb_stars=on&star_frames=20&star_exposure_s=15"
    )
    target = queue.all()[0]
    assert (target.rgb_stars, target.star_frames, target.star_exposure_s) == (True, 20, 15.0)
    client.simulate_post("/targets/update", headers=FORM, body=base)  # a form without the toggle
    assert queue.all()[0].rgb_stars
    client.simulate_post("/targets/update", headers=FORM, body=f"{base}&rgb_stars_shown=1")
    assert not queue.all()[0].rgb_stars
    assert client.simulate_post("/targets/update", headers=FORM, body=f"{base}&star_frames=0").status_code == 400

    queue.merge([{"name": "Veil", "ra": 20.87, "dec": 30.48, "lp_filter": True, "mosaic_scale": 1.7, "mosaic_angle": 10.0}])
    veil = next(t for t in queue.all() if t.name == "Veil")
    client.simulate_post("/targets/stars-copy", headers=FORM, body=f"id={veil.id}")
    copy = next(t for t in queue.all() if t.name == "Veil RGB stars")
    assert (copy.mosaic_scale, copy.mosaic_angle, copy.ra, copy.dec) == (1.7, 10.0, 20.87, 30.48)
    assert not copy.lp_filter and copy.exposure_s == 10.0
    assert copy.goal_hours == copy.min_session_hours == 1.375  # one run, at the scope's estimate for 1.7x
    client.simulate_post("/targets/stars-copy", headers=FORM, body=f"id={veil.id}")
    assert [t.name for t in queue.all()].count("Veil RGB stars") == 1


# ---- rebooting a scope whose plate solver is stuck ---------------------------


def _opens(calls):
    return sum(1 for c in calls if isinstance(c, tuple) and c[0] == "open_arm")


def _fail_with_fast_solves(list_rig, fails=6):
    """The run's target fails while the solver rejects every frame in under a second."""
    list_rig.rig.set_scope(fast_solve_fails=fails)
    _fail_target(list_rig)


def test_fast_solve_failures_reboot_then_retry_the_target_straight_away(list_rig):
    from roof.automation import REBOOT_WAIT_S, REBOOTING

    rig = list_rig.rig
    rig.settle_and_start()
    _fail_with_fast_solves(list_rig)
    name = _failed_name(rig)
    # Parked first, then the reboot.
    calls = rig.scope.calls
    assert calls.index("park") < calls.index("reboot")
    assert rig.auto.phase == REBOOTING
    # The scope drops off while it reboots; nothing starts in the meantime.
    rig.set_scope(connected=False, parked=None, fast_solve_fails=0)
    rig.tick(60)
    assert rig.auto.phase == REBOOTING and _opens(calls) == 1
    # Back, but the wait isn't over yet.
    rig.set_scope(connected=True, parked=True)
    rig.tick(60)
    assert rig.auto.phase == REBOOTING
    rig.tick(REBOOT_WAIT_S)
    assert rig.auto.phase == IDLE
    assert name not in rig.auto._failed_targets
    assert any("trying" in line and name in line for line in rig.auto.status()["log"])
    rig.tick(10)
    assert list_rig.excluded == set()
    assert _opens(calls) == 2


def test_slow_or_few_solve_failures_do_not_reboot(list_rig):
    rig = list_rig.rig
    rig.settle_and_start()
    _fail_with_fast_solves(list_rig, fails=2)
    assert "reboot" not in rig.scope.calls
    assert rig.auto.phase == IDLE


def test_a_scope_that_never_comes_back_raises_an_alarm(list_rig):
    from roof.automation import REBOOT_RECONNECT_S, REBOOT_WAIT_S

    rig = list_rig.rig
    rig.settle_and_start()
    _fail_with_fast_solves(list_rig)
    rig.set_scope(connected=False, parked=None)
    rig.tick(REBOOT_WAIT_S + REBOOT_RECONNECT_S + 1)
    assert rig.auto.phase == IDLE
    assert "hasn't reconnected" in rig.auto.status()["alarm"]
    assert _failed_name(rig)  # still left out: nothing was retried


def test_reboots_at_most_twice_a_night(list_rig):
    from roof.automation import MAX_REBOOTS, REBOOT_WAIT_S

    rig = list_rig.rig
    rig.settle_and_start()
    for _ in range(MAX_REBOOTS + 1):
        _fail_with_fast_solves(list_rig)
        rig.tick(REBOOT_WAIT_S + 1)
        rig.auto._failed_targets.clear()
        rig.tick(10)
        rig.set_scope(parked=False, sched_state="complete")
        rig.tick(30)
        rig.set_scope(sched_state="working", item_number=1)
        rig.tick(10)
    assert rig.scope.calls.count("reboot") == MAX_REBOOTS


def test_stop_during_the_reboot_wait_cancels_the_retry(list_rig):
    from roof.automation import REBOOTING

    rig = list_rig.rig
    rig.settle_and_start()
    _fail_with_fast_solves(list_rig)
    assert rig.auto.phase == REBOOTING
    rig.auto.request("stop")
    rig.tick(10)
    assert rig.auto._reboot_retry == []
    rig.set_scope(parked=True)
    rig.tick(70)
    assert rig.scope.calls.count("reboot") == 1


def test_device_counts_only_fast_solve_failures_in_a_row():
    from device.seestar_device import Seestar

    dev = Seestar.__new__(Seestar)
    dev.fast_solve_fails = 0

    def solve(state, ms):
        dev._count_solve({"page": "preview", "state": state, "result": {"duration_ms": ms}})

    for _ in range(3):
        solve("fail", 630)
    assert dev.fast_solve_fails == 3
    solve("fail", 30285)  # a real, slow failure: the solver is working
    assert dev.fast_solve_fails == 0
    solve("fail", 620)
    solve("complete", 2100)
    assert dev.fast_solve_fails == 0


def test_a_stuck_target_with_fast_solve_failures_reboots_too(list_rig):
    # 2026-11-28: every solve failed fast, then the scheduler hung on the next target.
    # The watchdog's skip didn't move it, so the run was stopped as "target stuck"; that
    # path parked without rebooting, and the night was lost.
    from roof.automation import NEVER_STARTED_S, REBOOTING, SKIP_WAIT_S

    rig = list_rig.rig
    rig.settle_and_start()
    rig.set_scope(sched_state="working", item_number=1, view_stage="AutoGoto", fast_solve_fails=6)
    rig.tick(10)
    rig.tick(NEVER_STARTED_S)
    assert "skip_item" in rig.scope.calls
    rig.tick(SKIP_WAIT_S + 1)  # the skip didn't take
    assert "park" in rig.scope.calls and "reboot" not in rig.scope.calls
    rig.set_scope(parked=True, sched_state="stopped")
    rig.tick(10)
    calls = rig.scope.calls
    assert calls.index("park") < calls.index("reboot")
    assert rig.auto.phase == REBOOTING


def test_a_stuck_target_without_solve_failures_does_not_reboot(list_rig):
    from roof.automation import NEVER_STARTED_S, SKIP_WAIT_S

    rig = list_rig.rig
    rig.settle_and_start()
    rig.set_scope(sched_state="working", item_number=1, view_stage="AutoGoto", fast_solve_fails=0)
    rig.tick(10)
    rig.tick(NEVER_STARTED_S)
    rig.tick(SKIP_WAIT_S + 1)
    rig.set_scope(parked=True, sched_state="stopped")
    rig.tick(10)
    assert "reboot" not in rig.scope.calls


def test_a_1_6_second_solve_failure_still_counts_as_fast():
    # 2026-11-28's run: 637, 1638, 640, 625, 623, 631 ms. Under the old 1.5 s limit the
    # 1638 reset the count to 4 and the reboot never fired.
    from device.seestar_device import Seestar

    dev = Seestar.__new__(Seestar)
    dev.fast_solve_fails = 0
    for ms in (637, 1638, 640, 625, 623, 631):
        dev._count_solve({"page": "preview", "state": "fail", "result": {"duration_ms": ms}})
    assert dev.fast_solve_fails == 6


def _goto_dev(monkeypatch):
    import threading
    import types

    from device.seestar_device import Seestar

    dev = Seestar.__new__(Seestar)
    dev.event_state = {}
    dev.event_state_lock = threading.RLock()
    dev.schedule = {"state": "working"}
    dev.logger = types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None, debug=lambda *a: None)
    clock = [0.0]
    monkeypatch.setattr("device.seestar_device.time.time", lambda: clock[0])

    def sleep(s):
        clock[0] += s

    monkeypatch.setattr("device.seestar_device.time.sleep", sleep)
    return dev, clock


def test_a_goto_the_scope_never_takes_up_gives_up(monkeypatch):
    # 2026-11-28: no AutoGoto event ever came for Witch Head; the wait ran 22 minutes
    # until the run was stopped, and then on, blocking every later start-up.
    dev, clock = _goto_dev(monkeypatch)
    assert dev.wait_end_op("goto_target") is False
    assert dev.GOTO_ACK_TIMEOUT_S <= clock[0] < dev.GOTO_ACK_TIMEOUT_S + 5


def test_a_goto_ends_when_its_scheduler_is_stopped(monkeypatch):
    dev, clock = _goto_dev(monkeypatch)
    real_sleep = __import__("device.seestar_device", fromlist=["time"]).time.sleep

    def sleep(s):
        real_sleep(s)
        dev.event_state["AutoGoto"] = {"state": "working", "Timestamp": "1"}
        if clock[0] >= 30:
            dev.schedule["state"] = "stopped"

    monkeypatch.setattr("device.seestar_device.time.sleep", sleep)
    assert dev.wait_end_op("goto_target") is False
    assert 30 <= clock[0] < 35


def test_a_goto_the_scope_is_working_on_is_waited_for(monkeypatch):
    dev, clock = _goto_dev(monkeypatch)
    real_sleep = __import__("device.seestar_device", fromlist=["time"]).time.sleep

    def sleep(s):
        real_sleep(s)
        state = "complete" if clock[0] >= 200 else "working"
        dev.event_state["AutoGoto"] = {"state": state, "Timestamp": "1"}

    monkeypatch.setattr("device.seestar_device.time.sleep", sleep)
    assert dev.wait_end_op("goto_target") is True
    assert clock[0] >= 200
