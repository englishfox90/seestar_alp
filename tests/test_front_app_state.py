import json
import os
import re
import shutil
from pathlib import Path
import pytest
import falcon
import front.app as front_app
from device.config import Config
from falcon import testing


@pytest.fixture(autouse=True)
def _clear_auth_cache():
    front_app._auth_needs_cache.clear()
    yield
    front_app._auth_needs_cache.clear()


@pytest.fixture(autouse=True)
def _isolate_emulator_flag(monkeypatch):
    # Isolate from the developer's local config.toml: if a [[seestars]] entry
    # has is_emulator = true (e.g. for local emulator testing), tests below
    # that don't care about it must not silently start skipping their
    # check_needs_auth path. Tests exercising is_emulator_telescope or the
    # is_emulator short-circuit explicitly override get_telescope again.
    monkeypatch.setattr(front_app, "get_telescope", lambda _tid: {"device_num": _tid})


class DummyReq:
    def __init__(self, host="localhost:5432", scheme="http"):
        self.host = host
        self.scheme = scheme
        self.relative_uri = "/1/live"


class DummyResp:
    def __init__(self):
        self.cookies = []

    def set_cookie(self, key, value, path="/"):
        self.cookies.append((key, value, path))

    def unset_cookie(self, key, path="/"):
        self.cookies = [c for c in self.cookies if c[0] != key]


class DummyHTMXReq(DummyReq):
    def __init__(
        self,
        host="localhost:5432",
        scheme="http",
        relative_uri="/1/",
        params=None,
        headers=None,
    ):
        super().__init__(host=host, scheme=scheme)
        self.relative_uri = relative_uri
        self._params = params or {}
        self._headers = headers or {}

    def get_param(self, key, default=None):
        return self._params.get(key, default)

    def get_header(self, key):
        return self._headers.get(key)

    def get_cookie_values(self, _key):
        return []


def _render_nav(partial_path):
    template = front_app.fetch_template("nav.html")
    telescopes = [
        {"device_num": 1, "name": "Seestar Alpha", "ip_address": "192.168.11.124"},
    ]
    context = {
        "root": "/1",
        "telescope": telescopes[0],
        "telescopes": telescopes,
        "partial_path": partial_path,
        "experimental": True,
        "platform": "raspberry_pi",
        "uitheme": "dark",
    }
    return template.render(**context)


def _minimal_context(partial_path, online=True):
    telescope = {
        "device_num": 1,
        "name": "Seestar Alpha",
        "ip_address": "192.168.11.124",
    }
    return {
        "telescope": telescope,
        "telescopes": [telescope],
        "root": "/1",
        "partial_path": partial_path,
        "online": online,
        "imager_root": "http://localhost:7556/1",
        "experimental": True,
        "confirm": False,
        "uitheme": "dark",
        "webui_text_color": None,
        "webui_font_family": None,
        "webui_font_url": None,
        "webui_link_color": None,
        "webui_accent_color": None,
        "client_master": True,
        "current_item": None,
        "current_stack": None,
        "platform": "raspberry_pi",
        "defgain": 80,
        "current_exp": None,
        "needs_auth_warning": False,
    }


def test_flash_and_get_messages_roundtrip():
    front_app.messages.clear()
    resp = DummyResp()
    front_app.flash(resp, "hello")

    assert resp.cookies == [("flash_cookie", "hello", "/")]
    assert front_app.get_messages() == ["hello"]
    assert front_app.get_messages() == []


def test_nav_keeps_every_page_reachable():
    # Each section lists its own pages, so walk one page of each.
    html = "".join(_render_nav(path) for path in ("dashboard", "targets", "live", "settings"))
    for route in (
        "", "dashboard", "targets", "live", "roof", "startup", "system",
        "guestmode", "goto", "image", "mosaic", "framed_mosaic", "planning",
        "schedule", "settings", "config", "platform-rpi", "support",
    ):
        assert f'href="/1/{route}"' in html, route


def test_scope_and_status_stay_in_the_top_bar():
    html = _render_nav("")
    top_bar = html[html.index('class="ssc-topbar"'):html.index("</header>")]
    assert 'class="ssc-menu ssc-scope"' in top_bar
    assert 'id="ssc-status"' in top_bar and 'hx-get="/roof/badge"' in top_bar


def test_nav_needs_no_bootstrap_javascript():
    html = _render_nav("")
    assert "data-bs-toggle" not in html and "navbar" not in html and "dropdown" not in html


def test_red_mode_is_reachable_from_the_scope_menu():
    html = _render_nav("")
    menu = html[html.index('class="ssc-menu ssc-scope"'):html.index("</details>")]
    assert "data-red-toggle" in menu and "Red night mode" in menu
    assert "sscTheme.toggleRed()" in Path(front_app.__file__).with_name("public").joinpath("ssc/shell.js").read_text()


def test_the_dark_mode_switch_is_gone():
    assert "toggleuitheme" not in _render_nav("")
    assert "Dark Mode" not in _render_nav("")


def test_phone_tab_bar_matches_the_top_level_nav():
    html = _render_nav("")
    tabbar = html[html.index('class="ssc-tabbar"'):]
    tabbar = tabbar[:tabbar.index("</nav>")]
    assert re.findall(r'class="ssc-tab" href="([^"]+)"', tabbar) == [
        "/1/dashboard", "/1/targets", "/1/live", "/1/settings",
    ]
    assert "More" not in tabbar


def test_nav_shows_federation_option_on_home():
    html = _render_nav("")
    assert "Seestar Federation" in html
    assert 'href="/0/"' in html


def test_nav_shows_federation_option_for_supported_pages():
    partial_paths = [
        "command",
        "guestmode",
        "live",
        "planning",
        "config",
        "stats",
        "platform-rpi",
        "support",
    ]
    for path in partial_paths:
        html = _render_nav(path)
        assert "Seestar Federation" in html
        assert f'href="/0/{path}"' in html


def test_get_root_and_imager_root(monkeypatch):
    monkeypatch.setattr(
        Config,
        "seestars",
        [
            {"device_num": 1, "name": "A", "ip_address": "a.local"},
            {"device_num": 2, "name": "B", "ip_address": "b.local"},
        ],
    )
    monkeypatch.setattr(Config, "imgport", 7556)
    req = DummyReq(host="myhost:1234")

    assert front_app.get_root(0) == "/0"
    assert front_app.get_root(2) == "/2"
    assert front_app.get_imager_root(2, req) == "http://myhost:7556/2"


def test_get_imager_root_strips_incoming_port_and_preserves_scheme(monkeypatch):
    monkeypatch.setattr(
        Config,
        "seestars",
        [
            {"device_num": 2, "name": "B", "ip_address": "b.local"},
        ],
    )
    monkeypatch.setattr(Config, "imgport", 7556)
    req = DummyReq(host="securehost.example:8443", scheme="https")

    assert front_app.get_imager_root(2, req) == "https://securehost.example:7556/2"


def test_process_queue_dispatches_actions(monkeypatch):
    calls = []
    front_app.queue.clear()
    front_app.queue[1] = [
        {"Parameters": json.dumps({"action": "wait_for", "params": {"timer_sec": 5}})},
        {"Parameters": json.dumps({"action": "noop", "params": None})},
    ]
    monkeypatch.setattr(front_app, "check_api_state", lambda telescope_id: True)
    monkeypatch.setattr(
        front_app,
        "do_schedule_action_device",
        lambda action, params, telescope_id: (
            calls.append((action, params, telescope_id)) or {"ok": True}
        ),
    )

    front_app.process_queue(DummyResp(), 1)
    assert calls == [("wait_for", {"timer_sec": 5}, 1), ("noop", None, 1)]


def test_process_queue_offline_flashes_error(monkeypatch):
    monkeypatch.setattr(front_app, "check_api_state", lambda telescope_id: False)
    resp = DummyResp()
    front_app.process_queue(resp, 1)
    msgs = front_app.get_messages()
    assert any("API is Offline" in msg for msg in msgs)


def test_get_nearest_csc_uses_result_cache(monkeypatch):
    monkeypatch.setattr(Config, "init_lat", 42.0)
    monkeypatch.setattr(Config, "init_long", -71.0)
    front_app._nearest_csc_cache.clear()

    calls = {"count": 0}

    def fake_get_csc_sites_data():
        calls["count"] += 1
        return {
            "42": {
                "-71": [
                    {"id": "TEST", "lat": 42.0, "lng": -71.0},
                ]
            }
        }

    monkeypatch.setattr(front_app, "get_csc_sites_data", fake_get_csc_sites_data)

    first = front_app.get_nearest_csc()
    second = front_app.get_nearest_csc()

    assert first["status_msg"] == "SUCCESS"
    assert second["status_msg"] == "SUCCESS"
    assert first["href"] == "https://www.cleardarksky.com/c/TESTkey.html"
    assert calls["count"] == 1


def test_config_json_resource_contract(monkeypatch):
    monkeypatch.setattr(
        Config,
        "seestars",
        [
            {"device_num": 1, "name": "Seestar Alpha", "ip_address": "192.168.1.50"},
            {"device_num": 2, "name": "Seestar Beta", "ip_address": "192.168.1.51"},
        ],
    )
    monkeypatch.setattr(Config, "port", 5555)
    monkeypatch.setattr(Config, "imgport", 7556)

    resp = falcon.Response()
    front_app.ConfigJsonResource.on_get(DummyReq(), resp)

    assert resp.status == falcon.HTTP_200
    assert resp.content_type == "application/json"
    data = json.loads(resp.text)
    assert data["server"] == {"alpaca_port": 5555, "imaging_port": 7556}
    assert data["devices"] == [
        {"device_num": 1, "name": "Seestar Alpha", "ip_address": "192.168.1.50"},
        {"device_num": 2, "name": "Seestar Beta", "ip_address": "192.168.1.51"},
    ]


def test_get_planning_cards_uses_file_mtime_cache(monkeypatch, tmp_path):
    planning_file = tmp_path / "planning.json"
    planning_file.write_text(
        json.dumps(
            [
                {
                    "card_name": "twilight_times",
                    "planning_page_enable": True,
                    "planning_page_collapsed": False,
                }
            ]
        )
    )

    original_json_load = front_app.json.load
    calls = {"count": 0}

    def counting_json_load(fp):
        calls["count"] += 1
        return original_json_load(fp)

    monkeypatch.setattr(front_app.os.path, "dirname", lambda _: str(tmp_path))
    monkeypatch.setattr(front_app.json, "load", counting_json_load)
    front_app._planning_cards_cache = None
    front_app._planning_cards_cache_mtime = None

    first = front_app.get_planning_cards()
    second = front_app.get_planning_cards()

    assert first[0]["card_name"] == "twilight_times"
    assert second[0]["card_name"] == "twilight_times"
    assert calls["count"] == 1


def test_update_planning_card_state_invalidates_cache(monkeypatch, tmp_path):
    planning_file = tmp_path / "planning.json"
    planning_file.write_text(
        json.dumps(
            [
                {
                    "card_name": "twilight_times",
                    "planning_page_enable": True,
                    "planning_page_collapsed": False,
                }
            ]
        )
    )

    monkeypatch.setattr(front_app.os.path, "dirname", lambda _: str(tmp_path))
    front_app._planning_cards_cache = None
    front_app._planning_cards_cache_mtime = None

    cards = front_app.get_planning_cards()
    assert cards[0]["planning_page_enable"] is True
    assert front_app._planning_cards_cache is not None

    front_app.update_planning_card_state(
        "twilight_times", "planning_page_enable", False
    )

    assert front_app._planning_cards_cache is None
    updated_cards = front_app.get_planning_cards()
    assert updated_cards[0]["planning_page_enable"] is False


def test_get_planning_cards_merges_missing_cards_from_example(monkeypatch, tmp_path):
    planning_file = tmp_path / "planning.json"
    planning_file.write_text(
        json.dumps(
            [
                {
                    "card_name": "twilight_times",
                    "card_friendly_name": "Twilight Times",
                    "template": "partials/twilight_times.html",
                    "planning_page_enable": False,
                    "planning_page_collapsed": True,
                }
            ]
        )
    )
    example_file = tmp_path / "planning.json.example"
    example_file.write_text(
        json.dumps(
            [
                {
                    "card_name": "twilight_times",
                    "card_friendly_name": "Twilight Times",
                    "template": "partials/twilight_times.html",
                    "planning_page_enable": True,
                    "planning_page_collapsed": False,
                },
                {
                    "card_name": "framed_mosaic",
                    "card_friendly_name": "Framed Mosaic",
                    "template": "partials/framed_mosaic_planning.html",
                    "planning_page_enable": True,
                    "planning_page_collapsed": False,
                },
            ]
        )
    )

    monkeypatch.setattr(front_app.os.path, "dirname", lambda _: str(tmp_path))
    front_app._planning_cards_cache = None
    front_app._planning_cards_cache_mtime = None

    cards = front_app.get_planning_cards()

    names = {card["card_name"] for card in cards}
    assert names == {"twilight_times", "framed_mosaic"}

    # the user's existing settings for a card they already have must be preserved
    twilight = next(c for c in cards if c["card_name"] == "twilight_times")
    assert twilight["planning_page_enable"] is False
    assert twilight["planning_page_collapsed"] is True

    # the merge is persisted so a second load doesn't need the cache
    front_app._planning_cards_cache = None
    front_app._planning_cards_cache_mtime = None
    persisted = json.loads(planning_file.read_text())
    assert {c["card_name"] for c in persisted} == {"twilight_times", "framed_mosaic"}


def test_planning_page_includes_framed_mosaic_card(monkeypatch, tmp_path):
    example_source = os.path.join(
        os.path.dirname(front_app.__file__), "planning.json.example"
    )
    shutil.copyfile(example_source, tmp_path / "planning.json")

    monkeypatch.setattr(front_app.os.path, "dirname", lambda _: str(tmp_path))
    front_app._planning_cards_cache = None
    front_app._planning_cards_cache_mtime = None

    cards = front_app.get_planning_cards()
    names = {card["card_name"] for card in cards}
    assert "framed_mosaic" in names

    framed_mosaic_card = next(c for c in cards if c["card_name"] == "framed_mosaic")
    assert framed_mosaic_card["template"] == "partials/framed_mosaic_planning.html"


def test_get_csc_sites_data_uses_in_memory_cache(monkeypatch, tmp_path):
    csc_file = tmp_path / "csc_sites.json"
    csc_file.write_text(json.dumps({"42": {"-71": [{"id": "A"}]}}))

    original_json_load = front_app.json.load
    calls = {"count": 0}

    def counting_json_load(fp):
        calls["count"] += 1
        return original_json_load(fp)

    monkeypatch.setattr(front_app.os.path, "dirname", lambda _: str(tmp_path))
    monkeypatch.setattr(front_app.json, "load", counting_json_load)
    front_app._csc_sites_cache = None

    first = front_app.get_csc_sites_data()
    second = front_app.get_csc_sites_data()

    assert first == second
    assert calls["count"] == 1


def test_get_device_settings_uses_fallback_keys_for_newer_firmware(monkeypatch):
    monkeypatch.setattr(front_app, "get_client_master", lambda _tid: True)
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2670)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")

    def fake_method_sync(method, telescope_id=1, **kwargs):
        if method == "get_setting":
            return {
                "stack_dither": {"pix": 10, "interval": 2, "enable": True},
                "exp_ms": {"stack_l": 10000, "continuous": 500},
                "auto_3ppa_calib": True,
                "frame_calib": True,
                "focal_pos": 1500,
                "heater_enable": False,
                "auto_power_off": False,
                "stack_lenhance": False,
                "dark_mode": False,
                "stack_cont_capt": True,
                "stack": {"drizzle2x": False},
                "plan": {"target_af": True},
                "viewplan_go_home": True,
                "expert_mode": False,
            }
        if method == "get_stack_setting":
            return {}
        raise AssertionError(f"Unexpected method call: {method}")

    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    settings = front_app.get_device_settings(1)

    assert settings["stack_cont_capt"] is True
    assert settings["plan_target_af"] is True
    assert settings["viewplan_gohome"] is True


def test_settings_post_tries_fallback_variants_for_firmware_specific_keys(monkeypatch):
    class DummyReq:
        def __init__(self):
            self.media = {
                "stack_lenhance": "false",
                "stack_dither_pix": "10",
                "stack_dither_interval": "2",
                "stack_dither_enable": "true",
                "exp_ms_stack_l": "10000",
                "exp_ms_continuous": "500",
                "focal_pos": "1500",
                "auto_power_off": "false",
                "auto_3ppa_calib": "true",
                "frame_calib": "true",
                "plan_target_af": "true",
                "viewplan_gohome": "true",
                "expert_mode": "false",
                "save_discrete_frame": "false",
                "save_discrete_ok_frame": "true",
                "light_duration_min": "10",
                "stack_capt_type": "stack",
                "stack_capt_num": "1",
                "stack_brightness": "0",
                "stack_contrast": "0",
                "stack_saturation": "0",
                "stack_dbe_enable": "false",
                "heater_enable": "false",
                "dark_mode": "false",
                "stack_cont_capt": "true",
                "stack_drizzle2x": "false",
            }

    captured = {"output": None, "calls": []}

    def fake_do_action_device(action, dev_num, parameters, is_schedule=False):
        captured["calls"].append((action, parameters))
        if action == "method_async":
            return {"ErrorNumber": 0, "Value": {"code": 0}}

        method = parameters.get("method")
        params = parameters.get("params", {})
        if method != "set_setting":
            return {"ErrorNumber": 0, "Value": {"code": 0}}

        if params == {"stack": {"cont_capt": True}}:
            return {"ErrorNumber": 0, "Value": {"code": -1, "error": "unsupported"}}
        if params == {"stack_cont_capt": True}:
            return {"ErrorNumber": 0, "Value": {"code": 0}}

        if params == {"plan_target_af": True}:
            return {"ErrorNumber": 0, "Value": {"code": -1, "error": "unsupported"}}
        if params == {"plan": {"target_af": True}}:
            return {"ErrorNumber": 0, "Value": {"code": 0}}

        if params == {"viewplan_gohome": True}:
            return {"ErrorNumber": 0, "Value": {"code": -1, "error": "unsupported"}}
        if params == {"viewplan_go_home": True}:
            return {"ErrorNumber": 0, "Value": {"code": 0}}

        return {"ErrorNumber": 0, "Value": {"code": 0}}

    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2670)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")
    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)
    monkeypatch.setattr(
        front_app.SettingsResource,
        "render_settings",
        staticmethod(
            lambda _req, _resp, _tid, output: captured.__setitem__("output", output)
        ),
    )

    front_app.SettingsResource().on_post(DummyReq(), object(), 1)

    assert captured["output"] == "Successfully Updated Settings."
    assert (
        "method_sync",
        {"method": "set_setting", "params": {"stack_cont_capt": True}},
    ) in captured["calls"]
    assert (
        "method_sync",
        {"method": "set_setting", "params": {"plan": {"target_af": True}}},
    ) in captured["calls"]
    assert (
        "method_sync",
        {"method": "set_setting", "params": {"viewplan_go_home": True}},
    ) in captured["calls"]


