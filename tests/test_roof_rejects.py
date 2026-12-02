"""Cloud grading, and moving unusable runs' stacks out of the share and mirror."""

import json
import os

import pytest

from roof import rejects
from roof.queue import Target
from roof.sessions import COVERAGE_GIVE_UP_S, SessionLog, unusable_reason

DAY = 86400


def single(name="M 42", **kw):
    return Target(id=name, name=name, ra=5.5, dec=-5.4, **kw)


def framed(name="Ngc 7000", **kw):
    return Target(id=name, name=name, ra=20.98, dec=44.5, mosaic_scale=2.0, **kw)


def run(name, started, stacked, dropped=0, wall_s=3600, exposure_s=30.0, scale=1.0, **extra):
    return {
        "target": " ".join(name.lower().split()).rsplit("_", 1)[0] if name[-3:-2] == "_" else name.lower(),
        "name": name, "night": "2026-11-23", "started": started, "stacked": stacked,
        "dropped": dropped, "wall_s": wall_s, "exposure_s": exposure_s, "scale": scale,
        "last_seen": started + wall_s, **extra,
    }  # fmt: skip


def write_log(tmp_path, rows, cycle=lambda scale: 1.0):
    path = tmp_path / "s.json"
    path.write_text(json.dumps(rows))
    return SessionLog(str(path), cycle_hours=cycle)


def saved_stack(folder, name, when):
    folder.mkdir(parents=True, exist_ok=True)
    paths = [folder / f"{name}.fit", folder / f"{name}.jpg", folder / f"{name}_thn.jpg"]
    for p in paths:
        p.write_text("x")
        os.utime(p, (when, when))
    return paths


# ---- cloud grading ---------------------------------------------------------


def test_a_run_that_dropped_too_many_frames_is_cloudy():
    # 2026-11-23: Ngc 7000 stacked 23 of 41 frames through cloud.
    row = run("M 42", 0, stacked=230, dropped=180, wall_s=15000)
    assert unusable_reason(single(), row) == "cloudy, 44% of frames dropped"
    assert unusable_reason(single(), row, max_dropped=0.5) is None
    assert unusable_reason(single(), row, max_dropped=0) is None  # 0 turns it off


def test_a_clear_run_is_not_cloudy():
    assert unusable_reason(single(), run("M 42", 0, stacked=300, dropped=30)) is None


def test_a_few_frames_are_not_judged_on_cloud():
    tiny = run("M 42", 0, stacked=6, dropped=6, exposure_s=300)
    assert unusable_reason(single(), tiny) is None


def test_the_log_uses_its_cloud_setting(tmp_path):
    log = write_log(tmp_path, [run("M 42", 0, stacked=100, dropped=60)])
    assert log.progress(single()).stacks == 0
    log.max_dropped = 0.5
    assert log.progress(single()).stacks == 1


# ---- moving rejected stacks ------------------------------------------------


def test_an_unusable_runs_stack_moves_out_of_the_share_and_mirror(tmp_path):
    share, mirror = tmp_path / "share" / "MyWorks", tmp_path / "mirror"
    start = 1_000_000.0
    row = run("Ngc 7000", start, stacked=23, dropped=18, wall_s=1500, scale=2.0, covered=False, black=0.3)
    log = write_log(tmp_path, [row])
    ended = row["last_seen"]
    saved_stack(share / "Ngc 7000_mosaic", "Stacked_23_mosaic_Ngc 7000", ended + 60)
    saved_stack(mirror / "Ngc 7000_mosaic", "Stacked_23_mosaic_Ngc 7000", ended + 60)

    done = rejects.reject(log, [framed()], str(share), mirror_dir=str(mirror), now=ended + DAY)

    assert len(done) == 1 and "cloudy" in done[0]["reason"]
    assert list((share / "Ngc 7000_mosaic").iterdir()) == []
    assert list((mirror / "Ngc 7000_mosaic").iterdir()) == []
    kept = tmp_path / "share" / "Rejected" / "Ngc 7000_mosaic"
    assert sorted(p.name for p in kept.iterdir()) == [
        "Stacked_23_mosaic_Ngc 7000.fit", "Stacked_23_mosaic_Ngc 7000.jpg", "Stacked_23_mosaic_Ngc 7000_thn.jpg",
    ]  # fmt: skip
    assert (tmp_path / "mirror Rejected" / "Ngc 7000_mosaic" / "Stacked_23_mosaic_Ngc 7000.fit").exists()
    assert "cloudy" in (tmp_path / "share" / "Rejected" / "rejected.log").read_text()
    assert log.rows()[0]["rejected"]["reason"].startswith("cloudy")
    # Done once.
    assert rejects.reject(log, [framed()], str(share), mirror_dir=str(mirror), now=ended + DAY) == []


