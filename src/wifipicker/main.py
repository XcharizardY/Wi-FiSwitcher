"""Starts the tray app."""
from __future__ import annotations

import logging
import sys
import time

from .branding import app_icon
from .conditions import SystemConditions
from .config import app_dir, load_config
from .decision import DecisionEngine
from .history import History
from .idle import IdleDetector
from .log import setup_logging
from .onboarding import WelcomeDialog, first_run_pending
from .scheduler import Scheduler
from .single_instance import InstanceServer, notify_running
from .wlan_events import WlanNotifier
from .wlan_native import create_client


def cleanup_resources(*, scheduler=None, wlan=None, history=None, server=None, notifier=None,
                      app=None, resume_filter=None, lock=None, join_timeout: float = 15.0) -> None:
    log = logging.getLogger("wifipicker")

    def safe(label: str, action) -> None:
        try:
            action()
        except Exception:
            log.warning("shutdown cleanup failed: %s", label, exc_info=True)

    scheduler_stopped = True
    if scheduler is not None:
        try:
            scheduler.stop()
        except Exception:
            log.warning("shutdown cleanup failed: stop scheduler", exc_info=True)
        try:
            if scheduler.is_alive():
                scheduler.join(join_timeout)
            if scheduler.is_alive():
                scheduler_stopped = False
                log.warning("scheduler did not stop in time; leaving Wi-Fi and history to process exit")
        except Exception:
            scheduler_stopped = False
            log.warning("shutdown cleanup failed: join scheduler", exc_info=True)
    if scheduler_stopped:
        if wlan is not None and hasattr(wlan, "close"):
            safe("close Wi-Fi backend", wlan.close)
        if history is not None:
            safe("close history", history.close)
    if app is not None and resume_filter is not None:
        safe("remove resume filter", lambda: app.removeNativeEventFilter(resume_filter))
    if server is not None:
        safe("close activation server", server.close)
    if notifier is not None:
        close = getattr(notifier, "close", None)
        if close is not None:
            safe("close WLAN notifier", close)
    if lock is not None:
        safe("release single-instance lock", lock.unlock)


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
    app.setWindowIcon(app_icon())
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
                          on_switch=bridge.switched.emit, on_snapshot=bridge.snapshot.emit,
                          conditions=SystemConditions(cfg))
    tray = TrayApp(cfg, cfg_path, scheduler, bridge, base)
    server = InstanceServer(tray.show_status)
    if not server.listen():
        log.warning("could not open the activation channel; second launches will just exit")
    notifier = WlanNotifier(scheduler.check_now)
    resume = ResumeWatcher(scheduler.check_now)
    app.installNativeEventFilter(resume)

    started = False

    def start_scheduler() -> None:
        nonlocal started
        if started:
            return
        started = True
        scheduler.start()
        log.info("WifiPicker started (Wi-Fi backend: %s)", wlan.backend)

    welcome = None
    if first_run_pending(base):
        def show_welcome() -> None:
            nonlocal welcome
            welcome = WelcomeDialog(cfg, cfg_path, base)
            try:
                if welcome.exec() == QDialog.DialogCode.Accepted:
                    welcome.apply()
            finally:
                # Do not probe or switch networks before the user has seen the welcome dialog.
                start_scheduler()

        QTimer.singleShot(300, show_welcome)
    else:
        start_scheduler()

    code = app.exec()
    cleanup_resources(scheduler=scheduler, wlan=wlan, history=history, server=server,
                      notifier=notifier, app=app, resume_filter=resume, lock=lock)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
