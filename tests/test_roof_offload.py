"""The storage manager: copy the scope's images here, check them, clear them off the scope."""

import os
from dataclasses import replace

import pytest

from roof import offload
from roof.config import Settings

HOUR = 3600
NOW = 1_800_000_000.0


def write(path, data=b"x" * 1000, age_s=48 * HOUR):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (NOW - age_s, NOW - age_s))
    return path


@pytest.fixture
def scope(tmp_path):
    share = tmp_path / "EMMC" / "MyWorks"
    share.mkdir(parents=True)
    dest = tmp_path / "local" / "Seestar"
    dest.mkdir(parents=True)
    return share, dest


def make(tmp_path, share, dest, busy=False, free_gb=50.0, **settings):
    s = replace(Settings(), offload_enabled=True, offload_dir=str(dest), discord_image_dir=str(share), **settings)
    holder = {"s": s, "busy": busy}
    o = offload.Offloader(
        offload.Manifest(str(tmp_path / "offload.db")),
        lambda: holder["s"],
        lambda: str(share),
        busy=lambda: holder["busy"],
        free_gb=lambda path: free_gb if "EMMC" in path else 500.0,
        clock=lambda: NOW,
    )
    return o, holder


def test_copies_checks_and_clears_old_files(tmp_path, scope):
    share, dest = scope
    stack = write(share / "M 42" / "Stacked_M 42.fit", b"stack")
    sub = write(share / "M 42_sub" / "Light_M 42_001.fit", b"sub" * 100)
    o, _ = make(tmp_path, share, dest)
    o.run_pass()
    assert (dest / "M 42" / "Stacked_M 42.fit").read_bytes() == b"stack"
    assert (dest / "M 42_sub" / "Light_M 42_001.fit").read_bytes() == b"sub" * 100
    assert not stack.exists() and not sub.exists()
    assert not (share / "M 42").exists()  # emptied folders go too
    assert share.exists()  # never the root
    totals = o.status()["totals"]
    assert totals["copied"] == 2 and totals["cleared"] == 2
    # the copy keeps the scope's modified time
    assert os.path.getmtime(dest / "M 42" / "Stacked_M 42.fit") == pytest.approx(NOW - 48 * HOUR)


def test_recent_files_are_copied_but_kept_for_the_hold_time(tmp_path, scope):
    share, dest = scope
    f = write(share / "M 42" / "a.fit", age_s=2 * HOUR)
    o, _ = make(tmp_path, share, dest, offload_keep_h=24)
    o.run_pass()
    assert (dest / "M 42" / "a.fit").exists() and f.exists()
    assert o.status()["run"]["held"] == 1


def test_files_still_being_written_are_left_alone(tmp_path, scope):
    share, dest = scope
    f = write(share / "M 42" / "a.fit", age_s=60)
    o, _ = make(tmp_path, share, dest)
    o.run_pass()
    assert not (dest / "M 42" / "a.fit").exists() and f.exists()


def test_nothing_is_cleared_while_imaging(tmp_path, scope):
    share, dest = scope
    f = write(share / "M 42" / "a.fit")
    o, holder = make(tmp_path, share, dest, busy=True)
    o.run_pass()
    assert (dest / "M 42" / "a.fit").exists() and f.exists()
    holder["busy"] = False
    o.run_pass()
    assert not f.exists()


def test_low_space_clears_early_even_while_imaging_but_not_the_last_hour(tmp_path, scope):
    share, dest = scope
    old = write(share / "M 42" / "old.fit", age_s=2 * HOUR)
    new = write(share / "M 42" / "new.fit", age_s=30 * 60)
    o, _ = make(tmp_path, share, dest, busy=True, free_gb=2.0, storage_alert_gb=5.0, offload_keep_h=24)
    o.run_pass()
    assert not old.exists()
    assert new.exists() and (dest / "M 42" / "new.fit").exists()


