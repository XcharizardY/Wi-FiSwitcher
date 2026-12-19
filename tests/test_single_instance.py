import os
import threading
import time

from PyQt6.QtCore import QCoreApplication
from PyQt6.QtNetwork import QLocalSocket

from wifipicker.single_instance import (ACTIVATE_MESSAGE, InstanceServer, is_activate_message,
                                        notify_running, server_name)


def test_server_name_is_stable_and_per_user():
    first = server_name("alice")
    assert first == server_name("alice")
    assert first != server_name("bob")
    assert first.startswith("WifiPicker-")


def test_only_activate_messages_are_recognized():
    assert is_activate_message(ACTIVATE_MESSAGE)
    assert is_activate_message(b"activate")
    assert is_activate_message(b"hello\nactivate\n")
    assert not is_activate_message(b"")
    assert not is_activate_message(b"hello\n")
    assert not is_activate_message(b"do not activate\n")


def test_notify_running_returns_false_when_no_instance_listens():
    name = f"WifiPicker-missing-{os.getpid()}-{time.time_ns()}"
    assert notify_running(name, timeout_ms=50, retries=2) is False


def _send_payload(name: str, payload: bytes) -> None:
    sock = QLocalSocket()
    sock.connectToServer(name)
    if sock.waitForConnected(500):
        sock.write(payload)
        sock.flush()
        sock.waitForBytesWritten(500)
        sock.disconnectFromServer()


def _pump_until(qapp, condition, timeout=5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.01)


def test_second_launch_activates_running_instance(qapp):
    name = f"WifiPicker-test-{os.getpid()}-{time.time_ns()}"
    fired = threading.Event()
    server = InstanceServer(fired.set, name=name)
    assert server.listen()
    result = {}
    try:
        thread = threading.Thread(target=lambda: result.setdefault(
            "ok", notify_running(name, timeout_ms=500, retries=5)))
        thread.start()
        _pump_until(qapp, fired.is_set)
        thread.join(2)
    finally:
        server.close()
    assert result.get("ok") is True
    assert fired.is_set()


def test_other_messages_do_not_activate_running_instance(qapp):
    name = f"WifiPicker-test-{os.getpid()}-{time.time_ns()}"
    fired = threading.Event()
    server = InstanceServer(fired.set, name=name)
    assert server.listen()
    try:
        thread = threading.Thread(target=_send_payload, args=(name, b"ping\n"))
        thread.start()
        thread.join(2)
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.01)
    finally:
        server.close()
    assert not fired.is_set()
