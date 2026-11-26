"""Tonight's sky chart: sun and moon altitude, and the roof's record and forecast."""

from datetime import datetime
from zoneinfo import ZoneInfo

from roof import sky_chart as sc
from roof.planner import night_times

TZ = ZoneInfo("America/Chicago")
LAT, LON = 31.0, -99.0


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=TZ).timestamp()


def clock(when):
    return datetime.fromtimestamp(when, TZ).strftime("%H:%M")


WINDOW = night_times("2026-11-14", LAT, LON, -18.0)


def test_horizon_crossings_are_interpolated():
    times = [0.0, 600.0, 1200.0]
    assert sc.crossings(times, [-10.0, 10.0, 20.0]) == [(300.0, "rise")]
    assert sc.crossings(times, [5.0, -5.0, -6.0]) == [(300.0, "set")]
    assert sc.crossings(times, [5.0, 6.0, 7.0]) == []


def test_altitude_maps_to_the_plot_and_clamps():
    assert sc.y_of(90) == 0 and sc.y_of(45, top=45) == 0
    # The horizon is a quarter up from the bottom at any scale, and the floor is -18°.
    assert sc.y_of(0) == 90.0 and sc.y_of(0, top=30) == 90.0 and sc.y_of(-18) == sc.VIEW_H
    # Below the floor the curve carries on past the bottom, for the clip to cut.
    assert sc.y_of(-36) == 150.0


def test_the_plot_top_fits_the_night():
    assert sc.plot_top([-60, 5], [24, -10]) == 45
    assert sc.plot_top([-60], [-20]) == 30
    assert sc.plot_top([10], [88]) == 90


def test_roof_record_before_now_and_forecast_after():
    open_, close = at("2026-11-14T17:00"), at("2026-11-15T08:00")
    now = at("2026-11-14T23:00")
    record = {
        "closed": [{"start": at("2026-11-14T20:00"), "end": at("2026-11-14T21:00")}, {"start": at("2026-11-14T22:30"), "end": None}],
        "unknown": [{"start": at("2026-11-14T16:00"), "end": at("2026-11-14T17:30")}],
    }
    hours = [
        {"start": at("2026-11-14T23:00"), "end": at("2026-11-15T02:00"), "state": "closed"},
        {"start": at("2026-11-15T02:00"), "end": at("2026-11-15T09:00"), "state": "open"},
    ]
    spans = sc.roof_spans(open_, close, now, record, hours)
    assert [(clock(s), clock(e), state) for s, e, state in spans] == [
        ("17:00", "17:30", "unknown"),
        ("17:30", "20:00", "open"),
        ("20:00", "21:00", "closed"),
        ("21:00", "22:30", "open"),
        ("22:30", "23:00", "closed"),
        ("23:00", "02:00", "fc-closed"),
        ("02:00", "08:00", "fc-open"),
    ]


def test_before_the_night_is_all_forecast():
    spans = sc.roof_spans(at("2026-11-14T17:00"), at("2026-11-15T08:00"), at("2026-11-14T12:00"), {"closed": [], "unknown": []},
                          [{"start": at("2026-11-14T17:00"), "end": at("2026-11-15T08:00"), "state": "maybe"}])  # fmt: skip
    assert [state for *_, state in spans] == ["fc-maybe"]


def test_the_chart_shows_the_sun_setting_and_rising():
    now = at("2026-11-14T23:00")
    data = sc.sky_chart(WINDOW, LAT, LON, now, clock, {"closed": [], "unknown": []}, None, True)
    assert data["available"] and data["roof_now"] is True
    # The margin either side puts sunset and sunrise inside the chart, not at its edges.
    assert 5 < data["sunset"] < 15 and 85 < data["sunrise"] < 95
    sun = [b for b in data["bodies"] if b["name"] == "sun"][0]
    assert sun["up"] is False and sun["x"] == data["now"]
    assert data["sun_path"].startswith("M0.0,") and data["sun_path"].count(" L") > 50
    assert f"Sun sets {clock(WINDOW['sunset'])}" in data["label"]


def test_no_site_or_night_means_no_chart():
    assert sc.sky_chart(WINDOW, 0, 0)["available"] is False
    assert sc.sky_chart({}, LAT, LON)["available"] is False


def test_phase_names_and_shadow():
    assert sc.phase_name(1, True) == "New moon" and sc.phase_name(99, False) == "Full moon"
    assert sc.phase_name(24, False) == "Waning crescent" and sc.phase_name(70, True) == "Waxing gibbous"
    assert sc.phase_name(50, True) == "First quarter" and sc.phase_name(50, False) == "Last quarter"
    assert sc.moon_shadow(0, True) == 0 and sc.moon_shadow(100, True) == -2 and sc.moon_shadow(50, False) == 1


def test_rise_and_set_are_marked_on_the_horizon_with_the_moon_phase():
    data = sc.sky_chart(WINDOW, LAT, LON, at("2026-11-14T20:00"), clock)
    sun = [e for e in data["horizon_events"] if e["body"] == "sun"]
    assert [e["text"] for e in sun] == [f"Sunset {clock(WINDOW['sunset'])}", f"Sunrise {clock(WINDOW['sunrise'])}"]
    assert sun[0]["at"] == data["sunset"]
    moon = [e for e in data["horizon_events"] if e["body"] == "moon"]
    assert all(e["text"].startswith(("Moonrise", "Moonset")) for e in moon)
    if data["phase"]:
        assert data["phase"]["name"] in data["label"] and data["phase"]["y"] < data["horizon_pct"]
    assert 40 < data["middle"] < 60 and len(data["grid"]) > 10


