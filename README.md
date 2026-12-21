<p align="center">
  <img src="src/wifipicker/assets/logo.png" alt="WifiPicker logo" width="160">
</p>

# WifiPicker

Windows 10/11 tray app that keeps you on the best of your saved Wi-Fi networks.
It only uses networks you already saved in Windows and never reads passwords.
Probe history, switching history, and diagnostics stay on the local PC.
The logo appears on the app windows, tray icon (with a colored status badge), and built exe.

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
wifipicker-cli aps                      # per-access-point signal, band, channel, congestion, rates
wifipicker-cli probe --speed            # one quality check (< 5 s)
wifipicker-cli switch-gap "Other SSID"  # risk test: how long the internet drops
```

`switch-gap` joins another saved profile, measures the outage, then returns to the original
network; `--no-restore` stays on the tested profile instead. The old `--back` flag is still
accepted but no longer needed. It also reports whether Windows changed profile order or
connection modes, and reports the gap as unavailable instead of guessing when no successful
connectivity probe occurred.
3 s or less: idle-only testing is fine. 10 s or more: plan on a second USB adapter.

## Run

```powershell
pythonw -m wifipicker        # tray app
.\build.ps1                  # runs tests, then builds dist\WifiPicker.exe and dist\wifipicker-cli.exe
```

On the first launch of the built exe, a Welcome dialog offers **Start WifiPicker when I sign in
to Windows** (checked by default; the checkbox is disabled when running from source). Clicking
Start or simply closing the dialog marks setup as done. Launching WifiPicker again while it is
running opens the dashboard instead of starting a second copy.

## Dashboard

Open it from the tray menu (**Status…**) or by launching WifiPicker again. Closing the window
only hides it; the tray app keeps running.

- **Overview**: current connection, quality/score/latency/loss, connected access point (BSSID),
  band/channel, dBm, link rates, and advertised AP details. It also has the operating mode,
  pinned network, pause controls, **Check now**, **Undo last switch**, any pending switch
  recommendation, and a decision explanation.
- **Available networks**: searchable, sortable table of visible saved networks with strongest
  signal and visible BSSID count. You can connect to or pin a saved network; hidden and unsaved
  networks cannot be selected. Selection is kept on the same SSID/profile across refreshes.
- **Individual access points**: searchable, sortable table of visible BSSIDs with signal,
  band/channel, width, PHY, vendor/model, features, advertised channel utilization, station count,
  congestion count, and measured probe quality. Missing metadata is shown as `—`. Selection is
  kept on the same BSSID across refreshes. Connecting to a specific BSSID requires the native
  Windows backend.
- **Network performance history**: five local charts for latency, jitter, packet loss, signal,
  and download throughput above the recent probe table (latency, jitter, loss, signal, download
  speed, captive portal, errors). Charts show an explanation when data is missing or unavailable.
- **Switching history**: network switches, confirmations, manual choices, undo events, and
  same-SSID access-point steers.
- **Diagnostics**: local troubleshooting report, redacted by default (see below).
- **Settings**: same controls as the Settings dialog, plus the allow/deny network list.

AP metadata shown on these tabs:
- **Congestion** counts visible BSSIDs on the same band/channel; it is not measured airtime.
- **Advertised channel utilization** and **stations** are reported by the AP (BSS Load element).
- **Measured probe quality** comes from WifiPicker's own probes on that BSSID.
- **Max theoretical rate** is the PHY rate set advertised by the AP, not a measured speed.

## Modes, pinning, and pause

- **Automatic**: normal behavior with switching, idle sweeps, and access-point steering.
- **Confirm switches**: non-emergency switches become an Overview recommendation and a tray
  notification instead of running immediately; emergencies still switch automatically. Idle
  sweeps and automatic steering are off.
- **Manual (recommend only)**: WifiPicker never changes the network automatically, including in
  an emergency. Idle sweeps and automatic steering are off. A pending sweep return still restores
  the origin network.
- **Pinned network**: while connected to the pinned saved network, non-emergency switches, idle
  sweeps, and steering are held; an emergency may still switch away. Pinning never joins or
  returns to the pinned network on its own.
- **Pause all automatic checks and switching**: saved in `config.json`. While paused, WifiPicker
  does not probe or switch automatically, including emergencies, but **Check now** still runs one
  check without switching. The Overview tab also has temporary pauses (15 minutes, 1 hour, or
  custom minutes) that are kept in memory until they expire or you resume. Enabling persistent
  pause clears a temporary pause.

## Tray menu

- **Status…** opens the dashboard.
- **Check now** runs a check immediately, including while paused (check-only while paused).
- **Pause** stops automatic probing and switching.
- **Undo last switch** goes back to the previous network within 5 minutes of a switch. Clicking a
  switch notification does the same. Undo also starts the manual-choice grace period.
- **Networks (allow / deny)…** limits which saved profiles may be joined. Deny always wins; if
  any network is allowed, only allowed networks are used.
- **Settings…** opens the standalone settings dialog (the same settings are in the dashboard).
- **Open log folder** and **Quit**.

Wi-Fi backend: the app talks to Windows directly through `wlanapi.dll`, which works the same in
every Windows language, reports exact signal and channel, extra per-access-point details, and can
target one access point when steering. If it fails to load it falls back to `netsh`; steering is
skipped there because `netsh` cannot choose a specific access point. The CLI prints which backend
it is using.

## How it decides

Defaults are shown; most values are adjustable in **Settings** or `config.json`.

- **Normal probing** every 45 s (TCP connects to 1.1.1.1 / 8.8.8.8 / 9.9.9.9, captive-portal
  check, small speed test every 10th probe — skipped while paused by metered data or low battery).
- **Connection readiness**: after WifiPicker asks Windows to join a network, it reports success
  only after the adapter has a usable IPv4 **or IPv6** address and a short TCP reachability check
  to an endpoint on one of those address families (`1.1.1.1:443` and/or
  `2606:4700:4700::1111:443`) succeeds. It retries until the connect timeout. Probes, readiness
  checks, and downloads are bound to the selected adapter. This is an external request; see the
  privacy section below.
- **Degraded but working networks** (probes succeed, quality is below `bad_quality` 40):
  - Needs 3 bad checks in a row, an alternative with recent test history that scores at least 30%
    higher (and at least `min_good_score` 50), outside the 15-minute switch cooldown.
  - In Automatic mode it switches only while the computer is idle (no recent input, no
    fullscreen/presenting app, low adapter traffic) and not in the manual-choice grace period.
  - While idle and the bad streak is still building, probes are repeated every ~5 s, so a switch
    typically happens in 10–15 s instead of minutes. If held, the Overview note says
    `Better network found, switch held: <reason>` and probing returns to the normal interval.
- **Emergency: truly broken connection** (no endpoint reachable or a captive portal):
  - Automatic and Confirm modes switch on the first failed check, even while you are active,
    inside the manual-choice grace period, or inside the switch cooldown. Manual mode only shows a
    recommendation.
  - Calls (microphone/camera in use) and VPNs still block an automatic switch. The note says
    `Connection is down, switch held: <reason>` and rechecks every ~5 s so it can react as soon as
    the call/VPN ends.
  - After any connection WifiPicker makes, or a manual/external network change, an **8 s settle
    window** ignores hard-failure probes (retries every ~3 s) instead of writing them to history or
    counting them as a bad streak. This avoids DHCP/route races right after connecting from
    triggering a false emergency. The Overview state shows `Connected · Settling` with the note
    `Waiting for the connection to settle`.
  - If the connection is down and no tested alternative is usable, WifiPicker runs the bounded
    idle-test sweep immediately even while you are active or in the manual grace period. Each round
    tests at most `max_tests_per_sweep` (2) untested/stale visible alternatives; failed targets are
    recorded and not retried until stale, while remaining untested ones are tried on the next ~5 s
    check.
- **Manual network choice**: if the connected profile changes without WifiPicker doing it, it
  treats that as your choice and pauses non-emergency switching, idle sweeps, and access-point
  steering for `manual_grace_s` (default 30 min, configurable 0–360 min; 0 disables). The note says
  `Better network found, switch held: manual network choice`. Emergency switching still overrides
  it, and a successful switch by WifiPicker clears it.
- **Idle testing**: while you are idle and not in manual grace, at most every 30 min (and only if
  the last sweep is older than `sweep_interval_s`), WifiPicker tests up to 2 saved networks with no
  history or stale history (older than 6 h; failed attempts are retried on the next sweep rather
  than treated as good for 6 h). It stays on the best one only if it meets the normal margin,
  otherwise it returns to the origin network. An interrupted sweep never moves to a better network;
  if a call/VPN blocks the return, it returns as soon as the block clears. A temporary connect
  failure keeps the pending return and retries safely; a manual network change cancels it. On quit,
  a pending return is restored even if a call/VPN is still active, unless you manually changed
  networks. Idle sweeps are skipped while tests are paused (metered/low battery) or the network is
  pinned; a skipped round does not advance the sweep clock.
- **Metered & battery awareness**: optional test traffic pauses instead of spending data or power;
  light probes, degraded/emergency switching, pending returns, and undo keep working.
  - On a **metered connection** (Windows connection cost `Fixed` or `Variable`, or approaching/over
    the data limit) with `avoid_metered_data` on (default): no speed-test downloads anywhere
    (periodic, sweep, or switch verification) and no normal idle sweeps. When an idle round would
    otherwise have run, the note reads `…; idle testing paused: metered connection`. Emergency
    switching and the emergency sweep still run, just without speed tests.
  - On **low battery** (unplugged and battery at or below `battery_pause_pct`, default 20%; 0
    disables): the same pause applies and the note reads `…; idle testing paused: battery 15%`.
    Desktops and unknown battery state are unaffected.
  - Unknown connection cost or a failed query fails open (normal behavior). The connection cost is
    read from Windows via a hidden PowerShell/WinRT call (~0.5 s), cached for 5 minutes, refreshed
    when the connection changes, and invalidated by **Check now** or resume.
- **AP-aware steering (same-SSID mesh / extenders)**: on networks with several access points
  sharing one SSID, while idle and outside manual grace it looks for another BSSID of the current
  SSID that is clearly stronger.
  - It becomes eligible when a target access point is at least `steer_signal_gap` (20%) stronger
    than the connected one, in `steer_checks_in_row` (2) checks in a row. Recently failed access
    points and access points measured worse than the current one are skipped. Ranking prefers
    fresh measured probe quality, lower advertised channel utilization, fewer stations, 5/6 GHz,
    a less-congested channel, stronger signal, then BSSID.
  - Steering only happens on a check where no SSID switch, emergency, switch attempt, or idle sweep
    ran, and never during a call/VPN, manual grace, or while the network is pinned. While held, the
    note says `Stronger access point found, steer held: <reason>` and includes the evidence
    (measured quality and/or advertised load) when available.
  - It reconnects to that BSSID through the native backend and confirms the new access point;
    Overview then shows `Steered to a stronger access point (signal X% → Y%…)` and the new AP
    details. The same 8 s settle window applies. Steering sends no notification, adds no undo
    entry, does not record a network switch or start the global switch cooldown, and needs no speed
    test.
  - Steering waits `steer_cooldown_s` (10 min by default, 60 s–24 h) before the next steer; targets
    that fail or are ignored by Windows are benched for the same cooldown. Emergency switching and
    SSID switching always keep priority and never steer. The `netsh` fallback skips steering.
- **Switch verification**: after joining the winner it probes it (with a speed test unless tests are
  paused) and rolls back if the target failed its test or scored worse than the old network. Failed
  targets are benched for the cooldown period and failed/rolled-back switches do not start the
  global switch cooldown.
- **Safety rules**: ignores open/WEP profiles, networks whose visible security differs from the
  saved profile (and warns about possible fakes), deny-listed networks, networks outside the allow
  list, and signals below `min_signal` 30%.

## History, privacy, and network use

- Local data lives in `%LOCALAPPDATA%\WifiPicker`: `config.json`, `history.sqlite3`,
  `wifipicker.log`, and the `setup_done` marker. Probe and switch history is kept for
  `history_keep_days` (default 30) and pruned about once an hour; per-BSSID probe history is
  indexed so steering can use measured access-point quality.
- WifiPicker never requests plaintext Wi-Fi keys or runs `netsh ... key=clear`, and never
  writes profile XML, passwords, or key material to history, logs, or diagnostics.
- Diagnostics use a field whitelist. SSIDs, profile names, BSSIDs/MACs, and user paths are
  replaced with placeholders unless you opt in to include identifiers, and the report is only
  copied or saved when you ask.
- Network requests: normal probes connect to `1.1.1.1:443`, `8.8.8.8:443`, and `9.9.9.9:443`,
  plus the IPv6 equivalents `2606:4700:4700::1111`, `2001:4860:4860::8888`, and `2620:fe::fe`
  when the selected adapter has a usable IPv6 address; the captive portal check requests
  `http://www.msftconnecttest.com/connecttest.txt`; optional speed tests download at most 500 KB
  from `https://speed.cloudflare.com` (2 s limit); connect readiness checks one endpoint per
  usable address family (`1.1.1.1:443` and/or `2606:4700:4700::1111:443`). There is no telemetry
  or other upload.