def test_settings_post_saves_firmware_keys_in_2598_2669_band(monkeypatch):
    # Regression: render_settings exposes expert_mode / plan_target_af /
    # viewplan_gohome at fw > 2597, but the SAVE gate required fw >= 2670, so on
    # firmware in [2598, 2669] these rendered editable yet silently did not save.
    # Both gates now use fw > 2597.
    class DummyReq:
        def __init__(self):
            self.media = {
                "stack_lenhance": "false",
                "stack_dither_pix": "10",
                "stack_dither_interval": "2",
                "stack_dither_enable": "true",
                "exp_ms_stack_l": "10000",
                "exp_ms_continuous": "500",
                "focal_pos": "1500",
                "auto_power_off": "false",
                "auto_3ppa_calib": "true",
                "frame_calib": "true",
                "plan_target_af": "true",
                "viewplan_gohome": "true",
                "expert_mode": "true",
                "save_discrete_frame": "false",
                "save_discrete_ok_frame": "true",
                "light_duration_min": "10",
                "stack_capt_type": "stack",
                "stack_capt_num": "1",
                "stack_brightness": "0",
                "stack_contrast": "0",
                "stack_saturation": "0",
                "stack_dbe_enable": "false",
                "heater_enable": "false",
                "dark_mode": "false",
                "stack_cont_capt": "true",
                "stack_drizzle2x": "false",
            }

    calls = []

    def fake_do_action_device(action, dev_num, parameters, is_schedule=False):
        calls.append((action, parameters))
        return {"ErrorNumber": 0, "Value": {"code": 0}}

    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2600)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")
    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)
    monkeypatch.setattr(
        front_app.SettingsResource,
        "render_settings",
        staticmethod(lambda _req, _resp, _tid, output: None),
    )

    front_app.SettingsResource().on_post(DummyReq(), object(), 1)

    sent_params = [
        p.get("params")
        for a, p in calls
        if isinstance(p, dict) and isinstance(p.get("params"), dict)
    ]
    # plan_target_af is saved via a dedicated variant call, gated by fw > 2597.
    assert any(
        pp.get("plan_target_af") is True or pp.get("plan", {}).get("target_af") is True
        for pp in sent_params
    )
    # expert_mode rides along in the main settings payload.
    assert any("expert_mode" in pp for pp in sent_params)


def test_get_device_settings_loads_discrete_save_flags_from_get_stack_setting(
    monkeypatch,
):
    monkeypatch.setattr(front_app, "get_client_master", lambda _tid: True)
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2500)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")

    def fake_method_sync(method, telescope_id=1, **kwargs):
        if method == "get_setting":
            return {
                "stack_dither": {"pix": 10, "interval": 2, "enable": True},
                "exp_ms": {"stack_l": 10000, "continuous": 500},
                "auto_3ppa_calib": True,
                "frame_calib": True,
                "focal_pos": 1500,
                "heater_enable": False,
                "auto_power_off": False,
                "stack_lenhance": False,
                "dark_mode": False,
                "stack_cont_capt": True,
                "stack": {"drizzle2x": False},
            }
        if method == "get_stack_setting":
            return {
                "save_discrete_frame": True,
                "save_discrete_ok_frame": False,
            }
        raise AssertionError(f"Unexpected method call: {method}")

    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    settings = front_app.get_device_settings(1)

    assert settings["save_discrete_frame"] is True
    assert settings["save_discrete_ok_frame"] is False


def test_method_sync_handles_wrapped_single_device_value(monkeypatch):
    def fake_do_action_device(action, dev_num, parameters, is_schedule=False):
        assert action == "method_sync"
        return {
            "ServerTransactionID": 1,
            "ClientTransactionID": 999,
            "Value": {
                "1": {
                    "jsonrpc": "2.0",
                    "method": "get_stack_setting",
                    "result": {
                        "save_discrete_frame": True,
                        "save_discrete_ok_frame": True,
                        "light_duration_min": -1,
                    },
                    "code": 0,
                    "id": 27207,
                }
            },
            "ErrorNumber": 0,
            "ErrorMessage": "",
        }

    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)

    result = front_app.method_sync("get_stack_setting", telescope_id=1)

    assert result["save_discrete_frame"] is True
    assert result["save_discrete_ok_frame"] is True
    assert result["light_duration_min"] == -1


def test_settings_post_saves_discrete_flags_under_stack_payload(monkeypatch):
    class DummyReq:
        def __init__(self):
            self.media = {
                "stack_lenhance": "false",
                "stack_dither_pix": "10",
                "stack_dither_interval": "2",
                "stack_dither_enable": "true",
                "exp_ms_stack_l": "10000",
                "exp_ms_continuous": "500",
                "focal_pos": "1500",
                "auto_power_off": "false",
                "auto_3ppa_calib": "true",
                "frame_calib": "true",
                "plan_target_af": "false",
                "viewplan_gohome": "false",
                "expert_mode": "false",
                "save_discrete_frame": "true",
                "save_discrete_ok_frame": "false",
                "light_duration_min": "10",
                "stack_capt_type": "stack",
                "stack_capt_num": "2",
                "stack_brightness": "1.1",
                "stack_contrast": "2.2",
                "stack_saturation": "3.3",
                "stack_dbe_enable": "true",
                "heater_enable": "false",
                "dark_mode": "false",
                "stack_cont_capt": "false",
                "stack_drizzle2x": "false",
            }

    captured = {"stack_payload": None}

    def fake_do_action_device(action, dev_num, parameters, is_schedule=False):
        method = parameters.get("method")
        params = parameters.get("params", {})
        if (
            action == "method_sync"
            and method == "set_setting"
            and isinstance(params, dict)
            and "stack" in params
        ):
            captured["stack_payload"] = params["stack"]
        return {"ErrorNumber": 0, "Value": {"code": 0}}

    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2670)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")
    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)
    monkeypatch.setattr(
        front_app.SettingsResource,
        "render_settings",
        staticmethod(lambda _req, _resp, _tid, _output: None),
    )

    front_app.SettingsResource().on_post(DummyReq(), object(), 1)

    assert captured["stack_payload"] is not None
    assert captured["stack_payload"]["save_discrete_frame"] is True
    assert captured["stack_payload"]["save_discrete_ok_frame"] is False


def test_settings_post_falls_back_to_set_stack_setting_for_discrete_flags(monkeypatch):
    class DummyReq:
        def __init__(self):
            self.media = {
                "stack_lenhance": "false",
                "stack_dither_pix": "10",
                "stack_dither_interval": "2",
                "stack_dither_enable": "true",
                "exp_ms_stack_l": "10000",
                "exp_ms_continuous": "500",
                "focal_pos": "1500",
                "auto_power_off": "false",
                "auto_3ppa_calib": "true",
                "frame_calib": "true",
                "plan_target_af": "false",
                "viewplan_gohome": "false",
                "expert_mode": "false",
                "save_discrete_frame": "true",
                "save_discrete_ok_frame": "false",
                "light_duration_min": "15",
                "stack_capt_type": "stack",
                "stack_capt_num": "2",
                "stack_brightness": "0",
                "stack_contrast": "0",
                "stack_saturation": "0",
                "stack_dbe_enable": "false",
                "heater_enable": "false",
                "dark_mode": "false",
                "stack_cont_capt": "false",
                "stack_drizzle2x": "false",
            }

    captured = {"output": None, "stack_fallback_called": False}

    def fake_do_action_device(action, dev_num, parameters, is_schedule=False):
        if action == "method_async":
            return {"ErrorNumber": 0, "Value": {"code": 0}}

        method = parameters.get("method")
        params = parameters.get("params", {})
        if method == "set_setting" and params == {"stack": {"cont_capt": False}}:
            return {"ErrorNumber": 0, "Value": {"code": 0}}
        if method == "set_setting" and params == {"stack": {"drizzle2x": False}}:
            # Drizzle via set_setting succeeds here; this test targets the
            # discrete-stack-settings fallback, not drizzle.
            return {"ErrorNumber": 0, "Value": {"code": 0}}
        if method == "set_setting" and isinstance(params, dict) and "stack" in params:
            # Simulate firmware that rejects the stack-settings payload via
            # set_setting (forcing the set_stack_setting fallback below).
            return {"ErrorNumber": 0, "Value": {"code": -1, "error": "unsupported"}}
        if method == "set_stack_setting":
            captured["stack_fallback_called"] = True
            return {"ErrorNumber": 0, "Value": {"code": 0}}
        return {"ErrorNumber": 0, "Value": {"code": 0}}

    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2670)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")
    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)
    monkeypatch.setattr(
        front_app.SettingsResource,
        "render_settings",
        staticmethod(
            lambda _req, _resp, _tid, output: captured.__setitem__("output", output)
        ),
    )

    front_app.SettingsResource().on_post(DummyReq(), object(), 1)

    assert captured["stack_fallback_called"] is True
    assert captured["output"] == "Successfully Updated Settings."


def test_settings_post_older_firmware_uses_stack_setting_methods(monkeypatch):
    class DummyReq:
        def __init__(self):
            self.media = {
                "stack_lenhance": "false",
                "stack_dither_pix": "10",
                "stack_dither_interval": "2",
                "stack_dither_enable": "true",
                "exp_ms_stack_l": "10000",
                "exp_ms_continuous": "500",
                "focal_pos": "1500",
                "auto_power_off": "false",
                "auto_3ppa_calib": "true",
                "frame_calib": "true",
                "save_discrete_frame": "true",
                "save_discrete_ok_frame": "false",
                "light_duration_min": "20",
                "stack_capt_type": "stack",
                "stack_capt_num": "3",
                "stack_brightness": "0",
                "stack_contrast": "0",
                "stack_saturation": "0",
                "stack_dbe_enable": "false",
                "heater_enable": "false",
                "dark_mode": "false",
                "stack_cont_capt": "false",
                "stack_drizzle2x": "false",
            }

    captured = {"stack_method_calls": []}

    def fake_do_action_device(action, dev_num, parameters, is_schedule=False):
        method = parameters.get("method")
        params = parameters.get("params", {})
        if action == "method_async":
            return {"ErrorNumber": 0, "Value": {"code": 0}}
        if method in {"set_stack_setting", "set_stack_settings"}:
            captured["stack_method_calls"].append((method, params))
            return {"ErrorNumber": 0, "Value": {"code": 0}}
        return {"ErrorNumber": 0, "Value": {"code": 0}}

    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2500)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")
    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)
    monkeypatch.setattr(
        front_app.SettingsResource,
        "render_settings",
        staticmethod(lambda _req, _resp, _tid, _output: None),
    )

    front_app.SettingsResource().on_post(DummyReq(), object(), 1)

    assert captured["stack_method_calls"]
    method_name, payload = captured["stack_method_calls"][0]
    assert method_name in {"set_stack_setting", "set_stack_settings"}
    assert payload["save_discrete_frame"] is True
    assert payload["save_discrete_ok_frame"] is False


def test_settings_post_missing_light_duration_min_does_not_raise(monkeypatch):
    class DummyReq:
        def __init__(self):
            self.media = {
                "stack_lenhance": "false",
                "stack_dither_pix": "10",
                "stack_dither_interval": "2",
                "stack_dither_enable": "true",
                "exp_ms_stack_l": "10000",
                "exp_ms_continuous": "500",
                "focal_pos": "1500",
                "auto_power_off": "false",
                "auto_3ppa_calib": "true",
                "frame_calib": "true",
                "save_discrete_frame": "true",
                "save_discrete_ok_frame": "false",
                "heater_enable": "false",
                "dark_mode": "false",
                "stack_cont_capt": "false",
                "stack_drizzle2x": "false",
            }

    captured = {"stack_payload": None}

    def fake_do_action_device(action, dev_num, parameters, is_schedule=False):
        method = parameters.get("method")
        params = parameters.get("params", {})
        if method in {"set_stack_setting", "set_stack_settings"}:
            captured["stack_payload"] = params
            return {"ErrorNumber": 0, "Value": {"code": 0}}
        return {"ErrorNumber": 0, "Value": {"code": 0}}

    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2500)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")
    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)
    monkeypatch.setattr(
        front_app.SettingsResource,
        "render_settings",
        staticmethod(lambda _req, _resp, _tid, _output: None),
    )

    front_app.SettingsResource().on_post(DummyReq(), object(), 1)

    assert captured["stack_payload"] is not None
    assert captured["stack_payload"]["light_duration_min"] == -1


@pytest.mark.parametrize(
    "timed_out_call", ["settings", "dark_mode", "drizzle", "star_trails"]
)
def test_settings_post_does_not_crash_when_a_write_times_out(
    monkeypatch, timed_out_call
):
    # Issue #728: a device-side write timeout (do_action_device returns None,
    # matching a real requests.exceptions.Timeout in front/app.py's
    # do_action_device) must not crash on_post with
    # `TypeError: 'NoneType' object is not subscriptable` when the result is
    # later subscripted as e.g. settings_output["ErrorNumber"].
    model = "Seestar S30 Pro" if timed_out_call == "star_trails" else "Seestar S50"

    class DummyReq:
        def __init__(self):
            self.media = {
                "stack_lenhance": "false",
                "stack_dither_pix": "10",
                "stack_dither_interval": "2",
                "stack_dither_enable": "true",
                "exp_ms_stack_l": "10000",
                "exp_ms_continuous": "500",
                "focal_pos": "1500",
                "auto_power_off": "false",
                "auto_3ppa_calib": "true",
                "frame_calib": "true",
                "save_discrete_frame": "true",
                "save_discrete_ok_frame": "false",
                "heater_enable": "false",
                "dark_mode": "false",
                "stack_cont_capt": "false",
                "stack_drizzle2x": "false",
                "stack_star_trails": "false",
            }

    def fake_do_action_device(action, dev_num, parameters, is_schedule=False):
        method = parameters.get("method")
        params = parameters.get("params", {})
        if timed_out_call == "settings" and "stack_lenhance" in params:
            return None
        if timed_out_call == "dark_mode" and "dark_mode" in params:
            return None
        if timed_out_call == "drizzle" and "drizzle2x" in params.get("stack", {}):
            return None
        if timed_out_call == "star_trails" and "star_trails" in params.get("stack", {}):
            return None
        assert method  # sanity: every other call still gets a normal response
        return {"ErrorNumber": 0, "Value": {"code": 0}}

    captured = {}
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2500)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: model)
    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)
    monkeypatch.setattr(
        front_app.SettingsResource,
        "render_settings",
        staticmethod(lambda _req, _resp, _tid, output: captured.update(output=output)),
    )

    front_app.SettingsResource().on_post(DummyReq(), object(), 1)

    assert captured["output"] == "Error Updating Settings."


def test_settings_post_auto_lenhance_sent_on_fw_2775(monkeypatch):
    class DummyReq:
        def __init__(self):
            self.media = {
                "stack_lenhance": "false",
                "auto_lenhance": "true",
                "stack_dither_pix": "10",
                "stack_dither_interval": "2",
                "stack_dither_enable": "true",
                "exp_ms_stack_l": "10000",
                "exp_ms_continuous": "500",
                "focal_pos": "1500",
                "auto_power_off": "false",
                "auto_3ppa_calib": "true",
                "frame_calib": "true",
                "plan_target_af": "false",
                "viewplan_gohome": "false",
                "expert_mode": "false",
                "heater_enable": "false",
                "dark_mode": "false",
                "stack_cont_capt": "false",
                "stack_drizzle2x": "false",
            }

    captured = {"main_set_setting_params": None}

    def fake_do_action_device(action, dev_num, parameters, is_schedule=False):
        if action == "method_async":
            return {"ErrorNumber": 0, "Value": {"code": 0}}
        method = parameters.get("method")
        params = parameters.get("params", {})
        if (
            action == "method_sync"
            and method == "set_setting"
            and "auto_lenhance" in params
        ):
            captured["main_set_setting_params"] = params
        return {"ErrorNumber": 0, "Value": {"code": 0}}

    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2775)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")
    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)
    monkeypatch.setattr(
        front_app.SettingsResource,
        "render_settings",
        staticmethod(lambda _req, _resp, _tid, _output: None),
    )

    front_app.SettingsResource().on_post(DummyReq(), object(), 1)

    assert captured["main_set_setting_params"] is not None
    assert captured["main_set_setting_params"]["auto_lenhance"] is True


def test_settings_post_auto_lenhance_not_sent_on_older_fw(monkeypatch):
    class DummyReq:
        def __init__(self):
            self.media = {
                "stack_lenhance": "false",
                "stack_dither_pix": "10",
                "stack_dither_interval": "2",
                "stack_dither_enable": "true",
                "exp_ms_stack_l": "10000",
                "exp_ms_continuous": "500",
                "focal_pos": "1500",
                "auto_power_off": "false",
                "auto_3ppa_calib": "true",
                "frame_calib": "true",
                "plan_target_af": "false",
                "viewplan_gohome": "false",
                "expert_mode": "false",
                "heater_enable": "false",
                "dark_mode": "false",
                "stack_cont_capt": "false",
                "stack_drizzle2x": "false",
            }

    captured = {"saw_auto_lenhance": False}

    def fake_do_action_device(action, dev_num, parameters, is_schedule=False):
        if action == "method_async":
            return {"ErrorNumber": 0, "Value": {"code": 0}}
        params = parameters.get("params", {})
        if "auto_lenhance" in params:
            captured["saw_auto_lenhance"] = True
        return {"ErrorNumber": 0, "Value": {"code": 0}}

    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2670)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")
    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)
    monkeypatch.setattr(
        front_app.SettingsResource,
        "render_settings",
        staticmethod(lambda _req, _resp, _tid, _output: None),
    )

    front_app.SettingsResource().on_post(DummyReq(), object(), 1)

    assert captured["saw_auto_lenhance"] is False