def test_copy_only_never_deletes(tmp_path, scope):
    share, dest = scope
    f = write(share / "M 42" / "a.fit")
    o, _ = make(tmp_path, share, dest, offload_delete=False)
    o.run_pass()
    assert (dest / "M 42" / "a.fit").exists() and f.exists()


def test_existing_identical_copy_counts_without_rewriting(tmp_path, scope):
    share, dest = scope
    f = write(share / "M 42" / "a.fit", b"same")
    write(dest / "M 42" / "a.fit", b"same", age_s=1)
    o, _ = make(tmp_path, share, dest)
    o.run_pass()
    assert not f.exists()
    assert o.status()["run"]["matched"] == 1


def test_different_copy_is_never_overwritten_and_the_scope_keeps_its_file(tmp_path, scope):
    share, dest = scope
    f = write(share / "M 42" / "a.fit", b"scope")
    write(dest / "M 42" / "a.fit", b"other")
    o, _ = make(tmp_path, share, dest)
    o.run_pass()
    o.run_pass()
    assert f.exists()
    assert (dest / "M 42" / "a.fit").read_bytes() == b"other"
    assert o.status()["totals"]["conflicts"] == 1


def test_a_copy_that_went_missing_is_not_trusted(tmp_path, scope):
    share, dest = scope
    f = write(share / "M 42" / "a.fit", age_s=2 * HOUR)
    o, holder = make(tmp_path, share, dest, offload_keep_h=24)
    o.run_pass()
    (dest / "M 42" / "a.fit").write_bytes(b"y" * 1000)  # same size, different bytes
    holder["s"] = replace(holder["s"], offload_keep_h=1)
    o.run_pass()
    assert f.exists()  # the copy no longer matches, so the scope's file stays


def test_a_file_the_scope_rewrote_is_copied_again_before_it_goes(tmp_path, scope):
    share, dest = scope
    f = write(share / "M 42" / "a.fit", b"v1", age_s=2 * HOUR)
    o, holder = make(tmp_path, share, dest, offload_keep_h=24)
    o.run_pass()
    write(f, b"v2-longer", age_s=30 * HOUR)
    (dest / "M 42" / "a.fit").unlink()  # the old copy is still v1; let the new one land
    o.run_pass()
    assert (dest / "M 42" / "a.fit").read_bytes() == b"v2-longer"
    assert not f.exists()


def test_rejected_folder_is_left_alone(tmp_path, scope):
    share, dest = scope
    r = write(share.parent / "Rejected" / "M 42" / "bad.fit", b"bad")
    o, _ = make(tmp_path, share, dest)
    o.run_pass()
    assert r.exists()
    assert not (dest.parent / "Seestar Rejected").exists()
    assert o.status()["totals"]["copied"] == 0


def test_mac_litter_is_ignored(tmp_path, scope):
    share, dest = scope
    write(share / "M 42" / "._a.fit")
    write(share / ".DS_Store")
    o, _ = make(tmp_path, share, dest)
    o.run_pass()
    assert not (dest / "M 42" / "._a.fit").exists()
    assert o.status()["totals"]["copied"] == 0


def test_turned_off_does_nothing(tmp_path, scope):
    share, dest = scope
    f = write(share / "M 42" / "a.fit")
    o, holder = make(tmp_path, share, dest)
    holder["s"] = replace(holder["s"], offload_enabled=False)
    o.run_pass()
    assert f.exists() and not (dest / "M 42").exists()


def test_share_missing_waits(tmp_path, scope):
    share, dest = scope
    share.rmdir()
    o, _ = make(tmp_path, share, dest)
    o.run_pass()
    assert o.status()["state"] == "waiting"


def test_destination_must_not_overlap_the_share(tmp_path, scope):
    share, dest = scope
    assert offload.check_destination(str(dest), [str(share)]) is None
    (share / "inner").mkdir()
    assert "overlaps" in offload.check_destination(str(share / "inner"), [str(share)])
    assert "isn't a folder" in offload.check_destination(str(tmp_path / "nope"), [str(share)])