- All probe and download sockets are bound to the active Wi-Fi adapter (source address plus the
  Windows interface index), and fail closed when that adapter has no usable address. They cannot
  silently use Ethernet, a VPN, or another adapter. WifiPicker uses its own direct HTTP/HTTPS
  connections for the captive-portal check and speed test, so they **do not use the Windows
  system proxy/PAC** configuration.
- Probe results optionally store the connected signal percentage alongside the profile and BSSID.
  Older history rows without signal remain readable and show `—` in the dashboard.

## Reliability and lifecycle

- WLAN BSS/IE parsing validates offsets, lengths, entry counts, and buffer sizes before reading,
  so malformed or truncated driver data is ignored. 6 GHz channels (including 5935 MHz / channel
  2) are supported.
- A connect reports success only after the adapter has a usable IPv4 or IPv6 address and a short
  internet reachability check succeeds; loopback, link-local, and unspecified addresses are
  rejected.
- A Wi-Fi backend error is caught, shown as `Wi-Fi backend error, retrying`, recovers the backend
  handle, and retries after 5 s instead of stopping the scheduler.
- One power-broadcast watcher handles resume from sleep; WLAN connect/disconnect/roam
  notifications also trigger an early check. Notification failures are logged and ignored.
- Shutdown stops the scheduler first, then closes the backend, history, activation server,
  notifier, and single-instance lock. Shutdown aborts in-progress connection waits and sweeps;
  interrupted switch verification is not recorded as a failed probe, and an interrupted switch or
  sweep remembers the network to restore on quit. Scheduler cleanup restores that origin network
  before the backend closes (with an 8 s connect timeout). If the scheduler does not stop within
  15 s, the backend and history are left to process exit.
