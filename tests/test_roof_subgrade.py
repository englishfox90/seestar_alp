"""The sub grader: measure subs, fail the bad ones, move them out, count only good ones."""

import json
import os
from dataclasses import replace

import numpy as np
import pytest
from astropy.io import fits

from roof import offload, subgrade
from roof.config import Settings
from roof.queue import Target
from roof.sessions import SessionLog, good_frames, run_hours, unusable_reason

NOW = 1_800_000_000.0
HOUR = 3600


# ---- measuring -------------------------------------------------------------


def fake_sub(path, stars=200, sigma=1.6, elong=1.0, sky=40.0, seed=1, taken="2026-12-16T03:00:00"):
    """A Bayer-free synthetic frame: Gaussian stars on a noisy sky, as a 16-bit FITS."""
    rng = np.random.default_rng(seed)
    h, w = 800, 600
    img = rng.normal(1107 + sky, 8.0, (h, w))
    yy, xx = np.mgrid[0:h, 0:w]
    for _ in range(stars):
        y, x = rng.uniform(40, h - 40), rng.uniform(40, w - 40)
        flux = rng.uniform(3000, 20000)
        sy, sx = sigma, sigma * elong
        y0, y1, x0, x1 = int(y) - 12, int(y) + 13, int(x) - 12, int(x) + 13
        gy, gx = yy[y0:y1, x0:x1], xx[y0:y1, x0:x1]
        img[y0:y1, x0:x1] += flux / (2 * np.pi * sy * sx) * np.exp(-((gy - y) ** 2 / (2 * sy**2) + (gx - x) ** 2 / (2 * sx**2)))
    header = fits.Header()
    header["BIAS"] = 1107
    header["EXPTIME"] = 30.0
    header["WIDECAM"] = 0
    header["DATE-OBS"] = taken
    path.parent.mkdir(parents=True, exist_ok=True)
    fits.PrimaryHDU(np.clip(img, 0, 65535).astype(np.uint16), header=header).writeto(path, overwrite=True)
    return path


def test_measure_reads_stars_focus_and_trailing(tmp_path):
    sharp = subgrade.measure(str(fake_sub(tmp_path / "a.fit", sigma=1.6)))
    soft = subgrade.measure(str(fake_sub(tmp_path / "b.fit", sigma=3.2)))
    trailed = subgrade.measure(str(fake_sub(tmp_path / "c.fit", sigma=1.6, elong=3.0)))
    few = subgrade.measure(str(fake_sub(tmp_path / "d.fit", stars=20)))
    assert sharp["stars"] > 100 and sharp["hfr"] and sharp["snr"] > 10
    assert soft["hfr"] > 1.5 * sharp["hfr"]
    assert trailed["ecc"] > subgrade.MAX_ELONGATION > sharp["ecc"]
    assert few["stars"] < 0.3 * sharp["stars"]
    assert sharp["sky"] == pytest.approx(40, abs=3)
    from datetime import datetime, timezone

    assert sharp["taken"] == datetime(2026, 12, 16, 3, tzinfo=timezone.utc).timestamp()  # DATE-OBS is UTC


# ---- judging ---------------------------------------------------------------


def sub(i, stars=2000, hfr=1.6, ecc=0.46, snr=60.0, sky=30.0, verdict="pending", start=NOW - 5 * HOUR):
    return {"file": f"s{i:04}.fit", "taken": start + i * 40, "stars": stars, "hfr": hfr, "ecc": ecc,
            "snr": snr, "sky": sky, "noise": 20.0, "verdict": verdict}  # fmt: skip


def judged(subs, history=()):
    return {s["file"]: (v, why, grade) for s, v, why, grade, _ in subgrade.decide(subs, list(history), NOW)}


def test_good_subs_pass_and_are_graded():
    subs = [sub(i) for i in range(40)]
    out = judged(subs)
    assert len(out) == 40 and all(v == "good" and g == "A" for v, _, g in out.values())


def test_a_passing_cloud_fails_against_its_neighbours():
    subs = [sub(i) for i in range(40)]
    subs[20] = sub(20, stars=700, sky=60.0, snr=25.0)
    v, why, grade = judged(subs)["s0020.fit"]
    assert v == "rejected" and grade == "F" and "cloud" in why and "sky" in why and "snr" in why


