"""PyQt6 tray icon: status window, pause, Check now, allow/deny list."""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
from pathlib import Path

from PyQt6.QtCore import (QAbstractNativeEventFilter, QObject, QRectF, Qt, QTimer, pyqtSignal,
                          pyqtSlot)
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView,
                             QLabel, QMenu, QPushButton, QSystemTrayIcon, QTableWidget,
                             QTableWidgetItem, QVBoxLayout)

from .config import Config, save_config
from .settings_dialog import SettingsDialog
from .wlan import WlanError

log = logging.getLogger("wifipicker.tray")

STATE_COLORS = {"good": "#2e9e5b", "bad": "#d98c1f", "disconnected": "#8a8f98",
                "paused": "#5b6b8c", "error": "#c0392b", "settling": "#d98c1f"}

WM_POWERBROADCAST = 0x0218
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012


def is_resume_message(message: int, wparam: int) -> bool:
    """True for the WM_POWERBROADCAST notifications Windows sends after waking from sleep."""
    return message == WM_POWERBROADCAST and wparam in (PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC)


class _MSG(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint),
                ("wParam", ctypes.c_size_t), ("lParam", ctypes.c_ssize_t)]


class ResumeWatcher(QAbstractNativeEventFilter):
    """Calls ``on_resume()`` when Windows reports the PC resumed from sleep."""

    def __init__(self, on_resume):
        super().__init__()
        self._on_resume = on_resume

    def nativeEventFilter(self, event_type, message):
        if sys.platform == "win32":
            try:
                msg = ctypes.cast(int(message), ctypes.POINTER(_MSG)).contents
                if is_resume_message(int(msg.message), int(msg.wParam)):
                    self._on_resume()
            except Exception:
                log.debug("could not inspect native message", exc_info=True)
        return False, 0


