# WifiPicker

Windows 10/11 tray app that keeps you on the best of your saved Wi-Fi networks.
It only uses networks you already saved in Windows and never reads passwords.

## Setup

```powershell
py -3 -m venv .venv
.venv\Scripts\activate
pip install -e .[dev]
python -m pytest
```

## First steps (do these before trusting auto-switching)

```powershell
wifipicker-cli list                     # saved profiles, current connection, visible networks
wifipicker-cli aps                      # per-access-point signal, band, channel, congestion, link rates
wifipicker-cli probe --speed            # one quality check (< 5 s)
wifipicker-cli switch-gap "Other SSID" --back   # risk test: how long the internet drops
```

`switch-gap` reports the worst gap and whether profile order / connection modes changed.
3 s or less: idle-only testing is fine. 10 s or more: plan on a second USB adapter.

## Run

```powershell
pythonw -m wifipicker        # tray app
.\build.ps1                  # runs tests, then builds dist\WifiPicker.exe and dist\wifipicker-cli.exe
```

On the first launch of the built exe, a Welcome dialog offers **Start WifiPicker when I sign in to Windows** (checked by default; the checkbox is disabled when running from source). Clicking Start or simply closing the dialog marks setup as done. Launch WifiPicker again while it is running and the live **Status** window opens instead of starting a second copy.

Tray menu:
- **Status…** opens a small live window: current state, quality/score/latency/loss, the current access point (BSSID), band/channel, dBm and link rates when the backend reports them, the latest note, and the last network switch.
- **Check now** runs a check immediately (and checks only while Paused).
- **Pause** stops switching and sweeps while still probing occasionally.
- **Undo last switch** goes back to the previous network within 5 minutes of a switch. Clicking the switch notification does the same. Undo also starts the manual-choice grace period.
- **Networks (allow / deny)…** limits which saved profiles may be joined. Deny always wins; if any network is allowed, only allowed networks are used.
- **Settings…** changes thresholds and intervals (saved to the config file), toggles switch notifications, configures **Access points** steering (on/off, signal gap, checks in a row, cooldown), pauses optional tests on metered connections or low battery, and turns **Start with Windows** on or off.
- **Open log folder** and **Quit**.

Wi-Fi backend: the app talks to Windows directly through `wlanapi.dll`, which works the same in every Windows language, reports exact signal and channel, extra per-access-point details (band, dBm, link rates), and can target one access point when steering. If it fails to load it falls back to `netsh`; steering is skipped there because `netsh` cannot choose a specific access point. The CLI prints which backend it is using.

## How it decides

Defaults are shown; most values are adjustable in **Settings…** or `config.json`.

- **Normal probing** every 45 s (TCP connect to 1.1.1.1 / 8.8.8.8 / 9.9.9.9, captive-portal check, small speed test every 10th probe — skipped while paused by metered data or low battery).
- **Degraded but working networks** (probes succeed, quality is below `bad_quality` 40):
  - Needs 3 bad checks in a row, an alternative with recent test history that scores at least 30% higher (and at least `min_good_score` 50), outside the 15-minute switch cooldown.
  - Switches only while the computer is idle (no recent input, no fullscreen/presenting app, low adapter traffic) and not in the manual-choice grace period.
  - While idle and the bad streak is still building, probes are repeated every ~5 s, so a switch typically happens in 10–15 s instead of minutes. If held, the Status note says `Better network found, switch held: <reason>` and probing returns to the normal interval.
- **Emergency: truly broken connection** (no endpoint reachable or a captive portal):
  - Switches on the first failed check, even while you are active, inside the manual-choice grace period, or inside the switch cooldown.
  - Calls (microphone/camera in use) and VPNs still block the switch. The Status note says `Connection is down, switch held: <reason>` and rechecks every ~5 s so it can react as soon as the call/VPN ends.
  - After any connection WifiPicker makes, or a manual/external network change, an **8 s settle window** ignores hard-failure probes (retries every ~3 s) instead of writing them to history or counting them as a bad streak. This avoids DHCP/route races right after connecting from triggering a false emergency. The Status state shows `Connected · Settling` with the note `Waiting for the connection to settle`.
  - If the connection is down and no tested alternative is usable, WifiPicker runs the bounded idle-test sweep immediately even while you are active or in the manual grace period. Each round tests at most `max_tests_per_sweep` (2) untested/stale visible alternatives; failed targets are recorded and not retried until stale, while remaining untested ones are tried on the next ~5 s check.
