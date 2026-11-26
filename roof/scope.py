"""The automation's view of the scope: direct, in-process calls into the device.

RealScope commands hardware. DryRunScope reads the real scope but only pretends
to act, keeping a virtual state so the loop runs through its transitions.
"""

import threading
from dataclasses import dataclass, replace

from roof.schedule_tools import SETTING_ACTIONS
from roof.schedule_tools import load as schedule_load


@dataclass(frozen=True)
class ScopeState:
    connected: bool = False
    name: str = ""
    parked: bool | None = None  # firmware mount.close; None = unknown
    tracking: bool | None = None
    sched_state: str = "unknown"
    item_number: int = 0
    item_count: int = 0
    target: str = ""
    view_state: str = ""
    view_stage: str = ""
    plan_state: str = ""
    mosaic_scale: float | None = None
    busy: bool = False  # a start-up or scheduler thread is still alive
    view_target: str = ""  # what the firmware says it's stacking
    stacked: int = 0
    dropped: int = 0
    drop_reason: str = ""  # the firmware's reason for its last dropped frame
    exposure_s: float = 0.0
    stack_lapse_s: float = 0.0
    mosaic_estimate_h: float | None = None  # the firmware's time for this framing
    gain: int | None = None
    framing: dict | None = None  # the device's framing guard: its latest outcome
    # The wide angle camera's stack, while a schedule item images with it. Its
    # events, not the app state, carry it: View.Stack is the telescope's.
    wide_target: str = ""  # the stack's name, with a mosaic's _<ra><dec> panel
    wide_stacked: int = 0
    wide_dropped: int = 0
    wide_lapse_s: float | None = None  # None when the events don't say
    wide_exposure_s: float = 0.0
    # Battery, charging, temperature and storage, from the device state each tick
    # already reads. None when the scope didn't say. See health_from.
    health: dict | None = None
    # Plate solves in a row that failed in under a second (the device's count).
    fast_solve_fails: int = 0


def health_from(device_state: dict) -> dict | None:
    """The scope's own health readings, or None when it reported none."""
    pi = device_state.get("pi_status") if isinstance(device_state, dict) else None
    storage = device_state.get("storage") if isinstance(device_state, dict) else None
    if not isinstance(pi, dict) and not isinstance(storage, dict):
        return None
    pi = pi if isinstance(pi, dict) else {}

    def number(value):
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    def flag(value):
        return value if isinstance(value, bool) else None

    free_gb = total_gb = None
    if isinstance(storage, dict):
        current = storage.get("cur_storage")
        for volume in storage.get("storage_volume") or ():
            if isinstance(volume, dict) and (volume.get("name") == current or current is None):
                free = number(volume.get("free_mb"))
                total = number(volume.get("total_mb"))
                free_gb = None if free is None else free / 1024
                total_gb = None if total is None else total / 1024
                break
    battery = number(pi.get("battery_capacity"))
    return {
        "battery": None if battery is None else int(battery),
        "charging": flag(pi.get("charge_online")),
        "charger": str(pi.get("charger_status") or ""),
        "temp_c": number(pi.get("temp")),
        "overtemp": flag(pi.get("is_overtemp")),
        "battery_overtemp": flag(pi.get("battery_overtemp")),
        "free_gb": free_gb,
        "total_gb": total_gb,
    }


def _failed(res) -> str | None:
    """Failure text for a device reply, or None when it looks fine."""
    if not isinstance(res, dict):
        return f"unexpected reply: {res!r}"[:160]
    if res.get("error"):
        return str(res["error"])
    code = res.get("code", 0)
    if code:
        return str(res.get("result") or f"code {code}")
    result = res.get("result")
    if isinstance(result, str) and result.startswith("Error"):
        return result  # send_message_param_sync's timeout shape
    return None


