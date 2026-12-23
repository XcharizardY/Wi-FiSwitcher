"""First-run welcome dialog and one-time setup marker."""
from __future__ import annotations

import logging
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox, QLabel, QVBoxLayout

from . import autostart
from .config import Config, save_config

log = logging.getLogger("wifipicker.onboarding")
MARKER_NAME = "setup_done"

WELCOME_TEXT = (
    "WifiPicker sits in the notification area and keeps you on the best Wi-Fi network "
    "you already saved in Windows.<br><br>"
    "• <b>Private:</b> It only uses networks already saved in Windows and never reads "
    "passwords.<br>"
    "• <b>Careful switching:</b> It switches immediately if the connection is truly down "
    "(like a captive portal), but waits until you are idle before reacting to a slow "
    "network, and leaves Wi-Fi alone during calls and VPNs.<br>"
    "• <b>Respects your choice:</b> It pauses automatic changes for a while after you pick "
    "a network yourself, and while you are idle briefly tests other saved networks, moving "
    "only to a clearly better one.<br>"
    "• <b>Mesh steering:</b> On mesh or multi-access-point networks, while idle it can "
    "reconnect to a much stronger access point of the same Wi-Fi network (using the native "
    "Windows Wi-Fi backend; no notification or undo).<br>"
    "• <b>Metered and battery:</b> It skips speed tests and idle testing on metered "
    "connections or low battery, while still fixing a dead connection.<br>"
    "• <b>Stay in control:</b> The tray's Status… window has tabs for networks, access "
    "points, history, diagnostics, and settings, plus Automatic, Confirm, and Manual modes, "
    "network pinning, and temporary pauses.<br>"
    "• <b>Easy undo:</b> After a switch, click the notification or use the tray menu to "
    "undo it."
)


def first_run_pending(base: Path) -> bool:
    return not (Path(base) / MARKER_NAME).exists()


def mark_setup_done(base: Path) -> None:
    try:
        base = Path(base)
        base.mkdir(parents=True, exist_ok=True)
        (base / MARKER_NAME).write_text("done\n", encoding="utf-8")
    except OSError:
        log.warning("could not write setup marker", exc_info=True)


class WelcomeDialog(QDialog):
    def __init__(self, cfg: Config, cfg_path: Path, base: Path, parent=None):
        super().__init__(parent)
        self.cfg, self.cfg_path, self.base = cfg, Path(cfg_path), Path(base)
        self.setWindowTitle("Welcome to WifiPicker")
        self.setMinimumWidth(520)

        heading = QLabel("Welcome to WifiPicker")
        heading.setStyleSheet("font-size: 18px; font-weight: 600;")
        text = QLabel(WELCOME_TEXT)
        text.setTextFormat(Qt.TextFormat.RichText)
        text.setWordWrap(True)

        self.autostart = QCheckBox("Start WifiPicker when I sign in to Windows")
        self.autostart.setChecked(autostart.supported())
        self.autostart.setEnabled(autostart.supported())
        if not autostart.supported():
            self.autostart.setToolTip("Available in the built WifiPicker.exe")
            self.autostart.setText("Start WifiPicker when I sign in to Windows (available in the built exe)")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Start")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        # Closing via X or Esc still counts as "done" so the welcome never nags again.
        self.rejected.connect(lambda: mark_setup_done(self.base))

        layout = QVBoxLayout(self)
        layout.addWidget(heading)
        layout.addWidget(text)
        layout.addWidget(self.autostart)
        layout.addWidget(buttons)

    def apply(self) -> None:
        if self.autostart.isEnabled() and self.autostart.isChecked() != autostart.is_enabled():
            try:
                autostart.set_enabled(self.autostart.isChecked())
            except OSError:
                log.warning("could not update autostart setting", exc_info=True)
        try:
            save_config(self.cfg, self.cfg_path)
        except OSError:
            log.warning("could not save config", exc_info=True)
        mark_setup_done(self.base)