def make_icon(state: str) -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(STATE_COLORS.get(state, STATE_COLORS["disconnected"])))
    p.drawEllipse(2, 2, 60, 60)
    pen = QPen(QColor("#ffffff"), 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    for r in (12, 22):
        p.drawArc(QRectF(32 - r, 46 - r, 2 * r, 2 * r), 45 * 16, 90 * 16)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#ffffff"))
    p.drawEllipse(28, 42, 8, 8)
    p.end()
    return QIcon(pix)


class Bridge(QObject):
    """Carries scheduler-thread events to the GUI thread."""
    status = pyqtSignal(dict)
    warning = pyqtSignal(str)
    switched = pyqtSignal(dict)


class NetworksDialog(QDialog):
    def __init__(self, profiles, cfg: Config, parent=None):
        super().__init__(parent)
        self.setWindowTitle("WifiPicker networks")
        self.resize(520, 360)
        self.table = QTableWidget(len(profiles), 4)
        self.table.setHorizontalHeaderLabels(["Saved network", "Security", "Allow", "Deny"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        for row, prof in enumerate(profiles):
            self.table.setItem(row, 0, QTableWidgetItem(prof.name))
            sec = QTableWidgetItem("/".join(prof.auth) + ("" if prof.secure else "  (never auto-joined)"))
            self.table.setItem(row, 1, sec)
            for col, listed in ((2, prof.name in cfg.allow_list), (3, prof.name in cfg.deny_list)):
                item = QTableWidgetItem()
                item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                item.setCheckState(Qt.CheckState.Checked if listed else Qt.CheckState.Unchecked)
                self.table.setItem(row, col, item)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("If any network is allowed, only allowed networks are used. Deny always wins."))
        layout.addWidget(self.table)
        layout.addWidget(buttons)

    def apply(self, cfg: Config) -> None:
        allow, deny = [], []
        for row in range(self.table.rowCount()):
            name = self.table.item(row, 0).text()
            if self.table.item(row, 3).checkState() == Qt.CheckState.Checked:
                deny.append(name)
            elif self.table.item(row, 2).checkState() == Qt.CheckState.Checked:
                allow.append(name)
        cfg.allow_list, cfg.deny_list = allow, deny


def _rate_text(value) -> str:
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


def ap_summary(status: dict) -> list[str]:
    """Describe the connected access point and link rates for the Status window."""
    parts: list[str] = []
    if status.get("bssid"):
        parts.append(f"AP {status['bssid']}")
    band, channel = status.get("band"), status.get("channel")
    if band and channel:
        parts.append(f"{band} ch {channel}")
    elif band:
        parts.append(str(band))
    elif channel:
        parts.append(f"ch {channel}")
    if status.get("rssi_dbm") is not None:
        parts.append(f"{status['rssi_dbm']} dBm")
    rx, tx = status.get("rx_rate_mbps"), status.get("tx_rate_mbps")
    if rx is not None and tx is not None:
        parts.append(f"Link {_rate_text(rx)}/{_rate_text(tx)} Mbps")
    elif rx is not None:
        parts.append(f"Link rx {_rate_text(rx)} Mbps")
    elif tx is not None:
        parts.append(f"Link tx {_rate_text(tx)} Mbps")
    return parts


class StatusWindow(QDialog):
    """Small non-modal window with live scheduler state; closing only hides it."""

    def __init__(self, on_check, on_networks, on_settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("WifiPicker status")
        self.setMinimumWidth(460)
        self.heading = QLabel("Starting…")
        self.heading.setStyleSheet("font-size: 16px; font-weight: 600;")
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.last = QLabel("No switch yet this session")
        self.last.setWordWrap(True)

        check = QPushButton("Check now")
        check.clicked.connect(on_check)
        networks = QPushButton("Networks…")
        networks.clicked.connect(on_networks)
        settings = QPushButton("Settings…")
        settings.clicked.connect(on_settings)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        self.check_button = check

        buttons = QHBoxLayout()
        buttons.addWidget(check)
        buttons.addWidget(networks)
        buttons.addWidget(settings)
        buttons.addStretch(1)
        buttons.addWidget(close)

        layout = QVBoxLayout(self)
        layout.addWidget(self.heading)
        layout.addWidget(self.detail)
        layout.addWidget(self.note)
        layout.addWidget(self.last)
        layout.addLayout(buttons)

    def update_status(self, s: dict) -> None:
        state = s.get("state", "disconnected")
        if s.get("ssid"):
            self.heading.setText(str(s["ssid"]))
            state_label = {"good": "Connected · Good", "bad": "Connected · Bad",
                           "paused": "Connected · Paused",
                           "settling": "Connected · Settling"}.get(state, state.capitalize())
            latency = s.get("latency_ms")
            signal = s.get("signal")
            parts = [state_label, f"Signal {'?' if signal is None else signal}%",
                     f"Quality {s.get('quality', 0)}", f"Score {s.get('score', 0)}",
                     "Latency —" if latency is None else f"Latency {latency:.0f} ms"]
            if s.get("loss") is not None:
                parts.append(f"Loss {s['loss'] * 100:.0f}%")
            if s.get("captive"):
                parts.append("Captive portal")
            ap_parts = ap_summary(s)
            parts.extend(ap_parts)
            self.detail.setText(" · ".join(parts))
            self.detail.setToolTip(" · ".join(ap_parts))
        else:
            self.heading.setText({"paused": "Paused", "error": "Wi-Fi error"}.get(state, "Not connected"))
            self.detail.setText("")
            self.detail.setToolTip("")
        self.note.setText(s.get("note", "") or "")

    def update_event(self, event: dict) -> None:
        when = time.strftime("%H:%M", time.localtime(event.get("ts", 0)))
        new_q = event.get("new_quality")
        quality = f" (quality {new_q})" if new_q is not None else f" (old score {event.get('old_score', 0)})"
        self.last.setText(f"Last switch {when}: {event['from']} → {event['to']}{quality}")


class TrayApp(QObject):
    def __init__(self, cfg: Config, cfg_path: Path, scheduler, bridge: Bridge, log_dir: Path):
        super().__init__()
        self.cfg, self.cfg_path, self.scheduler, self.log_dir = cfg, cfg_path, scheduler, log_dir
        self._last_status: dict = {}
        self._last_event: dict | None = None
        self.status_window: StatusWindow | None = None
        self.tray = QSystemTrayIcon(make_icon("paused" if cfg.paused else "disconnected"))
        self.tray.setToolTip("WifiPicker: starting")
        menu = QMenu()
        status = QAction("Status…", menu)
        status.triggered.connect(self.show_status)
        self.status_action = QAction("Starting…", menu)
        self.status_action.setEnabled(False)
        self.note_action = QAction("", menu)
        self.note_action.setEnabled(False)
        check = QAction("Check now", menu)
        check.triggered.connect(self.scheduler.check_now)
        self.pause_action = QAction("Pause", menu)
        self.pause_action.setCheckable(True)
        self.pause_action.setChecked(cfg.paused)
        self.pause_action.toggled.connect(self.set_paused)
        self.undo_action = QAction("Undo last switch", menu)
        self.undo_action.setEnabled(False)
        self.undo_action.triggered.connect(self.undo)
        networks = QAction("Networks (allow / deny)…", menu)
        networks.triggered.connect(self.open_networks)
        settings = QAction("Settings…", menu)
        settings.triggered.connect(self.open_settings)
        self._undo_timer = QTimer(self)
        self._undo_timer.setSingleShot(True)
        self._undo_timer.timeout.connect(lambda: self.undo_action.setEnabled(False))
        self._last_message = ""
        logs = QAction("Open log folder", menu)
        logs.triggered.connect(lambda: os.startfile(str(self.log_dir)))  # noqa: S606 - fixed local path
        quit_action = QAction("Quit", menu)
        quit_action.triggered.connect(QApplication.quit)
        menu.addAction(status)
        menu.addSeparator()
        for a in (self.status_action, self.note_action):
            menu.addAction(a)
        menu.addSeparator()
        for a in (check, self.undo_action, self.pause_action):
            menu.addAction(a)
        menu.addSeparator()
        for a in (networks, settings, logs):
            menu.addAction(a)
        menu.addSeparator()
        menu.addAction(quit_action)
        self.menu = menu
        self.tray.setContextMenu(menu)
        self.tray.messageClicked.connect(self.on_message_clicked)
        bridge.status.connect(self.on_status)
        bridge.warning.connect(self.on_warning)
        bridge.switched.connect(self.on_switched)
        self.resume_filter = None
        if sys.platform == "win32":
            app = QApplication.instance()
            if app is not None:
                self.resume_filter = ResumeWatcher(self.scheduler.check_now)
                app.installNativeEventFilter(self.resume_filter)
        self.tray.show()

    @pyqtSlot()
    def show_status(self) -> None:
        """Bring up the live Status window (also called on a second launch)."""
        if self.status_window is None:
            self.status_window = StatusWindow(self.scheduler.check_now, self.open_networks, self.open_settings)
            if self._last_status:
                self.status_window.update_status(self._last_status)
            if self._last_event is not None:
                self.status_window.update_event(self._last_event)
        self.status_window.show()
        self.status_window.raise_()
        self.status_window.activateWindow()

    @pyqtSlot(dict)
    def on_status(self, s: dict) -> None:
        self._last_status = dict(s)
        state = "paused" if self.cfg.paused and s.get("state") != "error" else s.get("state", "disconnected")
        self.tray.setIcon(make_icon(state))
        if s.get("ssid"):
            latency = s.get("latency_ms")
            line = f"{s['ssid']} · quality {s.get('quality', 0)} · " \
                   f"{'—' if latency is None else f'{latency:.0f} ms'} · signal {s.get('signal') or '?'}%"
        else:
            line = s.get("note", "Not connected")
        self.status_action.setText(line)
        self.note_action.setText(s.get("note", "") if s.get("ssid") else "")
        self.tray.setToolTip(f"WifiPicker\n{line}\n{s.get('note', '')}"[:127])
        if self.status_window is not None:
            self.status_window.update_status(s)

    @pyqtSlot(dict)
    def on_switched(self, event: dict) -> None:
        self._last_event = dict(event)
        self.undo_action.setText(f"Undo: go back to {event['from']}")
        self.undo_action.setEnabled(True)
        self._undo_timer.start(int(self.cfg.undo_window_s * 1000))
        if self.status_window is not None:
            self.status_window.update_event(event)
        if not self.cfg.notify_switches:
            return
        new_q = event.get("new_quality")
        detail = f"Quality {new_q} (was {event['old_score']} on {event['from']})" if new_q is not None \
            else f"Left {event['from']} (score {event['old_score']})"
        self._last_message = "switch"
        self.tray.showMessage(f"Switched to {event['to']}", f"{detail}.\nClick here to undo.",
                              QSystemTrayIcon.MessageIcon.Information, 10000)

    @pyqtSlot()
    def on_message_clicked(self) -> None:
        if self._last_message == "switch" and self.undo_action.isEnabled():
            self.undo()

    @pyqtSlot()
    def undo(self) -> None:
        self.undo_action.setEnabled(False)
        self._undo_timer.stop()
        self.scheduler.request_undo()

    @pyqtSlot()
    def open_settings(self) -> None:
        dialog = SettingsDialog(self.cfg, getattr(self.scheduler.wlan, "backend", "netsh"))
        if dialog.exec() == QDialog.DialogCode.Accepted:
            dialog.apply(self.cfg)
            save_config(self.cfg, self.cfg_path)
            self.scheduler.check_now()

    @pyqtSlot(str)
    def on_warning(self, message: str) -> None:
        self._last_message = "warning"
        self.tray.showMessage("WifiPicker security warning", message,
                              QSystemTrayIcon.MessageIcon.Warning, 15000)

    @pyqtSlot(bool)
    def set_paused(self, paused: bool) -> None:
        self.cfg.paused = paused
        save_config(self.cfg, self.cfg_path)
        self.scheduler.check_now()

    @pyqtSlot()
    def open_networks(self) -> None:
        try:
            profiles = self.scheduler.profiles(refresh=True)
        except WlanError as exc:
            self.tray.showMessage("WifiPicker", f"Could not read saved networks: {exc}")
            return
        dialog = NetworksDialog(profiles, self.cfg)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            dialog.apply(self.cfg)
            save_config(self.cfg, self.cfg_path)