def test_auto_lenhance_defaults_to_false_when_absent_from_firmware(monkeypatch):
    # Firmware may not include auto_lenhance in get_setting response even on 7.75+.
    # Defaulting to False ensures the setting renders as a boolean toggle, not "None".
    monkeypatch.setattr(front_app, "check_api_state", lambda _tid: True)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")
    monkeypatch.setattr(
        front_app,
        "do_action_device",
        lambda action, tid, params, **kw: {
            "Value": {
                "result": {
                    "exp_ms": {"stack_l": 10000, "continuous": 500},
                    "stack_dither": {"pix": 10, "interval": 2, "enable": True},
                    "stack_lenhance": False,
                    # auto_lenhance intentionally absent
                }
            }
        },
    )
    settings = front_app.get_device_settings(1)
    assert settings["auto_lenhance"] is False


def test_home_content_endpoint_returns_non_empty_html(monkeypatch):
    monkeypatch.setattr(
        front_app,
        "get_telescopes_state",
        lambda: [
            {
                "device_num": 1,
                "name": "Seestar Alpha",
                "ip_address": "192.168.11.124",
                "stats": {"View State": "Idle", "Wi-Fi Signal": "-62 dBm"},
            }
        ],
    )
    monkeypatch.setattr(
        front_app,
        "get_context",
        lambda _tid, _req: _minimal_context("home-content", online=True),
    )
    req = DummyHTMXReq(relative_uri="/1/home-content")
    resp = DummyResp()

    front_app.HomeContentResource.on_get(req, resp, telescope_id=1)

    assert "Welcome to the Simple Seestar" not in resp.text
    assert "Seestar Alpha" in resp.text


def test_stats_content_endpoint_returns_non_empty_html(monkeypatch):
    front_app.StatsContentResource._last_render_by_key.clear()
    monkeypatch.setattr(
        front_app,
        "get_device_state",
        lambda _tid: {"View State": "Idle", "Wi-Fi Signal": "-62 dBm"},
    )
    monkeypatch.setattr(
        front_app,
        "get_context",
        lambda _tid, _req: _minimal_context("stats-content", online=True),
    )
    req = DummyHTMXReq(relative_uri="/1/stats-content")
    resp = DummyResp()

    front_app.StatsContentResource.on_get(req, resp, telescope_id=1)

    assert "Wi-Fi Signal" in resp.text


def _fail_if_called(name):
    def _fail(*_a, **_k):
        raise AssertionError(f"{name} must not run while the page itself loads")

    return _fail


def test_device_page_sends_a_placeholder_and_loads_stats_after(monkeypatch):
    # The Device page used to wait on several scope round trips before sending anything.
    monkeypatch.setattr(
        front_app, "get_telescopes_state", _fail_if_called("get_telescopes_state")
    )
    monkeypatch.setattr(
        front_app, "get_device_state", _fail_if_called("get_device_state")
    )
    monkeypatch.setattr(
        front_app, "get_telescopes", lambda: [_minimal_context("")["telescope"]]
    )
    monkeypatch.setattr(
        front_app, "get_context", lambda _tid, _req: _minimal_context("", online=True)
    )
    resp = DummyResp()

    front_app.HomeTelescopeResource.on_get(DummyHTMXReq(relative_uri="/1/"), resp, 1)

    assert 'hx-get="/1/home-content"' in resp.text
    assert 'hx-trigger="load, every 15s"' in resp.text
    assert "data-skeleton" in resp.text


def test_stats_page_sends_a_placeholder_that_fetches_fresh_stats(monkeypatch):
    monkeypatch.setattr(
        front_app, "get_device_state", _fail_if_called("get_device_state")
    )
    monkeypatch.setattr(
        front_app,
        "get_context",
        lambda _tid, _req: _minimal_context("stats", online=True),
    )
    resp = DummyResp()

    front_app.StatsResource.on_get(DummyHTMXReq(relative_uri="/1/stats"), resp, 1)

    assert "data-skeleton" in resp.text
    assert 'hx-get="/1/stats-content?fresh=1"' in resp.text
    assert 'hx-target="#stats-content"' in resp.text


def test_fresh_stats_fetch_is_never_an_unchanged_204(monkeypatch):
    # The unchanged cache is shared by every viewer; a placeholder given a 204 would stay up.
    front_app.StatsContentResource._last_render_by_key.clear()
    monkeypatch.setattr(
        front_app, "get_device_state", lambda _tid: {"View State": "Idle"}
    )
    monkeypatch.setattr(
        front_app,
        "get_context",
        lambda _tid, _req: _minimal_context("stats-content", online=True),
    )
    first = DummyResp()
    front_app.StatsContentResource.on_get(
        DummyHTMXReq(relative_uri="/1/stats-content"), first, 1
    )
    fresh = DummyResp()
    front_app.StatsContentResource.on_get(
        DummyHTMXReq(relative_uri="/1/stats-content", params={"fresh": "1"}), fresh, 1
    )
    poll = DummyResp()
    front_app.StatsContentResource.on_get(
        DummyHTMXReq(relative_uri="/1/stats-content"), poll, 1
    )

    assert fresh.status == front_app.falcon.HTTP_200 and "View State" in fresh.text
    assert poll.status == front_app.falcon.HTTP_204


def test_settings_page_sends_a_placeholder_and_the_form_follows(monkeypatch):
    monkeypatch.setattr(
        front_app, "get_device_settings", _fail_if_called("get_device_settings")
    )
    monkeypatch.setattr(
        front_app, "get_firmware_ver_int", _fail_if_called("get_firmware_ver_int")
    )
    monkeypatch.setattr(
        front_app,
        "get_context",
        lambda _tid, _req: _minimal_context("settings", online=True),
    )
    page = DummyResp()

    front_app.SettingsResource().on_get(
        DummyHTMXReq(relative_uri="/1/settings"), page, 1
    )

    assert 'hx-get="/1/settings-content"' in page.text
    assert 'hx-target="#settingsContent"' in page.text
    assert 'id="settingsForm"' not in page.text
    assert "Appearance" in page.text


def test_settings_content_returns_the_form_and_the_firmware_note(monkeypatch):
    monkeypatch.setattr(
        front_app, "get_device_settings", lambda _tid: {"heater_enable": False}
    )
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 3000)
    monkeypatch.setattr(
        front_app,
        "get_context",
        lambda _tid, _req: _minimal_context("settings-content", online=True),
    )
    resp = DummyResp()

    front_app.SettingsContentResource.on_get(
        DummyHTMXReq(relative_uri="/1/settings-content"), resp, 1
    )

    assert '<form id="settingsForm"' in resp.text
    assert 'name="heater_enable"' in resp.text
    # No action: the form posts to the page it sits in (/1/settings), not to this fragment.
    assert 'action=""' in resp.text
    assert 'id="settingsFirmware"' in resp.text and 'hx-swap-oob="true"' in resp.text
    assert "<html" not in resp.text


def test_guestmode_content_endpoint_handles_sparse_state(monkeypatch):
    front_app.GuestModeContentResource._last_render_by_key.clear()
    monkeypatch.setattr(
        front_app,
        "get_context",
        lambda _tid, _req: _minimal_context("guestmode-content", online=True),
    )
    monkeypatch.setattr(
        front_app,
        "get_guestmode_state",
        lambda _tid: {"guest_mode": False},
    )
    req = DummyHTMXReq(relative_uri="/1/guestmode-content")
    resp = DummyResp()

    front_app.GuestModeContentResource.on_get(req, resp, telescope_id=1)

    assert "Guest mode is unavailable" in resp.text


def test_eventstatus_endpoint_handles_empty_event_result(monkeypatch):
    front_app.EventStatus._last_render_by_key.clear()
    monkeypatch.setattr(
        front_app,
        "get_context",
        lambda _tid, _req: _minimal_context("eventstatus", online=True),
    )
    monkeypatch.setattr(
        front_app,
        "do_action_device",
        lambda *_args, **_kwargs: {"Value": {"result": {}}},
    )
    req = DummyHTMXReq(
        relative_uri="/1/eventstatus",
        params={"action": "goto"},
        headers={
            "User-Agent": "pytest-agent",
            "HX-Current-URL": "http://localhost/1/goto",
        },
    )
    resp = DummyResp()

    front_app.EventStatus.on_get(req, resp, telescope_id=1)

    assert "No results available." in resp.text


def test_eventstatus_framed_mosaic_uses_same_eventlist_as_mosaic(monkeypatch):
    monkeypatch.setattr(
        front_app,
        "get_context",
        lambda _tid, _req: _minimal_context("eventstatus", online=True),
    )
    monkeypatch.setattr(
        front_app,
        "do_action_device",
        lambda *_args, **_kwargs: {"Value": {"result": {"x": {"state": "idle"}}}},
    )

    def render(action):
        front_app.EventStatus._last_render_by_key.clear()
        req = DummyHTMXReq(
            relative_uri="/1/eventstatus",
            params={"action": action},
            headers={
                "User-Agent": "pytest-agent",
                "HX-Current-URL": f"http://localhost/1/{action}",
            },
        )
        resp = DummyResp()
        front_app.EventStatus.on_get(req, resp, telescope_id=1)
        return resp.text

    mosaic_html = render("mosaic")
    framed_mosaic_html = render("framed_mosaic")

    for expected in ("DarkLibrary", "Stack"):
        assert expected in mosaic_html
        assert expected in framed_mosaic_html


@pytest.mark.parametrize(
    "stack_from_get_setting,stack_from_get_stack_setting,expected_discrete",
    [
        (
            {"save_discrete_frame": False, "save_discrete_ok_frame": True},
            {},
            (False, True),
        ),
        (
            {},
            {"save_discrete_frame": True, "save_discrete_ok_frame": False},
            (True, False),
        ),
    ],
)
def test_get_device_settings_discrete_flags_compat_matrix(
    monkeypatch,
    stack_from_get_setting,
    stack_from_get_stack_setting,
    expected_discrete,
):
    monkeypatch.setattr(front_app, "get_client_master", lambda _tid: True)
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2670)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")

    def fake_method_sync(method, telescope_id=1, **kwargs):
        if method == "get_setting":
            return {
                "stack_dither": {"pix": 10, "interval": 2, "enable": True},
                "exp_ms": {"stack_l": 10000, "continuous": 500},
                "auto_3ppa_calib": True,
                "frame_calib": True,
                "focal_pos": 1500,
                "heater_enable": False,
                "auto_power_off": False,
                "stack_lenhance": False,
                "dark_mode": False,
                "stack_cont_capt": True,
                "stack": {"drizzle2x": False, **stack_from_get_setting},
                "plan": {"target_af": True},
                "viewplan_go_home": True,
                "expert_mode": False,
            }
        if method == "get_stack_setting":
            return stack_from_get_stack_setting
        raise AssertionError(f"Unexpected method call: {method}")

    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    settings = front_app.get_device_settings(1)

    assert settings["save_discrete_frame"] is expected_discrete[0]
    assert settings["save_discrete_ok_frame"] is expected_discrete[1]


@pytest.mark.parametrize(
    "template_name,context",
    [
        (
            "partials/home_content.html",
            {
                "telescopes": [
                    {
                        "device_num": 1,
                        "name": "Seestar Alpha",
                        "ip_address": "192.168.11.124",
                        "stats": {},
                    }
                ],
                "version": "test",
            },
        ),
        (
            "partials/guestmode_content.html",
            {
                "online": True,
                "state": {"guest_mode": False},
                "action": "/1/guestmode",
                "version": "test",
            },
        ),
        (
            "eventstatus.html",
            {"results": [], "events": [], "now": "now"},
        ),
    ],
)
def test_sparse_template_contexts_render_without_error(template_name, context):
    template = front_app.fetch_template(template_name)
    html = template.render(**context)
    assert isinstance(html, str)
    assert len(html) > 0


# --- check_needs_auth ---


def test_is_emulator_telescope_true_when_flagged(monkeypatch):
    monkeypatch.setattr(
        front_app, "get_telescope", lambda _tid: {"device_num": 1, "is_emulator": True}
    )
    assert front_app.is_emulator_telescope(1) is True


def test_is_emulator_telescope_false_when_absent(monkeypatch):
    monkeypatch.setattr(front_app, "get_telescope", lambda _tid: {"device_num": 1})
    assert front_app.is_emulator_telescope(1) is False


def test_is_emulator_telescope_false_when_no_such_telescope(monkeypatch):
    monkeypatch.setattr(front_app, "get_telescope", lambda _tid: None)
    assert front_app.is_emulator_telescope(1) is False


def test_check_needs_auth_false_for_emulator_telescope_without_network_call(
    monkeypatch,
):
    # The emulator's license signature check can never pass (no real device's
    # signing key is shipped in the repo), so is_emulator must short-circuit
    # before any pi_is_verified round trip -- not just return False after one.
    monkeypatch.setattr(front_app, "is_emulator_telescope", lambda _tid: True)

    def fail_if_called(_tid):
        raise AssertionError("check_api_state must not be called for emulator devices")

    monkeypatch.setattr(front_app, "check_api_state", fail_if_called)
    assert front_app.check_needs_auth(1) is False


def test_check_needs_auth_false_when_offline(monkeypatch):
    monkeypatch.setattr(front_app, "check_api_state", lambda _tid: False)
    assert front_app.check_needs_auth(1) is False


def test_check_needs_auth_false_for_old_firmware(monkeypatch):
    # Old firmware has no pi_is_verified → method_sync returns error dict → no warning
    monkeypatch.setattr(front_app, "check_api_state", lambda _tid: True)
    monkeypatch.setattr(
        front_app,
        "method_sync",
        lambda method, telescope_id=1, **kw: {
            "command": "pi_is_verified",
            "status": "error",
            "result": {"code": -32601, "message": "Method not found"},
        },
    )
    assert front_app.check_needs_auth(1) is False


def test_check_needs_auth_true_when_unverified(monkeypatch):
    # method_sync wraps result:False as {"status":"success","result":False}
    # because False==0 in Python triggers the == 0 branch in method_sync.
    monkeypatch.setattr(front_app, "check_api_state", lambda _tid: True)
    monkeypatch.setattr(
        front_app,
        "method_sync",
        lambda method, telescope_id=1, **kw: {
            "command": "pi_is_verified",
            "status": "success",
            "result": False,
        },
    )
    assert front_app.check_needs_auth(1) is True


def test_check_needs_auth_false_when_verified(monkeypatch):
    # method_sync returns True directly when firmware returns result:True
    monkeypatch.setattr(front_app, "check_api_state", lambda _tid: True)
    monkeypatch.setattr(
        front_app,
        "method_sync",
        lambda method, telescope_id=1, **kw: True,
    )
    assert front_app.check_needs_auth(1) is False


def test_check_needs_auth_false_on_exception(monkeypatch):
    monkeypatch.setattr(front_app, "check_api_state", lambda _tid: True)

    def raise_error(method, telescope_id=1, **kw):
        raise RuntimeError("connection failed")

    monkeypatch.setattr(front_app, "method_sync", raise_error)
    assert front_app.check_needs_auth(1) is False


def test_check_needs_auth_true_when_method_sync_returns_none(monkeypatch):
    # Firmware 7.32+ without auth silently ignores all commands.
    # The front-layer HTTP request times out → do_action_device returns None →
    # method_sync returns None.  With no prior confirmed-auth cache, this looks
    # like the auth gap (ALPACA says connected but firmware won't talk to us).
    front_app._auth_needs_cache.pop(99, None)
    monkeypatch.setattr(front_app, "check_api_state", lambda _tid: True)
    monkeypatch.setattr(
        front_app, "method_sync", lambda method, telescope_id=1, **kw: None
    )
    assert front_app.check_needs_auth(99) is True


def test_check_needs_auth_true_when_device_layer_times_out_faster_than_http(
    monkeypatch,
):
    # Once seestar_device.py's auth-gap fail-fast cap kicks in, the device
    # layer resolves its OWN timeout (~1.5s) faster than this request's HTTP
    # client timeout (Config.timeout, 5s) -- so the HTTP call succeeds and
    # method_sync unwraps the device's "Error: Exceeded allotted wait time for
    # result" string instead of the request itself timing out to None. That
    # string must be treated the same as the None case above, not silently
    # fall through to "no warning needed".
    front_app._auth_needs_cache.pop(98, None)
    monkeypatch.setattr(front_app, "check_api_state", lambda _tid: True)
    monkeypatch.setattr(
        front_app,
        "method_sync",
        lambda method, telescope_id=1, **kw: (
            "Error: Exceeded allotted wait time for result"
        ),
    )
    assert front_app.check_needs_auth(98) is True


def test_check_needs_auth_timeout_preserved_false_when_previously_authenticated(
    monkeypatch,
):
    # Device was confirmed authenticated (cached False), then pi_is_verified times
    # out — device is busy during imaging.  The warning must NOT reappear.
    front_app._auth_needs_cache[88] = (False, 0.0)  # expired entry, was authenticated
    monkeypatch.setattr(front_app, "check_api_state", lambda _tid: True)
    monkeypatch.setattr(
        front_app, "method_sync", lambda method, telescope_id=1, **kw: None
    )
    try:
        assert front_app.check_needs_auth(88) is False
    finally:
        front_app._auth_needs_cache.pop(88, None)


def test_check_needs_auth_timeout_stays_true_when_previously_needed_auth(monkeypatch):
    # Device previously needed auth (cached True), then times out again.
    # Warning must stay visible — don't suppress it.
    front_app._auth_needs_cache[77] = (True, 0.0)  # expired entry, was needing auth
    monkeypatch.setattr(front_app, "check_api_state", lambda _tid: True)
    monkeypatch.setattr(
        front_app, "method_sync", lambda method, telescope_id=1, **kw: None
    )
    try:
        assert front_app.check_needs_auth(77) is True
    finally:
        front_app._auth_needs_cache.pop(77, None)


def test_check_needs_auth_false_when_method_sync_returns_offline(monkeypatch):
    # "Offline" string means the device layer explicitly says the device is offline.
    monkeypatch.setattr(front_app, "check_api_state", lambda _tid: True)
    monkeypatch.setattr(
        front_app, "method_sync", lambda method, telescope_id=1, **kw: "Offline"
    )
    assert front_app.check_needs_auth(1) is False


def test_check_needs_auth_false_when_firmware_returns_bool_true(monkeypatch):
    # Firmware 7.32+ returns result: True (boolean) → method_sync returns True directly
    monkeypatch.setattr(front_app, "check_api_state", lambda _tid: True)
    monkeypatch.setattr(
        front_app, "method_sync", lambda method, telescope_id=1, **kw: True
    )
    assert front_app.check_needs_auth(1) is False


