"""Settings for roof automation: the [roof] section of config.toml.

Read on every tick, so a change saved from a page applies at once (a hand edit to the file needs a restart). The web
page only ever writes the keys in WRITABLE_KEYS. Only a literal
``dry_run = false`` arms the automation; the page sets it only after its checks.
"""

import os
from dataclasses import dataclass

import tomlkit

from device.config import Config

SECTION = "roof"
WRITABLE_KEYS = {
    "enabled",
    "schedule",
    "discord_enabled",
    "discord_muted",
    "dry_run",
    "sentinel_url",
    "safety_device",
    "pier_image_url",
    "pier_status_url",
    "dew_sentinel_url",
    "site_building",
    "discord_image_dir",
    "briefing_lead_min",
    "battery_alert_pct",
    "storage_alert_gb",
    "offload_enabled",
    "offload_dir",
    "offload_delete",
    "offload_keep_h",
    "subgrade_enabled",
    "subgrade_move",
    "sub_cloud_local",
    "sub_cloud_ref",
    "sub_sky_jump",
    "sub_focus_ref",
    "sub_focus_local",
    "sub_max_elongation",
    "sub_snr_ref",
}


@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    dry_run: bool = True
    schedule: str = ""
    device_num: int = 1
    sentinel_url: str = "http://127.0.0.1:11111"
    safety_device: int = 0
    sun_max_deg: float = -18.0
    min_target_alt_deg: float = 0.0  # 0 turns the gate off
    poll_s: float = 10.0
    start_settle_s: float = 120.0
    stop_grace_s: float = 30.0
    dew_enabled: bool = False
    dew_on_margin_c: float = 4.0
    dew_off_margin_c: float = 6.0
    dew_power: int = 30
    dew_sentinel_url: str = "http://127.0.0.1:8080/status"
    pier_image_url: str = "http://127.0.0.1:8080/latest"
    pier_status_url: str = "http://127.0.0.1:8080/status"
    discord_enabled: bool = False
    discord_muted: tuple = ()  # alert kinds switched off; see roof.alerts.KINDS
    briefing_lead_min: float = 60.0  # Tonight's briefing posts this long before dark
    battery_alert_pct: float = 20.0  # warn below this while the scope isn't charging
    storage_alert_gb: float = 5.0  # warn when the scope has less free than this
    # The Starfront building this scope is in, for its public roof state. 0 turns it off.
    site_building: int = 0
    # Where the scope's share keeps its stacks (its MyWorks folder), for the Stacked
    # image alert and for judging framed mosaics. Empty turns both off.
    discord_image_dir: str = ""
    # A run that drops more than this share of its frames was imaged through cloud,
    # and its stack doesn't count. 0 turns the check off.
    cloud_max_dropped: float = 0.35
    # Move the stacks of runs graded unusable out of the share's MyWorks folder, so the
    # mirror never copies them. Moved, never deleted: to rejected_dir (default: a
    # Rejected folder beside MyWorks), and out of mirror_dir, if set, to
    # mirror_rejected_dir (default: mirror_dir with " Rejected" on the end).
    reject_stacks: bool = True
    rejected_dir: str = ""
    mirror_dir: str = ""
    mirror_rejected_dir: str = ""
    # Storage manager (roof.offload): copy MyWorks off the scope into
    # offload_dir, check every copy, and with offload_delete clear checked files off
    # the scope once they are offload_keep_h old (sooner when free space falls below
    # storage_alert_gb). Off until a folder is chosen on the Automation page.
    offload_enabled: bool = False
    offload_dir: str = ""
    offload_delete: bool = True
    offload_keep_h: float = 24.0
    # Sub grader (roof.subgrade): measure each sub copied into offload_dir, and with
    # subgrade_move move the ones that fail to sub_rejected_dir (default: offload_dir
    # with " Rejected" on the end). Failed subs don't count toward a target's hours.
    subgrade_enabled: bool = True
    subgrade_move: bool = True
    sub_rejected_dir: str = ""
    # The grader's rules (roof.subgrade.Rules); 0 turns a check off.
    sub_cloud_local: float = 0.5
    sub_cloud_ref: float = 0.4
    sub_sky_jump: float = 1.5
    sub_focus_ref: float = 1.3
    sub_focus_local: float = 1.2
    sub_max_elongation: float = 0.62
    sub_snr_ref: float = 0.5
    # Chance the roof is open on a night no forecast covers, for the Plan page.
    # A starting guess; tune it once the roof record covers a season.
    typical_open_chance: float = 0.5
    lat: float = 0.0
    lon: float = 0.0


def _unwrap(value):
    return value.unwrap() if hasattr(value, "unwrap") else value


def _number(key, default, cast=float):
    try:
        return cast(_unwrap(Config.get_toml(SECTION, key, default)))
    except (TypeError, ValueError):
        return default


def _string_list(value) -> tuple:
    return tuple(str(v) for v in value) if isinstance(value, (list, tuple)) else ()


