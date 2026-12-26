import ast
from pathlib import Path

from app.core import models
from app.core.composition import compose_segment
from app.core.models import (
    Annotation, Asset, AssetRecord, Clip, FreezeFrame, MediaProbeInfo, PlaylistItem,
    Project,
)
from app.core.plan import playlist_plan, single_plan


def test_composition():
    asset = Asset(1, "A", MediaProbeInfo(180000, 640, 360, 30, 1, 1, 30, 0,
                                        True, 44, "a"*64))
    clip = Clip(1, 1, None, 149000, 166000, 0)
    a = Annotation(1, 1, None, 148000, 151000, "rect", 1, True, False, {}, {}, 0)
    b = Annotation(2, 1, None, 150000, 152000, "text", 0, True, False, {}, {}, 0)
    c = Annotation(3, 1, 1, None, None, "path", 0, True, False, {}, {}, 0)
    p = Project((AssetRecord.from_asset(asset, 0),), clips=(clip,),
                playlist_items=(PlaylistItem(0, 1),),
                freeze_frames=(FreezeFrame(1, 1, 157000, 3000, True, 0),
                               FreezeFrame(2, 1, 166000, 500, True, 0)),
                annotations=(a, b, c))
    review = single_plan(clip, asset, p)
    assert review == playlist_plan(p, {1: asset})
    segment, = review.segments
    assert (segment.source_duration_ms, segment.duration_ms) == (17000, 20000)
    plan = compose_segment(segment)
    assert plan.base_frames == 510 and plan.total_frames == 600
    freeze, = plan.freezes
    assert (freeze.anchor_frame, freeze.freeze_frames_count) == (240, 90)
    assert freeze.annotations == (c,)
    assert plan.overlays == ((0, 30, (a,)), (30, 60, (b, a)), (60, 90, (b,)))


def test_isolation():
    for path in Path(models.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [n.name for n in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert name.split(".")[0] not in {
                    "PySide6", "mpv", "sqlite3", "subprocess", "media", "storage", "ui"
                }
                assert not name.startswith("app.") or name.startswith("app.core")


def test_subframe_boundaries_match_display_times():
    # 第一帧位于 0ms，第二帧位于 33.33ms，只有第二帧落入 [1,34)。
    info = MediaProbeInfo(1000, 640, 360, 30, 1, 1, 30, 0, False, 2, "b"*64)
    a = Annotation(1, 1, None, 1, 34, "ellipse", 0, True, False, {}, {}, 0)
    segment = models.ClipSegment(1, Asset(1, "B", info), 0, 1000, annotations=(a,))
    assert compose_segment(segment).overlays == ((1, 2, (a,)),)
