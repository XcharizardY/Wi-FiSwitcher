from PyQt6.QtGui import QImage

from wifipicker import branding
from wifipicker.tray import STATE_COLORS, make_icon


def _scaled_color(image, logical_x: int, logical_y: int):
    x = min(image.width() - 1, round(logical_x * image.width() / 64))
    y = min(image.height() - 1, round(logical_y * image.height() / 64))
    return image.pixelColor(x, y)


def test_bundled_logo_assets_are_present_and_load(qapp):
    png = branding.logo_path(branding.LOGO_PNG)
    ico = branding.logo_path(branding.LOGO_ICO)
    assert png.is_file() and ico.is_file()
    image = QImage(str(png))
    assert (image.width(), image.height()) == (512, 512)
    assert image.hasAlphaChannel()

    icon = branding.app_icon()
    assert not icon.isNull()
    sizes = {(s.width(), s.height()) for s in icon.availableSizes()}
    assert {(16, 16), (32, 32), (64, 64), (256, 256)} <= sizes
    pix = icon.pixmap(64, 64)
    assert not pix.isNull() and pix.width() == pix.height() > 0
    assert not branding.logo_pixmap(64).isNull()


def test_app_icon_falls_back_to_png_logo_when_ico_is_missing(qapp, tmp_path, monkeypatch):
    (tmp_path / branding.LOGO_PNG).write_bytes(branding.logo_path(branding.LOGO_PNG).read_bytes())
    monkeypatch.setattr(branding, "ASSETS_DIR", tmp_path)
    icon = branding.app_icon()
    assert not icon.isNull()
    assert {(s.width(), s.height()) for s in icon.availableSizes()} == {(512, 512)}
    assert not branding.logo_pixmap(64).isNull()


def test_make_icon_uses_logo_tile_with_state_badge(qapp):
    image = make_icon("good").pixmap(64, 64).toImage()
    assert _scaled_color(image, 0, 0).alpha() == 0  # rounded tile corner
    assert _scaled_color(image, 32, 32).alpha() > 0  # logo tile centre
    for state, color in STATE_COLORS.items():
        image = make_icon(state).pixmap(64, 64).toImage()
        assert _scaled_color(image, 53, 53).name().lower() == color.lower()


def test_make_icon_falls_back_to_state_disc_without_assets(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(branding, "ASSETS_DIR", tmp_path)
    assert branding.app_icon().isNull()
    assert branding.logo_pixmap(64).isNull()
    icon = make_icon("bad")
    assert not icon.isNull()
    image = icon.pixmap(64, 64).toImage()
    assert _scaled_color(image, 32, 8).name().lower() == STATE_COLORS["bad"].lower()
    assert _scaled_color(image, 32, 53).name().lower() == STATE_COLORS["bad"].lower()