- Second launches signal the running instance over a local channel to show the dashboard.
- Saved-profile list reads are cached per adapter for 10 minutes; visible network lists are
  refreshed on each check.
- The Windows connection-cost query runs hidden (`CREATE_NO_WINDOW`) with a timeout; missing
  PowerShell, errors, or unparsable output are logged at debug level and treated as unmetered.

## Manual verification checklist

- [ ] `python -m pytest -q` passes and `python -m compileall -q src tests` is clean.
- [ ] First launch from the built exe shows the Welcome dialog with the sign-in checkbox checked
      and enabled; closing it still marks setup done and it does not appear again. Launching a
      second copy opens the dashboard.
- [ ] The dashboard has Overview, Available networks, Individual access points, Network performance
      history, Switching history, Diagnostics, and Settings tabs. Closing it leaves the tray icon
      running; **Status…** reopens the same window.
- [ ] The performance tab shows separate latency, jitter, packet loss, signal, and throughput
      charts; with no data each explains its empty state, and failed/missing values show `—` in
      the table. The networks and access-point tables filter from their search boxes and sort on
      header clicks. A selected network stays selected across refreshes by SSID/profile, and a
      selected access point stays selected by BSSID; missing AP metadata appears as `—`.
- [ ] On an IPv6-only Wi-Fi network (no IPv4 address), probes and connect readiness succeed via
      IPv6 endpoints. With Wi-Fi and Ethernet both connected, breaking only Wi-Fi cannot be masked
      by Ethernet in probes, captive-portal checks, speed tests, or connection readiness.