def test_check_needs_auth_true_when_firmware_returns_bool_false(monkeypatch):
    # Bare False boolean (also valid — treated as not-verified)
    monkeypatch.setattr(front_app, "check_api_state", lambda _tid: True)
    monkeypatch.setattr(
        front_app, "method_sync", lambda method, telescope_id=1, **kw: False
    )
    assert front_app.check_needs_auth(1) is True


def _auth_status_app():
    app = falcon.App()
    app.add_route("/{telescope_id:int}/auth-status", front_app.AuthStatusResource())
    return app


def test_auth_status_returns_204_no_swap_when_no_warning(monkeypatch):
    # When no auth warning is needed, endpoint should return 204 + HX-Reswap: none
    # so HTMX skips the DOM update entirely (no flash).
    monkeypatch.setattr(front_app, "check_needs_auth", lambda _tid: False)
    client = testing.TestClient(_auth_status_app())
    resp = client.simulate_get("/1/auth-status")
    assert resp.status_code == 204
    assert resp.headers.get("hx-reswap") == "none"


def test_auth_status_returns_warning_html_when_needed(monkeypatch):
    monkeypatch.setattr(front_app, "check_needs_auth", lambda _tid: True)
    client = testing.TestClient(_auth_status_app())
    resp = client.simulate_get("/1/auth-status")
    assert resp.status_code == 200
    assert "Authentication required" in resp.text
    assert resp.headers.get("hx-reswap") is None


def test_auth_warning_rendered_in_base_template(monkeypatch):
    context = _minimal_context("stats")
    context["needs_auth_warning"] = True
    context["flashed_messages"] = []
    context["messages"] = []
    context["version"] = "test"
    context["now"] = "now"
    template = front_app.fetch_template("base.html")
    html = template.render(**context)
    assert "Authentication required" in html
    assert "seestar-proxy" in html
    assert "interop_pem" in html


def test_design_stylesheet_loads_before_page_styles():
    context = _minimal_context("stats")
    context.update(flashed_messages=[], messages=[], version="test", now="now", root_path="/proxy")
    html = front_app.fetch_template("base.html").render(**context)
    assert (
        html.index("bootstrap.min.css")
        < html.index('href="/proxy/public/ssc/tokens.css"')
        < html.index('href="/proxy/public/design.css"')
    )
    # Theme is set before the first stylesheet, so a page never flashes the wrong one.
    assert html.index("/proxy/public/ssc/theme.js") < html.index("bootstrap.min.css")


def test_webui_settings_still_override_design_defaults():
    context = _minimal_context("stats")
    context.update(
        flashed_messages=[], messages=[], version="test", now="now",
        webui_accent_color="#123456", webui_link_color="#654321",
    )
    html = front_app.fetch_template("base.html").render(**context)
    assert "--ui-primary: #123456;" in html
    assert "--ui-link: #654321;" in html


def test_auth_warning_absent_when_not_needed(monkeypatch):
    context = _minimal_context("stats")
    context["needs_auth_warning"] = False
    context["flashed_messages"] = []
    context["messages"] = []
    context["version"] = "test"
    context["now"] = "now"
    template = front_app.fetch_template("base.html")
    html = template.render(**context)
    assert "Authentication required" not in html


def test_form_text_stays_legible_with_default_theme():
    """Regression guard: Bootstrap's .form-text/.text-muted use
    --bs-secondary-color, which used to only get a theme-aware value inside
    `{% if webui_text_color %}`. With the default (unconfigured) theme that
    left it at Bootstrap's stock dark-gray, unreadable against this app's
    dark background -- surfaced by the new, longer mosaic help text added
    for issues #37/#680. --bs-secondary-color must resolve to a visible
    color even when no custom webui_text_color is set."""
    context = _minimal_context("stats")
    context["flashed_messages"] = []
    context["messages"] = []
    context["version"] = "test"
    context["now"] = "now"
    template = front_app.fetch_template("base.html")
    html = template.render(**context)
    assert "--bs-secondary-color: var(--ui-muted);" in html
    assert "--ui-muted: var(--ssc-text-2);" in html


# ---------------------------------------------------------------------------
# Wide angle camera settings – GET (get_device_settings)
# ---------------------------------------------------------------------------


def _s30_get_setting_response():
    return {
        "stack_dither": {"pix": 10, "interval": 2, "enable": True},
        "exp_ms": {"stack_l": 10000, "continuous": 500},
        "auto_3ppa_calib": True,
        "frame_calib": True,
        "focal_pos": 1500,
        "heater_enable": False,
        "auto_power_off": False,
        "stack_lenhance": False,
        "dark_mode": False,
        "stack_cont_capt": False,
        "stack": {"drizzle2x": False},
        "wide_cam": True,
        "wide_4k": False,
        "wide_focal_pos": 1500,
    }


def test_get_device_settings_wide_cam_shown_for_s30_with_experimental(monkeypatch):
    monkeypatch.setattr(front_app, "get_client_master", lambda _tid: True)
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2775)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S30")
    monkeypatch.setattr(Config, "experimental", True)

    def fake_method_sync(method, telescope_id=1, **kwargs):
        if method == "get_setting":
            return _s30_get_setting_response()
        if method == "get_stack_setting":
            return {"wide_denoise": True}
        raise AssertionError(f"Unexpected: {method}")

    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    settings = front_app.get_device_settings(1)

    assert settings["wide_cam"] is True
    assert settings["wide_4k"] is False
    assert settings["wide_focal_pos"] == 1500
    assert settings["wide_denoise"] is True


def test_get_device_settings_wide_cam_shown_for_s30_pro_with_experimental(monkeypatch):
    monkeypatch.setattr(front_app, "get_client_master", lambda _tid: True)
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2775)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S30 Pro")
    monkeypatch.setattr(Config, "experimental", True)

    def fake_method_sync(method, telescope_id=1, **kwargs):
        if method == "get_setting":
            return _s30_get_setting_response()
        if method == "get_stack_setting":
            return {}
        raise AssertionError(f"Unexpected: {method}")

    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    settings = front_app.get_device_settings(1)

    assert "wide_cam" in settings
    assert "wide_4k" in settings


def test_get_device_settings_wide_cam_absent_for_s50(monkeypatch):
    monkeypatch.setattr(front_app, "get_client_master", lambda _tid: True)
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2775)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")
    monkeypatch.setattr(Config, "experimental", True)

    def fake_method_sync(method, telescope_id=1, **kwargs):
        if method == "get_setting":
            return _s30_get_setting_response()
        if method == "get_stack_setting":
            return {}
        raise AssertionError(f"Unexpected: {method}")

    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    settings = front_app.get_device_settings(1)

    assert "wide_cam" not in settings
    assert "wide_4k" not in settings
    assert "wide_denoise" not in settings
    assert "wide_focal_pos" not in settings


def test_get_device_settings_wide_cam_absent_when_experimental_off(monkeypatch):
    monkeypatch.setattr(front_app, "get_client_master", lambda _tid: True)
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2775)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S30")
    monkeypatch.setattr(Config, "experimental", False)

    def fake_method_sync(method, telescope_id=1, **kwargs):
        if method == "get_setting":
            return _s30_get_setting_response()
        if method == "get_stack_setting":
            return {}
        raise AssertionError(f"Unexpected: {method}")

    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    settings = front_app.get_device_settings(1)

    assert "wide_cam" not in settings
    assert "wide_4k" not in settings


def test_get_device_settings_wide_cam_omits_none_fields(monkeypatch):
    """Fields the firmware doesn't return should be absent, not present as None."""
    monkeypatch.setattr(front_app, "get_client_master", lambda _tid: True)
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2775)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S30")
    monkeypatch.setattr(Config, "experimental", True)

    def fake_method_sync(method, telescope_id=1, **kwargs):
        if method == "get_setting":
            # wide_focal_pos and wide_4k absent from firmware response
            resp = _s30_get_setting_response()
            del resp["wide_focal_pos"]
            resp["wide_4k"] = None
            return resp
        if method == "get_stack_setting":
            return {}
        raise AssertionError(f"Unexpected: {method}")

    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    settings = front_app.get_device_settings(1)

    assert settings["wide_cam"] is True
    assert "wide_focal_pos" not in settings
    assert "wide_4k" not in settings


def test_get_device_settings_wide_denoise_sourced_from_stack_settings(monkeypatch):
    """wide_denoise is returned by get_stack_setting, not get_setting."""
    monkeypatch.setattr(front_app, "get_client_master", lambda _tid: True)
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2775)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S30")
    monkeypatch.setattr(Config, "experimental", True)

    def fake_method_sync(method, telescope_id=1, **kwargs):
        if method == "get_setting":
            resp = _s30_get_setting_response()
            # wide_denoise NOT in get_setting response
            return resp
        if method == "get_stack_setting":
            return {"wide_denoise": True, "save_discrete_frame": False}
        raise AssertionError(f"Unexpected: {method}")

    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    settings = front_app.get_device_settings(1)

    assert settings["wide_denoise"] is True


# ---------------------------------------------------------------------------
# Wide angle camera settings – POST (SettingsResource.on_post)
# ---------------------------------------------------------------------------


def _base_settings_form():
    """Minimal valid settings POST payload (no wide cam fields)."""
    return {
        "stack_lenhance": "false",
        "stack_dither_pix": "10",
        "stack_dither_interval": "2",
        "stack_dither_enable": "true",
        "exp_ms_stack_l": "10000",
        "exp_ms_continuous": "500",
        "focal_pos": "1500",
        "auto_power_off": "false",
        "auto_3ppa_calib": "true",
        "frame_calib": "true",
        "plan_target_af": "false",
        "viewplan_gohome": "false",
        "expert_mode": "false",
        "heater_enable": "false",
        "dark_mode": "false",
        "stack_cont_capt": "false",
        "stack_drizzle2x": "false",
    }


def _run_settings_post(monkeypatch, model, form_extra=None, fw=2775):
    """Helper: POST to SettingsResource and return (output, captured_calls)."""

    class FormReq:
        def __init__(self):
            self.media = {**_base_settings_form(), **(form_extra or {})}

    captured = {"output": None, "calls": []}

    def fake_do_action_device(action, dev_num, parameters, is_schedule=False):
        captured["calls"].append((action, parameters))
        return {"ErrorNumber": 0, "Value": {"code": 0}}

    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: fw)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: model)
    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)
    monkeypatch.setattr(
        front_app.SettingsResource,
        "render_settings",
        staticmethod(
            lambda _req, _resp, _tid, output: captured.__setitem__("output", output)
        ),
    )

    front_app.SettingsResource().on_post(FormReq(), object(), 1)
    return captured["output"], captured["calls"]


def test_settings_post_wide_cam_fields_sent_for_s30(monkeypatch):
    output, calls = _run_settings_post(
        monkeypatch,
        model="Seestar S30",
        form_extra={
            "wide_cam": "true",
            "wide_4k": "false",
            "wide_denoise": "true",
            "wide_focal_pos": "1600",
        },
    )

    assert output == "Successfully Updated Settings."
    # Gather the flat set_setting params that were sent
    merged = {}
    stack_members = {}
    for action, params in calls:
        if (
            action in ("method_sync", "method_async")
            and params.get("method") == "set_setting"
        ):
            p = params.get("params", {})
            if isinstance(p, dict):
                merged.update(p)
                stack_members.update(p.get("stack", {}))

    assert merged.get("wide_cam") is True
    assert merged.get("wide_4k") is False
    # A stack member; top-level wide_denoise gets 109 (seestar-spec, READ).
    assert "wide_denoise" not in merged
    assert stack_members.get("wide_denoise") is True
    assert merged.get("wide_focal_pos") == 1600


def test_settings_post_wide_cam_not_sent_for_s50(monkeypatch):
    output, calls = _run_settings_post(
        monkeypatch,
        model="Seestar S50",
        form_extra={
            "wide_cam": "true",
            "wide_4k": "true",
            "wide_denoise": "true",
            "wide_focal_pos": "1600",
        },
    )

    assert output == "Successfully Updated Settings."
    merged = {}
    for action, params in calls:
        if (
            action in ("method_sync", "method_async")
            and params.get("method") == "set_setting"
        ):
            p = params.get("params", {})
            if isinstance(p, dict):
                merged.update(p)

    assert "wide_cam" not in merged
    assert "wide_4k" not in merged
    assert "wide_denoise" not in merged
    assert "wide_focal_pos" not in merged


def test_settings_post_wide_cam_absent_fields_not_sent(monkeypatch):
    """S30 form without wide cam fields should not error and should not send them."""
    output, calls = _run_settings_post(
        monkeypatch,
        model="Seestar S30",
        form_extra={},  # no wide cam keys
    )

    assert output == "Successfully Updated Settings."
    merged = {}
    for action, params in calls:
        if (
            action in ("method_sync", "method_async")
            and params.get("method") == "set_setting"
        ):
            p = params.get("params", {})
            if isinstance(p, dict):
                merged.update(p)

    assert "wide_cam" not in merged
    assert "wide_focal_pos" not in merged


def test_settings_post_wide_focal_pos_bad_value_coerced_to_zero(monkeypatch):
    """Non-numeric wide_focal_pos is safely coerced to 0."""
    output, calls = _run_settings_post(
        monkeypatch,
        model="Seestar S30",
        form_extra={"wide_focal_pos": "not_a_number"},
    )

    assert output == "Successfully Updated Settings."
    merged = {}
    for action, params in calls:
        if (
            action in ("method_sync", "method_async")
            and params.get("method") == "set_setting"
        ):
            p = params.get("params", {})
            if isinstance(p, dict):
                merged.update(p)

    assert merged.get("wide_focal_pos") == 0


# ---------------------------------------------------------------------------
# Autofocus-enabled toggle (auto_af) -- present since firmware 2732 (v3.1.2);
# firmware 2846 (v3.3.0) additionally gates the new sensor-temp-drift
# auto-refocus check on it (confirmed against the real decompiled firmware
# and the live QEMU emulator, not just the key's presence).
# ---------------------------------------------------------------------------


def test_get_device_settings_shows_auto_af(monkeypatch):
    monkeypatch.setattr(front_app, "get_client_master", lambda _tid: True)
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2732)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")

    def fake_method_sync(method, telescope_id=1, **kwargs):
        if method == "get_setting":
            return {
                "stack_dither": {"pix": 10, "interval": 2, "enable": True},
                "exp_ms": {"stack_l": 10000, "continuous": 500},
                "auto_3ppa_calib": True,
                "frame_calib": True,
                "focal_pos": 1500,
                "heater_enable": False,
                "auto_power_off": False,
                "stack_lenhance": False,
                "dark_mode": False,
                "stack_cont_capt": False,
                "stack": {"drizzle2x": False},
                "auto_af": True,
            }
        if method == "get_stack_setting":
            return {}
        raise AssertionError(f"Unexpected: {method}")

    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    settings = front_app.get_device_settings(1)

    assert settings["auto_af"] is True


def test_get_device_settings_omits_auto_af_when_absent(monkeypatch):
    """Firmware may not return auto_af; don't show it as None."""
    monkeypatch.setattr(front_app, "get_client_master", lambda _tid: True)
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2732)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")

    def fake_method_sync(method, telescope_id=1, **kwargs):
        if method == "get_setting":
            return {
                "stack_dither": {"pix": 10, "interval": 2, "enable": True},
                "exp_ms": {"stack_l": 10000, "continuous": 500},
                "auto_3ppa_calib": True,
                "frame_calib": True,
                "focal_pos": 1500,
                "heater_enable": False,
                "auto_power_off": False,
                "stack_lenhance": False,
                "dark_mode": False,
                "stack_cont_capt": False,
                "stack": {"drizzle2x": False},
                # auto_af intentionally absent
            }
        if method == "get_stack_setting":
            return {}
        raise AssertionError(f"Unexpected: {method}")

    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    settings = front_app.get_device_settings(1)

    assert "auto_af" not in settings


def test_settings_post_auto_af_sent(monkeypatch):
    output, calls = _run_settings_post(
        monkeypatch,
        model="Seestar S50",
        fw=2846,
        form_extra={"auto_af": "true"},
    )

    assert output == "Successfully Updated Settings."
    merged = {}
    for action, params in calls:
        if (
            action in ("method_sync", "method_async")
            and params.get("method") == "set_setting"
        ):
            p = params.get("params", {})
            if isinstance(p, dict):
                merged.update(p)

    assert merged.get("auto_af") is True


def test_settings_post_auto_af_absent_not_sent(monkeypatch):
    """Form without auto_af should not error and should not send it."""
    output, calls = _run_settings_post(
        monkeypatch,
        model="Seestar S50",
        fw=2846,
        form_extra={},
    )

    assert output == "Successfully Updated Settings."
    merged = {}
    for action, params in calls:
        if (
            action in ("method_sync", "method_async")
            and params.get("method") == "set_setting"
        ):
            p = params.get("params", {})
            if isinstance(p, dict):
                merged.update(p)

    assert "auto_af" not in merged


# ---------------------------------------------------------------------------
# On-device ASCOM Alpaca server toggle (alpaca_enable) -- new in firmware
# v3.3.1 (build 9.16). This is ZWO's own Alpaca REST server running on the
# device itself, separate from seestar_alp's Alpaca API layer. Feature-detect
# by payload presence, like auto_af above, since we don't have a confirmed
# firmware_ver_int threshold for this firmware family's release.
# ---------------------------------------------------------------------------


def test_get_device_settings_shows_alpaca_enable(monkeypatch):
    monkeypatch.setattr(front_app, "get_client_master", lambda _tid: True)
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2846)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")

    def fake_method_sync(method, telescope_id=1, **kwargs):
        if method == "get_setting":
            return {
                "stack_dither": {"pix": 10, "interval": 2, "enable": True},
                "exp_ms": {"stack_l": 10000, "continuous": 500},
                "auto_3ppa_calib": True,
                "frame_calib": True,
                "focal_pos": 1500,
                "heater_enable": False,
                "auto_power_off": False,
                "stack_lenhance": False,
                "dark_mode": False,
                "stack_cont_capt": False,
                "stack": {"drizzle2x": False},
                "alpaca_enable": True,
            }
        if method == "get_stack_setting":
            return {}
        raise AssertionError(f"Unexpected: {method}")

    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    settings = front_app.get_device_settings(1)

    assert settings["alpaca_enable"] is True


