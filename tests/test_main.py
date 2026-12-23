import sys

import pytest

from wifipicker import main as main_module
from wifipicker.main import cleanup_resources


def test_cleanup_resources_stops_scheduler_before_closing_and_releases_everything():
    events = []

    class Scheduler:
        alive = True

        def stop(self):
            events.append("scheduler.stop")

        def join(self, timeout):
            events.append(("scheduler.join", timeout))
            self.alive = False

        def is_alive(self):
            events.append("scheduler.is_alive")
            return self.alive

    class Wlan:
        def close(self):
            events.append("wlan.close")

    class History:
        def close(self):
            events.append("history.close")

    class Server:
        def close(self):
            events.append("server.close")

    class Notifier:
        def close(self):
            events.append("notifier.close")

    class App:
        def removeNativeEventFilter(self, native_filter):
            events.append(("remove_filter", native_filter))

    class Lock:
        def unlock(self):
            events.append("lock.unlock")

    resume = object()
    cleanup_resources(scheduler=Scheduler(), wlan=Wlan(), history=History(), server=Server(),
                      notifier=Notifier(), app=App(), resume_filter=resume, lock=Lock(),
                      join_timeout=3.5)
    assert events == [
        "scheduler.stop", "scheduler.is_alive", ("scheduler.join", 3.5), "scheduler.is_alive",
        "wlan.close", "history.close", ("remove_filter", resume), "server.close",
        "notifier.close", "lock.unlock",
    ]


def test_cleanup_resources_closes_backend_when_scheduler_stop_raises_but_is_stopped():
    events = []

    class Scheduler:
        def stop(self):
            events.append("scheduler.stop")
            raise RuntimeError("stop failed")

        def is_alive(self):
            events.append("scheduler.is_alive")
            return False

        def join(self, timeout):
            events.append("scheduler.join")

    class Closable:
        def __init__(self, name):
            self.name = name

        def close(self):
            events.append(self.name)

    cleanup_resources(scheduler=Scheduler(), wlan=Closable("wlan.close"),
                      history=Closable("history.close"), server=Closable("server.close"),
                      notifier=Closable("notifier.close"))
    assert events == ["scheduler.stop", "scheduler.is_alive", "scheduler.is_alive", "wlan.close",
                      "history.close", "server.close", "notifier.close"]
    assert "scheduler.join" not in events


def test_cleanup_resources_keeps_backend_open_when_scheduler_is_still_running():
    events = []

    class Scheduler:
        def stop(self):
            events.append("scheduler.stop")

        def is_alive(self):
            events.append("scheduler.is_alive")
            return True

        def join(self, timeout):
            events.append("scheduler.join")
            raise RuntimeError("join failed")

    class Wlan:
        def close(self):
            events.append("wlan.close")

    class History:
        def close(self):
            events.append("history.close")

    class Server:
        def close(self):
            events.append("server.close")

    class Notifier:
        def close(self):
            events.append("notifier.close")

    class App:
        def removeNativeEventFilter(self, native_filter):
            events.append(("remove_filter", native_filter))

    class Lock:
        def unlock(self):
            events.append("lock.unlock")

    resume = object()
    cleanup_resources(scheduler=Scheduler(), wlan=Wlan(), history=History(), server=Server(),
                      notifier=Notifier(), app=App(), resume_filter=resume, lock=Lock())
    assert events == [
        "scheduler.stop", "scheduler.is_alive", "scheduler.join", ("remove_filter", resume),
        "server.close", "notifier.close", "lock.unlock",
    ]
    assert "wlan.close" not in events and "history.close" not in events


def test_cleanup_resources_continues_after_individual_resource_errors():
    events = []

    class Wlan:
        def close(self):
            events.append("wlan.close")
            raise RuntimeError("wlan close failed")

    class History:
        def close(self):
            events.append("history.close")

    class Server:
        def close(self):
            events.append("server.close")
            raise RuntimeError("server close failed")

    class Notifier:
        def close(self):
            events.append("notifier.close")

    class App:
        def removeNativeEventFilter(self, native_filter):
            events.append(("remove_filter", native_filter))
            raise RuntimeError("filter removal failed")

    class Lock:
        def unlock(self):
            events.append("lock.unlock")

    resume = object()
    cleanup_resources(wlan=Wlan(), history=History(), server=Server(), notifier=Notifier(),
                      app=App(), resume_filter=resume, lock=Lock())
    assert events == ["wlan.close", "history.close", ("remove_filter", resume), "server.close",
                      "notifier.close", "lock.unlock"]


