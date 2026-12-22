"""Per-user single-instance activation channel (second launch shows the Status window)."""
from __future__ import annotations

import getpass
import hashlib
import time
from collections.abc import Callable

from PyQt6.QtNetwork import QLocalServer, QLocalSocket

ACTIVATE_MESSAGE = b"activate\n"


def is_activate_message(data: bytes) -> bool:
    return any(line.strip() == b"activate" for line in data.splitlines())


def server_name(user: str | None = None) -> str:
    who = user or getpass.getuser()
    digest = hashlib.sha1(who.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]
    return f"WifiPicker-{digest}"


def notify_running(name: str | None = None, timeout_ms: int = 500, retries: int = 15) -> bool:
    """Ask a running instance to show its Status window. False when none answered."""
    name = name or server_name()
    for attempt in range(max(1, retries)):
        sock = QLocalSocket()
        sock.connectToServer(name)
        if sock.waitForConnected(timeout_ms):
            sock.write(ACTIVATE_MESSAGE)
            sock.flush()
            sock.waitForBytesWritten(timeout_ms)
            sock.disconnectFromServer()
            return True
        sock.abort()
        if attempt + 1 < retries:
            time.sleep(0.1)  # let a just-starting first instance open its server
    return False


class InstanceServer:
    """QLocalServer that calls ``on_activate`` when another launch sends the activate message."""

    def __init__(self, on_activate: Callable[[], None], name: str | None = None, parent=None):
        self.name = name or server_name()
        self._on_activate = on_activate
        self._sockets: dict[int, dict] = {}
        self.server = QLocalServer(parent)
        self.server.newConnection.connect(self._on_connection)

    def listen(self) -> bool:
        QLocalServer.removeServer(self.name)
        return self.server.listen(self.name)

    def close(self) -> None:
        self.server.close()
        self._sockets.clear()

    def _on_connection(self) -> None:
        while self.server.hasPendingConnections():
            sock = self.server.nextPendingConnection()
            if sock is None:
                continue
            state = {"buf": bytearray(), "fired": False}
            self._sockets[id(sock)] = state

            def read(s=sock, st=state):
                st["buf"].extend(bytes(s.readAll()))
                if not st["fired"] and is_activate_message(bytes(st["buf"])):
                    st["fired"] = True
                    self._on_activate()

            def finish(s=sock, st=state):
                read(s, st)
                self._sockets.pop(id(s), None)
                s.deleteLater()

            sock.readyRead.connect(read)
            sock.disconnected.connect(finish)
            if sock.bytesAvailable():
                read()
