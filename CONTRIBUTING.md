# Contributing to WifiPicker

WifiPicker is a Windows-only tray app in Python (PyQt6 + psutil), tested with
pytest and packaged with PyInstaller. Contributions are welcome.

## Development setup

```powershell
py -3 -m venv .venv
.venv\Scripts\activate
pip install -e .[dev]
python -m pytest -q
python -m compileall -q src tests
```

Run the tray app from source with `pythonw -m wifipicker` (or `python -m wifipicker`),
and the diagnostic CLI with `python -m wifipicker.cli list`. Use `.\build.ps1`
to run the tests and build `dist\WifiPicker.exe` and `dist\wifipicker-cli.exe`.

## Project layout

- `src/wifipicker/wlan.py`, `wlan_native.py` — Wi-Fi backends (native WLAN API plus netsh fallback).
- `src/wifipicker/scheduler.py` — probe loop, operating modes, pinning/pausing, emergency/idle switching, manual grace, access-point steering, and dashboard snapshots.
- `src/wifipicker/decision.py`, `scoring.py`, `history.py` — switching rules, quality scores, and local history.
- `src/wifipicker/conditions.py`, `idle.py` — metered/battery checks and idle/call/VPN detection.
- `src/wifipicker/probe.py` — TCP latency/loss, captive-portal check, optional speed test.
- `src/wifipicker/tray.py`, `dashboard.py`, `settings.py`, `settings_dialog.py`, `onboarding.py`, `single_instance.py` — PyQt6 UI and lifecycle.
- `src/wifipicker/diagnostics.py` — local diagnostic report building.
- `src/wifipicker/branding.py`, `src/wifipicker/assets/` — rounded-tile logo PNG/ICO and app/tray icon helpers.
- `docs/logo-original.png` — original transparent logo source; `assets/` holds the resized/tiled icons.
- `src/wifipicker/cli.py` — diagnostic commands.
- `tests/` — unit tests; no real Wi-Fi changes are needed to run them.

## Guidelines

- Keep Wi-Fi calls on the scheduler thread; the UI communicates through tray actions, signals, the scheduler command API/snapshots, and the single-instance channel.
- Never read or store Wi-Fi passwords; only use profiles already saved in Windows.
- Treat SSIDs, profile names, BSSIDs, and netsh output as untrusted input.
- Never put profile XML, passwords, or keys in diagnostics; redact identifiers by default.
- Keep build outputs (`build/`, `dist/`, generated `*.spec` files, executables), caches, logs, and
  local databases out of commits and source archives; `build.ps1` and CI regenerate them.
- Add or update tests for behavior changes and run the full suite before opening a pull request.
- Update `README.md` when behavior, settings, or the manual verification checklist changes.
- Keep commits focused (`feat: ...`, `fix: ...`, `test: ...`, `docs: ...`).

## Reporting issues

Include your Windows version, Wi-Fi adapter/driver, relevant `wifipicker.log` lines from
`%LOCALAPPDATA%\WifiPicker` (redact SSIDs if needed), and the output of
`wifipicker-cli list` or `wifipicker-cli aps`.