def test_get_device_settings_omits_alpaca_enable_when_absent(monkeypatch):
    """Firmware may not return alpaca_enable; don't show it as None."""
    monkeypatch.setattr(front_app, "get_client_master", lambda _tid: True)
    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2846)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")

    def fake_method_sync(method, telescope_id=1, **kwargs):
        if method == "get_setting":
            return {
                "stack_dither": {"pix": 10, "interval": 2, "enable": True},
                "exp_ms": {"stack_l": 10000, "continuous": 500},
                "auto_3ppa_calib": True,
                "frame_calib": True,
                "focal_pos": 1500,
                "heater_enable": False,
                "auto_power_off": False,
                "stack_lenhance": False,
                "dark_mode": False,
                "stack_cont_capt": False,
                "stack": {"drizzle2x": False},
                # alpaca_enable intentionally absent
            }
        if method == "get_stack_setting":
            return {}
        raise AssertionError(f"Unexpected: {method}")

    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    settings = front_app.get_device_settings(1)

    assert "alpaca_enable" not in settings


def test_settings_post_alpaca_enable_sent(monkeypatch):
    output, calls = _run_settings_post(
        monkeypatch,
        model="Seestar S50",
        fw=2846,
        form_extra={"alpaca_enable": "true"},
    )

    assert output == "Successfully Updated Settings."
    merged = {}
    for action, params in calls:
        if (
            action in ("method_sync", "method_async")
            and params.get("method") == "set_setting"
        ):
            p = params.get("params", {})
            if isinstance(p, dict):
                merged.update(p)

    assert merged.get("alpaca_enable") is True


def test_settings_post_alpaca_enable_absent_not_sent(monkeypatch):
    """Form without alpaca_enable should not error and should not send it."""
    output, calls = _run_settings_post(
        monkeypatch,
        model="Seestar S50",
        fw=2846,
        form_extra={},
    )

    assert output == "Successfully Updated Settings."
    merged = {}
    for action, params in calls:
        if (
            action in ("method_sync", "method_async")
            and params.get("method") == "set_setting"
        ):
            p = params.get("params", {})
            if isinstance(p, dict):
                merged.update(p)

    assert "alpaca_enable" not in merged


# ---------------------------------------------------------------------------
# Stack type – form extraction (do_create_image / do_create_mosaic)
# ---------------------------------------------------------------------------


def _make_image_form(extra=None):
    base = {
        "targetName": "Test Target",
        "ra": "10.5",
        "dec": "-5.0",
        "panelTime": "3600",
        "gain": "80",
        "num_tries": "1",
        "retry_wait_s": "300",
    }
    if extra:
        base.update(extra)
    return base


def _make_mosaic_form(extra=None):
    base = {
        "targetName": "Test Target",
        "ra": "10.5",
        "raPanels": "1",
        "dec": "-5.0",
        "decPanels": "1",
        "panelOverlap": "10",
        "panelSelect": "",
        "panelTime": "3600",
        "gain": "80",
        "num_tries": "1",
        "retry_wait_s": "300",
    }
    if extra:
        base.update(extra)
    return base


def _make_framed_mosaic_form(extra=None):
    base = {
        "targetName": "Test Target",
        "ra": "10.5",
        "dec": "-5.0",
        "mosaicScale": "1.5",
        "mosaicAngle": "45",
        "panelTime": "3600",
        "gain": "80",
        "num_tries": "1",
        "retry_wait_s": "300",
    }
    if extra:
        base.update(extra)
    return base


class _FormReq:
    def __init__(self, data):
        self.media = data


@pytest.mark.parametrize(
    "stack_type_input,expected",
    [
        (None, "DeepSky"),
        ("DeepSky", "DeepSky"),
        ("SolarSystem", "SolarSystem"),
        ("MilkyWay", "MilkyWay"),
        ("invalid_type", "DeepSky"),
        ("", "DeepSky"),
        ("solarsystem", "DeepSky"),  # case-sensitive; wrong case falls back
    ],
)
def test_do_create_image_stack_type_extraction(monkeypatch, stack_type_input, expected):
    captured = {}

    def fake_do_action_device(action, dev_num, params, is_schedule=False):
        captured["params"] = params
        return {"ErrorNumber": 0, "Value": {}}

    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)

    form = _make_image_form(
        {"stackType": stack_type_input} if stack_type_input is not None else {}
    )
    req = _FormReq(form)
    resp = DummyResp()

    values, errors = front_app.do_create_image(req, resp, False, 1)

    assert not errors
    assert values["stack_type"] == expected


@pytest.mark.parametrize(
    "stack_type_input,expected",
    [
        (None, "DeepSky"),
        ("SolarSystem", "SolarSystem"),
        ("MilkyWay", "MilkyWay"),
        ("bogus", "DeepSky"),
    ],
)
def test_do_create_mosaic_stack_type_extraction(
    monkeypatch, stack_type_input, expected
):
    captured = {}

    def fake_do_action_device(action, dev_num, params, is_schedule=False):
        captured["params"] = params
        return {"ErrorNumber": 0, "Value": {}}

    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)

    form = _make_mosaic_form(
        {"stackType": stack_type_input} if stack_type_input is not None else {}
    )
    req = _FormReq(form)
    resp = DummyResp()

    values, errors = front_app.do_create_mosaic(req, resp, False, 1)

    assert not errors
    assert values["stack_type"] == expected


def test_do_create_image_stack_type_included_in_start_mosaic_params(monkeypatch):
    """stack_type must reach the start_mosaic payload sent to the device layer."""
    captured = {}

    def fake_do_action_device(action, dev_num, params, is_schedule=False):
        if action == "start_mosaic":
            captured["start_mosaic_params"] = params
        return {"ErrorNumber": 0, "Value": {}}

    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)

    form = _make_image_form({"stackType": "SolarSystem"})
    req = _FormReq(form)
    resp = DummyResp()

    front_app.do_create_image(req, resp, False, 1)

    assert captured.get("start_mosaic_params", {}).get("stack_type") == "SolarSystem"


def test_do_create_framed_mosaic_builds_expected_params(monkeypatch):
    captured = {}

    def fake_do_action_device(action, dev_num, params, is_schedule=False):
        captured["action"] = action
        captured["params"] = params
        return {"ErrorNumber": 0, "Value": {}}

    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)

    form = _make_framed_mosaic_form()
    req = _FormReq(form)
    resp = DummyResp()

    values, errors = front_app.do_create_framed_mosaic(req, resp, False, 1)

    assert not errors
    assert captured["action"] == "start_framed_mosaic"
    assert values["mosaic_scale"] == 1.5
    assert values["mosaic_angle"] == 45.0
    assert values["target_name"] == "Test Target"
    assert values["panel_time_sec"] == 3600
    assert values["gain"] == 80


def test_do_create_framed_mosaic_rejects_scale_out_of_range(monkeypatch):
    called = {"device": False}

    def fake_do_action_device(action, dev_num, params, is_schedule=False):
        called["device"] = True
        return {"ErrorNumber": 0, "Value": {}}

    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)

    form = _make_framed_mosaic_form({"mosaicScale": "4.5"})
    req = _FormReq(form)
    resp = DummyResp()

    values, errors = front_app.do_create_framed_mosaic(req, resp, False, 1)

    assert "mosaic_scale" in errors
    assert called["device"] is False


def test_do_create_framed_mosaic_rejects_angle_out_of_range(monkeypatch):
    called = {"device": False}

    def fake_do_action_device(action, dev_num, params, is_schedule=False):
        called["device"] = True
        return {"ErrorNumber": 0, "Value": {}}

    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)

    form = _make_framed_mosaic_form({"mosaicAngle": "120"})
    req = _FormReq(form)
    resp = DummyResp()

    values, errors = front_app.do_create_framed_mosaic(req, resp, False, 1)

    assert "mosaic_angle" in errors
    assert called["device"] is False


def test_do_create_framed_mosaic_invalid_ra_does_not_call_device(monkeypatch):
    called = {"device": False}

    def fake_do_action_device(action, dev_num, params, is_schedule=False):
        called["device"] = True
        return {"ErrorNumber": 0, "Value": {}}

    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)

    form = _make_framed_mosaic_form({"ra": "not_valid"})
    req = _FormReq(form)
    resp = DummyResp()

    values, errors = front_app.do_create_framed_mosaic(req, resp, False, 1)

    assert "ra" in errors
    assert called["device"] is False


def test_do_create_framed_mosaic_schedule_append(monkeypatch):
    captured = {}

    def fake_do_action_device(action, dev_num, params, is_schedule=False):
        captured["action"] = action
        captured["params"] = params
        return {"ErrorNumber": 0, "Value": {}}

    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)

    form = _make_framed_mosaic_form({"action": "append"})
    req = _FormReq(form)
    resp = DummyResp()

    front_app.do_create_framed_mosaic(req, resp, True, 1)

    assert captured["action"] == "add_schedule_item"
    assert captured["params"]["action"] == "start_framed_mosaic"
    assert captured["params"]["params"]["mosaic_scale"] == 1.5


def test_framed_mosaic_resource_renders_form(monkeypatch):
    monkeypatch.setattr(
        front_app,
        "get_context",
        lambda telescope_id, req: {
            "online": True,
            "client_master": True,
            "root": "",
            "defgain": 80,
            "telescope": {"device_num": telescope_id},
        },
    )
    monkeypatch.setattr(
        front_app,
        "do_action_device",
        lambda action, dev_num, params, is_schedule=False: {
            "Value": {"state": "stopped"}
        },
    )

    app = falcon.App()
    app.add_route("/{telescope_id:int}/framed_mosaic", front_app.FramedMosaicResource())
    client = testing.TestClient(app)

    resp = client.simulate_get("/1/framed_mosaic")

    assert resp.status_code == 200
    assert "Framed Mosaic" in resp.text
    assert 'id="mosaicScale"' in resp.text
    assert 'id="mosaicAngle"' in resp.text


def test_mosaic_resource_renders_order_and_notation_guidance(monkeypatch):
    """Regression guard for the mosaic clarity cleanup (issues #37/#680):
    the create form must explain panel order, panel-select notation, and
    show a computed total-time readout, without touching Framed Mosaic."""
    monkeypatch.setattr(
        front_app,
        "get_context",
        lambda telescope_id, req: {
            "online": True,
            "client_master": True,
            "root": "",
            "defgain": 80,
            "telescope": {"device_num": telescope_id},
        },
    )
    monkeypatch.setattr(
        front_app,
        "do_action_device",
        lambda action, dev_num, params, is_schedule=False: {
            "Value": {"state": "stopped"}
        },
    )

    app = falcon.App()
    app.add_route("/{telescope_id:int}/mosaic", front_app.MosaicResource())
    client = testing.TestClient(app)

    resp = client.simulate_get("/1/mosaic")

    assert resp.status_code == 200
    assert "Panel Acquisition Time (per panel)" in resp.text
    assert 'id="mosaicTotalTime"' in resp.text
    assert "does not alternate direction row to row" in resp.text
    assert "RA panel number followed by its Dec panel number" in resp.text


def test_mosaic_panel_count_uses_grid_when_no_selection():
    assert front_app.mosaic_panel_count({"ra_num": 3, "dec_num": 2}) == 6


def test_mosaic_panel_count_uses_selected_panels_when_present():
    assert (
        front_app.mosaic_panel_count(
            {"ra_num": 3, "dec_num": 2, "selected_panels": "11;21"}
        )
        == 2
    )


def test_do_create_image_invalid_ra_does_not_propagate_stack_type_to_device(
    monkeypatch,
):
    """Coordinate validation errors should abort before the device call."""
    called = {"device": False}

    def fake_do_action_device(action, dev_num, params, is_schedule=False):
        called["device"] = True
        return {"ErrorNumber": 0, "Value": {}}

    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)

    form = _make_image_form({"ra": "not_valid", "stackType": "SolarSystem"})
    req = _FormReq(form)
    resp = DummyResp()

    values, errors = front_app.do_create_image(req, resp, False, 1)

    assert "ra" in errors
    assert not called["device"]


# ---------------------------------------------------------------------------
# Settings page template – wide cam fields rendered / hidden
# ---------------------------------------------------------------------------


def test_settings_template_renders_wide_cam_fields_for_s30(monkeypatch):
    """Wide cam rows appear in the settings page when model is S30 and experimental."""
    context = _minimal_context("settings")
    context["experimental"] = True
    context["settings"] = {
        "wide_cam": True,
        "wide_4k": False,
        "wide_denoise": True,
        "wide_focal_pos": 1500,
        "focal_pos": 1500,
        "heater_enable": False,
        "auto_power_off": False,
        "stack_lenhance": False,
        "dark_mode": False,
    }
    context["settings_friendly_names"] = {k: k for k in context["settings"]}
    context["settings_helper_text"] = {k: "" for k in context["settings"]}
    context["output"] = None
    context["action"] = "/1/settings"
    context["firmware_ver_int"] = 2775
    context["version"] = "test"

    template = front_app.fetch_template("settings.html")
    html = template.render(**context)

    assert "wide_cam" in html
    assert "wide_4k" in html
    assert "wide_denoise" in html
    assert "wide_focal_pos" in html


def test_settings_template_groups_wide_fields_under_imaging(monkeypatch):
    """wide_* settings should land in the Imaging group, not General."""
    context = _minimal_context("settings")
    context["experimental"] = True
    context["settings"] = {
        "wide_cam": True,
        "wide_4k": False,
    }
    context["settings_friendly_names"] = {
        "wide_cam": "Wide Angle Camera",
        "wide_4k": "Wide 4K",
    }
    context["settings_helper_text"] = {"wide_cam": "", "wide_4k": ""}
    context["output"] = None
    context["action"] = "/1/settings"
    context["firmware_ver_int"] = 2775
    context["version"] = "test"

    template = front_app.fetch_template("settings.html")
    html = template.render(**context)

    imaging_pos = html.find("Imaging")
    general_pos = html.find("General")
    wide_cam_pos = html.find("wide_cam")

    # wide_cam should appear after the Imaging header and before (or without) General
    assert imaging_pos != -1
    assert wide_cam_pos > imaging_pos
    if general_pos != -1:
        assert wide_cam_pos < general_pos or general_pos < imaging_pos


# ---------------------------------------------------------------------------
# LiveWideCamResource – wide cam toggle in live view
# ---------------------------------------------------------------------------


def _live_wide_cam_app():
    app = falcon.App()
    app.add_route("/{telescope_id:int}/live/wide-cam", front_app.LiveWideCamResource())
    return app


def test_live_wide_cam_get_returns_204_for_non_s30(monkeypatch):
    monkeypatch.setattr(front_app.Config, "experimental", True)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")
    client = testing.TestClient(_live_wide_cam_app())
    resp = client.simulate_get("/1/live/wide-cam")
    assert resp.status_code == 204
    assert resp.headers.get("hx-reswap") == "none"


def test_live_wide_cam_get_returns_204_when_experimental_off(monkeypatch):
    monkeypatch.setattr(front_app.Config, "experimental", False)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S30")
    client = testing.TestClient(_live_wide_cam_app())
    resp = client.simulate_get("/1/live/wide-cam")
    assert resp.status_code == 204


def test_live_wide_cam_get_returns_toggle_for_s30(monkeypatch):
    monkeypatch.setattr(front_app.Config, "experimental", True)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S30")
    monkeypatch.setattr(
        front_app,
        "do_action_device",
        lambda *a, **kw: {"Value": {"result": {"wide_cam": False}}},
    )
    client = testing.TestClient(_live_wide_cam_app())
    resp = client.simulate_get("/1/live/wide-cam")
    assert resp.status_code == 200
    assert "wide-cam-toggle" in resp.text
    assert "wide camera" in resp.text.lower()


def test_live_wide_cam_get_shows_checked_when_enabled(monkeypatch):
    monkeypatch.setattr(front_app.Config, "experimental", True)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S30 Pro")
    monkeypatch.setattr(
        front_app,
        "do_action_device",
        lambda *a, **kw: {"Value": {"result": {"wide_cam": True}}},
    )
    client = testing.TestClient(_live_wide_cam_app())
    resp = client.simulate_get("/1/live/wide-cam")
    assert resp.status_code == 200
    # The checkbox attribute "checked" appears as a standalone HTML attribute
    # when enabled; hx-vals always contains "checked.toString()" regardless.
    assert resp.text.count("checked") >= 2


def test_live_wide_cam_post_sets_true(monkeypatch):
    monkeypatch.setattr(front_app.Config, "experimental", True)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S30")
    calls = []
    monkeypatch.setattr(
        front_app,
        "do_action_device",
        lambda action, tid, params, **kw: calls.append(params) or {},
    )
    client = testing.TestClient(_live_wide_cam_app())
    resp = client.simulate_post("/1/live/wide-cam", json={"wide_cam": "true"})
    assert resp.status_code == 200
    assert any(
        p.get("params", {}).get("wide_cam") is True
        for p in calls
        if isinstance(p, dict) and "params" in p
    )
    assert resp.text.count("checked") >= 2  # attribute + hx-vals JS


def test_live_wide_cam_post_sets_false(monkeypatch):
    monkeypatch.setattr(front_app.Config, "experimental", True)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S30")
    calls = []
    monkeypatch.setattr(
        front_app,
        "do_action_device",
        lambda action, tid, params, **kw: calls.append(params) or {},
    )
    client = testing.TestClient(_live_wide_cam_app())
    resp = client.simulate_post("/1/live/wide-cam", json={"wide_cam": "false"})
    assert resp.status_code == 200
    assert any(
        p.get("params", {}).get("wide_cam") is False
        for p in calls
        if isinstance(p, dict) and "params" in p
    )
    assert resp.text.count("checked") == 1  # only the hx-vals JS, not the attribute


def test_live_wide_cam_post_returns_204_when_experimental_off(monkeypatch):
    monkeypatch.setattr(front_app.Config, "experimental", False)
    calls = []
    monkeypatch.setattr(
        front_app,
        "do_action_device",
        lambda *a, **kw: calls.append(a),
    )
    client = testing.TestClient(_live_wide_cam_app())
    resp = client.simulate_post("/1/live/wide-cam", json={"wide_cam": "true"})
    assert resp.status_code == 204
    assert resp.headers.get("hx-reswap") == "none"
    assert calls == []


