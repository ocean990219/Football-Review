"""QPainter 仅绘制有效内容区。底图与图层分离，放大镜永远采样原帧。"""

from collections.abc import Sequence
from functools import lru_cache
from math import atan2, cos, sin
import os
from pathlib import Path
import re
from statistics import median
from struct import iter_unpack, pack
import sys
import zlib

from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QFontMetrics, QGuiApplication, QImage, QPainter,
    QPainterPath, QPen,
)

from app.core.geometry import (
    LABEL_FONT, ContentRect, arrow_points, drawing_scale, label_origin, label_size,
    lens_rects, norm_to_px, quadratic_control, shape_box,
)
from app.core.models import Annotation
from . import GROUND_SHAPES


@lru_cache(maxsize=1)
def label_font_registration() -> tuple[str, Path | None]:
    """返回 Qt 注册的字族和实际来源。注册失败回退系统字族，未初始化 Qt 时抛 ValueError。"""
    if QGuiApplication.instance() is None:
        raise ValueError("注册标注字体需要先初始化 Qt 图形应用")
    folders = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"]
    if hasattr(sys, "_MEIPASS"):
        folders.insert(0, Path(sys._MEIPASS) / "fonts")
    for folder in folders:
        path = folder / "NotoSansSC-VF.ttf"
        if not path.is_file():
            continue
        font_id = QFontDatabase.addApplicationFont(str(path))
        if font_id >= 0:
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families:
                return families[0], path
            QFontDatabase.removeApplicationFont(font_id)
    return LABEL_FONT, None


def label_font_family() -> str:
    """标注编辑与合成共用的字族。Qt 初始化前仅返回回退字族。"""
    return label_font_registration()[0] if QGuiApplication.instance() else LABEL_FONT


def _green_hue(r: int, g: int, b: int, chroma: int) -> int:
    # 已知 G > B，只可能落在红、绿两个 HSV 扇区。
    if r > g:
        return 60 * (g - b) // chroma
    return 120 + 60 * (b - r) // chroma


@lru_cache(maxsize=2)
def _grass_sample(pixels: bytes) -> tuple[tuple[int, int, int], int] | None:
    # 仅缓存缩略图，暂停拖拽时复用中位数，原帧不驻留在渲染器。
    reds, greens, blues, hues = [], [], [], []
    cyan = magenta = 0
    for r, g, b in iter_unpack("BBBx", pixels):
        if g - b <= 20:
            # 合成彩条中纯绿、纯黄也会命中色相；同时出现大片品红和青色时直通。
            if b > 220:
                cyan += g > 220 and r < 35
                magenta += r > 220 and g < 35
            continue
        value = max(r, g)
        chroma = value - min(r, b)
        if value < 39 or chroma * 4 < value:
            continue
        hue = _green_hue(r, g, b, chroma)
        if 55 <= hue <= 145:
            reds.append(r)
            greens.append(g)
            blues.append(b)
            hues.append(hue)
    count = len(pixels) // 4
    if len(hues) * 100 < count * 12 or min(cyan, magenta) * 20 >= count:
        return None
    rgb = round(median(reds)), round(median(greens)), round(median(blues))
    return rgb, round(median(hues))


def _grass(raw: QImage, rect: ContentRect) -> tuple[tuple[int, int, int], int] | None:
    if raw.isNull() or rect.width <= 0 or rect.height <= 0:
        return None
    thumb = QImage(min(160, rect.width), min(90, rect.height), QImage.Format.Format_RGBA8888)
    thumb.fill(0)
    source = raw.rect()
    source.setRect(rect.x, rect.y, rect.width, rect.height)
    with QPainter(thumb) as p:
        p.drawImage(thumb.rect(), raw, source)
    return _grass_sample(bytes(thumb.constBits()))


def detect_grass_rgb(
    raw_frame: QImage, content_rect: ContentRect,
) -> tuple[int, int, int] | None:
    """返回内容区草皮中位 RGB。空帧、彩条或草皮占比低于 12% 时返回 None。"""
    sample = _grass(raw_frame, content_rect)
    return sample[0] if sample else None


def detect_grass_png(data: bytes, rect: ContentRect) -> tuple[int, int, int] | None:
    """读取编码器抽取的规范化代表帧。解码失败抛 ValueError。"""
    raw = QImage.fromData(data)
    if raw.isNull():
        raise ValueError("无法读取草皮检测原帧，请检查解码器")
    return detect_grass_rgb(raw, rect)


@lru_cache(maxsize=1)
def _green_palette() -> list[tuple[int, int, int]]:
    # RGB565 只量化颜色，不降低空间分辨率。预计算饱和度、明度及绿通道优势的羽化。
    entries = []
    for g in range(32, 256, 4):
        for r in range(0, min(256, g + 12), 8):
            for b in range(0, g - 10, 8):
                chroma = max(g, r) - min(r, b)
                hue = _green_hue(r, g, b, chroma)
                alpha = min(255, (g - 28) * 24, (g - b - 10) * 24,
                            (g - r + 10) * 14, (chroma * 5 - g) * 8)
                if alpha > 0 and 55 <= hue <= 150:
                    index = (r << 8) | (g << 3) | (b >> 3)
                    entries.append((index, hue, alpha))
    return entries