class RealScope:
    dry_run = False

    def __init__(self, get_device):
        self._get_device = get_device

    def read(self) -> ScopeState:
        dev = self._get_device()
        if dev is None or not dev.is_connected:
            return ScopeState(connected=False, name=getattr(dev, "device_name", ""))
        sched = dev.schedule
        items = sched.get("list") or []
        number = int(sched.get("item_number") or 0)
        target = ""
        if 1 <= number <= len(items):
            target = items[number - 1].get("params", {}).get("target_name", "")
        state = ScopeState(
            connected=True,
            name=dev.device_name,
            sched_state=str(sched.get("state", "unknown")),
            item_number=number if number <= len(items) else 0,
            item_count=len(items),
            target=target,
            busy=self.busy(),
            framing=getattr(dev, "framing_status", None),
            fast_solve_fails=int(getattr(dev, "fast_solve_fails", 0) or 0),
        )
        device_state = self._rpc(dev, "get_device_state")
        mount = device_state.get("mount")
        if isinstance(mount, dict):
            parked, tracking = mount.get("close"), mount.get("tracking")
            state = replace(
                state,
                parked=parked if isinstance(parked, bool) else None,
                tracking=tracking if isinstance(tracking, bool) else None,
            )
        mosaic = (device_state.get("setting") or {}).get("mosaic")
        if isinstance(mosaic, dict) and isinstance(mosaic.get("scale"), (int, float)):
            estimate = mosaic.get("estimated_hours")
            state = replace(
                state,
                mosaic_scale=float(mosaic["scale"]),
                mosaic_estimate_h=float(estimate) if isinstance(estimate, (int, float)) else None,
            )
        state = replace(state, health=health_from(device_state))
        state = self._wide(dev, state, items, number, device_state)
        app_state = self._rpc(dev, "iscope_get_app_state")
        view = app_state.get("View") or {}
        plan = app_state.get("ViewPlan") or {}
        stack = view.get("Stack") if isinstance(view.get("Stack"), dict) else {}
        exposure = stack.get("Exposure") if isinstance(stack.get("Exposure"), dict) else {}
        return replace(
            state,
            view_target=str(view.get("target_name", "")),
            stacked=int(stack.get("stacked_frame") or 0),
            dropped=int(stack.get("dropped_frame") or 0),
            drop_reason="" if str(stack.get("error") or "no error") == "no error" else str(stack.get("error")),
            exposure_s=float(exposure.get("exp_ms") or 0) / 1000,
            stack_lapse_s=float(stack.get("lapse_ms") or 0) / 1000,
            view_state=str(view.get("state", "")),
            view_stage=str(view.get("stage", "")),
            plan_state=str(plan.get("state", "")),
            target=target or str(view.get("target_name", "")),
            gain=view.get("gain") if isinstance(view.get("gain"), int) else None,
        )

    @staticmethod
    def _wide(dev, state, items, number, device_state) -> ScopeState:
        """The wide angle camera's stack, when the running item images with it."""
        if getattr(dev, "imaging_camera", "main") not in ("wide", "both") or state.sched_state != "working":
            return state
        events = getattr(dev, "event_state", None) or {}
        stack = events.get("WideStack")
        if not isinstance(stack, dict) or not stack.get("stacked_frame"):
            return state
        params = items[number - 1].get("params", {}) if 1 <= number <= len(items) else {}
        name = params.get("target_name") or state.target
        if not name:
            return state
        item = (events.get("scheduler") or {}).get("cur_scheduler_item") or {}
        panels = int(params.get("ra_num", 1) or 1) * int(params.get("dec_num", 1) or 1)
        if panels > 1 and item.get("cur_ra_panel_num") and item.get("cur_dec_panel_num"):
            name = f"{name}_{item['cur_ra_panel_num']}{item['cur_dec_panel_num']}"
        lapse = stack.get("lapse_ms")
        second = (device_state.get("setting") or {}).get("second_camera") or {}
        exposure = ((second.get("exp_ms") or {}).get("stack_l") or 0) / 1000
        return replace(
            state,
            wide_target=str(name),
            wide_stacked=int(stack.get("stacked_frame") or 0),
            wide_dropped=int(stack.get("dropped_frame") or 0),
            wide_lapse_s=float(lapse) / 1000 if isinstance(lapse, (int, float)) else None,
            wide_exposure_s=float(exposure) if isinstance(exposure, (int, float)) else 0.0,
        )

    @staticmethod
    def _rpc(dev, method) -> dict:
        try:
            res = dev.send_message_param_sync({"method": method})
        except Exception:
            return {}
        result = res.get("result") if isinstance(res, dict) else None
        return result if isinstance(result, dict) else {}

    def busy(self) -> bool:
        dev = self._get_device()
        if dev is None:
            return False
        sched_thread = getattr(dev, "scheduler_thread", None)
        if sched_thread is not None and sched_thread.is_alive():
            return True
        prefix = f"start-up-thread:{dev.device_name}"
        return any(t.name == prefix and t.is_alive() for t in threading.enumerate())

    def _device(self):
        dev = self._get_device()
        if dev is None:
            raise RuntimeError("device is not available")
        return dev

    def open_arm(self, lat: float, lon: float) -> str | None:
        """Open the arm with NO alignment. Returns failure text or None.

        3ppa is always false: this rig is permanently polar-aligned.
        """
        return _failed(
            self._device().action_start_up_sequence(
                {
                    "lat": lat,
                    "lon": lon,
                    "3ppa": False,
                    "auto_focus": False,
                    "dark_frames": False,
                }
            )
        )

    def import_schedule(self, path: str) -> str | None:
        return _failed(
            self._device().import_schedule({"filepath": path, "is_retain_state": False})
        )

    def apply_setting(self, item: dict) -> str | None:
        dev = self._device()
        action, params = item["action"], item.get("params", {})
        if action not in SETTING_ACTIONS:
            return None
        if action == "action_set_exposure":
            dev.action_set_exposure(params)
            return None
        if action == "action_set_dew_heater":
            return _failed(dev.action_set_dew_heater(params))
        return _failed(dev.send_message_param_sync({"method": action, "params": params}))

    def start_scheduler(self, start_item: int) -> str | None:
        return _failed(self._device().start_scheduler({"start_item": start_item}))

    def ensure_master(self) -> None:
        dev = self._device()
        if not dev.is_client_master():
            dev.send_message_param_sync(
                {"method": "set_setting", "params": {"master_cli": True}}
            )

    def clear_view_plan(self) -> str | None:
        return _failed(self._device().send_message_param_sync({"method": "clear_view_plan"}))

    def stop_scheduler(self) -> None:
        # Replies "not running" when idle, which is fine here.
        self._device().stop_scheduler({})

    def stop_view(self) -> str | None:
        return _failed(self._device().send_message_param_sync({"method": "iscope_stop_view"}))

    def skip_item(self) -> str | None:
        return _failed(self._device().skip_scheduler_cur_item({}))

    def set_heater(self, power: int) -> str | None:
        return _failed(self._device().action_set_dew_heater({"heater": power}))

    def park(self) -> str | None:
        return _failed(self._device().send_message_param_sync({"method": "scope_park"}))

    def reboot(self) -> str | None:
        """Reboot the scope. The device parks first, then sends pi_reboot; the
        connection drops and the device reconnects on its own once it's back."""
        dev = self._device()
        dev.fast_solve_fails = 0
        return _failed(dev.send_message_param_sync({"method": "pi_reboot"}))


