"""在整段规范化的 30 fps 原片时轴上切分，所有帧区间右端排他。"""

from dataclasses import dataclass
from typing import NamedTuple

from .models import Annotation, ClipSegment, FreezeFrame
from .timebase import frame_count


class OverlayInterval(NamedTuple):
    start_frame: int
    end_frame: int
    annotations: tuple[Annotation, ...]


@dataclass(frozen=True, slots=True)
class FreezeInsertion:
    freeze: FreezeFrame
    anchor_frame: int
    freeze_frames_count: int
    annotations: tuple[Annotation, ...]


@dataclass(frozen=True, slots=True)
class CompositionPlan:
    base_frames: int
    freezes: tuple[FreezeInsertion, ...]
    overlays: tuple[OverlayInterval, ...]

    @property
    def total_frames(self) -> int:
        return self.base_frames + sum(f.freeze_frames_count for f in self.freezes)


def compose_segment(clip: ClipSegment, elapsed_ms: int = 0) -> CompositionPlan:
    """按累计舍入分配帧，elapsed_ms 是前序原片时长。负时长抛 ValueError。"""
    origin = frame_count(elapsed_ms)
    base = frame_count(elapsed_ms + clip.source_duration_ms) - origin

    def boundary(at_ms: int) -> int:
        offset = max(0, min(clip.source_duration_ms, at_ms - clip.start_ms))
        return frame_count(elapsed_ms + offset) - origin

    freezes = tuple(FreezeInsertion(
        f, max(0, min(base - 1, boundary(f.at_ms))), f.duration_ms * 30 // 1000,
        tuple(a for a in clip.annotations if a.freeze_id == f.freeze_id),
    ) for f in clip.freeze_frames)

    def first_visible(at_ms: int) -> int:
        # n / 30 >= (at_ms - start_ms) / 1000。左闭右开两端都向上取整，
        # 避免例如 1ms 开始的标注提前浮在第 0 帧。
        offset = max(0, at_ms - clip.start_ms)
        return min(base, (offset * 30 + 999) // 1000)

    ranges = [(first_visible(a.show_start_ms), first_visible(a.show_end_ms), a)
              for a in clip.annotations if a.freeze_id is None]
    edges = sorted({n for start, end, _ in ranges if start < end for n in (start, end)})
    intervals = []
    for start, end in zip(edges, edges[1:]):
        active = tuple(a for left, right, a in ranges if left <= start < right)
        if active:
            intervals.append(OverlayInterval(start, end, active))
    return CompositionPlan(base, freezes, tuple(intervals))
