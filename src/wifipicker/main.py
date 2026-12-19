"""Starts the tray app."""
from __future__ import annotations

import logging
import sys
import time

from .config import app_dir, load_config
from .conditions import SystemConditions
from .decision import DecisionEngine
from .history import History
from .idle import IdleDetector
from .log import setup_logging
from .onboarding import WelcomeDialog, first_run_pending
from .scheduler import Scheduler
from .single_instance import InstanceServer, notify_running
from .wlan_events import WlanNotifier
from .wlan_native import create_client


def main() -> int:
    if sys.platform != "win32":
        print("WifiPicker runs on Windows 10/11.")
        return 1
    from PyQt6.QtCore import QLockFile, QTimer
    from PyQt6.QtWidgets import QApplication, QDialog, QSystemTrayIcon

    from .tray import Bridge, ResumeWatcher, TrayApp

    base = app_dir()
    setup_logging(base)
    log = logging.getLogger("wifipicker")
    cfg_path = base / "config.json"
    cfg = load_config(cfg_path)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    lock = QLockFile(str(base / "wifipicker.lock"))
    if not lock.tryLock(100):
        if not notify_running():
            log.info("another instance is already running")
        return 0
    if not QSystemTrayIcon.isSystemTrayAvailable():
        log.error("system tray not available")
        return 1

    history = History(base / "history.sqlite3")
    history.prune(time.time() - cfg.history_keep_days * 86400)
    bridge = Bridge()
    wlan = create_client()
    scheduler = Scheduler(cfg, wlan, history, DecisionEngine(cfg), IdleDetector(cfg),
                          on_status=bridge.status.emit, on_warning=bridge.warning.emit,
                          on_switch=bridge.switched.emit, conditions=SystemConditions(cfg))
    tray = TrayApp(cfg, cfg_path, scheduler, bridge, base)  # noqa: F841 - keeps the tray alive
    server = InstanceServer(tray.show_status)
    if not server.listen():
        log.warning("could not open the activation channel; second launches will just exit")
    notifier = WlanNotifier(scheduler.check_now)
    resume = ResumeWatcher(scheduler.check_now)
    app.installNativeEventFilter(resume)
    scheduler.start()
    log.info("WifiPicker started (Wi-Fi backend: %s)", wlan.backend)

    welcome = None
    if first_run_pending(base):
        def show_welcome() -> None:
            nonlocal welcome
            welcome = WelcomeDialog(cfg, cfg_path, base)
            if welcome.exec() == QDialog.DialogCode.Accepted:
                welcome.apply()

        QTimer.singleShot(300, show_welcome)

    code = app.exec()
    scheduler.stop()
    scheduler.join(15)  # long enough for the quit cleanup to restore the origin network (8 s timeout)
    if scheduler.is_alive():
        log.warning("scheduler did not stop in time; leaving Wi-Fi and history to process exit")
    else:
        if hasattr(wlan, "close"):
            wlan.close()
        history.close()
    server.close()
    app.removeNativeEventFilter(resume)
    notifier.close()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
