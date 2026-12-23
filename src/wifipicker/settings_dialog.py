"""PyQt6 Settings window built from settings.SECTIONS."""
from __future__ import annotations

import logging

from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QLabel,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import autostart
from .config import CONFIG_LIMITS, Config
from .settings import SECTIONS, apply_values, display_value

log = logging.getLogger("wifipicker.settings")


def make_settings_scroll(panel: SettingsPanel, parent: QWidget | None = None) -> QScrollArea:
    """Put the tall settings panel in a resize-friendly scroll area."""
    scroll = QScrollArea(parent)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidget(panel)
    return scroll


class SettingsPanel(QWidget):
    def __init__(self, cfg: Config, backend: str, parent=None):
        super().__init__(parent)
        self._inputs: dict[str, QSpinBox | QDoubleSpinBox] = {}
        self.avoid_metered = QCheckBox("Avoid speed tests and idle tests on metered connections")
        self.avoid_metered.setChecked(cfg.avoid_metered_data)
        self.avoid_metered.setAccessibleName("Avoid speed tests and idle tests on metered connections")
        self.avoid_metered.setToolTip(
            "Uses the Windows connection cost (Fixed/Variable, or near/over the data limit). "
            "Needed switches still happen without the speed-test download.")
        self.steer_same_ssid = QCheckBox("Steer to a stronger access point of the same Wi-Fi network")
        self.steer_same_ssid.setChecked(cfg.steer_same_ssid)
        self.steer_same_ssid.setAccessibleName("Steer to a stronger access point of the same Wi-Fi network")
        self.steer_same_ssid.setToolTip(
            "On mesh or multi-access-point networks, reconnects to a stronger access point of the same "
            "SSID while you are idle. Uses the Windows native Wi-Fi backend; no notification or undo.")
        layout = QVBoxLayout(self)
        for title, items in SECTIONS:
            box = QGroupBox(title)
            form = QFormLayout(box)
            if title == "Access points":
                form.addRow(self.steer_same_ssid)
            if title == "Data & battery":
                form.addRow(self.avoid_metered)
            for s in items:
                spin = QDoubleSpinBox() if s.decimals else QSpinBox()
                if s.decimals:
                    spin.setDecimals(s.decimals)
                spin.setRange(s.minimum, s.maximum)
                spin.setValue(display_value(cfg, s) if s.decimals else int(display_value(cfg, s)))
                spin.setSuffix(f" {s.unit}")
                spin.setAccessibleName(s.label)
                if s.help:
                    spin.setToolTip(s.help)
                self._inputs[s.field] = spin
                form.addRow(s.label, spin)
            layout.addWidget(box)

        general = QGroupBox("General")
        form = QFormLayout(general)
        self.notify = QCheckBox("Show a notification when WifiPicker switches networks")
        self.notify.setChecked(cfg.notify_switches)
        self.notify.setAccessibleName("Show a notification when WifiPicker switches networks")
        self.undo_window = QSpinBox()
        undo_low, undo_high = CONFIG_LIMITS["undo_window_s"]
        self.undo_window.setRange(int(undo_low), int(undo_high))
        self.undo_window.setSuffix(" s")
        self.undo_window.setValue(cfg.undo_window_s)
        self.undo_window.setAccessibleName("Undo is offered for (seconds)")
        self.autostart = QCheckBox("Start WifiPicker when I sign in to Windows")
        self.autostart.setChecked(autostart.is_enabled())
        self.autostart.setEnabled(autostart.supported())
        self.autostart.setAccessibleName("Start WifiPicker when I sign in to Windows")
        if not autostart.supported():
            self.autostart.setToolTip("Available in the built WifiPicker.exe")
        form.addRow(self.notify)
        form.addRow("Undo is offered for", self.undo_window)
        form.addRow(self.autostart)
        layout.addWidget(general)

        backend_label = QLabel(
            f"Wi-Fi access: {'Windows Native Wifi API' if backend == 'wlanapi' else 'netsh (fallback)'}")
        backend_label.setWordWrap(True)
        layout.addWidget(backend_label)
        layout.addStretch(1)

    def restore_defaults(self) -> None:
        defaults = Config()
        for _title, items in SECTIONS:
            for s in items:
                value = display_value(defaults, s)
                self._inputs[s.field].setValue(value if s.decimals else int(value))
        self.notify.setChecked(defaults.notify_switches)
        self.avoid_metered.setChecked(defaults.avoid_metered_data)
        self.steer_same_ssid.setChecked(defaults.steer_same_ssid)
        self.undo_window.setValue(defaults.undo_window_s)

    def apply(self, cfg: Config) -> str | None:
        apply_values(cfg, {name: spin.value() for name, spin in self._inputs.items()})
        cfg.notify_switches = self.notify.isChecked()
        cfg.avoid_metered_data = self.avoid_metered.isChecked()
        cfg.steer_same_ssid = self.steer_same_ssid.isChecked()
        cfg.undo_window_s = self.undo_window.value()
        if self.autostart.isEnabled():
            try:
                autostart.set_enabled(self.autostart.isChecked())
            except OSError:
                log.warning("could not update autostart setting", exc_info=True)
                return "Settings applied, but Windows sign-in startup could not be updated."
        return None


class SettingsDialog(QDialog):
    def __init__(self, cfg: Config, backend: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("WifiPicker settings")
        self.setMinimumWidth(460)
        self.panel = SettingsPanel(cfg, backend)
        self._inputs = self.panel._inputs
        self.avoid_metered = self.panel.avoid_metered
        self.steer_same_ssid = self.panel.steer_same_ssid
        self.notify = self.panel.notify
        self.undo_window = self.panel.undo_window
        self.autostart = self.panel.autostart
        layout = QVBoxLayout(self)
        self.scroll = make_settings_scroll(self.panel, self)
        layout.addWidget(self.scroll, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                   | QDialogButtonBox.StandardButton.Cancel
                                   | QDialogButtonBox.StandardButton.RestoreDefaults)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(
            self.restore_defaults)
        layout.addWidget(buttons)
        self._fit_to_screen()

    def _fit_to_screen(self) -> None:
        hint = self.panel.sizeHint()
        width = max(520, hint.width() + 40)
        height = max(420, hint.height() + 90)
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            width = min(width, max(320, available.width() - 60))
            height = min(height, max(260, available.height() - 80))
        self.resize(width, height)

    def restore_defaults(self) -> None:
        self.panel.restore_defaults()

    def apply(self, cfg: Config) -> str | None:
        return self.panel.apply(cfg)
