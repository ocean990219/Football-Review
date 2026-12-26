"""预览和编码共用的方形像素内容区，坐标原点为左上角。"""

from dataclasses import dataclass
from math import floor, hypot


Point = tuple[int, int]
LABEL_FONT = "Microsoft YaHei UI"


@dataclass(frozen=True, slots=True)
class ContentRect:
    x: int
    y: int
    width: int
    height: int


def compute_content_rect(
    src_w: int, src_h: int, dst_w: int, dst_h: int, sar_num: int = 1,
    sar_den: int = 1, rotation: int = 0,
) -> ContentRect:
    """按显示比例缩放并偶数对齐。无效尺寸、SAR 或非直角旋转抛 ValueError。"""
    if (any(type(n) is not int or n <= 0 for n in
            (src_w, src_h, dst_w, dst_h, sar_num, sar_den))
            or min(dst_w, dst_h) < 2 or type(rotation) is not int or rotation % 90):
        raise ValueError("请检查视频尺寸、像素宽高比与旋转角度")
    a, b = src_w * sar_num, src_h * sar_den
    if rotation % 180:
        a, b = b, a
    w = max(2, min(dst_w, dst_h * a // b) & ~1)
    h = max(2, min(dst_h, dst_w * b // a) & ~1)
    return ContentRect(((dst_w - w) // 2) & ~1, ((dst_h - h) // 2) & ~1, w, h)


def norm_to_px(x: int, y: int, rect: ContentRect) -> tuple[int, int]:
    """整型万分比转逻辑像素，非法坐标抛 ValueError。"""
    if any(type(n) is not int or not 0 <= n <= 10000 for n in (x, y)):
        raise ValueError("图形坐标必须为 0–10000 的整数")
    return (rect.x + (x * rect.width + 5000) // 10000,
            rect.y + (y * rect.height + 5000) // 10000)


def px_to_norm(x: float, y: float, rect: ContentRect) -> Point:
    """逻辑像素转整型万分比，拖出画面时夹紧至画面边缘。"""
    def convert(value: float, size: int) -> int:
        return min(10000, max(0, floor(value * 10000 / size + 0.5)))

    return convert(x - rect.x, rect.width), convert(y - rect.y, rect.height)


def arrow_points(g: dict, rect: ContentRect) -> tuple[Point, Point, Point | None]:
    """返回逻辑像素端点和弧顶 B(0.5)。非法坐标抛 ValueError。"""
    points = g.get("points") or ((g["x1"], g["y1"]), (g["x2"], g["y2"]))
    apex = g.get("control") or (points[1] if len(points) == 3 else None)
    return (norm_to_px(*points[0], rect), norm_to_px(*points[-1], rect),
            norm_to_px(*apex, rect) if apex else None)


def quadratic_control(start: Point, end: Point, apex: Point) -> tuple[float, float]:
    """从用户拖动的弧顶反解二次贝塞尔控制点，允许控制点在画面外。"""
    return (2 * apex[0] - (start[0] + end[0]) / 2,
            2 * apex[1] - (start[1] + end[1]) / 2)


def box_corners(g: dict) -> tuple[Point, Point]:
    """兼容中心半径、双端点和外接矩形，返回画面内的左上、右下万分比。"""
    if "cx" in g:
        rx, ry = g.get("rx", g.get("r", 500)), g.get("ry", g.get("r", 500))
        x, y = g["cx"] - rx, g["cy"] - ry
        u, v = g["cx"] + rx, g["cy"] + ry
    elif "x1" in g:
        x, y, u, v = g["x1"], g["y1"], g["x2"], g["y2"]
    else:
        x, y = g["x"], g["y"]
        u, v = x + g.get("w", g.get("width", 1000)), y + g.get("h", g.get("height", 1000))
    return ((max(0, min(x, u)), max(0, min(y, v))),
            (min(10000, max(x, u)), min(10000, max(y, v))))


def shape_box(g: dict, rect: ContentRect) -> tuple[int, int, int, int]:
    """外接框转逻辑像素，非法坐标抛 ValueError。"""
    first, last = box_corners(g)
    left, top = norm_to_px(*first, rect)
    right, bottom = norm_to_px(*last, rect)
    return left, top, max(1, right - left), max(1, bottom - top)


def dragged_box(
    start: Point, end: Point, rect: ContentRect, *, square: bool = False,
) -> dict[str, int]:
    """由万分比两角生成外接框，正方形约束按逻辑像素计算。"""
    x, y = start
    u, v = end
    if square:
        dx, dy = (u - x) * rect.width, (v - y) * rect.height
        side = min(abs(dx), abs(dy))
        u = x + round(side / rect.width) * (1 if dx > 0 else -1)
        v = y + round(side / rect.height) * (1 if dy > 0 else -1)
    return {"x": min(x, u), "y": min(y, v), "w": abs(u - x), "h": abs(v - y)}


def drawing_scale(rect: ContentRect) -> float:
    """按 1080p 基准缩放线宽、箭头与文字。"""
    return max(rect.width / 1920, rect.height / 1080)


def label_size(style: dict, rect: ContentRect) -> Point:
    """返回文字像素字号及单侧内边距，供原位编辑、命中与渲染共用。"""
    scale = drawing_scale(rect)
    return max(9, round(style.get("font_size", 36) * scale)), max(2, round(9 * scale))


def label_origin(g: dict, rect: ContentRect, width: int, height: int) -> Point:
    """将文字底板夹紧到内容区，非法坐标抛 ValueError。"""
    x, y = norm_to_px(g["x"], g["y"], rect)
    return (max(rect.x, min(x, rect.x + rect.width - width)),
            max(rect.y, min(y, rect.y + rect.height - height)))


def lens_rects(
    geometry: dict, style: dict, rect: ContentRect,
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """返回圆镜外接框和未叠图原帧的采样框，始终限制在内容区内。"""
    x, y, w, h = shape_box(geometry, rect)
    size = min(rect.width, rect.height, max(2, min(w, h))) & ~1
    zoom = style.get("zoom", geometry.get("zoom", 2))
    if zoom not in (1.5, 2, 2.5, 3):
        raise ValueError("放大倍率应为 1.5、2、2.5 或 3")
    sample = max(2, round(size / zoom) & ~1)

    def box(d: int) -> tuple[int, int, int, int]:
        left = min(rect.width - d, max(0, x - rect.x + (w - d) // 2))
        top = min(rect.height - d, max(0, y - rect.y + (h - d) // 2))
        return rect.x + (left & ~1), rect.y + (top & ~1), d, d

    return box(size), box(sample)


def resized_lens(
    geometry: dict, style: dict, rect: ContentRect, x: float, y: float,
) -> dict[str, int]:
    """按鼠标至圆心的距离改变镜片半径，保持圆心不动且镜片不出界。"""
    (left, top, w, h), _ = lens_rects(geometry, style, rect)
    cx, cy = left + w // 2, top + h // 2
    radius = min(max(1, round(hypot(x - cx, y - cy))),
                 cx - rect.x, rect.x + rect.width - cx,
                 cy - rect.y, rect.y + rect.height - cy)
    return dragged_box(px_to_norm(cx - radius, cy - radius, rect),
                       px_to_norm(cx + radius, cy + radius, rect), rect)
