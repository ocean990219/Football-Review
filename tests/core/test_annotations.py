from dataclasses import replace

import pytest

from app.core.annotations import (
    add_annotation, add_freeze_frame, clip_composed_duration_ms, delete_annotation,
    delete_freeze_frame, effective_freezes, effective_playback_annotations,
    handle_geometry, translated_geometry, update_annotation, update_freeze_frame,
)
from app.core.clips import create_manual_clip, delete_manual_clip, trim_clip
from app.core.events import delete_event, mark
from app.core.geometry import ContentRect, arrow_points, shape_box
from app.core.models import Annotation, AssetRecord, FreezeFrame, Project


@pytest.fixture
def marked():
    p = mark(Project((AssetRecord(1, "a", 20, "a"*64, 180000, 20, 10, True, 1),)),
             1, 161000, 6, 1)
    p = add_freeze_frame(p, 1, 157000, 3000, 2)
    p = add_annotation(p, 1, "ellipse", {"x": 1}, {}, 3, freeze_id=1)
    return add_annotation(p, 1, "path", {"points": [[0, 0], [1, 1]]}, {}, 4,
                          show_start_ms=154000, show_end_ms=156000)


@pytest.mark.parametrize("duration", [0, 499, 550, 30100, 500.0, True])
def test_invalid_freeze(duration):
    with pytest.raises(ValueError):
        FreezeFrame(1, 1, 0, duration, True, 1)


@pytest.mark.parametrize("mode", [
    (1, 0, None), (1, None, 2), (None, None, None), (None, 1, None),
    (None, -1, 2), (None, 2, 2), (None, 2, 1), (None, 1.0, 2),
])
def test_invalid_annotation(mode):
    with pytest.raises(ValueError):
        Annotation(1, 1, *mode, "path", 0, True, False, {}, {}, 0)


def test_reversible_and_cascade(marked):
    assert clip_composed_duration_ms(marked, marked.clip(1)) == 20000
    with pytest.raises(ValueError):
        add_freeze_frame(marked, 1, 157000, 500, 3)
    trimmed = trim_clip(marked, 1, 1, 149000, 154000)
    assert not effective_playback_annotations(trimmed, trimmed.clip(1))
    assert not effective_freezes(trimmed, trimmed.clip(1))
    assert trim_clip(trimmed, 1, 1, 149000, 166000) == marked
    hidden = update_freeze_frame(marked, 1, enabled=False)
    assert clip_composed_duration_ms(hidden, hidden.clip(1)) == 17000
    hidden = update_annotation(hidden, 2, visible=False)
    assert not effective_playback_annotations(hidden, hidden.clip(1))
    assert not delete_annotation(delete_freeze_frame(hidden, 1), 2).annotations
    assert delete_event(marked, 1) == Project(marked.assets)
    p = create_manual_clip(marked, 1, 1, 1000, 0)
    with pytest.raises(ValueError):
        add_annotation(p, 2, "rect", {}, {}, 0, freeze_id=1)
    assert delete_manual_clip(add_freeze_frame(p, 2, 5, 500, 1), 2) == marked


def test_snapshot_immutable(marked):
    a = marked.annotations[1]
    with pytest.raises((AttributeError, TypeError)):
        a.geometry["points"][0][0] = 400
    with pytest.raises(TypeError):
        a.style["color"] = "red"
    with pytest.raises(ValueError):
        replace(a, shape_type="unknown")


@pytest.mark.parametrize("bad", [{"x": 10001}, {"y": -1}, {"points": [[0.2, 1]]}])
def test_invalid_coordinates(marked, bad):
    with pytest.raises(ValueError):
        update_annotation(marked, 1, geometry=bad)


@pytest.mark.parametrize("g", [
    {"points": [(1000, 2000), (5000, 1000), (9000, 2000)]},
    {"points": [(1000, 2000), (9000, 2000)], "control": (5000, 1000)},
    {"x1": 1000, "y1": 2000, "x2": 9000, "y2": 2000, "control": (5000, 1000)},
])
def test_arc_handles_and_clamped_translation(marked, g):
    rect = ContentRect(0, 0, 1000, 500)
    a = replace(marked.annotations[-1], geometry=g)
    moved = translated_geometry(a, 2000, -3000)
    assert arrow_points(moved, rect) == ((200, 50), (1000, 50), (600, 0))
    for index, target in enumerate(((50, 180), (900, 400), (335, 105))):
        a = replace(a, geometry=handle_geometry(a, index, *target, rect))
    assert arrow_points(a.geometry, rect) == ((50, 180), (900, 400), (335, 105))
    assert arrow_points(g, rect) == ((100, 100), (900, 100), (500, 50))


@pytest.mark.parametrize("index,corner,expected", [
    (0, (50, 50), (50, 50, 350, 250)),
    (1, (500, 80), (200, 80, 300, 220)),
    (2, (100, 480), (100, 100, 300, 380)),
    (3, (600, 400), (200, 100, 400, 300)),
])
def test_box_handles_keep_opposite_corner(marked, index, corner, expected):
    rect = ContentRect(0, 0, 1000, 500)
    a = replace(marked.annotations[0],
                geometry={"cx": 3000, "cy": 4000, "rx": 1000, "ry": 2000})
    assert shape_box(handle_geometry(a, index, *corner, rect), rect) == expected
