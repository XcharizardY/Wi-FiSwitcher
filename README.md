<p align="center">
  <img src="src/wifipicker/assets/logo.png" alt="WifiPicker logo" width="160">
</p>

# WifiPicker

WifiPicker is a Windows 10/11 tray app that keeps you on the best Wi-Fi network you have
already saved in Windows. It switches only to saved, WPA2/WPA3 profiles, verifies that the new
connection is actually better, and rolls back if it is not. It never asks for or reads Wi-Fi
passwords, and all history and diagnostics stay on your PC.

![WifiPicker dashboard showing the Overview tab with sample data](docs/dashboard.png)

*Dashboard Overview tab (sample data).*

## Download and run

Prebuilt, unsigned Windows executables are attached to
[GitHub Releases](../../releases):

| File | Purpose |
| --- | --- |
| `WifiPicker.exe` | Tray app; no Python install needed |
| `wifipicker-cli.exe` | Diagnostic command-line tool |
| `SHA256SUMS.txt` | SHA-256 checksums for both executables |

1. Download both exe files and `SHA256SUMS.txt` from the latest release.
2. Optionally verify the download in PowerShell and compare it with `SHA256SUMS.txt`:
   ```powershell
   Get-FileHash .\WifiPicker.exe -Algorithm SHA256
   ```
3. Run `WifiPicker.exe`. The first launch shows a short welcome dialog with an option to start
   WifiPicker when you sign in to Windows. Automatic checking starts only after you choose
   **Start** or close the dialog; closing it still marks setup as done.
4. Look for the WifiPicker icon in the notification area. Click it to open the dashboard, or launch
   `WifiPicker.exe` again; that opens the existing dashboard instead of starting a second copy.

WifiPicker is currently unsigned, so Windows SmartScreen may warn about running it; choose
**More info → Run anyway** if you trust the download. It needs Windows 10/11 and one active Wi-Fi
adapter. Dual-adapter operation is not supported yet.