@lru_cache(maxsize=16)
def _grass_alpha(h_med: int) -> bytes:
    # 色相差 24° 以内保留深浅条纹，24°–36° 逐渐透出前景。
    table = bytearray(65536)
    for index, hue, alpha in _green_palette():
        delta = abs(hue - h_med)
        if delta <= 24:
            table[index] = alpha
        elif delta < 36:
            table[index] = min(alpha, (36 - delta) * 255 // 12)
    return bytes(table)


def _arrow(p: QPainter, a: Annotation, rect: ContentRect, scale: float) -> None:
    start, end, apex = arrow_points(a.geometry, rect)
    x, y = start
    u, v = end
    line = QPainterPath()
    line.moveTo(x, y)
    tx, ty = x, y
    if apex:
        tx, ty = quadratic_control(start, end, apex)
        line.quadTo(tx, ty, u, v)
    else:
        line.lineTo(u, v)
    color = p.pen().color()
    if a.style.get("dashed") or a.style.get("line") == "dashed":
        pen = p.pen()
        pen.setDashPattern([3.5, 2.0])
        p.setPen(pen)
    p.drawPath(line)
    angle = atan2(v - ty, u - tx)
    head = QPainterPath()
    head.moveTo(u, v)
    for delta, size in ((-0.41, 18), (0, 12), (0.41, 18)):
        head.lineTo(u - size * scale * cos(angle + delta),
                    v - size * scale * sin(angle + delta))
    head.closeSubpath()
    p.fillPath(head, color)


def _text(p: QPainter, a: Annotation, rect: ContentRect) -> None:
    if QGuiApplication.instance() is None:
        raise ValueError("绘制文字需要先初始化 Qt 图形应用")
    g = a.geometry
    size, pad = label_size(a.style, rect)
    font = QFont(label_font_family())
    font.setBold(True)
    font.setPixelSize(size)
    p.setFont(font)
    metrics = QFontMetrics(font)
    label = g.get("text", "")
    width = metrics.horizontalAdvance(label) + 2 * pad
    height = metrics.height() + 2 * pad
    x, y = label_origin(g, rect, width, height)
    p.fillRect(x, y, width, height, QColor(8, 14, 24, 202))
    p.drawText(x + pad, y + pad + metrics.ascent(), label)


def _shape(
    p: QPainter, a: Annotation, rect: ContentRect, raw: QImage | None,
    raw_rect: ContentRect,
) -> None:
    scale = drawing_scale(rect)
    color = QColor(a.style.get("color", "#ffdc38"))
    pen = QPen(color)
    pen.setWidthF(max(1.0, a.style.get("width", 5) * scale))
    p.setPen(pen)
    p.setOpacity(a.style.get("opacity", 1.0))
    if a.shape_type == "path":
        _arrow(p, a, rect, scale)
        return
    if a.shape_type == "text":
        _text(p, a, rect)
        return
    path = QPainterPath()
    if a.shape_type == "polygon":
        points = a.geometry["points"]
        path.moveTo(*norm_to_px(*points[0], rect))
        for point in points[1:]:
            path.lineTo(*norm_to_px(*point, rect))
        path.closeSubpath()
    elif a.shape_type == "magnifier":
        (x, y, w, h), source = lens_rects(a.geometry, a.style, rect)
        path.addEllipse(x, y, w, h)
        if raw is not None and not raw.isNull():
            p.save()
            try:
                p.setClipPath(path)
                target, sample = raw.rect(), raw.rect().toRectF()
                target.setRect(x, y, w, h)
                # 缩放和平移仅影响目标画面。采样始终回到未叠图的原帧坐标。
                sx, sy, sw, sh = source
                fx, fy = raw_rect.width / rect.width, raw_rect.height / rect.height
                sample.setRect(raw_rect.x + (sx - rect.x) * fx,
                               raw_rect.y + (sy - rect.y) * fy, sw * fx, sh * fy)
                p.drawImage(target.toRectF(), raw, sample)
            finally:
                p.restore()
    else:
        box = shape_box(a.geometry, rect)
        if a.shape_type == "rect":
            path.addRect(*box)
        else:
            path.addEllipse(*box)
    if a.style.get("fill"):
        p.fillPath(path, QColor(a.style["fill"]))
    elif a.shape_type == "polygon":
        tint = QColor(color)
        tint.setAlpha(64)
        p.fillPath(path, tint)
    p.strokePath(path, pen)


def _draw_layers(
    painter: QPainter, rect: ContentRect, layers: Sequence[Annotation],
    raw: QImage | None, raw_rect: ContentRect,
) -> None:
    for a in layers:
        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.setClipRect(rect.x, rect.y, rect.width, rect.height)
            _shape(painter, a, rect, raw, raw_rect)
        except (KeyError, TypeError, IndexError, OverflowError, ValueError) as exc:
            raise ValueError(f"请检查标注 #{a.annotation_id} 的图形与样式。{exc}") from exc
        finally:
            painter.restore()


def _draw_ground(
    painter: QPainter, rect: ContentRect, layers: Sequence[Annotation],
    raw: QImage, raw_rect: ContentRect, h_med: int,
) -> None:
    # 只分配视口内的内容区。宽度补齐到 4，RGB565 和 Alpha8 的行间均无填充。
    target = raw.rect()
    target.setRect(rect.x, rect.y, rect.width, rect.height)
    area = target.intersected(painter.viewport())
    if area.isEmpty():
        return
    width, height = (area.width() + 3) & ~3, area.height()
    ground = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    ground.fill(0)
    with QPainter(ground) as p:
        p.translate(-area.x(), -area.y())
        _draw_layers(p, rect, layers, raw, raw_rect)

    source = raw.rect()
    source.setRect(raw_rect.x, raw_rect.y, raw_rect.width, raw_rect.height)
    sample = QImage(width, height, QImage.Format.Format_RGB16)
    with QPainter(sample) as p:
        p.translate(-area.x(), -area.y())
        p.drawImage(target, raw, source)
    colors = sample.constBits().cast("H")
    mask = ground.convertToFormat(QImage.Format.Format_Alpha8)
    alpha = mask.bits()
    lookup = _grass_alpha(h_med).__getitem__
    # 只查实际落笔的连续像素。setAlphaChannel 会乘回原有透明度和抗锯齿边缘。
    for run in re.finditer(rb"\x00+|[^\x00]+", alpha):
        start, end = run.span()
        if alpha[start]:
            alpha[start:end] = bytes(map(lookup, colors[start:end]))
    ground.setAlphaChannel(mask)
    painter.drawImage(area.x(), area.y(), ground)


def render_annotations(
    painter: QPainter, content_rect: ContentRect, annotations: Sequence[Annotation],
    raw_frame: QImage | None = None, *, raw_content_rect: ContentRect | None = None,
) -> None:
    """画布缩放时另传原帧内容区。非法几何或样式抛 ValueError。"""
    raw_rect = raw_content_rect or content_rect
    layers = sorted((a for a in annotations if a.visible),
                    key=lambda a: (a.z_index, a.annotation_id))
    if raw_frame is not None:
        ground = [a for a in layers if a.shape_type in GROUND_SHAPES]
        if ground and (sample := _grass(raw_frame, raw_rect)):
            _draw_ground(painter, content_rect, ground, raw_frame, raw_rect, sample[1])
            layers = [a for a in layers if a.shape_type not in GROUND_SHAPES]
    _draw_layers(painter, content_rect, layers, raw_frame, raw_rect)


def _png(image: QImage) -> bytes:
    # 避免依赖 QtCore 的 QBuffer。RGBA8888 每行恰好 4 * width 字节。
    def chunk(key: bytes, data: bytes) -> bytes:
        return pack(">I", len(data)) + key + data + pack(">I", zlib.crc32(key + data))

    pixels = image.convertToFormat(QImage.Format.Format_RGBA8888)
    data = pixels.constBits()
    stride = pixels.bytesPerLine()
    header = pack(">IIBBBBB", pixels.width(), pixels.height(), 8, 6, 0, 0, 0)
    rows = b"".join(b"\0" + data[i:i+stride] for i in range(0, len(data), stride))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b""))


