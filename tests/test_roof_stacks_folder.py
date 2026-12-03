"""The scope's MyWorks folder: missing or empty means its share isn't connected.

On 2026-11-18 the folder was gone all night. Every Stacked card went without its
picture, two framed runs were judged on length instead of their image, and nothing
said why.
"""

from types import SimpleNamespace

from roof import alerts as roof_alerts
from roof.alerts import FolderWatch, folder_state
from roof.scope import ScopeState
from roof.sessions import COVERAGE_GIVE_UP_S, COVERAGE_RECHECK_S, SessionLog
from tests.test_roof_alerts_rich import NIGHT, Clock, _alerts, _observe
from tests.test_roof_queue import _ended_run, framed

# ---- folder_state ----------------------------------------------------------------------


def test_no_folder_set_is_off():
    assert folder_state("") == "off"


def test_a_folder_that_is_gone_is_missing(tmp_path):
    assert folder_state(str(tmp_path / "unmounted")) == "missing"


def test_an_empty_mount_point_is_empty_even_with_finder_litter(tmp_path):
    (tmp_path / ".DS_Store").write_bytes(b"")
    assert folder_state(str(tmp_path)) == "empty"


def test_a_folder_with_targets_is_ok(tmp_path):
    (tmp_path / "M 42").mkdir()
    assert folder_state(str(tmp_path)) == "ok"


def test_a_home_relative_folder_is_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "MyWorks" / "M 42").mkdir(parents=True)
    assert folder_state("~/MyWorks") == "ok"


# ---- FolderWatch -----------------------------------------------------------------------


class Runs:
    """Holds the watch's checks until a test runs them, as its thread would."""

    def __init__(self):
        self.waiting = []

    def __call__(self, fn):
        self.waiting.append(fn)

    def finish(self):
        while self.waiting:
            self.waiting.pop(0)()


def _watch(folder="/share", answer="ok", every_s=300):
    clock, runs, checks = Clock(), Runs(), []
    where = {"folder": folder}

    def check(directory):
        checks.append(directory)
        return answer() if callable(answer) else answer

    watch = FolderWatch(lambda: where["folder"], every_s=every_s, clock=clock, check=check, run=runs)
    return watch, clock, runs, checks, where


def test_the_watch_answers_at_once_and_checks_on_its_own_thread():
    watch, _, runs, checks, _ = _watch(answer="missing")
    assert watch.state() == "unknown"
    assert checks == []  # nothing looked at the folder on the caller's thread
    runs.finish()
    assert watch.state() == "missing"


def test_the_watch_checks_at_most_every_interval():
    answers = ["missing", "ok"]
    watch, clock, runs, checks, _ = _watch(answer=lambda: answers.pop(0))
    watch.state()
    runs.finish()
    for _ in range(5):
        watch.state()
    runs.finish()
    assert len(checks) == 1
    clock.t += 300
    watch.state()
    runs.finish()
    assert watch.state() == "ok"


def test_one_slow_check_at_a_time():
    watch, clock, runs, _, _ = _watch()
    watch.state()
    clock.t += 1000
    watch.state()
    assert len(runs.waiting) == 1  # the first hasn't answered, so no second is started


def test_a_changed_folder_is_checked_again_and_none_is_off():
    watch, _, runs, checks, where = _watch()
    watch.state()
    runs.finish()
    where["folder"] = "/other"
    assert watch.state() == "unknown"
    runs.finish()
    assert checks == ["/share", "/other"]
    where["folder"] = ""
    assert watch.state() == "off"
    assert runs.waiting == []


def test_a_check_that_raises_counts_as_missing():
    def boom(directory):
        raise OSError("share gone")

    runs = Runs()
    watch = FolderWatch(lambda: "/share", clock=Clock(), check=boom, run=runs)
    watch.state()
    runs.finish()
    assert watch.state() == "missing"


# ---- mounting the share again ------------------------------------------------------------


def _remounting_watch(back=True):
    """A watch whose folder is missing until a remount brings it back."""
    clock, runs, tries = Clock(), Runs(), []
    state = {"there": False}

    def check(directory):
        return "ok" if state["there"] else "missing"

    def remount(directory):
        tries.append(directory)
        state["there"] = back
        return back

    watch = FolderWatch(
        lambda: "/Volumes/EMMC Images/MyWorks", every_s=60, clock=clock, check=check, run=runs, remount=remount
    )
    return watch, clock, runs, tries