Before relying on automatic switching, run the checks in [First steps](#first-steps). Make sure you
can rejoin every network you plan to test.

## Switching flow

```mermaid
flowchart TD
    A["Probe the current network"] --> B{"Automatic checks paused?"}
    B -- "yes" --> A
    B -- "no" --> C{"Connection down or captive portal?"}
    C -- "yes" --> D["Emergency: switch now in Automatic/Confirm, recommend only in Manual"]
    C -- "no" --> E{"Quality below threshold?"}
    E -- "yes" --> F["Require 3 bad checks, idle PC, no manual grace, cooldown clear"]
    E -- "no" --> G{"Idle and sweep due?"}
    F --> H{"Tested alternative clearly better?"}
    H -- "yes" --> SW["Switch via Windows WLAN API"]
    H -- "no" --> G
    G -- "yes" --> I["Test up to 2 stale saved networks"]
    I --> J{"Better network found?"}
    J -- "yes" --> SW
    J -- "no" --> K["Return to the origin network"]
    G -- "no" --> L{"Same-SSID access point much stronger?"}
    L -- "yes" --> AP["Reconnect to the stronger AP (native backend)"]
    L -- "no" --> A
    D --> SW
    SW --> V["Verify the target; roll back if it failed or scored worse"]
    K --> A
    AP --> A
    V --> A
```

The main safety rules:

- **Modes:** Automatic switches on its own; Confirm switches asks first except in emergencies;
  Manual only recommends and never changes the network. Idle sweeps and automatic access-point
  steering run only in Automatic mode.
- **Safety holds:** calls, VPNs, pausing, pinning, recent manual network choices, cooldowns, and
  per-AP security mismatches can hold or reject a switch. A connection lost to a captive portal or
  outage is handled as an emergency; calls and VPNs still hold automatic emergency switches.
- **Switch and verify:** every switch is probed afterward; a failed or worse target is rolled back
  and benched for the cooldown.
- **AP-aware steering:** on mesh/extender networks with one SSID, WifiPicker can move to a stronger
  access point of the same network while idle, using the native Windows Wi-Fi backend.

The complete rules and defaults are in [docs/DESIGN.md](docs/DESIGN.md).

## Using WifiPicker

The dashboard opens from the tray menu (**Status…**) or by launching WifiPicker again. Closing it
hides it; the tray app keeps running. Tabs:

- **Overview** — current connection, quality score, latency/loss, access point details, mode,
  pin/pause controls, **Check now**, **Undo last switch**, and the latest decision explanation.
- **Available networks** — visible saved networks with signal, security, and connect/pin actions.
- **Individual access points** — visible BSSIDs with signal, band/channel, PHY, vendor/model,
  advertised load, measured probe quality, and AP security. Selecting a specific BSSID requires
  the native Windows backend.
- **Network performance history** — latency, jitter, packet loss, signal, and throughput charts
  above the recent probe table.
- **Switching history** — network switches, confirmations, manual choices, undos, and access-point
  steers.
- **Diagnostics** — local, redacted-by-default troubleshooting report.
- **Settings** — all tuning options, including the network allow/deny list.

The tray menu offers **Status…**, **Check now**, **Pause**, **Undo last switch**,
**Networks (allow / deny)…**, **Settings…**, **Open log folder**, and **Quit**. **Check now** runs
one check without switching, even while paused.

### Modes and pause

| Mode | Degraded network | Connection down / captive | Idle sweeps and AP steering |
| --- | --- | --- | --- |
| **Automatic** | Switches when idle and safe | Switches automatically | Enabled |
| **Confirm switches** | Recommends when a switch is warranted | Switches automatically | Off |
| **Manual (recommend only)** | Recommends when a switch is warranted | Recommends only | Off |

- **Pin** holds non-emergency switches, idle sweeps, and steering while connected to the pinned
  network. It never joins the pinned network on its own.
- **Pause** stops automatic checks and switching, including emergencies. The Overview tab also has
  temporary pauses (15 minutes, 1 hour, or custom).
- **Undo last switch** returns to the previous network within 5 minutes and starts the
  manual-choice grace period.

## First steps

Run these from PowerShell before trusting automatic switching (use the built
`wifipicker-cli.exe`, or `python -m wifipicker.cli` from a source checkout):

```powershell
.\wifipicker-cli.exe list                     # saved profiles, current connection, visible networks
.\wifipicker-cli.exe aps                      # per-AP signal, band, channel, congestion, rates
.\wifipicker-cli.exe probe --speed            # one quality check (< 5 s)
.\wifipicker-cli.exe snapshot                 # saved profile order and connection modes
.\wifipicker-cli.exe switch-gap "Other SSID"  # risk test: switches away, measures outage, restores
```

`switch-gap` joins another saved profile, measures how long connectivity is lost, then returns to
the original network; `--no-restore` stays on the tested profile instead. It also reports whether
Windows changed saved-profile order or connection modes, and says the gap is unavailable instead
of guessing if no connectivity probe succeeded. A result of 3 s or less means idle-only testing is
fine; 10 s or more means plan on a second USB adapter. It changes your live network connection, so
close calls and downloads first and make sure you can rejoin both networks.

## Privacy and network use

- WifiPicker never requests plaintext Wi-Fi keys, runs `netsh ... key=clear`, or writes passwords,
  profile XML, or key material to history, logs, or diagnostics. It only uses profiles already
  saved in Windows. WifiPicker never edits, reorders, or deletes saved profiles itself, but
  Windows may reorder them or change auto-connect settings during a switch (see
  [Known limitations](#known-limitations)).
- Local data lives in `%LOCALAPPDATA%\WifiPicker`: `config.json`, `history.sqlite3`,
  `wifipicker.log`, and the `setup_done` marker. Probe and switch history is kept locally for 30
  days by default; there is no telemetry or upload.
- Diagnostics use a field whitelist and redact SSIDs, profile names, BSSIDs/MACs, and user paths
  unless you opt in. Reports are only copied or saved when you ask.
- Normal probes connect to `1.1.1.1:443`, `8.8.8.8:443`, and `9.9.9.9:443` (plus IPv6 equivalents
  when available) and request `http://www.msftconnecttest.com/connecttest.txt` for captive-portal
  detection. Optional speed tests download up to 500 KB from `https://speed.cloudflare.com`; there
  is no upload. These connections bind to the active Wi-Fi adapter and do not use a Windows system
  proxy/PAC configuration.

See [docs/DESIGN.md](docs/DESIGN.md) for the full endpoint list and privacy details.

## Known limitations

- Windows may change saved profile order or auto-connect settings when WifiPicker switches
  networks. Run `wifipicker-cli switch-gap "Other SSID"` on your PC to check.
- Per-access-point security checks require the native Windows WLAN API. With the `netsh` fallback,
  only per-network security is available.
- The executables are not code-signed, so Windows SmartScreen may show a warning.

## Build from source

Runtime support is Python 3.10+ on Windows; the locked dev toolchain currently needs Python 3.11+
(CI uses 3.12 and 3.14).

```powershell
py -3 -m venv .venv
.venv\Scripts\activate
python -m pip install --require-hashes -r requirements-dev.lock
python -m pip install --no-deps -e .
python -m wifipicker               # or pythonw -m wifipicker for no console
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
```

The `powershell -ExecutionPolicy Bypass` wrapper runs `build.ps1` for that process only, so it
works on machines whose PowerShell execution policy blocks local scripts. It runs the tests, then
builds `dist\WifiPicker.exe` and `dist\wifipicker-cli.exe`.

See [CONTRIBUTING.md](CONTRIBUTING.md) for checks, lockfile updates, and project layout.

## Documentation

- [docs/DESIGN.md](docs/DESIGN.md) — complete switching rules, safety gates, dashboard details,
  privacy/network endpoints, and reliability behavior.
- [docs/QA.md](docs/QA.md) — automated checks, manual real-hardware verification checklist, and
  switch-gap measurement template.
- [CONTRIBUTING.md](CONTRIBUTING.md) — development setup, code layout, and guidelines.

## License

MIT — see [LICENSE](LICENSE).