def test_main_installs_single_resume_watcher_and_cleans_up_in_order(tmp_path, monkeypatch):
    events = []

    class FakeSignal:
        def __init__(self, name):
            self.name = name

        def emit(self, *args):
            events.append((self.name, args))

    class FakeBridge:
        def __init__(self):
            self.status = FakeSignal("status")
            self.warning = FakeSignal("warning")
            self.switched = FakeSignal("switched")
            self.snapshot = FakeSignal("snapshot")

    class FakeScheduler:
        def __init__(self, *args, **kwargs):
            events.append("scheduler.init")
            self.kwargs = kwargs

        def check_now(self):
            events.append("scheduler.check_now")

        def start(self):
            events.append("scheduler.start")

        def stop(self):
            events.append("scheduler.stop")

        def is_alive(self):
            events.append("scheduler.is_alive")
            return False

        def join(self, timeout):
            events.append("scheduler.join")

    class FakeWlan:
        backend = "fake"

        def close(self):
            events.append("wlan.close")

    class FakeHistory:
        def __init__(self, path):
            events.append("history.init")
            self.path = path

        def prune(self, cutoff):
            events.append("history.prune")

        def close(self):
            events.append("history.close")

    class FakeServer:
        def __init__(self, show_status):
            events.append("server.init")

        def listen(self):
            events.append("server.listen")
            return True

        def close(self):
            events.append("server.close")

    class FakeNotifier:
        def __init__(self, check_now):
            events.append("notifier.init")

        def close(self):
            events.append("notifier.close")

    fake_resume = object()

    class FakeResumeWatcher:
        def __new__(cls, check_now):
            events.append("resume.init")
            return fake_resume

    class FakeLock:
        def __init__(self, path):
            events.append("lock.init")

        def tryLock(self, timeout):
            events.append("lock.tryLock")
            return True

        def unlock(self):
            events.append("lock.unlock")

    app_holder = {}

    class FakeApp:
        def __init__(self, argv):
            events.append("app.init")
            self.filters = []
            self.window_icon = None
            app_holder["app"] = self

        def setQuitOnLastWindowClosed(self, value):
            events.append("app.setQuitOnLastWindowClosed")

        def setWindowIcon(self, icon):
            events.append("app.setWindowIcon")
            self.window_icon = icon

        def installNativeEventFilter(self, native_filter):
            self.filters.append(native_filter)
            events.append("app.install_filter")

        def removeNativeEventFilter(self, native_filter):
            events.append("app.remove_filter")

        def exec(self):
            events.append("app.exec")
            return 0

    class FakeTrayIcon:
        @staticmethod
        def isSystemTrayAvailable():
            return True

    class FakeTrayApp:
        def __init__(self, cfg_arg, cfg_path, scheduler, bridge, base):
            events.append("tray.init")
            self.scheduler = scheduler

        def show_status(self):
            pass

    fake_app_icon = object()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(main_module, "app_icon", lambda: fake_app_icon)
    monkeypatch.setattr(main_module, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(main_module, "setup_logging", lambda base: events.append("logging"))
    monkeypatch.setattr(main_module, "first_run_pending", lambda base: False)
    monkeypatch.setattr(main_module, "History", FakeHistory)
    monkeypatch.setattr(main_module, "create_client", lambda: FakeWlan())
    monkeypatch.setattr(main_module, "SystemConditions", lambda cfg_arg: ("conditions", cfg_arg))
    monkeypatch.setattr(main_module, "IdleDetector", lambda cfg_arg: ("idle", cfg_arg))
    monkeypatch.setattr(main_module, "DecisionEngine", lambda cfg_arg: ("engine", cfg_arg))
    monkeypatch.setattr(main_module, "Scheduler", FakeScheduler)
    monkeypatch.setattr(main_module, "InstanceServer", FakeServer)
    monkeypatch.setattr(main_module, "WlanNotifier", FakeNotifier)

    import PyQt6.QtCore as qtcore
    import PyQt6.QtWidgets as qtwidgets

    import wifipicker.tray as tray_module

    monkeypatch.setattr(tray_module, "Bridge", FakeBridge)
    monkeypatch.setattr(tray_module, "TrayApp", FakeTrayApp)
    monkeypatch.setattr(tray_module, "ResumeWatcher", FakeResumeWatcher)
    monkeypatch.setattr(qtcore, "QLockFile", FakeLock)
    monkeypatch.setattr(qtwidgets, "QApplication", FakeApp)
    monkeypatch.setattr(qtwidgets, "QSystemTrayIcon", FakeTrayIcon)

    assert main_module.main() == 0
    app = app_holder["app"]
    assert app.filters == [fake_resume]
    assert app.window_icon is fake_app_icon
    assert events.count("resume.init") == 1
    assert events.index("app.init") < events.index("app.setWindowIcon") < events.index("tray.init")
    assert events.index("app.install_filter") < events.index("scheduler.start") < events.index("app.exec")
    assert events.index("app.exec") < events.index("scheduler.stop") < events.index("wlan.close")
    assert events.index("wlan.close") < events.index("history.close") < events.index("app.remove_filter")
    assert events.index("app.remove_filter") < events.index("server.close") < events.index("notifier.close")
    assert events[-1] == "lock.unlock"


def _run_first_run_main(monkeypatch, tmp_path, accepted: bool):
    from PyQt6.QtWidgets import QDialog

    events = []
    callbacks = []

    class FakeTimer:
        @staticmethod
        def singleShot(delay, callback):
            events.append(("timer", delay))
            callbacks.append(callback)

    class FakeWelcome:
        def __init__(self, cfg, cfg_path, base):
            events.append("welcome.init")

        def exec(self):
            events.append("welcome.exec")
            return (QDialog.DialogCode.Accepted if accepted else QDialog.DialogCode.Rejected)

        def apply(self):
            events.append("welcome.apply")

    class FakeScheduler:
        def __init__(self, *args, **kwargs):
            events.append("scheduler.init")

        def check_now(self):
            events.append("scheduler.check_now")

        def start(self):
            events.append("scheduler.start")

        def stop(self):
            events.append("scheduler.stop")

        def is_alive(self):
            events.append("scheduler.is_alive")
            return False

        def join(self, timeout):
            events.append("scheduler.join")

    class FakeWlan:
        backend = "wlanapi"

        def close(self):
            events.append("wlan.close")

    class FakeHistory:
        def __init__(self, path):
            pass

        def prune(self, cutoff):
            pass

        def close(self):
            events.append("history.close")

    class FakeServer:
        def __init__(self, show_status):
            pass

        def listen(self):
            return True

        def close(self):
            events.append("server.close")

    class FakeNotifier:
        def __init__(self, check_now):
            pass

        def close(self):
            events.append("notifier.close")

    class FakeResumeWatcher:
        def __init__(self, check_now):
            pass

    class FakeLock:
        def __init__(self, path):
            pass

        def tryLock(self, timeout):
            return True

        def unlock(self):
            events.append("lock.unlock")

    class FakeApp:
        def __init__(self, argv):
            pass

        def setQuitOnLastWindowClosed(self, value):
            pass

        def setWindowIcon(self, icon):
            pass

        def installNativeEventFilter(self, native_filter):
            pass

        def removeNativeEventFilter(self, native_filter):
            pass

        def exec(self):
            events.append("app.exec")
            for callback in callbacks:
                callback()
            return 0

    class FakeTrayApp:
        def __init__(self, cfg, cfg_path, scheduler, bridge, base):
            events.append("tray.init")

        def show_status(self):
            pass

    class FakeTrayIcon:
        @staticmethod
        def isSystemTrayAvailable():
            return True

    class FakeSignal:
        def emit(self, *args):
            pass

    class FakeBridge:
        def __init__(self):
            self.status = FakeSignal()
            self.warning = FakeSignal()
            self.switched = FakeSignal()
            self.snapshot = FakeSignal()

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(main_module, "app_icon", lambda: object())
    monkeypatch.setattr(main_module, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(main_module, "setup_logging", lambda base: None)
    monkeypatch.setattr(main_module, "first_run_pending", lambda base: True)
    monkeypatch.setattr(main_module, "WelcomeDialog", FakeWelcome)
    monkeypatch.setattr(main_module, "History", FakeHistory)
    monkeypatch.setattr(main_module, "create_client", lambda: FakeWlan())
    monkeypatch.setattr(main_module, "SystemConditions", lambda cfg: object())
    monkeypatch.setattr(main_module, "IdleDetector", lambda cfg: object())
    monkeypatch.setattr(main_module, "DecisionEngine", lambda cfg: object())
    monkeypatch.setattr(main_module, "Scheduler", FakeScheduler)
    monkeypatch.setattr(main_module, "InstanceServer", FakeServer)
    monkeypatch.setattr(main_module, "WlanNotifier", FakeNotifier)

    import PyQt6.QtCore as qtcore
    import PyQt6.QtWidgets as qtwidgets

    import wifipicker.tray as tray_module

    monkeypatch.setattr(tray_module, "Bridge", FakeBridge)
    monkeypatch.setattr(tray_module, "TrayApp", FakeTrayApp)
    monkeypatch.setattr(tray_module, "ResumeWatcher", FakeResumeWatcher)
    monkeypatch.setattr(qtcore, "QLockFile", FakeLock)
    monkeypatch.setattr(qtcore, "QTimer", FakeTimer)
    monkeypatch.setattr(qtwidgets, "QApplication", FakeApp)
    monkeypatch.setattr(qtwidgets, "QSystemTrayIcon", FakeTrayIcon)

    assert main_module.main() == 0
    return events


@pytest.mark.parametrize("accepted", [True, False])
def test_main_starts_scheduler_only_after_first_run_welcome_closes(
        tmp_path, monkeypatch, accepted):
    events = _run_first_run_main(monkeypatch, tmp_path, accepted)
    timer = ("timer", 300)
    assert timer in events
    assert events.index(timer) < events.index("welcome.exec") < events.index("scheduler.start")
    if accepted:
        assert events.index("welcome.apply") < events.index("scheduler.start")
    else:
        assert "welcome.apply" not in events
    assert events.index("scheduler.start") < events.index("scheduler.stop")