- [ ] On a good network, Overview shows `Connected · Good`; probes stay on the normal interval with
      no switching or hold notes.
- [ ] On a working but slow network, with a better saved alternative already tested: when idle,
      Overview shows the bad streak building (`1/3`, `2/3`) with ~5 s rechecks and switches
      quickly; while typing/moving the mouse it shows `Better network found, switch held: recent
      keyboard or mouse input` and does not switch; during a call or VPN, it is held with that
      reason.
- [ ] In **Confirm switches** mode, a normal switch appears as an Overview recommendation and a tray
      notification; clicking either switches, while an emergency still switches automatically.
      Repeating checks does not duplicate the notification for the same recommendation. In **Manual**
      mode, even an emergency only produces a recommendation and no network change happens.
- [ ] Pin the current network: non-emergency switches and access-point steering are held with
      `pinned network`; an emergency may still move. Unpinning restores normal behavior, and
      WifiPicker never joins or returns to the pinned network on its own.
- [ ] Persistent **Pause** stops automatic checks and switching; **Check now** performs one check
      without switching. Temporary pauses (15 min, 1 hour, custom) count down and expire, and
      resuming clears them. Turning on persistent pause clears a temporary pause.
- [ ] On a broken connection (cable/adapter/Wi-Fi disabled or a captive portal), WifiPicker switches
      after the settle window even while active or in manual grace. During a call/VPN the note reads
      `Connection is down, switch held: …` and the switch happens within ~5 s after the call/VPN
      clears.
