# WifiPicker design and behavior

This document holds the detailed switching rules, dashboard behavior, privacy details, and
reliability notes. For a quick start, see [README.md](../README.md); for verification steps, see
[docs/QA.md](QA.md).

## Contents

- [Backends and saved profiles](#backends-and-saved-profiles)
- [Dashboard and access-point metadata](#dashboard-and-access-point-metadata)
- [Modes, pinning, and pause](#modes-pinning-and-pause)
- [Tray menu](#tray-menu)
- [How it decides](#how-it-decides)
- [History, privacy, and network use](#history-privacy-and-network-use)
- [Reliability and lifecycle](#reliability-and-lifecycle)

## Backends and saved profiles

- The app talks to Windows directly through `wlanapi.dll` (the native backend). It works the same
  in every Windows language, reports exact signal and channel, adds extra per-access-point details,
  parses per-BSS RSN/WPA security, and can target one access point when switching or steering.
- If `wlanapi.dll` cannot be opened or loaded, or the native structure layout does not match the
  running Windows build, WifiPicker logs the problem and falls back to `netsh`. Steering and
  specific-BSSID targeting are skipped on `netsh` because it cannot choose an access point. The CLI
  prints which backend it is using.
- WifiPicker never creates, edits, reorders, or deletes Windows Wi-Fi profiles. It joins profiles
  that are already saved in Windows by calling the WLAN connect API (or `netsh wlan connect` on
  the fallback). `wifipicker-cli snapshot` prints saved-profile preference order and connection
  modes; `switch-gap` snapshots both before and after and reports any changes Windows made.
- Saved-profile list reads are cached per adapter for 10 minutes; visible network lists are
  refreshed on each check.

## Dashboard and access-point metadata

Open the dashboard from the tray menu (**Status…**) or by launching WifiPicker again. Closing the
window only hides it; the tray app keeps running.

- **Overview**: current connection, quality/score/latency/loss, connected access point (BSSID),
  band/channel, dBm, link rates, and advertised AP details. It also has the operating mode,
  pinned network, pause controls, **Check now**, **Undo last switch**, any pending switch
  recommendation, and a decision explanation.
- **Available networks**: searchable, sortable table of visible saved networks with strongest
  signal and visible BSSID count. You can connect to or pin a saved network; hidden and unsaved
  networks cannot be selected. Selection is kept on the same SSID/profile across refreshes.
- **Individual access points**: searchable, sortable table of visible BSSIDs with signal,
  band/channel, width, PHY, vendor/model, features, advertised channel utilization, station count,
  congestion count, measured probe quality, and the trailing **AP security** column. Missing
  metadata is shown as `—`. Selection is kept on the same BSSID across refreshes. Connecting to a
  specific BSSID requires the native Windows backend.
- **Network performance history**: five local charts for latency, jitter, packet loss, signal,
  and download throughput above the recent probe table (latency, jitter, loss, signal, download
  speed, captive portal, errors). Charts show an explanation when data is missing or unavailable.
- **Switching history**: network switches, confirmations, manual choices, undo events, and
  same-SSID access-point steers.
- **Diagnostics**: local troubleshooting report, redacted by default (see below).
- **Settings**: same controls as the Settings dialog, plus the allow/deny network list. Both the
  dashboard Settings tab and the standalone dialog scroll when the form is taller than the window,
  and the dialog caps its initial size to the available screen.

AP metadata shown on these tabs:

- **Congestion** counts visible BSSIDs on the same band/channel; it is not measured airtime.
- **Advertised channel utilization** and **stations** are reported by the AP (BSS Load element).
- **Measured probe quality** comes from WifiPicker's own probes on that BSSID.
- **Max theoretical rate** is the PHY rate set advertised by the AP, not a measured speed.
- **AP security** is the authentication label parsed per BSS by the native backend (or the
  network-level label from `netsh`); unknown values are shown as `—`.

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
    points, access points measured worse than the current one, and access points whose security
    does not match the saved profile are skipped. Ranking prefers fresh measured probe quality,
    lower advertised channel utilization, fewer stations, 5/6 GHz, a less-congested channel,
    stronger signal, then BSSID.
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
- **Security and eligibility rules**:
  - Saved profiles must use WPA2 or WPA3 (every authentication label on the profile); open, WEP/
    legacy, and unknown saved profiles are ignored. Deny-listed networks, networks outside a
    non-empty allow list, and signals below `min_signal` 30% are also ineligible.
  - Visible networks whose advertised security differs from or is weaker than what the saved
    profile expects are skipped. Unknown security labels are not treated as mismatches.
  - The native backend parses RSN and WPA vendor information elements, including AKM suites, to
    assign authentication per BSS. An SSID's merged label uses the strongest security advertised
    by its access points.
  - Each candidate access point is checked individually against the saved profile. A BSS that
    advertises a different or weaker security class than the profile expects is excluded from
    signal scoring, eligibility, idle sweeps, confirm execution, and steering. When an SSID has
    both safe and unsafe BSSes, WifiPicker targets the strongest safe BSSID through the native
    backend.
  - Possible fake/evil-twin copies are logged and surfaced as warnings when a visible SSID or
    individual BSS advertises weaker or different security than the saved profile. WifiPicker
    never selects a mismatched BSS.
  - `weaker_security` treats security classes (open, legacy, personal, enterprise) as distinct and
    ranks WPA3/192-bit/OWE variants within their class; empty labels are treated as unknown and do
    not trigger a mismatch.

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
- Before using native structures, the backend validates their sizes and field offsets against the
  running Windows build. A mismatch raises a caught `WlanError` and triggers the `netsh` fallback.
  These explicit checks (not `assert`) still run under `python -O`.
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
- On first launch the Welcome dialog appears before the scheduler starts, so no probes or
  switches run until the dialog is dismissed with **Start** or closed. Closing it still writes the
  setup marker and leaves the tray app running.
- Second launches signal the running instance over a local channel to show the dashboard.
- The Windows connection-cost query runs hidden (`CREATE_NO_WINDOW`) with a timeout; missing
  PowerShell, errors, or unparsable output are logged at debug level and treated as unmetered.
