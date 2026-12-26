import pytest

from app.core.geometry import (
    ContentRect, compute_content_rect, dragged_box, lens_rects, norm_to_px, px_to_norm,
    resized_lens, shape_box,
)


@pytest.mark.parametrize("source,expected", [
    ((640, 360), (0, 0, 1920, 1080)),
    ((640, 480), (240, 0, 1440, 1080)),
    ((480, 640), (554, 0, 810, 1080)),
    ((720, 576, 16, 15, -90), (554, 0, 810, 1080)),
    ((720, 576, 64, 45, 0), (0, 0, 1920, 1080)),
])
def test_content(source, expected):
    rect = compute_content_rect(*source[:2], 1920, 1080, *source[2:])
    assert rect == ContentRect(*expected)
    for x in range(rect.x, rect.x + rect.width):
        assert norm_to_px(*px_to_norm(x, 540, rect), rect) == (x, 540)
    assert px_to_norm(-1, 1200, rect) == (0, 10000)


def test_odd_canvas_and_invalid_dimensions():
    rect = compute_content_rect(640, 360, 701, 413)
    assert not any(n % 2 for n in (rect.x, rect.y, rect.width, rect.height))
    with pytest.raises(ValueError):
        compute_content_rect(1, 0, 640, 480)


def test_reverse_drag_and_fractional_logical_pixels():
    rect = ContentRect(-83, 19, 1600, 900)
    assert px_to_norm(17.4, 109.25, rect) == (628, 1003)
    start, end = (5000, 5000), (2500, 3000)
    box = dragged_box(start, end, rect)
    assert shape_box(box, rect) == (317, 289, 400, 180)
    circle = dragged_box(start, end, rect, square=True)
    assert shape_box(circle, rect) == (537, 289, 180, 180)


@pytest.mark.parametrize("zoom", [1.5, 2, 2.5, 3])
def test_lens_at_edges_and_fixed_center_resize(zoom):
    rect = ContentRect(-51, 11, 800, 600)
    style = {"zoom": zoom}
    g = {"x": 0, "y": 0, "w": 1500, "h": 2000}
    for box in lens_rects(g, style, rect):
        x, y, w, h = box
        assert w == h and rect.x <= x <= rect.x + rect.width - w
        assert rect.y <= y <= rect.y + rect.height - h
    enlarged = resized_lens(g, style, rect, 10000, 10000)
    assert lens_rects(enlarged, style, rect)[0] == (-51, 11, 120, 120)
    smaller = resized_lens(g, style, rect, 33, 71)
    assert lens_rects(smaller, style, rect)[0] == (-15, 47, 48, 48)
