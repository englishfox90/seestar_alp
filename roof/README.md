# Roof automation (fork-only)

Runs one stored schedule whenever an ASCOM Alpaca safety monitor reads the roof
safe and it's dark, and stops + parks when it isn't. Page: `http://localhost:5432/roof`.

## Setting up

Everything is on the Automation page (`/roof`); nothing needs editing by hand.

1. **Site location.** Set latitude and longitude on the Config page (linked from
   Roof safety). Without it, it never counts as dark.
2. **Safety monitor.** Under Roof safety, press **Find safety monitors** and **Use**
   the one that gates your roof, or enter its Alpaca address and device number.
   **Test** shows what it reads now. Any Alpaca SafetyMonitor works:
   - [PFR Sentinel](https://github.com/englishfox90/PFRSentinel) 3.8 or later: turn on
     Enable ML Analysis and Alpaca Safety Monitor in its ML Models card (Image
     Processing tab). It serves `http://127.0.0.1:11111`, device 0, by default.
   - Hardware or software with its own Alpaca server.
   - A classic ASCOM driver on Windows, served on the network with ASCOM Remote.
   - The ASCOM Alpaca Simulators' SafetyMonitor, to try it all out safely.
3. **PFR Sentinel web server (optional).** Turn on Enable Web Server in PFR
   Sentinel (Web Server card, Output Settings tab), then enter its address here (default
   `http://127.0.0.1:8080`) for the pier camera on Tonight and its weather in dew
   control. Leave it blank otherwise; dew control then uses the Open-Meteo forecast.
   A plain webcam image URL works for the pier camera too.
   **Starfront building** and the **scope's MyWorks folder** are set just below.
4. **Pick what to image** under Image source, then **Enable automation**.
5. It starts in a **dry run**, logging what it would do. **Go live** appears once the
   site is set and the safety monitor answers; **Back to dry run** is always there
   when no session is running.

The safety monitor reads unsafe whenever it doesn't answer, isn't connected or says
anything but safe, so a missing or broken one keeps the scope parked.

## Behaviour

| Situation | What happens |
|---|---|
| Roof safe for `start_settle_s`, sun below `sun_max_deg`, and a target above `min_target_alt_deg` | Opens the arm (never polar aligns), imports and starts the selected schedule at the first target that's high enough |
| Roof opens before dark | Waits, parked, until the sun drops below `sun_max_deg` |
| Current target falls below `min_target_alt_deg` | Skips to the next item. A skipped target doesn't come back that night |
| Roof unsafe for `stop_grace_s` | Stops + parks, even a session started elsewhere |
| Roof safe again, same night | Resumes at the interrupted item, which runs its full time again |
| Next night | Starts from item 1 |
| Sun rises above `sun_max_deg` | Stops + parks |
| Schedule finishes | Parks and waits for the next night |
| Stop + Park button, or scheduler stopped elsewhere | Holds until Start or the next night |
| Start button | Ignores the roof until it next reads safe, but still requires dark and a high enough target |
| Target list selected | Each start plans the rest of the night from the list instead of resuming, and the plan ends at any gap of 30 min or more; it parks, then replans when the next target is due |
| Plan from the target list ends early | Under half its planned time means a target failed: alarm, and done until Start or the next night. At most 8 runs a night |
| Different schedule selected | Applies at the next start; clears the resume point and the "finished tonight" state |
| Framed target stacks at the wrong scale or angle | The device stops the stack and retries once without autofocus. If it still doesn't hold, the item is skipped and the schedule moves on. Each outcome raises an alarm that stays on Tonight, and the steps go in `roof_framing_diag.log` |
| Session started elsewhere, roof safe | Left alone |

The dew heater uses the smaller margin from Sentinel's weather and Open-Meteo, stays
on if neither answers, and turns off when a session ends. Both are regional
estimates, not a sensor at the scope.

Nights change at local solar noon. Hold, finished and resume state are kept in
`roof_state.json` beside config.toml, so an ALP restart doesn't forget them.

## Config

In `device/config.toml`. Site lat/long come from `[seestar_initialization]`.

```toml
[roof]
enabled = false         # also the page's toggle
dry_run = true          # only a literal false arms it; deliberately not on the page
schedule = ""           # .json name in schedule/; also the page's selector
device_num = 1
sentinel_url = "http://127.0.0.1:11111"
safety_device = 0
sun_max_deg = -18.0     # astronomical darkness; also parks when the sun rises past it
min_target_alt_deg = 20.0  # 0 turns this off
dew_enabled = false     # automatic dew heater during sessions
dew_on_margin_c = 4.0   # on when temperature minus dew point falls to this
dew_off_margin_c = 6.0  # off when it rises to this
dew_power = 30          # percent
dew_sentinel_url = "http://127.0.0.1:8080/status"
poll_s = 10
start_settle_s = 120
stop_grace_s = 30
discord_enabled = false # post the night's imaging events to Discord; also the page's toggle
discord_muted = []      # alert kinds switched off; also the page's switches
site_building = 0       # Starfront building number: its public roof state and camera on Tonight; 0 is off
discord_image_dir = ""  # the scope's MyWorks folder (e.g. a mounted share): stacked-image alerts
                        # and judging framed mosaics; "" turns both off
pier_image_url = "http://127.0.0.1:8080/latest"   # PFR Sentinel's pier camera, for Tonight
pier_status_url = "http://127.0.0.1:8080/status"
offload_enabled = false # storage manager: copy MyWorks off the scope (Automation page)
offload_dir = ""        # where the copies go; the Rejected folder is left alone
offload_delete = true   # clear a file off the scope once its copy reads back with the same SHA-256
offload_keep_h = 24     # ...and it is this old; below storage_alert_gb free, sooner (never the last hour)
```

A new install copies `device/config.toml.example` to `device/config.toml` on first
start, so this section is already there, switched off. Your schedules (`schedule/*.json`),
plans (`plans/`), `config.toml` and the automation's state files stay on your machine:
they're git-ignored, and the app creates the state files itself.

Changes made on the Automation and Config pages apply at once. A hand edit to config.toml takes effect after a restart.

## Discord alerts

Posts what the scope is doing as the `Seestar` webhook user. It doesn't repeat what
Your safety monitor's own alerts cover the roof opening and closing (PFR Sentinel posts those, with weather and all-sky images).

| Event | When |
|---|---|
| Tonight's briefing | Before dark (60 min by default): roof forecast, dark hours, moon, dew, the plan with each target's goal progress, the scope's health, and a timeline picture of the night |
| Imaging session started / resumed | The schedule launches, with the targets ahead |
| Autofocus passed / failed / no usable fit | Each run during a session |
| Stacking *target* | The first frame is stacked; warns if focus isn't confirmed |
| Switching target | With the last target's frames; warns if it stacked nothing or was skipped |
| Imaging finished / stopped | With the reason (dawn, roof unsafe, Stop + Park, ...) and frames per target |
| Arm parked | The firmware confirms it |
| Not imaging yet | 30 min into the dark with no session, and why |
| Night report | At dawn: per target frames, dropped frames and goal progress; roof open hours against the forecast; the night's alarms; the next night's outlook and plan; and the night's stacks in one picture (needs the MyWorks folder) |
| Lost / back in contact | No reply from the scope for 2 min during a session |
| Seestar alarm | Anything the automation raises as an alarm, such as a park it can't confirm |
| Battery low / stopped charging | Battery under your limit while not charging, or charging stops (power lost) |
| Overheating | The scope or its battery reports overheating |
| Storage low | Free space under your limit |
| Dew point reached | The air at its dew point for 15 minutes with the heater on |

Cards show their details as fields, and a footer with the scope's battery, temperature
and free space. **Send briefing now** posts the coming night's briefing straight away.
The briefing time and the battery and storage limits are set below the switches.

Set it up under **Discord alerts** on the Automation page: paste the webhook, send a test,
turn alerts on, and choose which kinds post. Alarms and lost contact always post. Changes
apply without a restart. The page also shows whether the last alert got through, since
the last restart.

The choices are `discord_enabled` and `discord_muted` under `[roof]` in config.toml. The
webhook goes in `device/discord_webhook.txt`, because support bundles include config.toml,
and the page never shows it again after saving. `.venv/bin/python -m roof.alerts --test`
posts a test from the command line. Posting never holds up the automation loop, and a
message that still can't be sent after three tries is logged and dropped.

## Service

```
roof/service.sh install     # start now and at every boot (asks for your password);
                            # refuses while imaging; --force overrides
roof/service.sh status
roof/service.sh logs        # follow roof_automation.log
roof/service.sh restart     # refuses while imaging; --force overrides
roof/service.sh stop
```

`run.sh` waits for the `[network] ip_address` to exist before starting, so binding to
a ZeroTier address survives a reboot.

Build the venv from `/opt/homebrew/bin/python3.13`. Under launchd, macOS gave the
Intel Python in `/usr/local` "No route to host" reaching the scope.

## Upstream merges

```
git fetch upstream && git merge upstream/main
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pytest tests/test_roof.py -q
```

Upstream files touched: one hook in `FrontMain.start` (`front/app.py`), and in
`front/templates/nav.html` one line for the badge and one menu entry for Target List. Everything else is new files.

## Files

- `automation.py`: the loop and every decision
- `scope.py`: device calls, plus the dry-run stand-in
- `sentinel.py`, `sun.py`: the two gates
- `schedule_tools.py`: listing, validation, app-plan conversion
- `web.py`: page, buttons and badge
- `queue.py`, `queue_web.py`: the target list and its page, `/targets`
- `planner.py`: picks targets for a night (`python -m roof.planner --nights 7`)
- `dashboard.py`: `/dashboard`, including tonight's plan and goal progress from the list
- `sessions.py`: what was actually stacked, kept in `roof_sessions.json`
- `alerts.py`: Discord alerts, tracking kept in `roof_alerts.json`; its controls are in `web.py`
- `night_history.py`: when the roof read safe or unsafe, kept in `roof_night_history.json`
- `night_web.py`: read-only roof history, morning summary and inline image routes