def test_a_soft_night_fails_against_the_targets_history():
    history = [sub(i, verdict="good", start=NOW - 30 * HOUR) for i in range(60)]
    tonight = [sub(i, hfr=2.2) for i in range(40)]  # every sub soft, so neighbours agree
    out = judged(history + tonight, history)
    assert all(v == "rejected" and why == ["focus"] for v, why, _ in out.values())


def test_a_slow_fade_towards_the_horizon_is_kept():
    subs = [sub(i, stars=int(2000 - 25 * i), hfr=1.6 + 0.004 * i) for i in range(48)]
    out = judged(subs)
    assert all(v == "good" for v, _, _ in out.values())


def test_trailed_stars_fail():
    subs = [sub(i) for i in range(30)]
    subs[10] = sub(10, ecc=0.75)
    assert judged(subs)["s0010.fit"][1] == ["trail"]


def test_waits_for_neighbours_until_the_run_is_over():
    recent = [sub(i, start=NOW - 600) for i in range(10)]
    out = judged(recent)
    assert len(out) == 3  # only the first three have seven subs after them
    old = [sub(i, start=NOW - 3 * HOUR) for i in range(10)]
    assert len(judged(old)) == 10


def test_folder_target_matches_the_session_log():
    assert subgrade.folder_target("Ngc 7000_mosaic_sub") == "ngc 7000"
    assert subgrade.folder_target("M 33 Triangulum Galaxy_sub") == "m 33 triangulum galaxy"
    assert subgrade.folder_target("M 33") is None


# ---- counting --------------------------------------------------------------


def test_failed_subs_leave_the_counted_hours_and_can_cloud_a_run():
    row = {"stacked": 120, "dropped": 0, "exposure_s": 30.0, "subs_rejected": 20}
    assert good_frames(row) == 100 and run_hours(row) == pytest.approx(100 * 30 / 3600)
    target = Target(id="M 42", name="M 42", ra=5.5, dec=-5.4)
    cloudy = {**row, "subs_rejected": 60, "wall_s": 3600}
    assert unusable_reason(target, cloudy) == "cloudy, 50% of frames dropped or failed"
    assert unusable_reason(target, {**row, "wall_s": 3600}) is None


# ---- a pass ----------------------------------------------------------------


def grader_setup(tmp_path, n=30, bad=(12,), start="2026-12-16T03:00:00"):
    dest = tmp_path / "Seestar"
    folder = dest / "M 42_sub"
    numbers = {}
    t0 = np.datetime64(start)
    for i in range(n):
        taken = str(t0 + np.timedelta64(40 * i, "s"))
        name = f"Light_M 42_30.0s_IRCUT_{i:04}.fit"
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"sub {i}".encode())
        (folder / name.replace(".fit", ".jpg")).write_bytes(b"jpg")
        (folder / name.replace(".fit", "_thn.jpg")).write_bytes(b"thn")
        os.utime(path, (NOW - 10 * HOUR, NOW - 10 * HOUR))
        from datetime import datetime, timezone

        when = datetime.fromisoformat(taken).replace(tzinfo=timezone.utc).timestamp()
        numbers[name] = {"taken": when, "exposure": 30.0, "wide": 0, "sky": 30.0, "noise": 20.0,
                         "stars": 300 if i in bad else 2000, "hfr": 1.6, "ecc": 0.46, "snr": 60.0}  # fmt: skip
    started = numbers[min(numbers)]["taken"]
    log_path = tmp_path / "sessions.json"
    log_path.write_text(json.dumps([{
        "target": "m 42", "name": "M 42", "night": "2026-12-15", "started": started - 30,
        "stacked": n, "dropped": 0, "wall_s": n * 40, "exposure_s": 30.0, "scale": 1.0,
        "last_seen": started + n * 40,
    }]))  # fmt: skip
    log = SessionLog(str(log_path), cycle_hours=lambda scale: 1.0)
    settings = replace(Settings(), offload_enabled=True, offload_dir=str(dest))
    manifest = offload.Manifest(str(tmp_path / "offload.db"))
    grades = subgrade.Grades(str(tmp_path / "subs.db"))
    grader = subgrade.SubGrader(
        grades, lambda: settings, session_log=log, manifest=manifest, clock=lambda: NOW,
        measure_fn=lambda path: numbers[os.path.basename(path)], workers=2,
    )  # fmt: skip
    return dest, folder, log, manifest, grades, grader