def test_a_missing_share_is_mounted_again():
    # 2026-11-28: the scope rebooted, its share dropped, and MyWorks stayed gone two nights.
    watch, _, runs, tries = _remounting_watch()
    watch.state()
    runs.finish()
    assert tries == ["/Volumes/EMMC Images/MyWorks"]
    assert watch.state() == "ok"


def test_a_share_that_wont_mount_is_tried_again_only_now_and_then():
    from roof.alerts import REMOUNT_EVERY_S

    watch, clock, runs, tries = _remounting_watch(back=False)
    for _ in range(5):
        watch.state()
        runs.finish()
        clock.t += 61
    assert len(tries) == 1
    assert watch.state() == "missing"
    clock.t += REMOUNT_EVERY_S
    watch.state()
    runs.finish()
    assert len(tries) == 2


def test_remount_asks_finder_for_the_scope_share_as_guest(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(roof_alerts.sys, "platform", "darwin")
    roof_alerts.remount_share(
        "/Volumes/EMMC Images/MyWorks", run=lambda args, **kw: calls.append(args), host=lambda: "10.0.0.1"
    )
    assert calls[-1] == ["osascript", "-e", 'mount volume "smb://guest:@10.0.0.1/EMMC%20Images"']


NINA = "/Users/astro/Library/Application Support/NINA Data Sync/seestar-share"
MOUNTED_BY_NINA = (
    f"//guest:@10.0.0.1/EMMC%20Images on {NINA} (smbfs, nodev, nosuid, read-only, noowners, mounted by astro)\n"
    "/dev/disk3s1 on / (apfs, local, journaled)\n"
)


def _mount_output(text):
    def run(args, **kw):
        run.calls.append(args)
        return SimpleNamespace(stdout=text if args == ["/sbin/mount"] else "")

    run.calls = []
    return run


def test_the_share_mounted_by_another_app_is_found_there(tmp_path, monkeypatch):
    # 2026-12-02: NINA Data Sync mounted the share under its own folder first, and
    # macOS wouldn't mount it at /Volumes as well: MyWorks looked gone all night.
    other = tmp_path / "seestar-share"
    (other / "MyWorks" / "M 42").mkdir(parents=True)
    # A share name no Mac running the tests has mounted at /Volumes.
    mounts = MOUNTED_BY_NINA.replace(NINA, str(other)).replace("EMMC%20Images", "Test%20Share%20x9")
    run = _mount_output(mounts)
    found = roof_alerts.share_elsewhere("/Volumes/Test Share x9/MyWorks", run=run, host=lambda: "10.0.0.1")
    assert found == str(other / "MyWorks")
    assert roof_alerts.share_elsewhere("/Volumes/Test Share x9/MyWorks", run=run, host=lambda: "10.0.0.9") is None


def test_mount_lines_name_where_and_whether_read_only():
    assert roof_alerts.share_mounts("EMMC Images", "10.0.0.1", MOUNTED_BY_NINA) == [(NINA, True)]
    assert roof_alerts.share_mounts("Other", "10.0.0.1", MOUNTED_BY_NINA) == []


def test_remount_lets_go_of_another_apps_mount_first(monkeypatch):
    monkeypatch.setattr(roof_alerts.sys, "platform", "darwin")
    run = _mount_output(MOUNTED_BY_NINA)
    roof_alerts.remount_share("/Volumes/EMMC Images/MyWorks", run=run, host=lambda: "10.0.0.1")
    assert ["/usr/sbin/diskutil", "unmount", NINA] in run.calls
    assert run.calls.index(["/usr/sbin/diskutil", "unmount", NINA]) < len(run.calls) - 1  # before mounting


def test_the_watch_follows_the_share_where_it_is_mounted():
    clock, runs = Clock(), Runs()
    watch = FolderWatch(
        lambda: "/Volumes/EMMC Images/MyWorks",
        clock=clock,
        check=lambda d: "ok" if d == "/elsewhere/MyWorks" else "missing",
        run=runs,
        remount=lambda d: False,
        elsewhere=lambda d: "/elsewhere/MyWorks",
    )
    watch.state()
    runs.finish()
    assert watch.state() == "ok"
    assert watch.path() == "/elsewhere/MyWorks"


def test_remount_leaves_folders_off_a_share_alone(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(roof_alerts.sys, "platform", "darwin")
    run = lambda args, **kw: calls.append(args)  # noqa: E731
    assert roof_alerts.remount_share(str(tmp_path / "MyWorks"), run=run, host=lambda: "10.0.0.1") is False
    assert roof_alerts.remount_share("", run=run, host=lambda: "10.0.0.1") is False
    assert roof_alerts.remount_share("/Volumes/EMMC Images/MyWorks", run=run, host=lambda: "") is False
    assert calls == []


# ---- judging framed runs -----------------------------------------------------------------


def _log(tmp_path):
    log = SessionLog(str(tmp_path / "s.json"))
    _ended_run(log, lapse=2 * 3600)
    return log, log.rows()[0]["last_seen"]


def test_an_unconnected_folder_never_gives_up_on_a_run(tmp_path):
    log, ended = _log(tmp_path)
    looked = []
    find = lambda d, n, e: looked.append(n)  # noqa: E731
    for state in ("missing", "empty", "unknown"):
        assert log.review("share", ended + COVERAGE_GIVE_UP_S * 2, folder=state, find=find) == 0
    assert "covered" not in log.rows()[0]
    assert looked == []


def test_once_connected_a_waiting_run_is_judged_by_its_image(tmp_path):
    log, ended = _log(tmp_path)
    log.review("share", ended + COVERAGE_GIVE_UP_S * 2, folder="missing", find=lambda d, n, e: None)
    judged = log.review(
        "share", ended + COVERAGE_GIVE_UP_S * 2, folder="ok", find=lambda d, n, e: "/x/s.jpg", measure=lambda p: 0.83
    )
    assert judged == 1
    row = log.rows()[0]
    assert row["covered"] is False and row["stack"] == "s.jpg"


def test_a_run_judged_on_length_is_judged_again_when_its_image_turns_up(tmp_path):
    log, ended = _log(tmp_path)
    log.review("share", ended + COVERAGE_GIVE_UP_S, folder="ok", find=lambda d, n, e: None)
    assert log.rows()[0]["covered"] is None
    assert log.progress(framed()).counted_hours > 0  # two hours, so its length counted
    judged = log.review(
        "share", ended + COVERAGE_GIVE_UP_S + 600, folder="ok", find=lambda d, n, e: "/x/s.jpg", measure=lambda p: 0.83
    )
    assert judged == 1
    assert log.rows()[0]["covered"] is False
    assert log.progress(framed()).counted_hours == 0  # its image shows holes


def test_a_run_judged_on_length_with_still_no_image_is_left_as_it_was(tmp_path):
    log, ended = _log(tmp_path)
    log.review("share", ended + COVERAGE_GIVE_UP_S, folder="ok", find=lambda d, n, e: None)
    assert log.review("share", ended + COVERAGE_GIVE_UP_S + 600, folder="ok", find=lambda d, n, e: None) == 0
    assert log.rows()[0]["covered"] is None


def test_an_old_run_judged_on_length_is_not_looked_at_again(tmp_path):
    log, ended = _log(tmp_path)
    log.review("share", ended + COVERAGE_GIVE_UP_S, folder="ok", find=lambda d, n, e: None)
    looked = []
    log.review("share", ended + COVERAGE_RECHECK_S, folder="ok", find=lambda d, n, e: looked.append(n))
    assert looked == []


def test_a_run_judged_by_its_image_is_not_judged_again(tmp_path):
    log, ended = _log(tmp_path)
    log.review("share", ended + 600, folder="ok", find=lambda d, n, e: "/x/s.jpg", measure=lambda p: 0.07)
    looked = []
    log.review("share", ended + 1200, folder="ok", find=lambda d, n, e: looked.append(n))
    assert looked == []


def test_with_no_folder_set_a_run_still_falls_back_to_length(tmp_path):
    log, ended = _log(tmp_path)
    assert log.review("", ended + COVERAGE_GIVE_UP_S, folder="off") == 1
    assert log.rows()[0]["covered"] is None


def test_without_a_watch_the_review_looks_at_the_folder_itself(tmp_path):
    log, ended = _log(tmp_path)
    assert log.review(str(tmp_path / "unmounted"), ended + COVERAGE_GIVE_UP_S) == 0
    assert "covered" not in log.rows()[0]


# ---- the warning ---------------------------------------------------------------------------


class Fixed:
    def __init__(self, state):
        self.value = state

    def state(self):
        return self.value


def _imaging(alerts, night=NIGHT):
    alerts.session_started("Target list", ["M 42"], 1, False, night)
    _observe(alerts, ScopeState(connected=True, sched_state="working"), dark=True, night=night)


WARNING = "Stacks folder not connected"


def _away(alerts, clock, night=NIGHT):
    """Imaging with the folder away, long enough for it to be reported."""
    _imaging(alerts, night)
    clock.t += roof_alerts.FOLDER_ALERT_AFTER_S
    _imaging(alerts, night)


def test_a_missing_folder_warns_once_a_night_while_imaging(tmp_path):
    folder, clock = Fixed("missing"), Clock()
    alerts, sender = _alerts(tmp_path, clock=clock, image_dir=lambda: "/Volumes/EMMC Images/MyWorks", folder=folder)
    _observe(alerts, ScopeState(connected=True), dark=False)
    assert WARNING not in sender.titles()  # not imaging yet
    _away(alerts, clock)
    _imaging(alerts)  # a second session the same night
    assert sender.titles().count(WARNING) == 1
    text = sender.find(WARNING)[1]
    assert "/Volumes/EMMC Images/MyWorks isn't there" in text
    _away(alerts, clock, night="2026-11-19")
    assert sender.titles().count(WARNING) == 2


def test_a_folder_away_for_a_moment_isnt_reported(tmp_path):
    folder, clock = Fixed("missing"), Clock()
    alerts, sender = _alerts(tmp_path, clock=clock, image_dir=lambda: "/share", folder=folder)
    _imaging(alerts)
    clock.t += roof_alerts.FOLDER_ALERT_AFTER_S - 60
    _imaging(alerts)
    folder.value = "ok"  # mounted again on a later check
    _imaging(alerts)
    clock.t += roof_alerts.FOLDER_ALERT_AFTER_S
    _imaging(alerts)
    assert WARNING not in sender.titles()


def test_an_empty_folder_warns_too(tmp_path):
    clock = Clock()
    alerts, sender = _alerts(tmp_path, clock=clock, image_dir=lambda: "/share", folder=Fixed("empty"))
    _away(alerts, clock)
    assert "/share is empty" in sender.find(WARNING)[1]


def test_a_folder_that_comes_back_and_goes_again_warns_again(tmp_path):
    folder, clock = Fixed("missing"), Clock()
    alerts, sender = _alerts(tmp_path, clock=clock, image_dir=lambda: "/share", folder=folder)
    _away(alerts, clock)
    folder.value = "ok"
    _imaging(alerts)
    folder.value = "missing"
    _away(alerts, clock)
    assert sender.titles().count(WARNING) == 2


def test_no_warning_when_connected_unset_still_checking_or_switched_off(tmp_path):
    for state, muted in (("ok", ()), ("off", ()), ("unknown", ()), ("missing", ("stacks_folder",))):
        alerts, sender = _alerts(tmp_path, image_dir=lambda: "/share", folder=Fixed(state), muted=muted)
        _imaging(alerts)
        assert WARNING not in sender.titles(), state


def test_the_warning_has_its_own_switch_on_the_page():
    assert "stacks_folder" in roof_alerts.KINDS


def test_a_stack_picture_is_held_while_the_folder_is_away_and_sent_when_back(tmp_path):
    folder = Fixed("missing")
    alerts, _ = _alerts(tmp_path, image_dir=lambda: "/share", folder=folder)
    photos = []
    alerts._sender.send_photo = lambda *a: photos.append(a)
    alerts._send_stack_image(SimpleNamespace(name="M 42", frames=10, started=0, summary=lambda: "10 frames"))
    assert photos == []
    alerts._send_held_photos()
    assert photos == []  # still away
    folder.value = "ok"
    alerts._send_held_photos()
    assert [p[0] for p in photos] == ["Stacked: M 42"]
    alerts._send_held_photos()
    assert len(photos) == 1  # sent once
