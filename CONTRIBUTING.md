# Contributing to WifiPicker

WifiPicker is a Windows-only tray app in Python (PyQt6 + psutil), tested with pytest, linted
with ruff, type-checked with mypy on the core modules, and packaged with PyInstaller.
Contributions are welcome.

## Development setup

The runtime package supports Python 3.10+, but the locked dev toolchain currently requires Python
3.11+ (CI uses 3.12 and 3.14):

```powershell
py -3 -m venv .venv
.venv\Scripts\activate
python -m pip install --require-hashes -r requirements-dev.lock
python -m pip install --no-deps -e .
```

## Checks

Run these before opening a pull request:

```powershell
ruff check src tests run_wifipicker.py run_cli.py
python -m mypy
python -m pytest -q
python -m compileall -q src tests
python -m pip_audit -r requirements-dev.lock --strict
```

`mypy` runs in strict mode for the core modules listed in `pyproject.toml`.

## Running and building

Run the tray app from source with `pythonw -m wifipicker` (or `python -m wifipicker`), and the
diagnostic CLI with `python -m wifipicker.cli list`. Use
`powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1` to run the tests and build
`dist\WifiPicker.exe` and `dist\wifipicker-cli.exe` (the wrapper avoids local execution-policy
blocks).

CI (`.github/workflows/ci.yml`) has quality, test-matrix (Python 3.12 and 3.14), and build jobs.
The release workflow triggers on `v*` tags, verifies the tag matches both `pyproject.toml` and
`wifipicker.__version__`, reuses `build.ps1`, smoke-tests the CLI, writes SHA-256 checksums, and
attests build provenance. Keep both version strings in sync when releasing.

## Updating the lockfile

After changing dependencies in `pyproject.toml`, regenerate the hashed lockfile and commit it:

```powershell
python -m piptools compile --extra dev --generate-hashes --allow-unsafe --strip-extras --output-file requirements-dev.lock pyproject.toml
```

Generate it on Windows with Python 3.12 or 3.14. CI installs it with `--require-hashes`.

## Project layout

- `src/wifipicker/wlan.py`, `wlan_native.py` — Wi-Fi backends (native WLAN API plus netsh fallback).
- `src/wifipicker/scheduler.py` — probe loop, operating modes, pinning/pausing, emergency/idle switching, manual grace, access-point steering, and dashboard snapshots.
- `src/wifipicker/decision.py`, `scoring.py`, `history.py` — switching rules, quality scores, and local history.
- `src/wifipicker/conditions.py`, `idle.py` — metered/battery checks and idle/call/VPN detection.
- `src/wifipicker/probe.py` — TCP latency/loss, captive-portal check, optional speed test.
- `src/wifipicker/tray.py`, `dashboard.py`, `settings.py`, `settings_dialog.py`, `onboarding.py`, `single_instance.py`, `wlan_events.py` — PyQt6 UI and lifecycle.
- `src/wifipicker/diagnostics.py` — local diagnostic report building.
- `src/wifipicker/branding.py`, `src/wifipicker/assets/` — rounded-tile logo PNG/ICO and app/tray icon helpers.
- `src/wifipicker/cli.py` — diagnostic commands.
- `tests/` — unit tests; no real Wi-Fi changes are needed to run them.
- `build.ps1`, `.github/workflows/` — build script and CI/release workflows.
- `requirements-dev.lock`, `pyproject.toml` — locked dev dependencies and lint/type/test config.
- `docs/DESIGN.md` — detailed behavior, safety rules, privacy/network endpoints, and lifecycle.
- `docs/QA.md` — automated checks, manual hardware checklist, and live `switch-gap` measurements.
- `docs/dashboard.png` — dashboard screenshot (sample data); `docs/logo-original.png` — original transparent logo source.
- `README.md` — user-facing overview, download/run instructions, and quick start.

## Guidelines

- Keep Wi-Fi calls on the scheduler thread; the UI communicates through tray actions, signals, the scheduler command API/snapshots, and the single-instance channel.
- Never read or store Wi-Fi passwords; only use profiles already saved in Windows. Never modify, reorder, or delete saved Wi-Fi profiles.
- Treat SSIDs, profile names, BSSIDs, and netsh output as untrusted input.
- Never put profile XML, passwords, or keys in diagnostics; redact identifiers by default.
- Keep build outputs (`build/`, `dist/`, generated `*.spec` files, executables), caches, logs, and
  local databases out of commits and source archives; `build.ps1` and CI regenerate them.
- Add or update tests for behavior changes, run the full suite plus lint/mypy as applicable, and
  keep changes behavior-preserving when doing cleanup.
- Update `README.md` for user-visible changes, `docs/DESIGN.md` for behavior/settings details, and
  `docs/QA.md` when the manual checklist or hardware measurements change.
- For live-hardware tests, use saved test networks only, snapshot profile order and connection
  modes first, restore the origin connection afterward, and do not disturb another user's real
  `%LOCALAPPDATA%\WifiPicker` data.
- Keep commits focused (`feat: ...`, `fix: ...`, `test: ...`, `docs: ...`).

## Reporting issues

Include your Windows version, Wi-Fi adapter/driver, relevant `wifipicker.log` lines from
`%LOCALAPPDATA%\WifiPicker` (redact SSIDs if needed), and the output of
`wifipicker-cli list` or `wifipicker-cli aps`.