class DryRunScope:
    """Reads the real scope; every action is simulated."""

    dry_run = True

    def __init__(self, real: RealScope):
        self._real = real
        self._parked: bool | None = None
        self._sched = "stopped"
        self._item = 0
        self._count = 0

    def read(self) -> ScopeState:
        real = self._real.read()
        if self._parked is None:
            self._parked = real.parked
        if real.sched_state == "working":
            return real  # a real session is running; show it as it is
        parked = self._parked if self._parked is not None else real.parked
        return replace(
            real,
            parked=parked,
            sched_state=self._sched,
            item_number=self._item,
            item_count=self._count or real.item_count,
            busy=False,
            framing=None,
        )

    def busy(self):
        return False

    def open_arm(self, lat, lon):
        self._parked = False
        self._sched = "complete"

    def import_schedule(self, path):
        self._sched = "stopped"
        self._count = len(schedule_load(path)[0])

    def set_heater(self, power):
        return None

    def skip_item(self):
        self._item += 1
        if self._item > self._count:
            self._sched = "complete"
            self._item = 0

    def apply_setting(self, item):
        return None

    def start_scheduler(self, start_item):
        self._sched = "working"
        self._item = start_item

    def ensure_master(self):
        return None

    def clear_view_plan(self):
        return None

    def stop_scheduler(self):
        self._sched = "stopped"
        self._item = 0

    def stop_view(self):
        return None

    def park(self):
        self._parked = True

    def reboot(self):
        return None
