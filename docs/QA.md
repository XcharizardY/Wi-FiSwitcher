# WifiPicker QA and hardware verification

This document tracks automated checks, the manual real-hardware verification checklist, and
live `switch-gap` measurements. For behavior details, see [docs/DESIGN.md](DESIGN.md).

## Automated checks

Run from a development environment set up as described in [CONTRIBUTING.md](../CONTRIBUTING.md):

```powershell
ruff check src tests run_wifipicker.py run_cli.py
python -m mypy
python -m pytest -q
python -m compileall -q src tests
python -m pip_audit -r requirements-dev.lock --strict
```

The unit tests do not change real Wi-Fi networks or profiles. They cover the probe/captive-portal
logic, switching rules, security filtering, per-BSS RSN/WPA parsing, evil-twin warnings, net
adapter binding, history/diagnostics, the netsh fallback, and optimized-Python (`python -O`)
layout validation.

## Verification status

Last updated: 2026-12-23.

| Area | Status | Evidence / remaining work |
| --- | --- | --- |
| Automated tests | Passed locally | `python -m pytest -q`: 393 passed. |
| Static checks and dependency audit | Passed locally | `ruff` all checks passed; `mypy` strict on the 11 core modules (no issues); `pip_audit` reported no known vulnerabilities; `compileall` clean. |
| Hashed lockfile install | Passed locally | Fresh Python 3.14 venv installed `--require-hashes -r requirements-dev.lock`, then passed tests, lint, mypy, and audit. Hosted CI on Python 3.12 and 3.14 has not run from this workstation. |
| Executable build | Passed locally | `powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1`: 393 tests passed; built `dist\WifiPicker.exe` and `dist\wifipicker-cli.exe`. |
| CLI read-only smoke and probe on real Windows | Passed locally | Built `wifipicker-cli.exe --help`, `list`, `aps`, `snapshot`, and `probe --speed` succeeded with the native `wlanapi` backend (temp `LOCALAPPDATA`). The probe completed in 4.8 s with `ok=true`. |
| Release workflow local dry-run | Passed locally | Version `v0.1.0` matched `pyproject.toml` and `wifipicker.__version__`; SHA-256 checksum generation and CLI `--help` smoke matched the workflow steps. Hosted release remains pending. |
| Isolated GUI smoke | Passed on final build | Temp `LOCALAPPDATA` with manual/paused config; `dist\WifiPicker.exe` started on `wlanapi`, a second launch opened the `WifiPicker dashboard` window, and the smoke processes were stopped. No real `%LOCALAPPDATA%\WifiPicker` data was present or touched. |
| First-run welcome flow | Passed locally | Fresh temp `LOCALAPPDATA` with the built exe: the Welcome dialog appeared with the sign-in checkbox enabled and checked. **Start** wrote `config.json` and `setup_done`; closing via X wrote only `setup_done`, kept the tray running, and the next launch opened the dashboard without showing the welcome again. No real `%LOCALAPPDATA%\WifiPicker` data was created. On the polished build, the log showed `scheduler started` only after the Welcome dialog was closed with X, and the second launch still opened the dashboard. |
| Settings layout | Passed locally | The dashboard Settings tab keeps its Save/Restore/networks buttons visible with a scrollable panel; the standalone dialog fits the available screen (`520x784` on the `1536x864` available screen; panel height `1092`) and scrolls. Unit tests cover the scrollable panels and autostart-error handling. |
| Autostart registry integration | Passed locally | **Start** with the checkbox checked created `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\WifiPicker` with the quoted path to `dist\WifiPicker.exe`; on a profile with that value pre-set, the checkbox was checked and unchecking it before **Start** removed the value. The test value was deleted afterward. |
| Live switching, rollback, undo, emergency | Not run | Needs explicit approval and a second saved network that is currently visible; only the current access point was visible during recon. |
| Live `switch-gap` measurements | Not measured | Use the template below; requires a second visible saved test network. No real switching has been performed yet. |
| Per-AP RSN security on live hardware | Not run | Unit-tested for RSN/WPA AKM parsing, per-BSS filtering, BSSID targeting, and evil-twin warnings. |
| Saved-profile preservation on real switches | Not run | CLI snapshot/diff logic is unit-tested; verify order and modes around a real `switch-gap` or switch. |
| IPv6-only network | Not run | Needs an IPv6-only test network. |
| Multi-adapter isolation | Not run | Current PC has one active Wi-Fi adapter; dual-adapter mode is out of scope for now. |
| Metered connection and low battery behavior | Not run | Needs a metered connection and an unplugged laptop. |
| Non-English Windows | Not run | Needs a non-English Windows install. |
| Second PC | Not run | Needs an independent machine/adapter. |
| `netsh` fallback on live hardware | Not run | Simulated in unit tests; needs a system where `wlanapi` is unavailable or layout validation fails. |