def render_overlay_png(
    width: int, height: int, content_rect: ContentRect, annotations: Sequence[Annotation],
) -> bytes:
    """透明 RGBA 叠层。无效画布或图层抛 ValueError。"""
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    if image.isNull():
        raise ValueError("无法创建标注画布，请检查画面尺寸")
    image.fill(0)
    with QPainter(image) as painter:
        render_annotations(painter, content_rect, annotations)
    return _png(image)


def render_freeze_frame_png(
    raw_frame: QImage, content_rect: ContentRect, annotations: Sequence[Annotation],
) -> bytes:
    """在规范化原帧副本上合成定格。无效帧或图层抛 ValueError。"""
    if raw_frame.isNull():
        raise ValueError("定格原帧不可用，请检查解码器")
    if (raw_frame.width(), raw_frame.height()) != (1920, 1080):
        rect = content_rect
        canvas = QImage(1920, 1080, QImage.Format.Format_RGB32)
        canvas.fill(0xff000000)
        with QPainter(canvas) as p:
            target = canvas.rect()
            target.setRect(rect.x, rect.y, rect.width, rect.height)
            p.drawImage(target, raw_frame)
        raw_frame = canvas
    result = raw_frame.copy()
    with QPainter(result) as painter:
        render_annotations(painter, content_rect, annotations, raw_frame)
    return _png(result)


def freeze_png(data: bytes, rect: ContentRect, annotations: Sequence[Annotation]) -> bytes:
    """供编码器注入的字节接口，无效帧抛 ValueError。"""
    return render_freeze_frame_png(QImage.fromData(data), rect, annotations)