def test_live_wide_cam_post_returns_204_for_non_s30(monkeypatch):
    monkeypatch.setattr(front_app.Config, "experimental", True)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")
    calls = []
    monkeypatch.setattr(
        front_app,
        "do_action_device",
        lambda *a, **kw: calls.append(a),
    )
    client = testing.TestClient(_live_wide_cam_app())
    resp = client.simulate_post("/1/live/wide-cam", json={"wide_cam": "true"})
    assert resp.status_code == 204
    assert resp.headers.get("hx-reswap") == "none"
    assert calls == []


def test_force_stop_goto_endpoint_returns_json(monkeypatch):
    seen = {}

    def _do_action(action, tid, params):
        seen["action"] = action
        seen["tid"] = tid
        return {"ErrorNumber": 0, "Value": {"ok": True, "stop_slew_result": {}}}

    monkeypatch.setattr(front_app, "do_action_device", _do_action)
    req = DummyHTMXReq(relative_uri="/api/1/force_stop_goto")
    resp = DummyResp()

    front_app.ForceStopGotoResource.on_post(req, resp, telescope_id=1)

    assert seen == {"action": "force_stop_goto", "tid": 1}
    assert resp.status == falcon.HTTP_200
    assert resp.content_type == "application/json"
    body = json.loads(resp.text)
    assert body["Value"]["ok"] is True


def test_force_stop_goto_endpoint_json_when_device_offline(monkeypatch):
    monkeypatch.setattr(front_app, "do_action_device", lambda *_a, **_k: None)
    req = DummyHTMXReq(relative_uri="/api/1/force_stop_goto")
    resp = DummyResp()

    front_app.ForceStopGotoResource.on_post(req, resp, telescope_id=1)

    body = json.loads(resp.text)
    assert body == {"ok": False, "reason": "no response"}


def test_force_stop_goto_endpoint_htmx_fragment(monkeypatch):
    monkeypatch.setattr(
        front_app,
        "do_action_device",
        lambda *_a, **_k: {"ErrorNumber": 0, "Value": {"ok": True}},
    )
    req = DummyHTMXReq(
        relative_uri="/api/1/force_stop_goto", headers={"HX-Request": "true"}
    )
    resp = DummyResp()

    front_app.ForceStopGotoResource.on_post(req, resp, telescope_id=1)

    assert resp.content_type == "text/html"
    assert "Cleared. Mount free." in resp.text


def test_force_stop_goto_endpoint_htmx_fragment_offline(monkeypatch):
    monkeypatch.setattr(front_app, "do_action_device", lambda *_a, **_k: None)
    req = DummyHTMXReq(
        relative_uri="/api/1/force_stop_goto", headers={"HX-Request": "true"}
    )
    resp = DummyResp()

    front_app.ForceStopGotoResource.on_post(req, resp, telescope_id=1)

    assert resp.content_type == "text/html"
    assert "No response from device." in resp.text


def test_goto_target_template_has_htmx_force_stop_button():
    template = front_app.fetch_template("goto_target.html")
    html = template.render(
        telescope={"device_num": 1},
        values={},
        errors={},
        action="/1/goto",
    )
    assert 'id="forceStopGotoBtn"' in html
    assert 'hx-post="/api/1/force_stop_goto"' in html
    assert 'hx-target="#forceStopGotoStatus"' in html
    assert 'id="forceStopGotoStatus"' in html
    # The button must not fall back to hand-rolled fetch() wiring.
    assert "fetch(" not in html


def test_schedule_list_renders_framed_mosaic_item():
    template = front_app.env.get_template("partials/schedule_list.html")
    html = template.render(
        schedule={
            "list": [
                {
                    "schedule_item_id": "fm1",
                    "action": "start_framed_mosaic",
                    "params": {
                        "target_name": "M31",
                        "ra": 0.7,
                        "dec": 41.27,
                        "mosaic_scale": 1.5,
                        "mosaic_angle": 45.0,
                        "panel_time_sec": 3600,
                        "gain": 80,
                        "num_tries": 1,
                        "retry_wait_s": 300,
                    },
                }
            ],
            "is_stacking": False,
        },
        current_item={},
    )

    assert "M31" in html
    # The schedule rows moved to label and value cells (labels render beside the value on phones).
    assert 'data-label="Scale">1.5x<' in html
    assert 'data-label="Angle">45.0&deg;<' in html


def test_schedule_list_shows_total_mosaic_time_and_labeled_current_panel():
    """Regression guard for the mosaic clarity cleanup (issues #37/#680):
    the schedule list must show a computed grand total next to the
    per-panel time, and label the running panel by RA/Dec instead of an
    ambiguous concatenated digit pair."""
    template = front_app.env.get_template("partials/schedule_list.html")
    html = template.render(
        schedule={
            "list": [
                {
                    "schedule_item_id": "x1",
                    "action": "start_mosaic",
                    "params": {
                        "target_name": "M31",
                        "ra": 0.7,
                        "dec": 41.27,
                        "ra_num": 2,
                        "dec_num": 2,
                        "panel_overlap_percent": 10,
                        "panel_time_sec": 3600,
                        "gain": 80,
                        "selected_panels": "",
                        "num_tries": 1,
                        "retry_wait_s": 300,
                    },
                }
            ],
            "is_stacking": True,
        },
        current_item={
            "schedule_item_id": "x1",
            "item_total_time_s": 14400,
            "item_remaining_time_s": 10800,
            "cur_ra_panel_num": 2,
            "cur_dec_panel_num": 1,
        },
    )

    assert "01:00:00 ea." in html
    assert "Total: 04:00:00" in html
    assert "Current Panel: 21" in html
    assert "RA 2 / Dec 1" in html


def _row_column_count(html):
    """Count the cells in a rendered schedule_list.html row, to catch
    column-count drift between action-type branches that share the same
    table header."""
    return len(re.findall(r'class="sch-cell[ "]', html))


@pytest.mark.parametrize("is_current", [True, False])
def test_schedule_list_framed_mosaic_column_count_matches_mosaic(is_current):
    """Regression guard: a framed_mosaic row must have the same column count
    as a start_mosaic row, since both render under schedule_base.html's one
    shared 10-column header. A mismatch silently shifts every column after
    the divergence point (this exact bug shipped once already)."""
    template = front_app.env.get_template("partials/schedule_list.html")
    current_item = {"schedule_item_id": "x1"} if is_current else {}

    mosaic_html = template.render(
        schedule={
            "list": [
                {
                    "schedule_item_id": "x1",
                    "action": "start_mosaic",
                    "params": {
                        "target_name": "M31",
                        "ra": 0.7,
                        "dec": 41.27,
                        "ra_num": 1,
                        "dec_num": 1,
                        "panel_overlap_percent": 10,
                        "panel_time_sec": 3600,
                        "gain": 80,
                        "selected_panels": "",
                        "num_tries": 1,
                        "retry_wait_s": 300,
                    },
                }
            ],
            "is_stacking": False,
        },
        current_item=current_item,
    )
    framed_html = template.render(
        schedule={
            "list": [
                {
                    "schedule_item_id": "x1",
                    "action": "start_framed_mosaic",
                    "params": {
                        "target_name": "M31",
                        "ra": 0.7,
                        "dec": 41.27,
                        "mosaic_scale": 1.5,
                        "mosaic_angle": 45.0,
                        "panel_time_sec": 3600,
                        "gain": 80,
                        "num_tries": 1,
                        "retry_wait_s": 300,
                    },
                }
            ],
            "is_stacking": False,
        },
        current_item=current_item,
    )

    assert _row_column_count(framed_html) == _row_column_count(mosaic_html)


@pytest.mark.parametrize(
    "model,wide,key",
    [
        ("Seestar S50", False, "S50"),
        ("Seestar S50 Pro", True, "S50 Pro"),
        ("S50Pro", True, "S50 Pro"),
        ("S50P", True, "S50 Pro"),
        ("Seestar S50P", True, "S50 Pro"),
        ("Seestar S30P", True, "S30 Pro"),
        ("Seestar S50N", False, "S50"),
        ("Seestar S30", True, "S30"),
        ("Seestar S30 Pro", True, "S30 Pro"),
        ("Seestar S30 Plus", True, "S30"),
        (None, False, None),
        (0, False, None),
    ],
)
def test_model_helpers_wide_camera_and_planner_key(model, wide, key):
    assert front_app.has_wide_camera(model) is wide
    assert front_app.planner_model_key(model) == key


def test_astro_mosaic_template_offers_s50_pro_and_preselects_model():
    from jinja2 import Environment, FileSystemLoader

    env = Environment(loader=FileSystemLoader("front/templates"))
    html = env.get_template("partials/astro_mosaic.html").render(
        planner_model="S50 Pro",
        utc_offset=0,
        config_lat=0,
        config_long=0,
        telescope={"device_num": 1},
        root="",
    )
    assert '<option value="S50 Pro" selected>' in html
    assert "Wide" not in html.split('id="seestar"')[1].split("</select>")[0]


def _render_astro_mosaic(**context):
    from jinja2 import Environment, FileSystemLoader

    env = Environment(loader=FileSystemLoader("front/templates"))
    base = {"planner_model": "S50", "telescope": {"device_num": 1}, "root": ""}
    base.update(context)
    return env.get_template("partials/astro_mosaic.html").render(**base)


def test_astro_mosaic_template_uses_configured_location():
    html = _render_astro_mosaic(utc_offset=1.0, config_lat=44.06, config_long=0.65)
    assert "location_lat: 44.06," in html
    assert "location_lng: 0.65," in html
    assert "32.92" not in html
    assert "-96.72" not in html
    # The chart's time zone is the site's, from the server, not a fixed UTC-5
    # nor the browser's.
    assert "timezoneOffset: 1.0," in html
    assert "getTimezoneOffset" not in html
    assert 'id="astro-mosaic-location-unset"' not in html


def test_astro_mosaic_template_handles_half_hour_site_offset():
    html = _render_astro_mosaic(utc_offset=5.5, config_lat=19.08, config_long=72.88)
    assert "timezoneOffset: 5.5," in html


def test_astro_mosaic_template_without_location_stays_valid_js():
    # Rendered without the planner's variables, the parameters must still be
    # JavaScript literals, not "location_lat: ," which breaks the card script.
    html = _render_astro_mosaic()
    assert "location_lat: 0," in html
    assert "location_lng: 0," in html
    assert "timezoneOffset: 0," in html


def test_astro_mosaic_template_warns_when_location_unset():
    html = _render_astro_mosaic(utc_offset=0, config_lat=0.0, config_long=0.0)
    assert 'id="astro-mosaic-location-unset"' in html


def test_astro_mosaic_template_versions_the_engine_script():
    # A cached engine of an older release must not be run with this template.
    html = _render_astro_mosaic(version="v3.3.1+17")
    assert 'src="/public/AstroMosaicEngine.js?v=v3.3.1%2B17"' in html


def test_site_utc_offset_follows_configured_timezone(monkeypatch):
    from datetime import datetime

    import pytz

    monkeypatch.setattr(Config, "init_timezone", "Europe/Paris", raising=False)
    winter = datetime(2026, 1, 15, 12, tzinfo=pytz.utc)
    summer = datetime(2026, 7, 15, 12, tzinfo=pytz.utc)
    assert front_app.site_utc_offset_hours(winter) == 1.0
    assert front_app.site_utc_offset_hours(summer) == 2.0

    monkeypatch.setattr(Config, "init_timezone", "Asia/Kolkata", raising=False)
    assert front_app.site_utc_offset_hours(winter) == 5.5


def test_site_utc_offset_falls_back_to_server_zone(monkeypatch):
    from datetime import datetime

    import pytz

    monkeypatch.setattr(
        front_app.tzlocal, "get_localzone", lambda: pytz.timezone("America/Chicago")
    )
    winter = datetime(2026, 1, 15, 12, tzinfo=pytz.utc)
    monkeypatch.setattr(Config, "init_timezone", "", raising=False)
    assert front_app.site_utc_offset_hours(winter) == -6.0
    # An unknown name is ignored rather than breaking the planning page.
    monkeypatch.setattr(Config, "init_timezone", "Mars/Olympus_Mons", raising=False)
    assert front_app.site_utc_offset_hours(winter) == -6.0


def _render_partial(name, **context):
    from jinja2 import Environment, FileSystemLoader

    env = Environment(loader=FileSystemLoader("front/templates"))
    base = {
        "planner_model": "S50",
        "utc_offset": 0,
        "config_lat": 44.06,
        "config_long": 0.65,
        "telescope": {"device_num": 1},
        "root": "",
    }
    return env.get_template(name).render(**{**base, **context})


def test_astro_mosaic_template_flat_horizon_without_profile():
    html = _render_partial("partials/astro_mosaic.html", horizon_limits=None)
    assert "horizonHard: [30]," in html


def test_astro_mosaic_template_uses_horizon_profile():
    limits = [12.5] * 71 + [40]
    html = _render_partial("partials/astro_mosaic.html", horizon_limits=limits)
    line = re.search(r"horizonHard: (\[[^\]]*\]),", html)
    assert json.loads(line.group(1)) == limits


def test_horizon_card_draws_the_profile():
    curve = [(azimuth, 10) for azimuth in range(361)]
    html = _render_partial(
        "partials/horizon.html",
        horizon_curve=curve,
        horizon_point_count=4,
        horizon_file="/etc/seestar/site.hrz",
        horizon_error=None,
    )
    assert 'id="horizon-profile"' in html
    assert "0,80 1,80" in html  # altitude 10 drawn 80 units down a 0-90 scale
    assert "/etc/seestar/site.hrz" in html
    assert "4 points" in html


def test_horizon_card_reports_an_unusable_file():
    html = _render_partial(
        "partials/horizon.html",
        horizon_curve=None,
        horizon_error="site.hrz, line 2: expected 'azimuth altitude'",
    )
    assert "Horizon file not used" in html
    assert "line 2" in html
    assert 'id="horizon-profile"' not in html


def test_horizon_card_explains_how_to_set_a_profile():
    html = _render_partial("partials/horizon.html", horizon_curve=None)
    assert "No horizon profile" in html
    assert "Horizon file" in html


def test_cached_context_is_not_rewritten_by_a_request_prefix(monkeypatch):
    # Isolate from a local config.toml [webui_settings] root_path.
    monkeypatch.setattr(Config, "root_path", "")
    # get_context() returns one cached dict per telescope for ~1s, shared by
    # every request. Each request must get its own prefix applied to a copy,
    # so a prefix from one proxy never leaks into another request's HTML.
    cached = {"root": "/1", "action": "/1/live", "imager_root": "/1/imaging"}
    snapshot = dict(cached)
    behind_a = DummyHTMXReq(headers={"X-Forwarded-Prefix": "/a"})
    behind_b = DummyHTMXReq(headers={"X-Forwarded-Prefix": "/b"})
    plain = DummyHTMXReq()

    out_a = front_app._template_context(behind_a, cached)
    out_b = front_app._template_context(behind_b, cached)
    out_plain = front_app._template_context(plain, cached)

    assert cached == snapshot
    assert out_a["root"] == "/a/1" and out_a["action"] == "/a/1/live"
    assert out_b["root"] == "/b/1" and out_b["action"] == "/b/1/live"
    assert out_plain["root"] == "/1" and out_plain["action"] == "/1/live"
    assert out_a["root_path"] == "/a" and out_plain["root_path"] == ""


# --- System pages on the shell ---


def _render_page(template_name, **extra):
    context = _minimal_context(template_name.split(".")[0])
    context.update(root_path="", version="test", webui_theme="dark", action="/1/page")
    context.update(extra)
    return front_app.fetch_template(template_name).render(**context)


@pytest.mark.parametrize(
    "template_name, extra",
    [
        ("config.html", {"config": Config}),
        ("guestmode.html", {"state": {"guest_mode": False}}),
        ("support.html", {}),
        ("system.html", {"threads": [], "now": "now", "output": "", "stats": {"Battery %": 90}}),
        ("system.html", {"threads": [], "now": "now", "output": "", "stats_lazy": True}),
        ("system.html", {"threads": [], "now": "now", "online": False}),
        ("platform_rpi.html", {"platform": "raspberry_pi", "display": None, "now": "now"}),
    ],
)
def test_system_pages_render_on_the_shell(template_name, extra):
    html = _render_page(template_name, **extra)
    assert 'class="ssc-page s-page"' in html
    assert "bootstrap" not in html
    # The federation option stays in the device menu on every page.
    assert "Seestar Federation" in html
    for legacy in ("panel-card", "page-hero", 'class="btn', "form-control", "text-bg-"):
        assert legacy not in html, legacy


def test_config_shows_help_and_keeps_field_names():
    html = Config.render_config_html()
    assert 'class="ssc-field__help"' in html
    assert 'name="ss_name"' in html
    assert 'name="uitheme"' in html
    assert 'type="checkbox" role="switch"' in html
    assert 'onclick="addSeestar()"' in html
    assert "col-sm-4" not in html


def test_config_escapes_values_in_attributes():
    html = Config.render_text("field", "Field:", 'a"b<c')
    assert 'value="a&quot;b&lt;c"' in html
    assert ">Field<" in html


def test_commands_page_keeps_every_form_contract():
    html = _render_page("system.html", output="done", threads=[])
    assert 'id="outputAlert"' in html and "done" in html
    assert 'value="adjust_mag_declination"' in html
    assert 'name="fudge_angle"' in html
    # Flat frames need the sheet, and it can't depend on Bootstrap.
    assert 'id="flatFrameModal"' in html and "bootstrap.Modal" not in html
    assert html.count('name="command"') == 9
    # Every form posts to the command route and lands back on the commands.
    assert html.count('action="/1/page#commands"') == 9
    assert 'id="commands"' in html


def test_commands_page_hides_empty_output():
    html = _render_page("system.html", output={}, threads=[])
    assert 'id="outputAlert"' not in html
    # The panel keeps its place, so the forms don't move when a reply arrives.
    assert 'class="sd-console__out" data-empty' in html


def test_command_output_is_readable_and_escaped():
    reply = {"method": "get_focuser_position", "result": 1172, "note": "<b>"}
    text = front_app.format_command_output(reply)
    assert text.splitlines()[0] == "{" and '  "result": 1172,' in text
    html = _render_page("system.html", output=reply, output_text=text, threads=[])
    panel = html[html.index('id="outputAlert"'):]
    panel = panel[: panel.index("</pre>")]
    assert "&#34;result&#34;: 1172" in panel
    assert "<b>" not in panel and "&lt;b&gt;" in panel
    assert front_app.format_command_output("Adjust Mag Dec not selected.") == "Adjust Mag Dec not selected."
    assert front_app.format_command_output(None) == ""
    assert "object" in front_app.format_command_output({"value": object()})