def test_our_building_sits_between_its_neighbours_with_real_roofs():
    from roof import site_status

    def row(n, is_open, updated="2026-11-14T07:33:00Z"):
        return {"device_number": n, "name": f"Building {n}", "is_open": is_open, "state_update": updated}

    now = datetime.fromisoformat("2026-11-14T07:40:00+00:00").timestamp()
    rows = [row(17, True), row(18, False), row(19, True), row(20, False, "2026-11-13T00:00:00Z")]
    street = site_status.street(rows, 19, clock, now)
    assert [(b["number"], b["open"], b["ours"]) for b in street] == [(18, False, False), (19, True, True), (20, None, False)]
    # Drawn, all three show our roof's state.
    data = sc.sky_chart(WINDOW, LAT, LON, now, clock, roof_safe=False, buildings=street)
    assert [b["open"] for b in data["buildings"]] == [True, True, True] and data["roof_now"] is True
    # The feed missing ours: it reads the roof monitor instead.
    data = sc.sky_chart(WINDOW, LAT, LON, now, clock, roof_safe=False, buildings=site_status.street(rows[:2], 19, clock, now))
    assert [b["label"] for b in data["buildings"]] == ["17", "18", "19"]
    assert data["roof_now"] is False and data["buildings"][2]["ours"]
    # No feed at all: ours alone.
    assert sc.sky_chart(WINDOW, LAT, LON, now, clock, roof_safe=True)["buildings"] == [{"label": "", "open": True, "ours": True}]


def test_the_hover_reads_altitudes_roof_and_targets():
    now = at("2026-11-14T23:00")
    blocks = [
        {"name": "M42", "kind": "Single", "start": at("2026-11-14T22:00"), "end": at("2026-11-15T01:00"),
         "progress": "now", "goal": "3.0 of 10 h", "ra": 5.588, "dec": -5.39},
        {"name": "Here", "kind": "Single", "start": at("2026-11-15T01:00"), "end": at("2026-11-15T02:00"), "ra": None, "dec": None},
    ]  # fmt: skip
    outlook = {"hours": [{"start": now, "end": at("2026-11-15T09:00"), "state": "closed", "why": "cloud 90%"}]}
    data = sc.sky_chart(WINDOW, LAT, LON, now, clock, {"closed": [], "unknown": []}, outlook, True, blocks=blocks)
    hover = data["hover"]
    first = hover["samples"][0]
    assert first[0] == 0 and first[1] == clock(WINDOW["sunset"] - sc.MARGIN_S) and first[2] > 0
    assert hover["span_min"] == round((WINDOW["sunrise"] - WINDOW["sunset"] + 2 * sc.MARGIN_S) / 60)
    assert [r[2] for r in hover["roof"]][-1] == "Roof likely closed"
    assert hover["reasons"][0][2] == "cloud 90%"
    # Only a target with a position gets an arc; it keeps its index in the plan.
    (m42,) = hover["targets"]
    assert m42["index"] == 0 and m42["state"] == "Imaging now" and m42["when"] == "22:00 to 01:00"
    # Orion climbs through the evening, high by one in the morning.
    assert m42["alts"][0][1] < m42["alts"][-1][1] and m42["alts"][-1][1] > 40
    assert [p["index"] for p in data["target_paths"]] == [0]
    assert sc.twilight(-10) == "Nautical twilight" and sc.twilight(-20) == "Dark"


def test_the_dial_carries_the_sky_overhead_for_every_block():
    sunset = WINDOW["sunset"]
    blocks = [
        {"name": "Veil", "start": sunset + 7200, "end": sunset + 14400, "ra": 20.76, "dec": 30.7, "progress": "now", "goal": "2 of 10 h"},
        {"name": "No position", "start": sunset + 14400, "end": sunset + 18000, "progress": "next"},
    ]
    outlook = {"hours": [{"start": sunset + 9000, "end": sunset + 20000, "state": "closed", "why": "Wind"}]}
    chart = sc.sky_chart(WINDOW, LAT, LON, sunset + 9000, clock, {"closed": [], "unknown": []}, outlook, True, None, blocks, 20.0)
    dial = chart["dial"]
    n = len(dial["samples"])
    assert len(dial["clocks"]) == n and dial["samples"][0][0] == 0.0 and dial["samples"][-1][0] == 100.0
    # Sun and moon carry altitude and azimuth; the sun sets in the west.
    assert all(len(row) == 6 for row in dial["samples"])
    assert 180 < dial["samples"][0][2] < 300
    veil, bare = dial["targets"]
    assert len(veil["track"]) == n and all(0 <= az < 360 and -90 <= alt <= 90 for alt, az in veil["track"])
    assert veil["progress"] == "now" and veil["when"] == f"{clock(sunset + 7200)} to {clock(sunset + 14400)}"
    # A block with no fixed position still gets its place on the plan ring.
    assert bare["track"] is None and bare["name"] == "No position" and bare["start"] == veil["end"]
    assert [state for _, _, state in dial["roof"]] == ["open", "fc-closed"]
    assert dial["reasons"][0][2] == "Wind"
    assert dial["min_alt"] == 20.0 and dial["lat"] == LAT and 0 <= dial["lst0"] < 24
    assert dial["now"] is not None and dial["label"] == chart["label"]
    assert round(dial["span_h"] * 3600) == round(WINDOW["sunrise"] - sunset + 2 * sc.MARGIN_S)


def test_a_target_track_agrees_with_its_altitudes():
    times = [WINDOW["sunset"] + k * 3600 for k in range(6)]
    track = sc.target_track(LAT, LON, 20.76, 30.7, times)
    alts = sc.target_altitudes(LAT, LON, 20.76, 30.7, times)
    assert [alt for alt, _ in track] == [round(a, 1) for a in alts]