- **Manual network choice**: if the connected profile changes without WifiPicker doing it, it treats that as your choice and pauses non-emergency switching and idle sweeps for `manual_grace_s` (default 30 min, configurable 0–360 min; 0 disables). The Status note says `Better network found, switch held: manual network choice`. Emergency switching still overrides it, and a successful switch by WifiPicker clears it.
- **Idle testing**: while you are idle and not in manual grace, at most every 30 min (and only if the last sweep is older than `sweep_interval_s`), WifiPicker tests up to 2 saved networks with no history or stale history (older than 6 h; failed attempts are retried on the next sweep rather than treated as good for 6 h). It stays on the best one only if it meets the normal margin, otherwise it returns to the origin network. An interrupted sweep never moves to a better network; if a call/VPN blocks the return, it returns as soon as the block clears. On quit, a pending return is restored even if a call/VPN is still active, unless you manually changed networks. Idle sweeps are skipped while tests are paused (metered/low battery); a skipped round does not advance the sweep clock.
- **Metered & battery awareness**: optional test traffic pauses instead of spending data or power; light probes, degraded/emergency switching, pending returns, and undo keep working.
  - On a **metered connection** (Windows connection cost `Fixed` or `Variable`, or approaching/over the data limit) with `avoid_metered_data` on (default): no speed-test downloads anywhere (periodic, sweep, or switch verification) and no normal idle sweeps. When an idle round would otherwise have run, the Status note reads `…; idle testing paused: metered connection`. Emergency switching and the emergency sweep still run, just without speed tests.
  - On **low battery** (unplugged and battery at or below `battery_pause_pct`, default 20%; 0 disables): the same pause applies and the note reads `…; idle testing paused: battery 15%`. Desktops and unknown battery state are unaffected.
  - Unknown connection cost or a failed query fails open (normal behavior). The connection cost is read from Windows via a hidden PowerShell/WinRT call (~0.5 s), cached for 5 minutes, refreshed when the connection changes, and invalidated by **Check now** or resume.
- **AP-aware steering (same-SSID mesh / extenders)**: on networks with several access points sharing one SSID, while idle and outside manual grace it watches for another BSSID of the current SSID that is clearly stronger.
  - It becomes eligible when a target access point is at least `steer_signal_gap` (20%) stronger than the connected one, in `steer_checks_in_row` (2) checks in a row. Ties prefer 5/6 GHz over 2.4 GHz, then a less-congested channel (fewer visible BSSIDs on the same band/channel), then the stronger signal, then BSSID order.
  - Steering only happens on a check where no SSID switch, emergency, switch attempt, or idle sweep ran, and never during a call/VPN or manual grace. While held, the Status note says `Stronger access point found, steer held: <reason>`.
  - It reconnects to that BSSID through the native backend and confirms the new access point; Status then shows `Steered to a stronger access point (signal X% → Y%)` and the new AP details. The same 8 s settle window applies. Steering sends no notification, adds no undo entry, does not record a network switch or start the global switch cooldown, and needs no speed test.
  - Steering waits `steer_cooldown_s` (10 min by default, 60 s–24 h) before the next steer; targets that fail or are ignored by Windows are benched for the same cooldown. Emergency switching and SSID switching always keep priority and never steer. The `netsh` fallback skips steering.
- **Switch verification**: after joining the winner it probes it (with a speed test unless tests are paused) and rolls back if the target failed its test or scored worse than the old network. Failed targets are benched for the cooldown period and failed/rolled-back switches do not start the global switch cooldown.
- **Safety rules**: ignores open/WEP profiles, networks whose visible security differs from the saved profile (and warns about possible fakes), deny-listed networks, networks outside the allow list, and signals below `min_signal` 30%.

## Reliability and lifecycle