def test_a_pass_moves_failed_subs_out_and_counts_them_against_the_run(tmp_path):
    dest, folder, log, manifest, grades, grader = grader_setup(tmp_path)
    bad = "Light_M 42_30.0s_IRCUT_0012.fit"
    manifest.put("share", f"M 42_sub/{bad}", size=6, mtime=1.0, sha256="x", dest=str(folder / bad),
                 copied_at=1.0, deleted_at=None, conflict=None)  # fmt: skip
    done = grader.run()
    assert done["measured"] == 30 and done["rejected"] == 1 and done["good"] == 29
    rejected = tmp_path / "Seestar Rejected" / "M 42_sub"
    assert (rejected / bad).exists() and (rejected / bad.replace(".fit", ".jpg")).exists()
    assert (rejected / bad.replace(".fit", "_thn.jpg")).exists()
    assert not (folder / bad).exists()
    assert "cloud" in (tmp_path / "Seestar Rejected" / "rejected.log").read_text()
    # the storage manager's record follows the move
    assert manifest.get("share", f"M 42_sub/{bad}")["dest"] == str(rejected / bad)
    row = log.rows()[0]
    assert row["subs_graded"] == 30 and row["subs_rejected"] == 1
    assert good_frames(row) == 29
    # a second pass finds nothing new
    assert grader.run()["measured"] == 0


def test_a_failed_sub_copied_back_in_is_removed(tmp_path):
    dest, folder, log, manifest, grades, grader = grader_setup(tmp_path)
    grader.run()
    bad = "Light_M 42_30.0s_IRCUT_0012.fit"
    (folder / bad).write_bytes(b"sub 12")  # another copier brings it back
    os.utime(folder / bad, (NOW - HOUR, NOW - HOUR))
    assert grader.run()["duplicates"] == 1
    assert not (folder / bad).exists()


def test_off_or_not_moving(tmp_path):
    dest, folder, log, manifest, grades, grader = grader_setup(tmp_path)
    grader._settings = lambda: replace(Settings(), offload_dir=str(dest), subgrade_move=False)
    grader.run()
    assert (folder / "Light_M 42_30.0s_IRCUT_0012.fit").exists()
    assert log.rows()[0]["subs_rejected"] == 1  # still not counted
    grader._settings = lambda: replace(Settings(), offload_dir=str(dest), subgrade_enabled=False)
    assert grader.run() == {}


def test_storage_manager_does_not_copy_a_moved_sub_again(tmp_path):
    share = tmp_path / "EMMC" / "MyWorks"
    sub_path = share / "M 42_sub" / "Light_1.fit"
    sub_path.parent.mkdir(parents=True)
    sub_path.write_bytes(b"sub")
    os.utime(sub_path, (NOW - 2 * HOUR, NOW - 2 * HOUR))
    dest = tmp_path / "Seestar"
    dest.mkdir()
    s = replace(Settings(), offload_enabled=True, offload_dir=str(dest), offload_keep_h=24.0, discord_image_dir=str(share))
    manifest = offload.Manifest(str(tmp_path / "offload.db"))
    o = offload.Offloader(manifest, lambda: s, lambda: str(share), busy=lambda: False,
                          free_gb=lambda p: 50.0, clock=lambda: NOW)  # fmt: skip
    o.run_pass()
    copy = dest / "M 42_sub" / "Light_1.fit"
    moved = tmp_path / "Seestar Rejected" / "M 42_sub" / "Light_1.fit"
    moved.parent.mkdir(parents=True)
    os.replace(copy, moved)
    manifest.relocate(str(copy), str(moved))
    o.run_pass()
    assert not copy.exists()  # not copied again
    # and the scope's copy is still cleared once old enough, checked against the moved one
    o._clock = lambda: NOW + 30 * HOUR
    o.run_pass()
    assert not sub_path.exists()