def test_commands_event_status_first_fill_asks_for_content():
    html = _render_page("system.html", output="", threads=[])
    assert "eventstatus?action=command&amp;fresh=1" in html
    assert "document.getElementById('eventStatusDiv').open" in html
    region = html[html.index('id="eventStatusContent"'):]
    region = region[: region.index(">")]
    assert 'hx-trigger="every 1s [!document.hidden' in region
    assert 'hx-sync="this:drop"' in region and 'hx-swap="innerHTML"' in region


def test_offline_status_page_shows_no_commands_and_keeps_the_services():
    html = _render_page("system.html", online=False, stats={}, threads=[])
    assert "You are currently in offline mode" in html
    assert 'name="command"' not in html and 'id="eventStatusDiv"' not in html
    assert 'id="system-services"' in html
    assert "Offline" in html


def _event_status(monkeypatch, results, params):
    monkeypatch.setattr(
        front_app,
        "get_context",
        lambda _tid, _req: _minimal_context("eventstatus", online=True),
    )
    monkeypatch.setattr(
        front_app,
        "do_action_device",
        lambda *_a, **_k: {"Value": {"result": results}},
    )
    resp = DummyResp()
    req = DummyHTMXReq(relative_uri="/1/eventstatus", params=params)
    front_app.EventStatus.on_get(req, resp, telescope_id=1)
    return resp


def test_event_rows_for_commands_say_state_in_words(monkeypatch):
    front_app.EventStatus._last_render_by_key.clear()
    results = {
        "WheelMove": {"Event": "WheelMove", "state": "complete", "position": 0},
        "DarkLibrary": {"Event": "DarkLibrary", "state": "fail", "error": "busy"},
    }
    html = _event_status(monkeypatch, results, {"action": "command"}).text
    assert "Filter wheel" in html and "Filter Dark" in html
    assert 'data-tone="danger"' in html and "Error: busy" in html
    assert "text-bg-" not in html


@pytest.mark.parametrize("action", ["goto", "image", "mosaic", "framed_mosaic"])
def test_older_pages_get_the_same_event_rows(monkeypatch, action):
    front_app.EventStatus._last_render_by_key.clear()
    results = {"WheelMove": {"Event": "WheelMove", "state": "complete"}}
    html = _event_status(monkeypatch, results, {"action": action}).text
    assert "Filter wheel" in html
    assert "text-bg-" not in html and 'class="card' not in html


def test_stack_row_keeps_the_counts_the_system_suite_reads(monkeypatch):
    front_app.EventStatus._last_render_by_key.clear()
    results = {"Stack": {"Event": "Stack", "state": "working", "stacked_frame": 3, "dropped_frame": 1}}
    html = _event_status(monkeypatch, results, {"action": "image"}).text
    assert "Stacked: 3" in html and "Dropped: 1" in html and "Fail rate: 25.0%" in html


@pytest.mark.parametrize("name", ["goto", "image", "mosaic", "framed_mosaic", "startup"])
def test_older_pages_fill_event_status_after_a_reload(name):
    source = (Path(front_app.__file__).parent / "templates" / f"{name}.html").read_text()
    assert "&amp;fresh=1" in source
    assert 'hx-target="#eventStatusContent"' in source
    assert "load, every 1s" not in source


def test_base_html_loads_the_event_row_styles():
    source = (Path(front_app.__file__).parent / "templates/base.html").read_text()
    assert "/public/ssc/rows.css" in source


def test_every_command_option_has_a_handler():
    root = Path(front_app.__file__).parent
    source = (root / "app.py").read_text()
    start = source.index("def do_command(")
    body = source[start : source.index("\ndef ", start + 10)]
    handled = set()
    for case in re.findall(r"^\s*case\s+(.+):\s*$", body, flags=re.M):
        handled |= set(re.findall(r'"([^"]+)"', case))
    options = re.findall(r'<option value="([^"]+)"', (root / "templates/do_command.html").read_text())
    assert options
    assert [o for o in options if o not in handled] == []


def test_event_status_fresh_returns_content_when_unchanged(monkeypatch):
    front_app.EventStatus._last_render_by_key.clear()
    results = {"WheelMove": {"Event": "WheelMove", "state": "complete"}}
    _event_status(monkeypatch, results, {"action": "command"})
    unchanged = _event_status(monkeypatch, results, {"action": "command"})
    assert unchanged.status == falcon.HTTP_204
    fresh = _event_status(monkeypatch, results, {"action": "command", "fresh": "1"})
    assert "Filter wheel" in fresh.text


def _stats_fragment(stats, online=True, **extra):
    context = _minimal_context("stats-content", online=online)
    context.update(extra)
    return front_app.fetch_template("partials/stats_content.html").render(stats=stats, **context)


def _card(html, key):
    start = html.index(f'<article class="sd-card" data-metric="{key}"')
    return html[start : html.index("</article>", start)]


def test_stats_cards_keep_bars_and_drop_the_storage_one():
    html = _stats_fragment(
        {
            "Free Storage": "120.0 GB",
            "Battery %": 80,
            "Wi-Fi Signal": "Unavailable in AP mode.",
            "Temperature Sensor": 32.939999,
            "Heater?": False,
            "Balance Sensor (angle)": 1.5,
        }
    )
    assert 'aria-valuenow="80"' in _card(html, "Battery %")
    assert 'role="progressbar"' not in _card(html, "Free Storage")
    assert "120.0" in _card(html, "Free Storage") and "GB" in _card(html, "Free Storage")
    # Temperature gets a bar on a fixed 0 to 80 scale, and one decimal.
    temperature = _card(html, "Temperature Sensor")
    assert "32.9" in temperature and "32.939999" not in html
    assert 'aria-valuenow="41"' in temperature
    # A reading that is a sentence stays a sentence, with no gauge made up for it.
    wifi = _card(html, "Wi-Fi Signal")
    assert "Unavailable in AP mode." in wifi and "sd-signal" not in wifi
    assert 'role="progressbar"' not in wifi
    assert ">Off<" in _card(html, "Heater?")
    assert 'data-open-sheet="bubbleLevelSheet"' in _card(html, "Balance Sensor (angle)")


def test_every_stats_card_has_an_icon_and_a_name():
    html = _stats_fragment(
        {
            "Temperature Sensor": 38.6,
            "Battery %": 86,
            "Wi-Fi Signal": "-58 dBm",
            "Free Storage": "41.2 GB",
            "Balance Sensor (angle)": 0.42,
            "Compass Sensor (direction)": 127.4,
            "Focal Position": 1172,
            "Heater?": True,
            "Auto Power Off": False,
        }
    )
    icons = {
        "Temperature Sensor": "thermometer",
        "Battery %": "battery-full",
        "Wi-Fi Signal": "wifi-high",
        "Free Storage": "hard-drive",
        "Compass Sensor (direction)": "compass",
        "Focal Position": "crosshair",
        "Heater?": "drop-fill",
        "Auto Power Off": "power",
    }
    for key, icon in icons.items():
        card = _card(html, key)
        assert f'<use href="#{icon}"/>' in card, key
        assert 'class="sd-card__label"' in card, key
    # The level has no Phosphor glyph, so ui.html draws one.
    assert "<rect" in _card(html, "Balance Sensor (angle)")
    assert html.count('data-tier="primary"') == 1 and html.count('data-tier="secondary"') == 1
    assert html.index('data-metric="Free Storage"') < html.index('data-tier="secondary"')


def test_battery_card_says_charging_and_low_in_words():
    charging = _card(
        _stats_fragment({"Battery %": 9, "Charge Status": "charging", "Battery Temp": 27}),
        "Battery %",
    )
    assert "#battery-charging" in charging and "data-tone" not in charging
    assert ">Charging<" in charging and ">27 °C<" in charging
    low = _card(_stats_fragment({"Battery %": 17, "Charge Status": "discharging"}), "Battery %")
    assert 'data-tone="attention"' in low and ">Low<" in low and ">Discharging<" in low
    empty = _card(_stats_fragment({"Battery %": 6}), "Battery %")
    assert 'data-tone="danger"' in empty and "#battery-warning" in empty and ">Low<" in empty
    # Charge state and battery temperature live on the card, not again under Details.
    html = _stats_fragment({"Battery %": 50, "Charge Status": "full", "Battery Temp": 25})
    assert 'class="sd-fact"' not in html


def test_wifi_card_shows_strength_in_steps_and_a_word():
    for reading, level, word in (
        ("-50 dBm", 4, "Excellent"),
        ("-62 dBm", 3, "Good"),
        ("-72 dBm", 2, "Fair"),
        ("-88 dBm", 1, "Weak"),
    ):
        card = _card(_stats_fragment({"Wi-Fi Signal": reading}), "Wi-Fi Signal")
        assert f'data-level="{level}"' in card, reading
        assert f">{word}<" in card, reading
    # The bar keeps the scale it always had: -90 dBm empty, -50 dBm full.
    assert 'aria-valuenow="70"' in _card(_stats_fragment({"Wi-Fi Signal": "-62 dBm"}), "Wi-Fi Signal")
    unreadable = _card(_stats_fragment({"Wi-Fi Signal": "N/A dBm"}), "Wi-Fi Signal")
    assert "N/A dBm" in unreadable and 'role="progressbar"' not in unreadable


def test_compass_card_turns_a_needle_and_names_the_heading():
    for heading, degrees, word in ((127.4, 127, "SE"), (351.0, 351, "N"), (359.7, 0, "N"), (90, 90, "E")):
        card = _card(_stats_fragment({"Compass Sensor (direction)": heading}), "Compass Sensor (direction)")
        assert f'style="--deg: {degrees}deg"' in card, heading
        assert f"Heading {word}" in card, heading


def test_stats_keys_without_a_card_are_still_shown():
    # Firmware varies: a key this page has never heard of must not vanish.
    html = _stats_fragment(
        {
            "Battery %": 80,
            "Dew Sensor <new>": 4.5,
            "Master client": True,
            "Client list": "master:10.0.0.2<br>10.0.0.3",
            "Temperature Sensor": "n/a",
            "Heater?": "auto",
            "Empty one": "",
            "Missing one": None,
        }
    )
    details = html[html.index('class="sd-facts"'):]
    assert "Dew Sensor &lt;new&gt;" in details and "4.5" in details
    assert "Master client" in details and ">Yes<" in details
    assert "master:10.0.0.2, 10.0.0.3" in details and "<br>" not in details
    # A known key with a value its card can't draw falls back to a plain cell.
    assert 'data-metric="Temperature Sensor"><dt>' in details and "n/a" in details
    assert 'data-metric="Heater?"><dt>' in details and "auto" in details
    assert "Empty one" not in html and "Missing one" not in html


def test_stats_that_could_not_be_read_say_so():
    html = _stats_fragment({"Info": "Unable to get stats."})
    assert "Unable to get stats." in html and 'class="ssc-notice"' in html
    assert "sd-grid" not in html


def test_device_strip_names_the_scope_and_what_it_is_doing():
    stats = {
        "Firmware Version": "6.45",
        "Mount Mode": "Equatorial",
        "Scheduler Status": "working",
        "View State": "working",
        "View Mode": "star",
        "View Stage": "Stack",
        "Target Name": "NGC <6992>",
        "Successful Frames": 30,
        "Failed Frames": 10,
    }
    html = _stats_fragment(stats)
    strip = html[html.index('class="sd-hero"') : html.index("</section>")]
    assert "Seestar Alpha" in strip and "192.168.11.124" in strip and "Firmware 6.45" in strip
    assert "Online" in strip and "Equatorial" in strip
    assert "NGC &lt;6992&gt;" in strip and "Star" in strip and "Stack" in strip
    assert "<strong>30</strong> stacked" in strip and "<strong>10</strong> dropped" in strip
    assert "75% kept" in strip and 'aria-valuenow="75"' in strip
    # Said once: nothing from the strip is repeated under Details.
    assert 'class="sd-fact"' not in html

    idle = _stats_fragment({**stats, "View State": "Idle", "Target Name": "Old target"})
    assert "Idle" in idle and "Old target" not in idle and 'class="sd-now"' not in idle


def test_stats_fragment_keeps_the_offline_and_federation_notices():
    offline = _stats_fragment({"Battery %": 80}, online=False)
    assert "You are currently in offline mode" in offline
    assert "Offline" in offline and "sd-card" not in offline
    federation = _stats_fragment({})
    assert "You have the Seestar Federation Device selected." in federation
    assert "sd-card" not in federation
    # Rendered with no telescope at all, it still says where things stand.
    bare = front_app.fetch_template("partials/stats_content.html").render(online=True, stats={"View State": "Idle"})
    assert "View State" in bare and "Idle" in bare


def test_status_placeholder_is_static_and_fetches_fresh_stats():
    html = _render_page("system.html", stats_lazy=True, threads=[], output="")
    region = html[html.index('id="stats-content"'):]
    opening = region[: region.index(">")]
    assert "data-keep-on-empty" in opening and "no-htmx-fx" in opening
    assert 'hx-get="/1/stats-content"' in opening
    assert 'hx-trigger="every 15s [!document.hidden]"' in opening
    assert 'hx-sync="this:drop"' in opening and 'hx-swap="innerHTML"' in opening
    skeleton = region[region.index("data-skeleton"):]
    skeleton = skeleton[: skeleton.index(">")]
    assert 'hx-get="/1/stats-content?fresh=1"' in skeleton and 'hx-trigger="load"' in skeleton
    assert 'hx-target="#stats-content"' in skeleton
    # shell.js looks for these to say "still waiting" and to offer a retry.
    assert "data-skeleton-text" in html and 'class="ssc-skeleton__label"' in html


def test_polled_system_regions_survive_an_empty_reply():
    for template_name, extra in (
        ("system.html", {"stats": {}, "threads": []}),
        ("guestmode.html", {"state": {"guest_mode": False}}),
    ):
        assert "data-keep-on-empty" in _render_page(template_name, **extra)
    shell_js = (Path(front_app.__file__).parent / "public/ssc/shell.js").read_text()
    assert "data-keep-on-empty" in shell_js


def test_bubble_level_sits_outside_the_polled_stats_region():
    html = _render_page(
        "system.html", stats={"Balance Sensor (angle)": 1.5}, stats_lazy=False, threads=[]
    )
    assert html.index('id="stats-content"') < html.index('id="bubbleLevelSheet"')
    assert html.index('id="system-services"') < html.index('id="bubbleLevelSheet"')
    fragment = _stats_fragment({"Balance Sensor (angle)": 1.5})
    assert 'id="bubbleLevelSheet"' not in fragment
    assert 'data-open-sheet="bubbleLevelSheet"' in fragment


def _threads():
    return [
        {"name": "ALPHeartbeatMessageThread.Alpha", "label": "Scope heartbeat", "scope": "Alpha",
         "running": True, "last_run": "2026-11-13 22:41:07.123456"},
        {"name": "SchedulerThread.Alpha", "label": "Scheduler", "scope": "Alpha",
         "running": "n/a", "last_run": "n/a"},
        {"name": "Imaging<Stream>Thread.Alpha", "label": "", "scope": "Alpha",
         "running": False, "last_run": "n/a"},
    ]


def test_services_card_says_each_threads_state_in_words():
    html = front_app.fetch_template("partials/system_services.html").render(threads=_threads())
    assert "Background services" in html
    assert "1 of 3 running" in html and "1 stopped" in html
    assert "Scope heartbeat" in html and "last loop 22:41:07" in html and "123456" not in html
    for state, word in (("running", "Running"), ("idle", "Not started"), ("stopped", "Stopped")):
        row = html[html.index(f'data-state="{state}"'):]
        assert word in row[: row.index("</div>")], state
    # A thread with no friendly name keeps its own, escaped.
    assert "Imaging&lt;Stream&gt;Thread.Alpha" in html and "<Stream>" not in html
    empty = front_app.fetch_template("partials/system_services.html").render(threads=[])
    assert "no threads to show" in empty


def test_services_region_polls_without_blanking():
    html = _render_page("system.html", threads=_threads(), output="")
    region = html[html.index('id="system-services"'):]
    opening = region[: region.index(">")]
    assert 'hx-get="/1/system-services"' in opening
    assert 'hx-trigger="every 15s [!document.hidden]"' in opening
    assert 'hx-sync="this:drop"' in opening and "data-keep-on-empty" in opening
    # Sent with the page, so there is nothing to wait for.
    assert "Scope heartbeat" in region


class _Thread:
    def __init__(self, name, alive):
        self.name = name
        self._alive = alive
        self.last_run = "2026-11-13 22:41:07.5"

    def is_alive(self):
        return self._alive


def _fake_scope(monkeypatch):
    device = type("Device", (), {})()
    device.get_msg_thread = _Thread("ALPReceiveMessageThread.Alpha", True)
    device.heartbeat_msg_thread = _Thread("ALPHeartbeatMessageThread.Alpha", False)
    device.scheduler_thread = None
    device.mosaic_thread = None
    imager = type("Imager", (), {})()
    imager.heartbeat_msg_thread = _Thread("ImagingHeartbeatMessageThread.Alpha", True)
    imager.get_stream_thread = None
    imager.get_image_thread = _Thread("SomethingNew.Alpha", True)
    monkeypatch.setattr(
        front_app,
        "get_telescopes",
        lambda: [{"device_num": 1, "name": "Alpha"}, {"device_num": 2, "name": "Beta"}],
    )
    # Scope 2 is in the config but was never started here.
    monkeypatch.setattr(front_app.telescope, "seestar_dev", {1: device})
    monkeypatch.setattr(front_app.telescope, "seestar_imager", {1: imager})


def test_thread_status_names_threads_and_skips_a_scope_that_is_not_running(monkeypatch):
    _fake_scope(monkeypatch)
    threads = front_app.get_thread_status()
    assert [t["name"].split(".")[1] for t in threads] == ["Alpha"] * 7
    by_name = {t["name"]: t for t in threads}
    assert by_name["ALPReceiveMessageThread.Alpha"]["label"] == "Scope messages"
    assert by_name["ALPReceiveMessageThread.Alpha"]["running"] is True
    assert by_name["ALPHeartbeatMessageThread.Alpha"]["running"] is False
    assert by_name["SchedulerThread.Alpha"]["running"] == "n/a"
    assert by_name["SchedulerThread.Alpha"]["last_run"] == "n/a"
    assert by_name["SomethingNew.Alpha"]["label"] == "SomethingNew"