- A Wi-Fi backend error is caught, shown as `Wi-Fi backend error, retrying`, recovers the backend handle, and retries after 5 s instead of stopping the scheduler.
- Windows WLAN notifications (connect/disconnect/roam) and resume from sleep wake the scheduler for an early check. Failures to register notifications are logged and ignored; the normal timer still works.
- Second launches signal the running instance over a local channel to show its Status window.
- Profile/network list reads are cached for 10 minutes, and a missing/failed notification path never breaks startup.
- The Windows connection-cost query runs hidden (`CREATE_NO_WINDOW`) with a timeout; missing PowerShell, errors, or unparsable output are logged at debug level and treated as unmetered.
- Data lives in `%LOCALAPPDATA%\WifiPicker` (`config.json`, `history.sqlite3`, `wifipicker.log`, `setup_done`).

## Manual verification checklist

- [ ] `python -m pytest -q` passes (currently 166 tests) and `python -m compileall -q src tests` is clean.
- [ ] First launch from the built exe shows the Welcome dialog with the sign-in checkbox checked and enabled; closing it still marks setup done and it does not appear again. Launching a second copy opens the Status window.
- [ ] On a good network, Status shows `Connected · Good`; probes stay on the normal interval with no switching or hold notes.
- [ ] On a working but slow network, with a better saved alternative already tested: when idle, Status shows the bad streak building (`1/3`, `2/3`) with ~5 s rechecks and switches quickly; while typing/moving the mouse, Status shows `Better network found, switch held: recent keyboard or mouse input` and does not switch; during a call or VPN, it is held with that reason.
- [ ] On a broken connection (cable/adapter/Wi-Fi disabled or a captive portal), WifiPicker switches after the settle window even while active or in manual grace. During a call/VPN the note reads `Connection is down, switch held: …` and the switch happens within ~5 s after the call/VPN clears.
- [ ] With the connection down and only untested saved alternatives visible, the emergency sweep tests them immediately even while active; the Status note reports `Emergency test: …` and does not retry failed alternatives every check.
- [ ] Manually pick a different saved network (or click Undo): Status holds non-emergency switches with `manual network choice`, idle sweeps are skipped, and an emergency still switches. After the grace period expires (or after setting it to 0 in Settings) normal optimization resumes. Settings displays the default as 30 min with a 0–360 min range.
- [ ] Right after a connect/manual change, simulate a temporary DHCP failure: Status shows `Connected · Settling` with `Waiting for the connection to settle`, no bad-streak increment or history entry is added, and it rechecks in ~3 s.
- [ ] With Windows **Set as metered connection** on (or a cost of Fixed/Variable), Status shows `…; idle testing paused: metered connection` when an idle round is due, no speed test downloads or idle sweeps run, and emergency switching still works without a speed test. Turn the setting or `avoid_metered_data` off and normal behavior returns. Settings shows the checkbox and the battery threshold under **Data & battery** (default 20%, range 0–100%).
- [ ] Unplug the laptop and set `battery_pause_pct` above the current charge: Status shows `…; idle testing paused: battery NN%` and the same pause applies; plug back in and it lifts immediately. Setting the threshold to 0 disables it.
- [ ] `wifipicker-cli aps` prints the current access point (BSSID), band/channel, dBm and link rates on the native backend, plus every visible BSSID with signal, band/channel, congestion and dBm; on `netsh` it says `link rates unavailable` and omits dBm.
- [ ] On a multi-access-point same-SSID network while idle, with a stronger access point at least `steer_signal_gap` (20%) stronger visible: after `steer_checks_in_row` (2) checks Status shows `Steered to a stronger access point (signal X% → Y%)`, the AP line changes to the new BSSID, no notification or undo appears, the settle window applies, and the next steer waits `steer_cooldown_s` (10 min). While active, in a call/VPN, or in manual grace, Status shows `Stronger access point found, steer held: …` and stays on the current AP. A degraded or dead network still switches SSID/emergency instead of steering.
- [ ] **Settings… → Access points** shows the steering checkbox, signal gap (5–80%), checks in a row (1–10), and cooldown (1–1440 min); defaults are on, 20%, 2 checks, and 10 min, and **Restore defaults** restores them.
- [ ] Resume from sleep triggers an early check; quitting while a sweep return is pending restores the origin network even if a call/VPN is active; quitting after manually changing networks does not touch your choice.