def test_busy_reads_the_automation_status():
    assert offload.busy_from({"phase": "imaging"})
    assert offload.busy_from({"phase": "idle", "connected": True, "view_stage": "Stack"})
    assert not offload.busy_from({"phase": "idle", "connected": True, "view_stage": ""})
    assert not offload.busy_from({"phase": "idle", "connected": False, "view_stage": "Stack"})


def test_panel_without_a_status():
    p = offload.panel(Settings(), {})
    assert p["enabled"] is False and p["copied"] == 0


def test_page_renders_the_section(tmp_path):
    import jinja2

    env = jinja2.Environment(loader=jinja2.FileSystemLoader("front/templates"))
    html = env.get_template("partials/roof_offload.html").render(
        offload=offload.panel(replace(Settings(), offload_enabled=True, offload_dir="/x"), {"state": "idle"}),
        root_path="", page_root="/1/roof",
    )
    assert "Storage manager" in html and 'action="/1/roof/offload"' in html and "Run now" in html


def test_a_pass_reports_its_progress(tmp_path, scope):
    share, dest = scope
    write(share / "M 42" / "a.fit", b"a" * 3000)
    write(share / "M 42" / "b.fit", b"b" * 1000)
    o, _ = make(tmp_path, share, dest)
    seen = []
    real = o._copy

    def spy(*args):
        seen.append(offload.progress(o.status(), now=NOW))
        return real(*args)

    o._copy = spy
    o.run_pass()
    assert seen[0]["running"] and seen[0]["headline"].startswith("File 1 of 2")
    assert seen[1]["fraction"] == pytest.approx(1.0)
    run = o.status()["run"]
    assert run["found"] == 2 and run["done"] == 2 and run["read_bytes"] == 4000
    done = offload.progress(o.status(), now=NOW)
    assert not done["running"] and "2 copied" in done["counts"] and "2 cleared off the scope" in done["counts"]


def test_progress_in_words():
    listing = offload.progress({"state": "listing", "run": {"found": 4210}})
    assert listing["running"] and "4,210 found" in listing["headline"]
    copying = offload.progress(
        {"state": "copying", "action": "copying", "current": "M 42/a.fit", "current_size": 100, "current_bytes": 25,
         "run": {"files": 10, "done": 3, "bytes": 4 * 1024**3, "done_bytes": 1024**3, "listed_at": 0, "read_bytes": 50 * 1024**2}},
        now=10,
    )
    assert copying["headline"] == "File 3 of 10 (1.0 of 4.0 GB)"
    assert copying["fraction"] == 0.25 and copying["file_fraction"] == 0.25
    assert copying["file"] == "Copying: M 42/a.fit" and "5.0 MB/s" in copying["detail"]
    assert not offload.progress({"state": "idle"})["running"]


def test_status_fragment_renders_progress(tmp_path):
    import jinja2

    env = jinja2.Environment(loader=jinja2.FileSystemLoader("front/templates"))
    s = replace(Settings(), offload_enabled=True, offload_dir="/x")
    html = env.get_template("partials/roof_offload_status.html").render(
        offload=offload.panel(s, {"state": "listing", "run": {"found": 12}}))
    assert "12 found so far" in html
    html = env.get_template("partials/roof_offload_status.html").render(
        offload=offload.panel(s, {"state": "copying", "current": "a.fit", "action": "copying", "current_size": 10,
                                  "current_bytes": 5, "run": {"files": 2, "done": 1, "bytes": 10, "done_bytes": 5}}))
    assert "File 1 of 2" in html and "ssc-bar__fill" in html and "Copying: a.fit" in html
    page = env.get_template("partials/roof_offload.html").render(offload=offload.panel(s, {}), root_path="", page_root="/1/roof")
    assert 'hx-get="/1/roof/offload/status"' in page
