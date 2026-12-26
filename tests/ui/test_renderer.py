import pytest
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.core.geometry import ContentRect
from app.core.models import Annotation
from app.rendering.renderer import (
    detect_grass_rgb, render_annotations, render_freeze_frame_png, render_overlay_png,
)

pytestmark = pytest.mark.gui


@pytest.fixture
def pitch():
    raw = QImage(640, 360, QImage.Format.Format_RGB32)
    raw.fill(QColor("#34842a"))
    with QPainter(raw) as p:
        p.fillRect(320, 0, 320, 360, QColor("#56a843"))
        for y, color in ((60, "#79cef5"), (140, "white"), (220, "#d39a75")):
            p.fillRect(280, y, 80, 80, QColor(color))
        p.fillRect(460, 170, 20, 20, QColor("white"))
    return raw


def _tactic(number, kind, geometry, **style):
    return Annotation(number, 1, None, 0, 500, kind, number, True, False,
                      geometry, {"color": "yellow", "width": 18, **style}, 0)


def test_grass_ring_and_dashes_leave_kit_legs_and_ball_untouched(pitch):
    rect = ContentRect(0, 0, 640, 360)
    ring = _tactic(1, "ellipse", {"x": 2000, "y": 2500, "w": 6000, "h": 5000})
    image = pitch.copy()
    with QPainter(image) as p:
        render_annotations(p, rect, [ring], pitch)
    for x in (128, 512):
        assert image.pixelColor(x, 180) == QColor("yellow")
    for y in (90, 270):
        assert image.pixel(320, y) == pitch.pixel(320, y)

    paths = [_tactic(i, "path", {"points": [(1000, y), (9000, y)]}, dashed=True)
             for i, y in enumerate((2500, 5000, 7500), 1)]
    image = pitch.copy()
    with QPainter(image) as p:
        render_annotations(p, rect, paths, pitch)
    for y in (90, 180, 270):
        # 每 33 px 一组虚线，328 和 468 均落在实笔内。
        for x in (72, 402):
            assert image.pixelColor(x, y) == QColor("yellow")
        for x in (90, 328):
            assert image.pixel(x, y) == pitch.pixel(x, y)
    assert image.pixel(468, 180) == pitch.pixel(468, 180)


def test_foreground_text_and_clean_lens_win_over_higher_ground_z(pitch):
    app = QApplication.instance() or QApplication([])
    layers = [
        _tactic(1, "text", {"x": 4000, "y": 2000, "text": "18"}, color="red", font_size=96),
        _tactic(2, "magnifier", {"x": 5000, "y": 3500, "w": 2000, "h": 3000}, zoom=2),
        _tactic(3, "rect", {"x": 0, "y": 0, "w": 10000, "h": 10000}, fill="yellow"),
    ]
    image = pitch.copy()
    with QPainter(image) as p:
        render_annotations(p, ContentRect(0, 0, 640, 360), layers, pitch)
    assert app and image.pixelColor(258, 74).red() < 80  # 底板压在黄层上
    assert any(image.pixelColor(x, y) == QColor("red")
               for y in range(75, 115) for x in range(280, 308))
    assert image.pixel(350, 180) == pitch.pixel(367, 180) != pitch.pixel(350, 180)
    assert image.pixel(410, 180) == pitch.pixel(410, 180)
    assert image.pixelColor(510, 180) == QColor("yellow")