- [ ] With the connection down and only untested saved alternatives visible, the emergency sweep
      tests them immediately even while active; the note reports `Emergency test: …` and does not
      retry failed alternatives every check.
- [ ] Manually pick a different saved network (or click Undo): the note holds non-emergency switches
      with `manual network choice`, idle sweeps are skipped, and an emergency still switches. After
      the grace period expires (or after setting it to 0 in Settings) normal optimization resumes.
      Settings displays the default as 30 min with a 0–360 min range.
- [ ] Right after a connect/manual change, simulate a temporary DHCP failure: Overview shows
      `Connected · Settling` with `Waiting for the connection to settle`, no bad-streak increment or
      history entry is added, and it rechecks in ~3 s.
- [ ] With Windows **Set as metered connection** on (or a cost of Fixed/Variable), the note shows
      `…; idle testing paused: metered connection` when an idle round is due, no speed test
      downloads or idle sweeps run, and emergency switching still works without a speed test. Turn
      the setting or `avoid_metered_data` off and normal behavior returns. Settings shows the
      checkbox and the battery threshold under **Data & battery** (default 20%, range 0–100%).
- [ ] Unplug the laptop and set `battery_pause_pct` above the current charge: the note shows
      `…; idle testing paused: battery NN%` and the same pause applies; plug back in and it lifts
      immediately. Setting the threshold to 0 disables it.
- [ ] `wifipicker-cli aps` prints the current access point (BSSID), band/channel, dBm and link rates
      on the native backend, plus every visible BSSID with signal, band/channel, congestion, dBm,
      advertised channel utilization/station count, and theoretical-rate details where available;
      on `netsh` it says `link rates unavailable` and omits dBm.
- [ ] On a multi-access-point same-SSID network while idle, with a stronger access point at least
      `steer_signal_gap` (20%) stronger visible: after `steer_checks_in_row` (2) checks the note
      shows `Steered to a stronger access point (signal X% → Y%…)`, the AP line changes to the new
      BSSID, no notification or undo appears, the settle window applies, and the next steer waits
      `steer_cooldown_s` (10 min). While active, in a call/VPN, in manual grace, or on a pinned
      network, the note shows `Stronger access point found, steer held: …` and stays on the current
      AP. A degraded or dead network still switches SSID/emergency instead of steering.
- [ ] **Settings → Access points** shows the steering checkbox, signal gap (5–80%), checks in a row
      (1–10), and cooldown (1–1440 min); defaults are on, 20%, 2 checks, and 10 min, and **Restore
      defaults** restores them.
- [ ] **Diagnostics** is redacted by default (no SSIDs, profile names, BSSIDs/MACs, or user paths),
      includes identifiers only after the opt-in checkbox, and never contains passwords, keys, or
      profile XML. **Copy report** and **Save report…** work locally.
- [ ] Resume from sleep triggers an early check; quitting while a sweep return is pending restores
      the origin network even if a call/VPN is active; quitting after manually changing networks
      does not touch your choice.
