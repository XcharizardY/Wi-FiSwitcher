from __future__ import annotations

import math
import time
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .config import MODES, Config
from .diagnostics import build_diagnostics, format_diagnostics
from .settings_dialog import SettingsPanel, make_settings_scroll

_STATE_HEADINGS = {"paused": "Paused", "error": "Wi-Fi error"}
_STATE_LABELS = {
    "good": "Connected · Good", "bad": "Connected · Bad",
    "paused": "Connected · Paused", "settling": "Connected · Settling",
}
_SWITCH_KINDS = {
    "network": "Network", "manual": "Manual", "confirmed": "Confirmed", "undo": "Undo",
    "ap_steer": "AP steer", "manual_ap": "AP select",
}


def _num(value, digits: int = 0, suffix: str = "") -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    text = f"{number:.{digits}f}" if digits else f"{number:g}"
    return f"{text}{suffix}"


def _when(ts) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError, OverflowError):
        return "—"


def _clock(ts) -> str:
    try:
        return time.strftime("%H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError, OverflowError):
        return "—"


def _sort_number(value, default: float = -1.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def format_status_heading(status: dict) -> str:
    if status.get("ssid"):
        return str(status["ssid"])
    state = status.get("state", "disconnected")
    return _STATE_HEADINGS.get(state, {"disconnected": "Not connected"}.get(state, str(state).capitalize()))


def format_ap_parts(status: dict) -> list[str]:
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
        parts.append(f"Link rx {_num(rx, 1)} / tx {_num(tx, 1)} Mbps")
    elif rx is not None:
        parts.append(f"Link rx {_num(rx, 1)} Mbps")
    elif tx is not None:
        parts.append(f"Link tx {_num(tx, 1)} Mbps")
    if status.get("width_mhz") is not None:
        parts.append(f"width {status['width_mhz']} MHz")
    if status.get("phy"):
        parts.append(str(status["phy"]))
    if status.get("max_rate_mbps") is not None:
        parts.append(f"max theoretical {_num(status['max_rate_mbps'], 1)} Mbps")
    vendor, model = str(status.get("vendor") or ""), str(status.get("model") or "")
    if vendor or model:
        parts.append(" ".join(v for v in (vendor, model) if v))
    features = status.get("features")
    if features:
        parts.append("features " + "/".join(str(f) for f in features))
    if status.get("channel_utilization") is not None:
        parts.append(f"advertised channel utilization {status['channel_utilization']}%")
    if status.get("station_count") is not None:
        parts.append(f"stations {status['station_count']}")
    if status.get("bssid_congestion") is not None:
        parts.append(f"congestion {status['bssid_congestion']} visible BSSIDs")
    return parts


def format_status_detail(status: dict) -> str:
    if not status.get("ssid"):
        return ""
    state = status.get("state", "disconnected")
    parts = [
        _STATE_LABELS.get(state, str(state).capitalize()),
        f"Signal {'?' if status.get('signal') is None else status['signal']}%",
        f"Measured quality {status.get('quality', 0)}",
        f"Score {status.get('score', 0)}",
        "Latency —" if status.get("latency_ms") is None else f"Latency {status['latency_ms']:.0f} ms",
    ]
    if status.get("loss") is not None:
        parts.append(f"Loss {status['loss'] * 100:.0f}%")
    if status.get("captive"):
        parts.append("Captive portal")
    parts.extend(format_ap_parts(status))
    return " · ".join(parts)


def format_switch_event(event: dict) -> str:
    when = _clock(event.get("ts", 0))
    new_q = event.get("new_quality")
    if new_q is not None:
        detail = f"quality {_num(new_q, 0)}"
    else:
        detail = f"old score {_num(event.get('old_score', 0), 0)}"
    return f"Last switch {when}: {event.get('from', '?')} → {event.get('to', '?')} ({detail})"


def render_decision(decision: dict, pending_return: dict | None = None) -> str:
    if not decision:
        return "No decision recorded yet."
    lines: list[str] = []
    mode = decision.get("mode")
    if mode:
        lines.append(f"Mode: {mode}")
    current = decision.get("current_profile")
    if current:
        line = f"Current: {current}"
        if decision.get("current_score") is not None:
            line += f" (score {_num(decision.get('current_score'), 1)}"
            if decision.get("required_score") is not None:
                line += f", needed {_num(decision.get('required_score'), 1)}"
            line += ")"
        lines.append(line)
    if decision.get("emergency"):
        lines.append("Emergency: connection is down or captive")
    streak = decision.get("bad_streak")
    if streak is not None:
        lines.append(f"Bad checks in a row: {streak}"
                     + (f"/{decision['bad_checks_needed']}" if decision.get("bad_checks_needed") else ""))
    reason = decision.get("decision") or decision.get("outcome")
    if reason:
        lines.append(f"Decision: {reason}")
    if decision.get("outcome") and decision.get("outcome") != reason:
        lines.append(f"Outcome: {decision['outcome']}")
    if decision.get("target"):
        lines.append(f"Target: {decision['target']}")
    holds: list[str] = []
    if decision.get("block"):
        holds.append(str(decision["block"]))
    if decision.get("pinned"):
        holds.append("pinned-network guard active")
    if decision.get("paused"):
        remaining = decision.get("pause_remaining_s")
        holds.append("paused" + (f" ({_num(remaining, 0)}s left)" if remaining else ""))
    if decision.get("in_grace"):
        left = decision.get("manual_grace_left_s")
        holds.append("manual network choice" + (f" ({_num(left, 0)}s left)" if left else ""))
    if decision.get("cooldown_left_s"):
        holds.append(f"switch cooldown {_num(decision['cooldown_left_s'], 0)}s")
    if holds:
        lines.append("Held: " + "; ".join(holds))
    candidates = decision.get("candidates") or []
    if candidates:
        lines.append("Candidates:")
        for row in candidates:
            if not isinstance(row, dict):
                continue
            name = row.get("profile") or row.get("ssid") or "?"
            ssid = row.get("ssid")
            label = f"{name} ({ssid})" if ssid and ssid != name else str(name)
            score = row.get("score")
            score_text = "untested" if score is None else f"score {_num(score, 1)}"
            lines.append(f"  • {label}: {score_text} — {row.get('status', '')}")
    elif decision.get("current_profile"):
        lines.append("Candidates: none evaluated")
    pending = pending_return or decision.get("pending_return")
    if pending:
        lines.append(f"Pending return: {pending.get('to', '?')} (currently on {pending.get('from', '?')})")
    return "\n".join(lines)


def _readonly_item(text) -> QTableWidgetItem:
    item = QTableWidgetItem("" if text is None else str(text))
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    return item


class HistoryChart(QWidget):
    """Dependency-free line chart for a single local probe-history series."""

    def __init__(self, title: str, unit: str, color: str, *, digits: int = 1,
                 fixed_range: tuple[float, float] | None = None, parent=None):
        super().__init__(parent)
        self._title = title
        self._unit = unit
        self._digits = digits
        self._color = QColor(color)
        self._fixed_range = fixed_range
        self._points: list[tuple[float, float]] = []
        self._empty_text = f"No {title.lower()} history yet."
        self.setMinimumHeight(104)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setAccessibleName(f"{title} history chart")
        self.setAccessibleDescription(self._empty_text)

    def points(self) -> list[tuple[float, float]]:
        return list(self._points)

    def is_empty(self) -> bool:
        return not self._points

    def empty_text(self) -> str:
        return self._empty_text

    def set_points(self, points, empty_text: str | None = None) -> None:
        clean: list[tuple[float, float]] = []
        for ts, value in points:
            try:
                timestamp, number = float(ts), float(value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(timestamp) and math.isfinite(number):
                clean.append((timestamp, number))
        clean.sort(key=lambda item: item[0])
        self._points = clean[-500:]
        if empty_text is not None:
            self._empty_text = empty_text
        self.setAccessibleDescription(self._description())
        self.update()

    def _description(self) -> str:
        if not self._points:
            return self._empty_text
        values = [value for _ts, value in self._points]
        return (f"{self._title} history: {len(values)} samples; latest "
                f"{_num(values[-1], self._digits)} {self._unit}; range "
                f"{_num(min(values), self._digits)}–{_num(max(values), self._digits)} "
                f"{self._unit}.")

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            painter.setPen(QPen(self.palette().mid().color(), 1))
            painter.setBrush(self.palette().base())
            painter.drawRoundedRect(outer, 6, 6)

            text_color = self.palette().text().color()
            muted = QColor(text_color)
            muted.setAlpha(155)
            title_font = self.font()
            title_font.setBold(True)
            painter.setFont(title_font)
            painter.setPen(text_color)
            title_rect = QRectF(outer.left() + 12, outer.top() + 5, outer.width() - 24, 18)
            painter.drawText(title_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             self._title)
            if self._points:
                painter.drawText(
                    title_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    f"{_num(self._points[-1][1], self._digits)} {self._unit}")
            small_font = self.font()
            if small_font.pointSizeF() > 8:
                small_font.setPointSizeF(small_font.pointSizeF() - 1)
            painter.setFont(small_font)

            plot = QRectF(outer.left() + 46, outer.top() + 27, outer.width() - 60,
                          outer.height() - 49)
            if plot.width() < 20 or plot.height() < 20:
                return
            if not self._points:
                painter.setPen(muted)
                painter.drawText(plot, Qt.AlignmentFlag.AlignCenter, self._empty_text)
                return

            values = [value for _ts, value in self._points]
            if self._fixed_range is None:
                low, high = min(values), max(values)
                if high - low < 0.000001:
                    high = low + max(1.0, abs(low) * 0.1)
                pad = (high - low) * 0.12
                low = low - pad if low < 0 else max(0.0, low - pad)
                high = high + pad
            else:
                low, high = self._fixed_range
                low, high = min(low, min(values)), max(high, max(values))
            if high - low < 0.000001:
                high = low + 1.0

            first_ts, last_ts = self._points[0][0], self._points[-1][0]
            if last_ts - first_ts < 0.000001:
                first_ts, last_ts = first_ts - 1.0, last_ts + 1.0

            for step in range(5):
                y = plot.bottom() - plot.height() * step / 4
                painter.setPen(QPen(muted, 1, Qt.PenStyle.DotLine))
                painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
                painter.setPen(muted)
                label = _num(low + (high - low) * step / 4, self._digits)
                painter.drawText(QRectF(outer.left() + 4, y - 8, 38, 16),
                                 Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, label)

            painter.setPen(muted)
            painter.drawText(QRectF(plot.left(), plot.bottom() + 4, plot.width(), 16),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             _clock(first_ts))
            painter.drawText(QRectF(plot.left(), plot.bottom() + 4, plot.width(), 16),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             _clock(last_ts))

            def point_x(ts: float) -> float:
                return plot.left() + (ts - first_ts) / (last_ts - first_ts) * plot.width()

            def point_y(value: float) -> float:
                return plot.bottom() - (value - low) / (high - low) * plot.height()

            deltas = sorted(b[0] - a[0] for a, b in zip(self._points, self._points[1:], strict=False)
                            if b[0] > a[0])
            median = deltas[len(deltas) // 2] if deltas else 60.0
            gap = max(60.0, median * 5)

            segments: list[list[tuple[float, float]]] = []
            segment: list[tuple[float, float]] = []
            for point in self._points:
                if segment and point[0] - segment[-1][0] > gap:
                    segments.append(segment)
                    segment = []
                segment.append(point)
            if segment:
                segments.append(segment)

            painter.save()
            painter.setClipRect(plot)
            fill = QColor(self._color)
            fill.setAlpha(28)
            for segment in segments:
                if len(segment) < 2:
                    continue
                path = QPainterPath(QPointF(point_x(segment[0][0]), point_y(segment[0][1])))
                for ts, value in segment[1:]:
                    path.lineTo(QPointF(point_x(ts), point_y(value)))
                area = QPainterPath(path)
                area.lineTo(QPointF(point_x(segment[-1][0]), plot.bottom()))
                area.lineTo(QPointF(point_x(segment[0][0]), plot.bottom()))
                area.closeSubpath()
                painter.fillPath(area, fill)
            painter.setPen(QPen(self._color, 2))
            painter.setBrush(self._color)
            for segment in segments:
                path = QPainterPath(QPointF(point_x(segment[0][0]), point_y(segment[0][1])))
                for ts, value in segment[1:]:
                    path.lineTo(QPointF(point_x(ts), point_y(value)))
                painter.drawPath(path)
                if len(self._points) <= 80:
                    for ts, value in segment:
                        painter.drawEllipse(QPointF(point_x(ts), point_y(value)), 2.4, 2.4)
            painter.restore()
        finally:
            painter.end()


class DashboardWindow(QDialog):
    checkRequested = pyqtSignal()
    undoRequested = pyqtSignal()
    confirmRequested = pyqtSignal(str)
    dismissRequested = pyqtSignal()
    connectRequested = pyqtSignal(str, str)
    modeChanged = pyqtSignal(str)
    pinChanged = pyqtSignal(str)
    pauseChanged = pyqtSignal(bool)
    temporaryPauseRequested = pyqtSignal(float)
    settingsSaved = pyqtSignal()
    networksRequested = pyqtSignal()

    _NETWORK_NUMERIC_COLUMNS = frozenset({3, 4})
    _AP_NUMERIC_COLUMNS = frozenset({2, 4, 5, 7, 10, 11, 12, 13})

    def __init__(self, cfg: Config, backend: str = "", parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self._snapshot: dict = {}
        self._last_event: dict | None = None
        self._recommendation_profile = ""
        self._network_rows: list[dict] = []
        self._network_source: list[dict] = []
        self._network_sort: tuple[int, Qt.SortOrder] | None = (3, Qt.SortOrder.DescendingOrder)
        self._ap_rows: list[dict] = []
        self._ap_source: list[dict] = []
        self._ap_sort: tuple[int, Qt.SortOrder] | None = None
        self._history_rows: list[dict] = []
        self.setWindowTitle("WifiPicker dashboard")
        self.resize(1040, 720)
        self.setMinimumSize(820, 560)

        self.tabs = QTabWidget(self)
        self.tabs.setAccessibleName("WifiPicker sections")
        self.overview_tab = self._build_overview()
        self.networks_tab = self._build_networks()
        self.aps_tab = self._build_aps()
        self.performance_tab = self._build_performance()
        self.switches_tab = self._build_switches()
        self.diagnostics_tab = self._build_diagnostics()
        self.settings_tab = self._build_settings(cfg, backend)
        self.tabs.addTab(self.overview_tab, "Overview")
        self.tabs.addTab(self.networks_tab, "Available networks")
        self.tabs.addTab(self.aps_tab, "Individual access points")
        self.tabs.addTab(self.performance_tab, "Network performance history")
        self.tabs.addTab(self.switches_tab, "Switching history")
        self.tabs.addTab(self.diagnostics_tab, "Diagnostics")
        self.tabs.addTab(self.settings_tab, "Settings")
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)

    def _build_overview(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.heading = QLabel("Starting…")
        self.heading.setStyleSheet("font-size: 20px; font-weight: 600;")
        self.heading.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.heading.setAccessibleName("Connection state")
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.detail.setAccessibleName("Connection details")
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.note.setAccessibleName("Latest status note")
        self.last = QLabel("No switch yet this session")
        self.last.setWordWrap(True)
        self.last.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.heading)
        layout.addWidget(self.detail)
        layout.addWidget(self.note)
        layout.addWidget(self.last)

        rec_box = QGroupBox("Switch recommendation")
        rec_layout = QVBoxLayout(rec_box)
        self.recommendation_label = QLabel("")
        self.recommendation_label.setWordWrap(True)
        self.recommendation_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        rec_buttons = QHBoxLayout()
        self.confirm_button = QPushButton("Confirm switch")
        self.confirm_button.setAccessibleName("Confirm recommended network switch")
        self.dismiss_button = QPushButton("Dismiss")
        self.dismiss_button.setAccessibleName("Dismiss switch recommendation")
        self.confirm_button.clicked.connect(self._confirm_clicked)
        self.dismiss_button.clicked.connect(self.dismissRequested.emit)
        rec_buttons.addWidget(self.confirm_button)
        rec_buttons.addWidget(self.dismiss_button)
        rec_buttons.addStretch(1)
        rec_layout.addWidget(self.recommendation_label)
        rec_layout.addLayout(rec_buttons)
        self.recommendation_box = rec_box
        self.recommendation_box.setVisible(False)
        layout.addWidget(rec_box)

        controls = QGroupBox("Control")
        grid = QGridLayout(controls)
        self.mode_combo = QComboBox()
        for label, value in (("Automatic", "automatic"), ("Confirm switches", "confirm"),
                             ("Manual (recommend only)", "manual")):
            self.mode_combo.addItem(label, value)
        self.mode_combo.setAccessibleName("Operating mode")
        self.mode_combo.setToolTip(
            "Automatic: switch and steer on its own. Confirm: ask before normal network switches "
            "(emergencies still switch). Manual: never switch automatically, only recommend.")
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)
        self.pin_combo = QComboBox()
        self.pin_combo.setAccessibleName("Pinned network")
        self.pin_combo.setToolTip(
            "While connected to this saved network, WifiPicker will not switch or steer away for "
            "non-emergency reasons. It never joins or returns to the pinned network on its own.")
        self.pin_combo.currentIndexChanged.connect(self._pin_changed)
        grid.addWidget(QLabel("Operating mode"), 0, 0)
        grid.addWidget(self.mode_combo, 0, 1)
        grid.addWidget(QLabel("Pinned network"), 1, 0)
        grid.addWidget(self.pin_combo, 1, 1)

        self.pause_check = QCheckBox("Pause all automatic checks and switching")
        self.pause_check.setAccessibleName("Pause all automatic checks and switching")
        self.pause_check.setToolTip("Persistent pause saved in the config file; Check now still checks once.")
        self.pause_check.toggled.connect(self._pause_toggled)
        grid.addWidget(self.pause_check, 2, 0, 1, 2)

        temp_row = QHBoxLayout()
        self.pause_status = QLabel("Automatic checking active")
        self.pause_status.setWordWrap(True)
        self.pause_15_button = QPushButton("Pause 15 min")
        self.pause_60_button = QPushButton("Pause 1 hour")
        self.pause_custom_button = QPushButton("Pause for")
        self.temp_minutes = QSpinBox()
        self.temp_minutes.setRange(1, 1440)
        self.temp_minutes.setValue(30)
        self.temp_minutes.setSuffix(" min")
        self.temp_minutes.setAccessibleName("Temporary pause length in minutes")
        self.resume_button = QPushButton("Resume")
        self.pause_15_button.setAccessibleName("Pause automatically for 15 minutes")
        self.pause_60_button.setAccessibleName("Pause automatically for 1 hour")
        self.pause_custom_button.setAccessibleName("Pause automatically for selected minutes")
        self.resume_button.setAccessibleName("Resume automatic switching")
        self.pause_15_button.clicked.connect(lambda: self.temporaryPauseRequested.emit(15 * 60.0))
        self.pause_60_button.clicked.connect(lambda: self.temporaryPauseRequested.emit(60 * 60.0))
        self.pause_custom_button.clicked.connect(
            lambda: self.temporaryPauseRequested.emit(float(self.temp_minutes.value()) * 60.0))
        self.resume_button.clicked.connect(lambda: self.temporaryPauseRequested.emit(0.0))
        temp_row.addWidget(self.pause_15_button)
        temp_row.addWidget(self.pause_60_button)
        temp_row.addWidget(self.temp_minutes)
        temp_row.addWidget(self.pause_custom_button)
        temp_row.addWidget(self.resume_button)
        temp_row.addStretch(1)
        grid.addWidget(QLabel("Temporary pause"), 3, 0)
        grid.addWidget(self.pause_status, 3, 1)
        grid.addLayout(temp_row, 4, 0, 1, 2)

        actions = QHBoxLayout()
        self.check_button = QPushButton("Check now")
        self.check_button.setAccessibleName("Check connection now")
        self.check_button.clicked.connect(self.checkRequested.emit)
        self.undo_button = QPushButton("Undo last switch")
        self.undo_button.setAccessibleName("Undo last network switch")
        self.undo_button.setEnabled(False)
        self.undo_button.clicked.connect(self.undoRequested.emit)
        actions.addWidget(self.check_button)
        actions.addWidget(self.undo_button)
        actions.addStretch(1)
        grid.addLayout(actions, 5, 0, 1, 2)
        layout.addWidget(controls)

        explanation_box = QGroupBox("Decision explanation")
        explanation_layout = QVBoxLayout(explanation_box)
        self.explanation = QPlainTextEdit()
        self.explanation.setReadOnly(True)
        self.explanation.setMaximumHeight(160)
        self.explanation.setAccessibleName("Decision explanation")
        explanation_layout.addWidget(self.explanation)
        layout.addWidget(explanation_box)
        layout.addStretch(1)
        return tab

    def _configure_table(self, table: QTableWidget, accessible_name: str,
                         default_width: int = 120) -> None:
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setWordWrap(False)
        table.setTextElideMode(Qt.TextElideMode.ElideRight)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        table.verticalHeader().setVisible(False)
        table.setAccessibleName(accessible_name)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setDefaultSectionSize(default_width)
        header.setStretchLastSection(False)

    def _build_networks(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        intro = QLabel("Saved networks currently visible. Connect runs on the scheduler thread; "
                       "pinning protects the current connection and never joins a network by itself.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        search_row = QHBoxLayout()
        self.network_search = QLineEdit()
        self.network_search.setPlaceholderText("Search networks by SSID, profile, or security")
        self.network_search.setClearButtonEnabled(True)
        self.network_search.setAccessibleName("Search available networks")
        self.network_search.setAccessibleDescription(
            "Filters the available networks table as you type.")
        self.network_search.textChanged.connect(self._network_search_changed)
        self.networks_count = QLabel("No visible networks")
        self.networks_count.setAccessibleName("Available network count")
        search_row.addWidget(self.network_search, 1)
        search_row.addWidget(self.networks_count)
        layout.addLayout(search_row)

        self.networks_empty = QLabel("")
        self.networks_empty.setWordWrap(True)
        self.networks_empty.setAccessibleName("Available networks status")
        self.networks_empty.setVisible(False)
        layout.addWidget(self.networks_empty)

        self.networks_table = QTableWidget(0, 5)
        self.networks_table.setHorizontalHeaderLabels(
            ["SSID", "Security", "Saved profile", "Strongest signal", "Visible BSSIDs"])
        self._configure_table(self.networks_table, "Available Wi-Fi networks")
        header = self.networks_table.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setSortIndicator(3, Qt.SortOrder.DescendingOrder)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, 5):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.sectionClicked.connect(self._network_header_clicked)
        self.networks_table.itemSelectionChanged.connect(self._update_network_buttons)
        layout.addWidget(self.networks_table, 1)

        row = QHBoxLayout()
        self.network_connect_button = QPushButton("Connect to saved network")
        self.network_connect_button.setAccessibleName("Connect to selected saved network")
        self.network_connect_button.clicked.connect(self._connect_network_clicked)
        self.network_pin_button = QPushButton("Pin / unpin selected network")
        self.network_pin_button.setAccessibleName("Pin or unpin selected network")
        self.network_pin_button.clicked.connect(self._pin_network_clicked)
        row.addWidget(self.network_connect_button)
        row.addWidget(self.network_pin_button)
        row.addStretch(1)
        layout.addLayout(row)
        self._update_network_buttons()
        return tab

    def _build_aps(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        intro = QLabel(
            "Per access point (BSSID), all visible networks. Congestion counts visible BSSIDs on "
            "the same band/channel. Advertised channel utilization and station count come from the "
            "AP itself. Max theoretical rate is the PHY rate set, not a measured speed. Measured "
            "probe quality comes from local probes while connected to that BSSID.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        search_row = QHBoxLayout()
        self.ap_search = QLineEdit()
        self.ap_search.setPlaceholderText("Search access points by SSID, BSSID, vendor, band, or channel")
        self.ap_search.setClearButtonEnabled(True)
        self.ap_search.setAccessibleName("Search individual access points")
        self.ap_search.setAccessibleDescription(
            "Filters the access point table as you type.")
        self.ap_search.textChanged.connect(self._ap_search_changed)
        self.aps_count = QLabel("No visible access points")
        self.aps_count.setAccessibleName("Access point count")
        search_row.addWidget(self.ap_search, 1)
        search_row.addWidget(self.aps_count)
        layout.addLayout(search_row)

        self.aps_empty = QLabel("")
        self.aps_empty.setWordWrap(True)
        self.aps_empty.setAccessibleName("Access point status")
        self.aps_empty.setVisible(False)
        layout.addWidget(self.aps_empty)

        headers = ["SSID", "BSSID", "Signal", "Band", "Channel", "Width", "PHY",
                   "Max theoretical rate", "Vendor / model", "Features",
                   "Advertised channel utilization", "Stations",
                   "Congestion (visible BSSIDs)", "Measured probe quality", "Saved profile",
                   "AP security"]
        self.aps_table = QTableWidget(0, len(headers))
        self.aps_table.setHorizontalHeaderLabels(headers)
        self._configure_table(self.aps_table, "Individual access points", default_width=110)
        header = self.aps_table.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(False)
        header.sectionClicked.connect(self._ap_header_clicked)
        self.aps_table.itemSelectionChanged.connect(self._update_ap_buttons)
        layout.addWidget(self.aps_table, 1)

        row = QHBoxLayout()
        self.ap_connect_button = QPushButton("Connect to selected access point")
        self.ap_connect_button.setAccessibleName("Connect to selected access point")
        self.ap_connect_button.clicked.connect(self._connect_ap_clicked)
        row.addWidget(self.ap_connect_button)
        row.addStretch(1)
        layout.addLayout(row)
        self._update_ap_buttons()
        return tab

    def _build_performance(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        label = QLabel("Local probe history. Charts show recent measured values; gaps mean no "
                       "successful sample. No history is uploaded.")
        label.setWordWrap(True)
        layout.addWidget(label)

        self.performance_empty = QLabel("")
        self.performance_empty.setWordWrap(True)
        self.performance_empty.setAccessibleName("Performance history status")
        self.performance_empty.setVisible(False)
        layout.addWidget(self.performance_empty)

        charts = QWidget()
        grid = QGridLayout(charts)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        self.latency_chart = HistoryChart("Latency", "ms", "#2563eb")
        self.jitter_chart = HistoryChart("Jitter", "ms", "#7c3aed")
        self.loss_chart = HistoryChart("Packet loss", "%", "#dc2626", digits=0,
                                       fixed_range=(0.0, 100.0))
        self.signal_chart = HistoryChart("Signal", "%", "#059669", digits=0,
                                         fixed_range=(0.0, 100.0))
        self.throughput_chart = HistoryChart("Download throughput", "Mbps", "#d97706")
        for index, chart in enumerate((self.latency_chart, self.jitter_chart, self.loss_chart,
                                       self.signal_chart, self.throughput_chart)):
            grid.addWidget(chart, index // 2, index % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        charts.setMinimumHeight(300)

        table_box = QWidget()
        table_layout = QVBoxLayout(table_box)
        table_layout.setContentsMargins(0, 0, 0, 0)
        self.performance_count = QLabel("No recent probes")
        self.performance_count.setAccessibleName("Probe history count")
        table_layout.addWidget(self.performance_count)
        headers = ["Time", "Network", "BSSID", "Result", "Latency ms", "Jitter ms", "Loss %",
                   "Signal %", "Download Mbps", "Captive portal", "Error"]
        self.performance_table = QTableWidget(0, len(headers))
        self.performance_table.setHorizontalHeaderLabels(headers)
        self._configure_table(self.performance_table, "Network performance history",
                              default_width=110)
        self.performance_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents)
        table_layout.addWidget(self.performance_table, 1)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(charts)
        splitter.addWidget(table_box)
        splitter.setSizes([380, 220])
        layout.addWidget(splitter, 1)
        return tab

    def _build_switches(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        label = QLabel("Local switching and access-point steering history (newest first).")
        label.setWordWrap(True)
        layout.addWidget(label)

        self.switches_empty = QLabel("")
        self.switches_empty.setWordWrap(True)
        self.switches_empty.setAccessibleName("Switching history status")
        self.switches_empty.setVisible(False)
        layout.addWidget(self.switches_empty)

        self.switches_count = QLabel("No recent switches")
        self.switches_count.setAccessibleName("Switch history count")
        layout.addWidget(self.switches_count)

        headers = ["Time", "Kind", "From", "To", "From BSSID", "To BSSID", "Old score",
                   "New quality", "Reason"]
        self.switches_table = QTableWidget(0, len(headers))
        self.switches_table.setHorizontalHeaderLabels(headers)
        self._configure_table(self.switches_table, "Switching history")
        self.switches_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.switches_table, 1)
        return tab

    def _build_diagnostics(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        label = QLabel(
            "Local-only troubleshooting report. By default SSIDs, profile names, BSSIDs/MACs and "
            "user paths are redacted. Saved profile XML, passwords and keys are never included.")
        label.setWordWrap(True)
        layout.addWidget(label)
        self.diagnostics_include = QCheckBox(
            "Include network names, SSIDs, BSSIDs/MACs and user paths (may be sensitive)")
        self.diagnostics_include.setChecked(False)
        self.diagnostics_include.setAccessibleName("Include identifiers in diagnostics report")
        self.diagnostics_include.toggled.connect(self._refresh_diagnostics)
        layout.addWidget(self.diagnostics_include)
        buttons = QHBoxLayout()
        self.diagnostics_refresh_button = QPushButton("Refresh")
        self.diagnostics_copy_button = QPushButton("Copy report")
        self.diagnostics_save_button = QPushButton("Save report…")
        for button in (self.diagnostics_refresh_button, self.diagnostics_copy_button,
                       self.diagnostics_save_button):
            button.setAccessibleName(button.text())
        self.diagnostics_refresh_button.clicked.connect(self._refresh_diagnostics)
        self.diagnostics_copy_button.clicked.connect(self.copy_diagnostics)
        self.diagnostics_save_button.clicked.connect(self.save_diagnostics)
        buttons.addWidget(self.diagnostics_refresh_button)
        buttons.addWidget(self.diagnostics_copy_button)
        buttons.addWidget(self.diagnostics_save_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.diagnostics_status = QLabel("")
        self.diagnostics_status.setAccessibleName("Diagnostics export status")
        layout.addWidget(self.diagnostics_status)
        self.diagnostics_text = QPlainTextEdit()
        self.diagnostics_text.setReadOnly(True)
        self.diagnostics_text.setAccessibleName("Diagnostics report")
        layout.addWidget(self.diagnostics_text)
        return tab

    def _build_settings(self, cfg: Config, backend: str) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.settings_panel = SettingsPanel(cfg, backend)
        self.settings_scroll = make_settings_scroll(self.settings_panel, tab)
        layout.addWidget(self.settings_scroll, 1)
        row = QHBoxLayout()
        self.save_settings_button = QPushButton("Save settings")
        self.save_settings_button.setAccessibleName("Save settings")
        self.restore_settings_button = QPushButton("Restore defaults")
        self.restore_settings_button.setAccessibleName("Restore default settings")
        self.networks_button = QPushButton("Allow / deny saved networks…")
        self.networks_button.setAccessibleName("Allow or deny saved networks")
        self.save_settings_button.clicked.connect(self._save_settings)
        self.restore_settings_button.clicked.connect(self.settings_panel.restore_defaults)
        self.networks_button.clicked.connect(self.networksRequested.emit)
        row.addWidget(self.save_settings_button)
        row.addWidget(self.restore_settings_button)
        row.addWidget(self.networks_button)
        row.addStretch(1)
        layout.addLayout(row)
        self.settings_status = QLabel("")
        self.settings_status.setAccessibleName("Settings status")
        layout.addWidget(self.settings_status)
        return tab

    def _mode_changed(self, _index: int) -> None:
        mode = self.mode_combo.currentData()
        if mode in MODES:
            self.modeChanged.emit(mode)

    def _pin_changed(self, _index: int) -> None:
        self.pinChanged.emit(str(self.pin_combo.currentData() or ""))

    def _pause_toggled(self, checked: bool) -> None:
        self.pauseChanged.emit(bool(checked))

    def _confirm_clicked(self) -> None:
        self.confirmRequested.emit(self._recommendation_profile)

    def _save_settings(self) -> None:
        warning = self.settings_panel.apply(self.cfg)
        self.settings_status.setText(warning or "Settings applied.")
        self.settingsSaved.emit()

    def _network_search_changed(self, _text: str) -> None:
        self._render_networks()

    def _ap_search_changed(self, _text: str) -> None:
        self._render_aps()

    def _network_header_clicked(self, column: int) -> None:
        current = self._network_sort
        if current is not None and current[0] == column:
            order = (Qt.SortOrder.AscendingOrder if current[1] == Qt.SortOrder.DescendingOrder
                     else Qt.SortOrder.DescendingOrder)
        else:
            order = (Qt.SortOrder.DescendingOrder if column in self._NETWORK_NUMERIC_COLUMNS
                     else Qt.SortOrder.AscendingOrder)
        self._network_sort = (column, order)
        header = self.networks_table.horizontalHeader()
        header.setSortIndicatorShown(True)
        header.setSortIndicator(column, order)
        self._render_networks()

    def _ap_header_clicked(self, column: int) -> None:
        current = self._ap_sort
        if current is not None and current[0] == column:
            order = (Qt.SortOrder.AscendingOrder if current[1] == Qt.SortOrder.DescendingOrder
                     else Qt.SortOrder.DescendingOrder)
        else:
            order = (Qt.SortOrder.DescendingOrder if column in self._AP_NUMERIC_COLUMNS
                     else Qt.SortOrder.AscendingOrder)
        self._ap_sort = (column, order)
        header = self.aps_table.horizontalHeader()
        header.setSortIndicatorShown(True)
        header.setSortIndicator(column, order)
        self._render_aps()

    @staticmethod
    def _find_row_index(rows: list[dict], previous: dict | None, key_name: str,
                        fallback_name: str) -> int:
        if not previous:
            return -1
        wanted = previous.get(key_name)
        for index, row in enumerate(rows):
            if row.get(key_name) == wanted:
                return index
        fallback = previous.get(fallback_name)
        if fallback:
            for index, row in enumerate(rows):
                if row.get(fallback_name) == fallback:
                    return index
        return -1

    def _render_networks(self) -> None:
        previous = self._selected_network()
        query = self.network_search.text().strip().lower()
        rows = [row for row in self._network_source if not query or query in row["search"]]
        if self._network_sort is not None:
            column, order = self._network_sort
            rows.sort(key=lambda row: row["sort"][column],
                      reverse=order == Qt.SortOrder.DescendingOrder)
        self._network_rows = rows
        self._populate_table(self.networks_table, [row["cells"] for row in rows])
        index = self._find_row_index(rows, previous, "key", "ssid")
        if rows:
            self.networks_table.setCurrentCell(index if index >= 0 else 0, 0)
        else:
            self.networks_table.clearSelection()
            self.networks_table.setCurrentCell(-1, -1)

        total = len(self._network_source)
        noun = "network" if total == 1 else "networks"
        self.networks_count.setText(f"{len(rows)} of {total} visible {noun}" if query
                                    else f"{total} visible {noun}")
        if total == 0:
            message = ("No visible networks. Wi-Fi may be disconnected or scanning is "
                       "unavailable.")
        elif not rows:
            message = f'No networks match "{self.network_search.text().strip()}".'
        else:
            message = ""
        self.networks_empty.setText(message)
        self.networks_empty.setVisible(bool(message))
        self.networks_table.setAccessibleDescription(
            f"{len(rows)} of {total} visible networks shown. Click a column heading to sort.")
        self._update_network_buttons()

    def _render_aps(self) -> None:
        previous = self._selected_ap()
        query = self.ap_search.text().strip().lower()
        rows = [row for row in self._ap_source if not query or query in row["search"]]
        if self._ap_sort is not None:
            column, order = self._ap_sort
            rows.sort(key=lambda row: row["sort"][column],
                      reverse=order == Qt.SortOrder.DescendingOrder)
        self._ap_rows = rows
        self._populate_table(self.aps_table, [row["cells"] for row in rows])
        index = self._find_row_index(rows, previous, "key", "ssid")
        if rows:
            self.aps_table.setCurrentCell(index if index >= 0 else 0, 0)
        else:
            self.aps_table.clearSelection()
            self.aps_table.setCurrentCell(-1, -1)

        total = len(self._ap_source)
        noun = "access point" if total == 1 else "access points"
        self.aps_count.setText(f"{len(rows)} of {total} visible {noun}" if query
                               else f"{total} visible {noun}")
        if total == 0:
            message = ("No visible access points. Wi-Fi may be disconnected or scanning is "
                       "unavailable.")
        elif not rows:
            message = f'No access points match "{self.ap_search.text().strip()}".'
        else:
            message = ""
        self.aps_empty.setText(message)
        self.aps_empty.setVisible(bool(message))
        self.aps_table.setAccessibleDescription(
            f"{len(rows)} of {total} visible access points shown. Click a column heading to sort.")
        self._update_ap_buttons()

    def _populate_table(self, table: QTableWidget, rows: list[list]) -> None:
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(0)
            table.setRowCount(len(rows))
            for row_index, values in enumerate(rows):
                for column, value in enumerate(values):
                    table.setItem(row_index, column, _readonly_item(value))
        finally:
            table.setUpdatesEnabled(True)

    def _update_charts(self, rows: list[dict], any_ok: bool) -> None:
        def series(field: str, scale: float = 1.0) -> list[tuple[float, float]]:
            points: list[tuple[float, float]] = []
            for row in rows:
                value = row.get(field)
                if value is None:
                    continue
                try:
                    points.append((row.get("ts"), float(value) * scale))
                except (TypeError, ValueError):
                    continue
            return points

        def empty(label: str, points: list[tuple[float, float]], *, signal: bool = False):
            if points:
                return None
            if not rows:
                return f"No {label} history yet."
            if signal:
                return "No signal history yet. Older results may not include signal."
            if not any_ok:
                return f"No successful {label} measurements yet."
            return f"No {label} measurements yet."

        latency = series("latency_ms")
        jitter = series("jitter_ms")
        loss = series("loss", 100.0)
        signal = series("signal")
        throughput = series("speed_mbps")
        self.latency_chart.set_points(latency, empty("latency", latency))
        self.jitter_chart.set_points(jitter, empty("jitter", jitter))
        self.loss_chart.set_points(loss, empty("packet loss", loss))
        self.signal_chart.set_points(signal, empty("signal", signal, signal=True))
        self.throughput_chart.set_points(
            throughput, empty("download throughput", throughput))

    def _selected_network(self) -> dict | None:
        row = self.networks_table.currentRow()
        return self._network_rows[row] if 0 <= row < len(self._network_rows) else None

    def _selected_ap(self) -> dict | None:
        row = self.aps_table.currentRow()
        return self._ap_rows[row] if 0 <= row < len(self._ap_rows) else None

    def _update_network_buttons(self) -> None:
        if not hasattr(self, "network_connect_button"):
            return
        selected = self._selected_network()
        profile = selected.get("profile") if selected else ""
        self.network_connect_button.setEnabled(bool(profile))
        self.network_pin_button.setEnabled(bool(profile))

    def _update_ap_buttons(self) -> None:
        if not hasattr(self, "ap_connect_button"):
            return
        selected = self._selected_ap()
        native = self._snapshot.get("backend") == "wlanapi"
        self.ap_connect_button.setEnabled(bool(selected and selected.get("profile") and native))
        if not native:
            self.ap_connect_button.setToolTip(
                "Targeting a specific access point requires the native Windows Wi-Fi backend.")
        elif not (selected and selected.get("profile")):
            self.ap_connect_button.setToolTip(
                "Select an access point belonging to a saved network first.")
        else:
            self.ap_connect_button.setToolTip("Reconnect to this saved network via this BSSID.")

    def _connect_network_clicked(self) -> None:
        selected = self._selected_network()
        if selected and selected.get("profile"):
            self.connectRequested.emit(selected["profile"], "")

    def _connect_ap_clicked(self) -> None:
        selected = self._selected_ap()
        if selected and selected.get("profile") and self._snapshot.get("backend") == "wlanapi":
            self.connectRequested.emit(selected["profile"], selected.get("bssid", ""))

    def _pin_network_clicked(self) -> None:
        selected = self._selected_network()
        profile = selected.get("profile") if selected else ""
        if profile:
            pinned = self._snapshot.get("pinned_network") or ""
            self.pinChanged.emit("" if pinned == profile else profile)

    def diagnostics_report_text(self, include_identifiers: bool | None = None) -> str:
        include = (self.diagnostics_include.isChecked() if include_identifiers is None
                   else bool(include_identifiers))
        return format_diagnostics(build_diagnostics(self._snapshot, include_identifiers=include))

    def _refresh_diagnostics(self, *_args) -> None:
        if not hasattr(self, "diagnostics_text"):
            return
        self.diagnostics_text.setPlainText(self.diagnostics_report_text())

    def copy_diagnostics(self) -> None:
        text = self.diagnostics_report_text()
        self.diagnostics_text.setPlainText(text)
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self.diagnostics_status.setText("Copied local diagnostics report to the clipboard.")

    def save_diagnostics_to(self, path: str | Path) -> bool:
        include = self.diagnostics_include.isChecked()
        text = self.diagnostics_report_text(include)
        try:
            Path(path).write_text(text, encoding="utf-8")
        except OSError as exc:
            self.diagnostics_status.setText(f"Could not save diagnostics: {exc}")
            return False
        self.diagnostics_text.setPlainText(text)
        kind = "identifiers included" if include else "redacted"
        self.diagnostics_status.setText(f"Saved diagnostics report ({kind}) to {path}")
        return True

    def save_diagnostics(self) -> None:
        path, _selected = QFileDialog.getSaveFileName(
            self, "Save WifiPicker diagnostics", "wifipicker-diagnostics.json",
            "JSON files (*.json);;All files (*)")
        if path:
            self.save_diagnostics_to(path)

    def update_event(self, event: dict) -> None:
        self._last_event = dict(event)
        self.last.setText(format_switch_event(event))

    @staticmethod
    def _set_combo_items(combo: QComboBox, items: list[tuple[str, str]], wanted: str) -> None:
        current = [(combo.itemText(i), str(combo.itemData(i) or "")) for i in range(combo.count())]
        combo.blockSignals(True)
        try:
            if current != items:
                combo.clear()
                for label, data in items:
                    combo.addItem(label, data)
            index = combo.findData(wanted)
            if index < 0 and wanted:
                combo.addItem(wanted, wanted)
                index = combo.findData(wanted)
            combo.setCurrentIndex(index if index >= 0 else 0)
        finally:
            combo.blockSignals(False)

    def _set_table_rows(self, table: QTableWidget, rows: list[list]) -> None:
        selected = table.currentRow()
        self._populate_table(table, rows)
        if rows:
            table.setCurrentCell(min(max(selected, 0), len(rows) - 1), 0)
        else:
            table.clearSelection()
            table.setCurrentCell(-1, -1)

    def update_snapshot(self, snapshot: dict) -> None:
        self._snapshot = dict(snapshot or {})
        snap = self._snapshot
        status = snap.get("status") or {}
        self.heading.setText(format_status_heading(status))
        self.detail.setText(format_status_detail(status))
        self.detail.setToolTip(" · ".join(format_ap_parts(status)))
        self.note.setText(status.get("note", "") or "")

        mode = str(snap.get("mode") or self.cfg.mode or "automatic")
        mode_index = self.mode_combo.findData(mode)
        if mode_index >= 0:
            self.mode_combo.blockSignals(True)
            try:
                self.mode_combo.setCurrentIndex(mode_index)
            finally:
                self.mode_combo.blockSignals(False)

        profiles = [p for p in snap.get("profiles") or [] if isinstance(p, dict)]
        names = sorted({str(p.get("name")) for p in profiles if p.get("name")})
        pinned = str(snap.get("pinned_network") or "")
        pin_items = [("Not pinned", "")] + [(name, name) for name in names]
        if pinned and pinned not in names:
            pin_items.append((pinned + " (not currently saved)", pinned))
        self._set_combo_items(self.pin_combo, pin_items, pinned)

        paused = bool(snap.get("paused"))
        self.pause_check.blockSignals(True)
        try:
            self.pause_check.setChecked(paused)
        finally:
            self.pause_check.blockSignals(False)
        remaining = snap.get("pause_remaining_s")
        if paused:
            self.pause_status.setText("Paused persistently")
        elif snap.get("temp_pause_until") is not None and remaining:
            minutes = int(remaining) // 60
            seconds = int(remaining) % 60
            left = f"{minutes} min {seconds} s" if minutes else f"{seconds} s"
            self.pause_status.setText(f"Temporarily paused: {left} remaining")
        else:
            self.pause_status.setText("Automatic checking active")

        engine = snap.get("engine") or {}
        self.undo_button.setEnabled(bool(engine.get("undo_available")))
        event = engine.get("last_switch_event")
        if isinstance(event, dict) and event:
            self.update_event(event)
        elif self._last_event is not None:
            self.update_event(self._last_event)

        rec = snap.get("recommendation")
        if isinstance(rec, dict) and rec:
            self._recommendation_profile = str(rec.get("profile") or "")
            target = rec.get("ssid") or rec.get("profile") or "another network"
            prefix = "Emergency recommendation" if rec.get("emergency") else "Recommended switch"
            self.recommendation_box.setTitle(
                "Emergency switch recommendation" if rec.get("emergency") else "Switch recommendation")
            self.recommendation_label.setText(
                f"{prefix}: {target} (profile {rec.get('profile') or '?'})\n"
                f"{rec.get('reason') or ''}\n"
                f"Score {_num(rec.get('score'), 1)} vs current {_num(rec.get('current_score'), 1)} "
                f"on {rec.get('from') or '?'}")
            self.confirm_button.setEnabled(True)
            self.dismiss_button.setEnabled(True)
            self.recommendation_box.setVisible(True)
        else:
            self._recommendation_profile = ""
            self.confirm_button.setEnabled(False)
            self.dismiss_button.setEnabled(False)
            self.recommendation_box.setVisible(False)

        self.explanation.setPlainText(render_decision(snap.get("decision") or {},
                                                      snap.get("pending_return")))

        profiles_by_ssid: dict[str, list[str]] = {}
        for p in profiles:
            ssid = str(p.get("ssid") or "")
            name = str(p.get("name") or "")
            if ssid and name:
                profiles_by_ssid.setdefault(ssid, []).append(name)
        for value in profiles_by_ssid.values():
            value.sort()

        visible = [n for n in snap.get("visible") or [] if isinstance(n, dict)]
        counts: dict[tuple[str, str], int] = {}
        for net in visible:
            for bss in net.get("bsses") or []:
                if isinstance(bss, dict) and bss.get("channel"):
                    key = (str(bss.get("band") or ""), str(bss.get("channel") or ""))
                    counts[key] = counts.get(key, 0) + 1

        net_source: list[dict] = []
        for net in sorted(visible, key=lambda n: (-(n.get("signal") or 0), str(n.get("ssid") or ""))):
            ssid = str(net.get("ssid") or "")
            saved = profiles_by_ssid.get(ssid, [])
            bsses = [b for b in net.get("bsses") or [] if isinstance(b, dict)]
            signal = net.get("signal")
            display_ssid = ssid or "<hidden>"
            auth = str(net.get("auth") or "unknown security")
            profile_text = ", ".join(saved) if saved else "not saved"
            cells = [
                display_ssid, auth, profile_text,
                _num(signal, 0, "%") if signal is not None else "—",
                len(bsses),
            ]
            net_source.append({
                "key": (ssid, saved[0] if saved else ""),
                "ssid": ssid,
                "profile": saved[0] if saved else "",
                "profiles": saved,
                "cells": cells,
                "search": " ".join(str(c) for c in cells if c != "—").lower(),
                "sort": [
                    display_ssid.lower(), auth.lower(), profile_text.lower(),
                    _sort_number(signal), len(bsses),
                ],
            })
        self._network_source = net_source
        self._render_networks()

        ap_source: list[dict] = []
        for net in visible:
            ssid = str(net.get("ssid") or "")
            saved = profiles_by_ssid.get(ssid, [])
            display_ssid = ssid or "<hidden>"
            profile_text = ", ".join(saved) if saved else "not saved"
            for bss in net.get("bsses") or []:
                if not isinstance(bss, dict):
                    continue
                bssid = str(bss.get("bssid") or "")
                band, channel = str(bss.get("band") or ""), str(bss.get("channel") or "")
                congestion = bss.get("bssid_congestion")
                if congestion is None:
                    congestion = counts.get((band, channel), 0) if channel else 0
                vendor_model = " ".join(str(v) for v in (bss.get("vendor"), bss.get("model")) if v)
                features = bss.get("features") or []
                features_text = "/".join(str(f) for f in features) if features else "—"
                measured = bss.get("measured_quality")
                if measured is None:
                    measured_text = "—"
                elif bss.get("measured_ok") is False:
                    measured_text = f"{_num(measured, 0)} (failed)"
                else:
                    measured_text = _num(measured, 0)
                max_rate = bss.get("max_rate_mbps")
                width = bss.get("width_mhz")
                channel_util = bss.get("channel_utilization")
                stations = bss.get("station_count")
                cells = [
                    display_ssid, bssid,
                    _num(bss.get("signal"), 0, "%") if bss.get("signal") is not None else "—",
                    band, channel or "—", f"{width} MHz" if width is not None else "—",
                    bss.get("phy") or "—",
                    f"{_num(max_rate, 1)} Mbps" if max_rate is not None else "—",
                    vendor_model or "—", features_text,
                    f"{channel_util}%" if channel_util is not None else "—",
                    str(stations) if stations is not None else "—",
                    str(congestion), measured_text, profile_text,
                    str(bss.get("auth") or "—"),
                ]
                ap_source.append({
                    "key": bssid.lower() or f"{ssid}|{band}|{channel}",
                    "ssid": ssid, "bssid": bssid,
                    "profile": saved[0] if saved else "", "profiles": saved,
                    "cells": cells,
                    "search": " ".join(str(c) for c in cells if c != "—").lower(),
                    "sort": [
                        display_ssid.lower(), bssid.lower(), _sort_number(bss.get("signal")),
                        band.lower(), _sort_number(channel), _sort_number(width),
                        str(bss.get("phy") or "").lower(), _sort_number(max_rate),
                        vendor_model.lower(), features_text.lower(),
                        _sort_number(channel_util), _sort_number(stations),
                        _sort_number(congestion), _sort_number(measured),
                        profile_text.lower(), str(bss.get("auth") or "").lower(),
                    ],
                })
        self._ap_source = ap_source
        self._render_aps()

        history_rows = [row for row in snap.get("history") or [] if isinstance(row, dict)]
        self._history_rows = history_rows
        perf_rows: list[list] = []
        ok_count = 0
        for row in history_rows:
            ok = bool(row.get("ok"))
            ok_count += int(ok)
            loss = row.get("loss")
            try:
                loss_text = _num(float(loss) * 100, 0, "%") if loss is not None else "—"
            except (TypeError, ValueError):
                loss_text = "—"
            signal = row.get("signal")
            speed = row.get("speed_mbps")
            perf_rows.append([
                _when(row.get("ts")), row.get("network") or "", row.get("bssid") or "",
                "OK" if ok else "Failed",
                _num(row.get("latency_ms"), 1), _num(row.get("jitter_ms"), 1), loss_text,
                _num(signal, 0, "%") if signal is not None else "—",
                _num(speed, 1) if speed is not None else "—",
                "Yes" if row.get("captive") else "No", row.get("error") or "",
            ])
        self._set_table_rows(self.performance_table, perf_rows)

        if history_rows:
            probe_noun = "probe" if len(history_rows) == 1 else "probes"
            self.performance_count.setText(
                f"{len(history_rows)} recent {probe_noun} · {ok_count} successful")
        else:
            self.performance_count.setText("No recent probes")
        any_ok = any(bool(row.get("ok")) for row in history_rows)
        if not history_rows:
            perf_message = ("No probe history yet. Results appear here after connection "
                            "checks run.")
        elif not any_ok:
            perf_message = ("No successful probes recorded yet. Failed attempts are listed "
                            "below.")
        else:
            perf_message = ""
        self.performance_empty.setText(perf_message)
        self.performance_empty.setVisible(bool(perf_message))
        self.performance_table.setAccessibleDescription(
            f"{len(history_rows)} recent probe results, {ok_count} successful. "
            "Charts above show latency, jitter, packet loss, signal, and throughput.")
        self._update_charts(history_rows, any_ok)

        switch_rows: list[list] = []
        for event in snap.get("switches") or []:
            if not isinstance(event, dict):
                continue
            kind = str(event.get("kind") or "network")
            switch_rows.append([
                _when(event.get("ts")), _SWITCH_KINDS.get(kind, kind),
                event.get("from") or "", event.get("to") or "",
                event.get("from_bssid") or "", event.get("to_bssid") or "",
                _num(event.get("old_score"), 0), _num(event.get("new_quality"), 0),
                event.get("why") or "",
            ])
        self._set_table_rows(self.switches_table, switch_rows)
        if switch_rows:
            switch_noun = "switch" if len(switch_rows) == 1 else "switches"
            self.switches_count.setText(f"{len(switch_rows)} recent {switch_noun}")
            switch_message = ""
        else:
            self.switches_count.setText("No recent switches")
            switch_message = ("No switching history yet. Switches and access-point steering "
                              "will appear here.")
        self.switches_empty.setText(switch_message)
        self.switches_empty.setVisible(bool(switch_message))
        self.switches_table.setAccessibleDescription(
            f"{len(switch_rows)} recent switching and access-point steering events.")
        self._refresh_diagnostics()