# config.toml.example's placeholder site. Read as no site, so a new install never
# images on someone else's sky times.
EXAMPLE_SITE = (37.12, -123.45)


def _site():
    lat = float(_unwrap(Config.get_toml("seestar_initialization", "lat", 0)) or 0)
    lon = float(_unwrap(Config.get_toml("seestar_initialization", "long", 0)) or 0)
    return (0.0, 0.0) if (lat, lon) == EXAMPLE_SITE else (lat, lon)


def load() -> Settings:
    get = lambda key, default: _unwrap(Config.get_toml(SECTION, key, default))  # noqa: E731
    return Settings(
        enabled=get("enabled", False) is True,
        dry_run=get("dry_run", True) is not False,
        schedule=str(get("schedule", "")),
        device_num=_number("device_num", 1, int),
        sentinel_url=str(get("sentinel_url", Settings.sentinel_url)).rstrip("/"),
        safety_device=_number("safety_device", 0, int),
        sun_max_deg=_number("sun_max_deg", -18.0),
        min_target_alt_deg=_number("min_target_alt_deg", 0.0),
        poll_s=max(1.0, _number("poll_s", 10.0)),
        start_settle_s=max(0.0, _number("start_settle_s", 120.0)),
        stop_grace_s=max(0.0, _number("stop_grace_s", 30.0)),
        dew_enabled=get("dew_enabled", False) is True,
        dew_on_margin_c=_number("dew_on_margin_c", 4.0),
        dew_off_margin_c=_number("dew_off_margin_c", 6.0),
        dew_power=min(100, max(0, _number("dew_power", 30, int))),
        dew_sentinel_url=str(get("dew_sentinel_url", Settings.dew_sentinel_url)),
        pier_image_url=str(get("pier_image_url", Settings.pier_image_url)),
        pier_status_url=str(get("pier_status_url", Settings.pier_status_url)),
        discord_enabled=get("discord_enabled", False) is True,
        discord_muted=_string_list(get("discord_muted", [])),
        briefing_lead_min=min(240.0, max(0.0, _number("briefing_lead_min", 60.0))),
        battery_alert_pct=min(100.0, max(0.0, _number("battery_alert_pct", 20.0))),
        storage_alert_gb=max(0.0, _number("storage_alert_gb", 5.0)),
        site_building=_number("site_building", Settings.site_building, int),
        typical_open_chance=min(1.0, max(0.0, _number("typical_open_chance", Settings.typical_open_chance))),
        discord_image_dir=os.path.expanduser(str(get("discord_image_dir", Settings.discord_image_dir))),
        cloud_max_dropped=min(1.0, max(0.0, _number("cloud_max_dropped", Settings.cloud_max_dropped))),
        reject_stacks=get("reject_stacks", True) is not False,
        rejected_dir=os.path.expanduser(str(get("rejected_dir", ""))),
        mirror_dir=os.path.expanduser(str(get("mirror_dir", ""))),
        mirror_rejected_dir=os.path.expanduser(str(get("mirror_rejected_dir", ""))),
        offload_enabled=get("offload_enabled", False) is True,
        offload_dir=os.path.expanduser(str(get("offload_dir", ""))),
        offload_delete=get("offload_delete", True) is not False,
        offload_keep_h=min(24.0 * 30, max(0.0, _number("offload_keep_h", 24.0))),
        subgrade_enabled=get("subgrade_enabled", True) is not False,
        subgrade_move=get("subgrade_move", True) is not False,
        sub_rejected_dir=os.path.expanduser(str(get("sub_rejected_dir", ""))),
        sub_cloud_local=min(1.0, max(0.0, _number("sub_cloud_local", Settings.sub_cloud_local))),
        sub_cloud_ref=min(1.0, max(0.0, _number("sub_cloud_ref", Settings.sub_cloud_ref))),
        sub_sky_jump=min(5.0, max(0.0, _number("sub_sky_jump", Settings.sub_sky_jump))),
        sub_focus_ref=min(3.0, max(0.0, _number("sub_focus_ref", Settings.sub_focus_ref))),
        sub_focus_local=min(3.0, max(0.0, _number("sub_focus_local", Settings.sub_focus_local))),
        sub_max_elongation=min(1.0, max(0.0, _number("sub_max_elongation", Settings.sub_max_elongation))),
        sub_snr_ref=min(1.0, max(0.0, _number("sub_snr_ref", Settings.sub_snr_ref))),
        lat=_site()[0],
        lon=_site()[1],
    )


def save(key: str, value) -> None:
    """Persist one page-writable setting to config.toml."""
    if key not in WRITABLE_KEYS:
        raise ValueError(f"{key} cannot be changed from the web page")
    if SECTION not in Config._dict:
        Config._dict[SECTION] = tomlkit.table()
    Config._dict[SECTION][key] = value
    Config.save_toml()