def test_zoomed_polygon_samples_content_only_and_feathers_edges():
    raw = QImage(400, 224, QImage.Format.Format_RGB888)
    raw.fill(QColor("black"))
    source = ContentRect(80, 32, 240, 160)
    with QPainter(raw) as p:
        p.fillRect(80, 32, 240, 160, QColor(48, 144, 32))
        p.fillRect(160, 92, 10, 10, QColor("white"))
        p.fillRect(180, 92, 10, 10, QColor(96, 120, 64))
    assert detect_grass_rgb(raw, source) == (48, 144, 32)
    layer = _tactic(1, "polygon", {"points": [(0, 0), (10000, 0), (10000, 10000),
                                               (0, 10000)]}, fill="yellow", opacity=0.5)
    image = QImage(400, 224, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    with QPainter(image) as p:
        render_annotations(p, ContentRect(-120, -80, 480, 320), [layer], raw,
                           raw_content_rect=source)
    assert image.pixelColor(50, 50).alpha() == 0
    assert 0 < image.pixelColor(90, 50).alpha() < 126
    assert 126 <= image.pixelColor(160, 92).alpha() <= 128
    assert image.pixelColor(380, 50).alpha() == 0


@pytest.mark.parametrize("color", ["blue", "gray"])
def test_no_grass_passthrough_and_content_threshold(color):
    raw = QImage(400, 100, QImage.Format.Format_RGB32)
    raw.fill(QColor(color))
    rect = ContentRect(100, 0, 100, 100)
    line = _tactic(1, "path", {"points": [(1000, 5000), (9000, 5000)]}, width=80)
    for source in (raw, QImage(), None):
        image = raw.copy()
        with QPainter(image) as p:
            render_annotations(p, rect, [line], source)
        assert image.pixelColor(150, 50) == QColor("yellow")
    for w in (11, 12):
        with QPainter(raw) as p:
            p.fillRect(100, 0, w, 100, QColor(32, 144, 64))
        assert detect_grass_rgb(raw, rect) == (None if w == 11 else (32, 144, 64))


@pytest.mark.parametrize("shape", ["path", "rect", "ellipse", "polygon", "magnifier", "text"])
def test_shapes(shape):
    app = QApplication.instance() or QApplication([])
    rect = ContentRect(0, 0, 1920, 1080)
    geometry = {"points": [[1000, 1000], [4000, 5000], [9000, 1000]],
                "x": 1000, "y": 1000, "w": 4000, "h": 4000, "text": "传球"}
    a = Annotation(1, 1, None, 0, 500, shape, 0, True, False, geometry, {}, 0)
    data = render_overlay_png(1920, 1080, rect, [a])
    overlay = QImage.fromData(data)
    assert overlay.hasAlphaChannel() and overlay.pixelColor(0, 0).alpha() == 0
    raw = QImage(1920, 1080, QImage.Format.Format_RGB32)
    raw.fill(0xff14283c)
    freeze = QImage.fromData(render_freeze_frame_png(raw, rect, [a]))
    assert freeze.size() == raw.size() and freeze != raw
    assert app is not None


def test_lens_samples_original_only():
    app = QApplication.instance() or QApplication([])
    rect = ContentRect(0, 0, 1920, 1080)
    raw = QImage(1920, 1080, QImage.Format.Format_RGB32)
    raw.fill(0xff14283c)
    g = {"x": 3500, "y": 3000, "w": 3000, "h": 4000}
    layers = [
        Annotation(1, 1, 1, None, None, "rect", 0, True, False, g, {"fill": "red"}, 0),
        Annotation(2, 1, 1, None, None, "magnifier", 1, True, False, g, {}, 0),
    ]
    image = QImage.fromData(render_freeze_frame_png(raw, rect, layers))
    assert app and image.pixel(960, 540) == raw.pixel(960, 540)
    assert image.pixelColor(700, 540).red() == 255


def test_zoomed_lens_samples_unpainted_source_with_letterbox():
    app = QApplication.instance() or QApplication([])
    raw = QImage(800, 400, QImage.Format.Format_RGB32)
    raw.fill(0xff101010)
    with QPainter(raw) as p:
        p.fillRect(245, 195, 10, 10, QColor("blue"))
    output = raw.copy()
    layers = [
        Annotation(1, 1, 1, None, None, "rect", 0, True, False,
                   {"x": 0, "y": 0, "w": 10000, "h": 10000}, {"fill": "red"}, 0),
        Annotation(2, 1, 1, None, None, "magnifier", 1, True, False,
                   {"x": 1500, "y": 3500, "w": 2000, "h": 3000}, {"zoom": 2}, 0),
    ]
    with QPainter(output) as p:
        render_annotations(p, ContentRect(-200, -200, 1200, 800), layers, raw,
                           raw_content_rect=ContentRect(100, 0, 600, 400))
    assert app and output.pixelColor(100, 200) == QColor("blue")
    assert output.pixelColor(115, 200) == QColor("blue")
    assert output.pixelColor(135, 200) == QColor("#101010")
    assert output.pixelColor(250, 200) == QColor("red")
    assert raw.pixelColor(250, 200) == QColor("blue")


@pytest.mark.parametrize("width", [2, 8])
def test_compact_arrow_head(width):
    app = QApplication.instance() or QApplication([])
    rect = ContentRect(0, 0, 1920, 1080)
    a = Annotation(1, 1, None, 0, 500, "path", 0, True, False,
                   {"points": [(1000, 5000), (5000, 5000)]}, {"width": width}, 0)
    image = QImage.fromData(render_overlay_png(1920, 1080, rect, [a]))
    assert app and image.pixelColor(945, 545).alpha() > 0
    assert image.pixelColor(939, 548).alpha() == 0