def test_a_usable_runs_stack_stays(tmp_path):
    share = tmp_path / "MyWorks"
    row = run("Ngc 7000", 1_000_000.0, stacked=229, dropped=3, wall_s=9000, scale=2.0, covered=True)
    log = write_log(tmp_path, [row])
    files = saved_stack(share / "Ngc 7000_mosaic", "Stacked_229_mosaic_Ngc 7000", row["last_seen"] + 60)
    assert rejects.reject(log, [framed()], str(share), now=row["last_seen"] + DAY) == []
    assert all(p.exists() for p in files)


def test_nothing_moves_until_the_grade_is_final(tmp_path):
    share = tmp_path / "MyWorks"
    # A framed run not yet judged on its image.
    row = run("Ngc 7000", 1_000_000.0, stacked=20, wall_s=1200, scale=2.0)
    log = write_log(tmp_path, [row])
    files = saved_stack(share / "Ngc 7000_mosaic", "Stacked_20_mosaic_Ngc 7000", row["last_seen"] + 60)
    assert rejects.reject(log, [framed()], str(share), now=row["last_seen"] + 600) == []
    # Just ended: wait for the scope to save and the share to sync.
    single_row = run("M 42", 2_000_000.0, stacked=10, wall_s=300)
    log = write_log(tmp_path, [single_row])
    assert rejects.reject(log, [single()], str(share), now=single_row["last_seen"] + 60) == []
    assert all(p.exists() for p in files)


def test_unlisted_targets_are_left_alone(tmp_path):
    share = tmp_path / "MyWorks"
    row = run("Other", 1_000_000.0, stacked=5, wall_s=300)
    log = write_log(tmp_path, [row])
    files = saved_stack(share / "Other", "Stacked_5_Other", row["last_seen"] + 60)
    assert rejects.reject(log, [single()], str(share), now=row["last_seen"] + DAY) == []
    assert all(p.exists() for p in files)


def test_a_stack_a_usable_run_also_claims_is_left_alone(tmp_path):
    share = tmp_path / "MyWorks"
    start = 1_000_000.0
    short = run("M 42", start, stacked=10, wall_s=300)  # aborted, saved nothing of its own
    good = run("M 42", start + 400, stacked=300, wall_s=1000)  # its stack lands within the window
    log = write_log(tmp_path, [short, good])
    files = saved_stack(share / "M 42", "Stacked_300_M 42", good["last_seen"] + 30)
    rejects.reject(log, [single()], str(share), now=good["last_seen"] + DAY)
    assert all(p.exists() for p in files)


def test_a_run_whose_stack_never_turns_up_is_given_up_on(tmp_path):
    share = tmp_path / "MyWorks"
    (share / "Unrelated").mkdir(parents=True)
    row = run("M 42", 1_000_000.0, stacked=10, wall_s=300)
    log = write_log(tmp_path, [row])
    assert rejects.reject(log, [single()], str(share), now=row["last_seen"] + 3600) == []
    assert "rejected" not in log.rows()[0]
    done = rejects.reject(log, [single()], str(share), now=row["last_seen"] + COVERAGE_GIVE_UP_S)
    assert len(done) == 1 and done[0]["moved"] == []
    assert log.rows()[0]["rejected"]["files"] == []


def test_default_rejected_folders_sit_beside_the_originals():
    assert rejects.default_rejected_dir("/Volumes/EMMC Images/MyWorks/") == "/Volumes/EMMC Images/Rejected"
    assert rejects.default_mirror_rejected_dir("~/Astrophotography/Seestar").endswith("Astrophotography/Seestar Rejected")
    assert rejects.default_rejected_dir("") == ""


def test_cloud_cutoff_is_read_from_config(monkeypatch):
    from device.config import Config
    from roof import config as roof_config

    real = Config.get_toml
    monkeypatch.setattr(
        Config, "get_toml",
        lambda section, key, default=None: 0.5 if (section, key) == ("roof", "cloud_max_dropped") else real(section, key, default),
    )  # fmt: skip
    assert roof_config.load().cloud_max_dropped == pytest.approx(0.5)