def test_services_endpoint_answers_204_only_to_the_viewer_who_has_the_content(monkeypatch):
    front_app.SystemServicesResource._last_render_by_key.clear()
    _fake_scope(monkeypatch)
    monkeypatch.setattr(
        front_app, "get_context", lambda _tid, _req: _minimal_context("system-services")
    )

    def poll(agent):
        resp = DummyResp()
        req = DummyHTMXReq(relative_uri="/1/system-services", headers={"User-Agent": agent})
        front_app.SystemServicesResource.on_get(req, resp, 1)
        return resp

    first = poll("phone")
    assert first.status == falcon.HTTP_200 and "Scope messages" in first.text
    assert poll("phone").status == falcon.HTTP_204
    # Another viewer has not seen it, so their poll is not turned into "unchanged".
    assert poll("laptop").status == falcon.HTTP_200


@pytest.mark.parametrize(
    "resource, uri",
    [
        (front_app.SystemResource(), "/1/system"),
        (front_app.StatsResource(), "/1/stats"),
        (front_app.CommandResource(), "/1/command"),
    ],
)
def test_old_and_new_addresses_all_open_the_status_page(monkeypatch, resource, uri):
    monkeypatch.setattr(front_app, "get_device_state", _fail_if_called("get_device_state"))
    monkeypatch.setattr(front_app, "do_action_device", _fail_if_called("do_action_device"))
    _fake_scope(monkeypatch)
    path = uri.rsplit("/", 1)[1]
    monkeypatch.setattr(front_app, "get_context", lambda _tid, _req: _minimal_context(path))
    resp = DummyResp()

    resource.on_get(DummyHTMXReq(relative_uri=uri), resp, 1)

    html = resp.text
    assert "<title>Status - SSC</title>" in html
    assert 'data-layout="dashboard"' in html
    for part in ('id="stats-content"', 'id="eventStatusDiv"', 'id="system-services"', 'id="commands"'):
        assert part in html, part
    assert 'action="/1/command#commands"' in html
    assert "Scope messages" in html
    # The sub-navigation marks Status whichever address was used, and the scope menu keeps it.
    assert re.findall(r'class="ssc-subnav__item" href="([^"]*)" aria-current="page"', html) == ["/1/system"]
    assert f'href="/0/{path}"' in html


def test_command_post_renders_the_reply_on_the_status_page(monkeypatch):
    monkeypatch.setattr(front_app, "do_command", lambda _req, _resp, _tid: {"result": 1172})
    _fake_scope(monkeypatch)
    monkeypatch.setattr(front_app, "get_context", lambda _tid, _req: _minimal_context("command"))
    resp = DummyResp()

    front_app.CommandResource().on_post(DummyHTMXReq(relative_uri="/1/command"), resp, 1)

    assert 'id="outputAlert"' in resp.text and "&#34;result&#34;: 1172" in resp.text
    assert 'id="stats-content"' in resp.text


def test_offline_commands_post_to_the_federation_as_before(monkeypatch):
    _fake_scope(monkeypatch)
    monkeypatch.setattr(
        front_app, "get_context", lambda _tid, _req: _minimal_context("command", online=False)
    )
    # action is in the context even though an offline page shows no forms.
    captured = {}
    real = front_app.render_template

    def spy(req, resp, name, **context):
        captured.update(context)
        return real(req, resp, name, **context)

    monkeypatch.setattr(front_app, "render_template", spy)
    front_app.CommandResource().on_get(DummyHTMXReq(relative_uri="/1/command"), DummyResp(), 1)
    assert captured["action"] == "/0/command"


def test_dashboard_styles_are_loaded_and_meet_the_theme_and_motion_rules():
    public = Path(front_app.__file__).parent / "public/ssc"
    assert '@import url("dashboard.css") layer(pages);' in (public / "ssc.css").read_text()
    css = (public / "dashboard.css").read_text()
    # Colour only through tokens, so Day, Night and Red all hold (test_design_rules checks values).
    assert "var(--ssc-surface)" in css and "var(--ssc-orange)" in css
    # Polled readings never move: no transitions or animations to switch off for reduced motion.
    assert "transition" not in css and "animation" not in css and "@keyframes" not in css
    # Phone first, then the wider grids.
    assert "repeat(2, minmax(0, 1fr))" in css
    assert "@media (min-width: 768px)" in css and "@media (min-width: 1200px)" in css


@pytest.mark.parametrize(
    "camera_input,expected",
    [(None, None), ("main", None), ("wide", "wide"), ("both", "both"), ("bogus", None)],
)
def test_do_create_image_passes_the_camera(monkeypatch, camera_input, expected):
    captured = {}

    def fake_do_action_device(action, dev_num, params, is_schedule=False):
        captured["params"] = params
        return {"ErrorNumber": 0, "Value": {}}

    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)
    form = _make_image_form({"camera": camera_input} if camera_input else {})
    values, errors = front_app.do_create_image(_FormReq(form), DummyResp(), False, 1)

    assert not errors
    assert captured["params"].get("camera") == expected


def test_device_state_helpers_request_only_needed_sections(monkeypatch):
    # A full get_device_state takes the scope ~1 s; the settings page calls
    # these helpers three times, so they must ask for just their sections.
    calls = []

    def fake_method_sync(method, telescope_id=1, **kwargs):
        calls.append((method, kwargs.get("params")))
        return {
            "device": {"firmware_ver_int": 2670, "product_model": "Seestar S50"},
            "setting": {"guest_mode": False},
        }

    monkeypatch.setattr(front_app, "check_api_state", lambda _tid: True)
    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    assert front_app.get_firmware_ver_int(1) == 2670
    assert front_app.get_device_model(1) == "Seestar S50"
    assert front_app.get_guestmode_state(1)["firmware_ver_int"] == 2670
    assert calls == [
        ("get_device_state", {"keys": ["device"]}),
        ("get_device_state", {"keys": ["device"]}),
        ("get_device_state", {"keys": ["device", "setting", "client"]}),
    ]


def _sent_stack_dither(calls):
    for action, params in calls:
        if params.get("method") == "set_setting":
            dither = (params.get("params") or {}).get("stack_dither")
            if dither is not None:
                return dither
    return None


@pytest.mark.parametrize(
    "pix, interval, expected",
    [
        ("5", "3", {"pix": 5, "interval": 3}),
        # Blank or out-of-range values are left out: the firmware ignores a
        # missing member but answers 204 to an out-of-range one, which also
        # stops the rest of that set_setting (seestar-spec, READ).
        ("NaN", "", {}),
        ("201", "0", {}),
        ("-1", "101", {}),
    ],
)
def test_settings_post_sends_only_valid_dither_values(
    monkeypatch, pix, interval, expected
):
    _output, calls = _run_settings_post(
        monkeypatch,
        model="Seestar S50",
        form_extra={
            "stack_dither_pix": pix,
            "stack_dither_interval": interval,
            "stack_dither_enable": "true",
        },
    )

    assert _sent_stack_dither(calls) == {"enable": True, **expected}


def test_local_db_path_uses_bundle_dir_when_frozen(monkeypatch, tmp_path):
    # PyInstaller builds unpack data files under sys._MEIPASS (_internal/),
    # not the working directory, so the frozen app must look there.
    monkeypatch.setattr(front_app.sys, "frozen", True, raising=False)
    monkeypatch.setattr(front_app.sys, "_MEIPASS", str(tmp_path), raising=False)
    assert front_app.local_db_path() == os.path.join(str(tmp_path), "data", "alp.dat")


def test_local_db_path_uses_repo_data_dir_from_source(monkeypatch):
    monkeypatch.delattr(front_app.sys, "frozen", raising=False)
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(front_app.__file__)))
    assert front_app.local_db_path() == os.path.join(repo_root, "data", "alp.dat")


def test_search_local_finds_object_in_bundled_db(monkeypatch, tmp_path):
    # The real catalog shipped in data/alp.dat must be found regardless of cwd.
    monkeypatch.chdir(tmp_path)
    rtn = front_app.searchLocal("M31")
    assert rtn
    first = json.loads(rtn)[0]
    assert first["objectName"] == "Andromeda Galaxy"
    assert first["ra"] == "00h42m44.35s"
    assert not (tmp_path / "data").exists()


def test_search_local_missing_db_does_not_create_empty_file(monkeypatch, tmp_path):
    missing = tmp_path / "data" / "alp.dat"
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(front_app, "local_db_path", lambda: str(missing))
    assert front_app.searchLocal("M31") == ""
    assert not missing.exists()


def test_build_workflow_bundles_alp_dat_into_data_dir():
    # --add-data DEST is a directory: "data/alp.dat:data/alp.dat" would land
    # the file at _internal/data/alp.dat/alp.dat, where the app never looks.
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(
        os.path.join(root, ".github", "workflows", "build_seestar_alp.yaml")
    ) as f:
        workflow = f.read()
    entries = re.findall(r'--add-data="data/alp\.dat([;:])([^"]*)"', workflow)
    assert len(entries) == 3, entries
    assert all(dest == "data" for _sep, dest in entries), entries




@pytest.mark.parametrize(
    "target, expected",
    [
        ("M31", "Andromeda Galaxy"),
        ("M 31", "Andromeda Galaxy"),  # catalog stores identifiers without spaces
        ("NGC 7000", "North America Nebula"),
        ("Eagle Nebula", "Eagle Nebula,Star Queen"),  # common names keep spaces
        ("Barnard's Merope", "Barnard's Merope Nebula"),
    ],
)
def test_local_search_endpoint_matches_spaced_names(target, expected):
    client = testing.TestClient(falcon.App())
    client.app.add_route("/localsearch", front_app.GetLocalSearch())
    r = client.simulate_get("/localsearch", params={"target": target})
    assert r.status_code == 200, r.text
    assert expected in [o["objectName"] for o in json.loads(r.text)]


def test_local_search_endpoint_unknown_object_is_404():
    client = testing.TestClient(falcon.App())
    client.app.add_route("/localsearch", front_app.GetLocalSearch())
    r = client.simulate_get("/localsearch", params={"target": "NoSuchThing12345"})
    assert r.status_code == 404


def test_live_zoom_forwards_telescope_id(monkeypatch):
    # Regression: LiveZoomResource.on_post dropped telescope_id, so changing
    # zoom always set rtsp_roi_index on device 1 regardless of targeted scope.
    from types import SimpleNamespace

    calls = []

    def fake_method_sync(method, telescope_id=1, **kwargs):
        calls.append((method, telescope_id, kwargs))
        return {"ErrorNumber": 0}

    monkeypatch.setattr(front_app, "method_sync", fake_method_sync)

    req = SimpleNamespace(media={"zoom": 2})
    resp = SimpleNamespace()
    front_app.LiveZoomResource().on_post(req, resp, telescope_id=3)

    set_setting_calls = [c for c in calls if c[0] == "set_setting"]
    assert set_setting_calls, "set_setting was not called"
    assert set_setting_calls[0][1] == 3  # telescope_id forwarded
    assert set_setting_calls[0][2]["params"] == {"rtsp_roi_index": 2}


def test_import_csv_schedule_tolerates_malformed_rows(monkeypatch):
    # Regression: short rows (None values -> AttributeError), comma-bearing
    # non-numeric values like "M31, Andromeda" (-> ValueError on int()), and
    # start_mosaic rows with missing/zero panel counts (-> TypeError /
    # ZeroDivisionError) used to crash import.
    calls = []
    monkeypatch.setattr(
        front_app,
        "do_schedule_action_device",
        lambda action, params, tid: calls.append((action, params)),
    )

    csv_lines = [
        "action,target_name,ra,dec,ra_num,dec_num,session_time_sec",
        "wait_for",  # short row: missing trailing columns -> None values
        'start_mosaic,"M31, Andromeda",1.0,2.0,,,600',  # comma in name, no panels
        "start_mosaic,M42,1.0,2.0,0,0,600",  # zero panel counts
    ]

    front_app.import_csv_schedule(csv_lines, 1)  # must not raise

    actions = [a for a, _ in calls]
    assert actions.count("start_mosaic") == 2
    assert "wait_for" in actions


def test_settings_post_reports_error_on_inner_code_rejection(monkeypatch):
    # Regression: an out-of-range value rejected by firmware as Value.code 204
    # (while the outer call still reports ErrorNumber 0) was shown as
    # "Successfully Updated Settings." The main set_setting result is now judged
    # with the inner-code-aware helper.
    class DummyReq:
        def __init__(self):
            self.media = {
                "stack_lenhance": "false",
                "stack_dither_pix": "10",
                "stack_dither_interval": "2",
                "stack_dither_enable": "true",
                "exp_ms_stack_l": "10000",
                "exp_ms_continuous": "500",
                "focal_pos": "1500",
                "auto_power_off": "false",
                "auto_3ppa_calib": "true",
                "frame_calib": "true",
                "plan_target_af": "true",
                "viewplan_gohome": "true",
                "expert_mode": "false",
                "save_discrete_frame": "false",
                "save_discrete_ok_frame": "true",
                "light_duration_min": "10",
                "stack_capt_type": "stack",
                "stack_capt_num": "1",
                "stack_brightness": "0",
                "stack_contrast": "0",
                "stack_saturation": "0",
                "stack_dbe_enable": "false",
                "heater_enable": "false",
                "dark_mode": "false",
                "stack_cont_capt": "true",
                "stack_drizzle2x": "false",
            }

    captured = {"output": None}

    def fake_do_action_device(action, dev_num, parameters, is_schedule=False):
        if action == "method_async":
            return {"ErrorNumber": 0, "Value": {"code": 0}}
        params = parameters.get("params", {})
        # The main FormattedNewSettings payload carries stack_lenhance; simulate
        # the firmware rejecting an out-of-range value inside it (code 204).
        if isinstance(params, dict) and "stack_lenhance" in params:
            return {"ErrorNumber": 0, "Value": {"code": 204}}
        return {"ErrorNumber": 0, "Value": {"code": 0}}

    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 2670)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S50")
    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)
    monkeypatch.setattr(
        front_app.SettingsResource,
        "render_settings",
        staticmethod(
            lambda _req, _resp, _tid, output: captured.__setitem__("output", output)
        ),
    )

    front_app.SettingsResource().on_post(DummyReq(), object(), 1)

    assert captured["output"] == "Error Updating Settings."


def test_import_csv_schedule_warns_on_unknown_action(monkeypatch):
    # Regression: `case "_"` matched only the literal string "_", so the
    # intended catch-all warning for unknown actions never fired. `case _` is
    # the real wildcard.
    warnings = []

    class _CapLogger:
        def warning(self, msg, *a, **k):
            warnings.append(msg)

        def info(self, *a, **k):
            pass

        def error(self, *a, **k):
            pass

        def debug(self, *a, **k):
            pass

    monkeypatch.setattr(front_app, "logger", _CapLogger())
    monkeypatch.setattr(front_app, "do_schedule_action_device", lambda *a, **k: None)

    front_app.import_csv_schedule(["action,x", "bogus_action,1"], 1)

    assert any("Unknown action" in w for w in warnings)


def test_comet_search_missing_param_is_404_not_500(monkeypatch):
    # Regression: quote_plus(req.get_param("cometname")) crashed with TypeError
    # (HTTP 500) when the param was absent; now it 404s gracefully.
    monkeypatch.setattr(front_app, "searchComet", lambda name: "")
    client = testing.TestClient(falcon.App())
    client.app.add_route("/getcomet", front_app.GetCometCoordinates())

    r = client.simulate_get("/getcomet")  # no cometname param

    assert r.status_code == 404


def _post_save_frames(monkeypatch, ok_frame, all_frame, stack_ok=True):
    class DummyReq:
        def __init__(self):
            self.media = {
                "stack_lenhance": "false",
                "stack_dither_pix": "50",
                "stack_dither_interval": "10",
                "stack_dither_enable": "true",
                "exp_ms_stack_l": "30000",
                "exp_ms_continuous": "500",
                "focal_pos": "1250",
                "auto_power_off": "false",
                "auto_3ppa_calib": "true",
                "frame_calib": "true",
                "plan_target_af": "true",
                "viewplan_gohome": "true",
                "expert_mode": "true",
                "stack_brightness": "0",
                "stack_contrast": "0",
                "stack_saturation": "0",
                "stack_dbe_enable": "false",
                "stack_cont_capt": "false",
                "stack_drizzle2x": "true",
                "save_discrete_frame": all_frame,
                "save_discrete_ok_frame": ok_frame,
                "light_duration_min": "-1",
                "stack_capt_type": "stack",
                "stack_capt_num": "50",
                "heater_enable": "false",
                "dark_mode": "false",
            }

    def fake_do_action_device(action, dev_num, parameters, is_schedule=False):
        params = parameters.get("params", {})
        if not stack_ok and "save_discrete_ok_frame" in str(params):
            return {"ErrorNumber": 0, "Value": {"code": 109, "error": "unexpected param"}}
        return {"ErrorNumber": 0, "Value": {"code": 0}}

    monkeypatch.setattr(front_app, "get_firmware_ver_int", lambda _tid: 3003)
    monkeypatch.setattr(front_app, "get_device_model", lambda _tid: "Seestar S30 Pro")
    monkeypatch.setattr(front_app, "do_action_device", fake_do_action_device)
    monkeypatch.setattr(
        front_app.SettingsResource,
        "render_settings",
        staticmethod(lambda *_a: None),
    )
    front_app.SettingsResource().on_post(DummyReq(), object(), 1)


def test_settings_post_writes_frame_saving_back_to_config(monkeypatch):
    # Connect-time init re-sends [seestar_initialization] save_good_frames, so
    # turning subs on from the Settings page must also land in config.toml.
    monkeypatch.setattr(Config, "init_save_good_frames", False)
    monkeypatch.setattr(Config, "init_save_all_frames", False)

    _post_save_frames(monkeypatch, "true", "false")

    assert Config.init_save_good_frames is True
    assert Config.init_save_all_frames is False
    saved = Path(Config.path_to_dat).read_text()
    assert "save_good_frames = true" in saved
    assert "save_all_frames = false" in saved


def test_settings_post_leaves_config_alone_when_scope_rejects(monkeypatch):
    monkeypatch.setattr(Config, "init_save_good_frames", False)

    _post_save_frames(monkeypatch, "true", "false", stack_ok=False)

    assert Config.init_save_good_frames is False
    assert not Path(Config.path_to_dat).exists()