## Before live hardware testing

- Get explicit approval before any test that changes the live connection, and use only saved test
  networks you can rejoin.
- Snapshot saved profiles and connection settings first:
  ```powershell
  .\wifipicker-cli.exe snapshot
  netsh wlan show profiles
  ```
  Never add `key=clear`.
- For isolated GUI smoke tests, point `LOCALAPPDATA` at a temporary directory with a manual/paused
  `config.json` and a `setup_done` marker. Do not click network/AP Connect or change the mode away
  from manual/paused unless a real switch is intended. Do not touch the real
  `%LOCALAPPDATA%\WifiPicker` data.
- After any real switching test, return to the original network and confirm saved-profile order
  and connection modes still match the snapshot.

## Manual verification checklist

- [ ] `python -m pytest -q` passes and `python -m compileall -q src tests` is clean.
- [ ] `powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1` succeeds,
      `.\dist\wifipicker-cli.exe --help` works, and the embedded exe icon matches the WifiPicker
      logo.
- [ ] First launch from the built exe shows the Welcome dialog with the sign-in checkbox checked
      and enabled. Automatic checking starts only after the Welcome dialog is dismissed (no switch
      happens while it is open); closing it still marks setup done and it does not appear again.
      Launching a second copy opens the dashboard.
- [ ] The dashboard has Overview, Available networks, Individual access points, Network performance
      history, Switching history, Diagnostics, and Settings tabs. Closing it leaves the tray icon
      running; **Status…** reopens the same window.
- [ ] The performance tab shows separate latency, jitter, packet loss, signal, and throughput
      charts; with no data each explains its empty state, and failed/missing values show `—` in
      the table. The networks and access-point tables filter from their search boxes and sort on
      header clicks. A selected network stays selected across refreshes by SSID/profile, and a
      selected access point stays selected by BSSID; missing AP metadata appears as `—`. The
      access-point table has a trailing **AP security** column.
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
- [ ] Per-AP security (requires test APs): a visible SSID or BSS advertising open/legacy or weaker
      security than the saved WPA2/WPA3 profile is never selected, switched to, or steered to; a
      possible fake copy is logged/surfaced as a warning; when an SSID mixes safe and unsafe BSSes,
      the native backend targets a safe BSSID. The dashboard **AP security** column matches each
      AP's advertised authentication.
- [ ] Saved-profile preservation: before and after a real switch (or `switch-gap`), saved-profile
      order and connection modes match `wifipicker-cli snapshot`; the origin network is restored.
- [ ] **Settings → Access points** shows the steering checkbox, signal gap (5–80%), checks in a row
      (1–10), and cooldown (1–1440 min); defaults are on, 20%, 2 checks, and 10 min, and **Restore
      defaults** restores them. On a short or scaled display, the Settings tab and Settings dialog
      scroll instead of clipping, and the dialog's Save/Cancel/Restore buttons stay visible.
- [ ] **Diagnostics** is redacted by default (no SSIDs, profile names, BSSIDs/MACs, or user paths),
      includes identifiers only after the opt-in checkbox, and never contains passwords, keys, or
      profile XML. **Copy report** and **Save report…** work locally.
- [ ] Resume from sleep triggers an early check; quitting while a sweep return is pending restores
      the origin network even if a call/VPN is active; quitting after manually changing networks
      does not touch your choice.

## Live `switch-gap` measurements

`switch-gap` joins another saved profile, samples connectivity while switching, and returns to
the origin network unless `--no-restore` is passed. Run it only with permission and saved test
networks you can rejoin. Capture several runs per network pair; treat an "unavailable" gap as
inconclusive rather than a pass.

Interpretation:

- **3 s or less:** idle-only testing is fine.
- **3–10 s:** repeat tests and test more network pairs.
- **10 s or more:** plan on a second USB adapter (dual-adapter mode is not implemented yet).

| Date | PC / Windows build | Adapter / driver | Backend | From → To | Runs (s) | Worst gap | Profile order changed | Modes changed | Restored | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| _pending_ | | | | | | | | | | |
