"""WifiPicker logo assets and icon helpers."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QIcon, QPixmap

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
LOGO_PNG = "logo.png"
LOGO_ICO = "logo.ico"


def logo_path(name: str = LOGO_ICO) -> Path:
    """Return the path of a bundled logo asset."""
    return ASSETS_DIR / name


def app_icon() -> QIcon:
    """Return the multi-size app icon, falling back to the PNG logo."""
    for name in (LOGO_ICO, LOGO_PNG):
        path = logo_path(name)
        if not path.is_file():
            continue
        icon = QIcon(str(path))
        if not icon.isNull():
            return icon
    return QIcon()


def logo_pixmap(size: int) -> QPixmap:
    """Return the logo tile at ``size`` logical pixels, or a null pixmap if no asset loads."""
    icon = app_icon()
    if not icon.isNull():
        pix = icon.pixmap(QSize(size, size))
        if not pix.isNull():
            return pix
    png = logo_path(LOGO_PNG)
    if png.is_file():
        pix = QPixmap(str(png))
        if not pix.isNull():
            return pix.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                              Qt.TransformationMode.SmoothTransformation)
    return QPixmap()
