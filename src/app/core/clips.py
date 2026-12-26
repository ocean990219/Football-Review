"""独立于素材播放位置的左闭右开片段。"""

from dataclasses import replace

from .models import Clip, Event, Project
from .annotations import remove_clip_layers
from .playlist import exclude_clips


def default_clip(
    event: Event, clip_id: int, duration_ms: int, before_ms: int, after_ms: int,
) -> Clip:
    """两端各自截断，绝不向另一端补时。时间窗或事件非法抛 ValueError。"""
    event.validate(duration_ms)
    if (type(before_ms) is not int or type(after_ms) is not int
            or not 0 <= before_ms <= 60000 or not 1000 <= after_ms <= 60000
            or before_ms % 1000 or after_ms % 1000):
        raise ValueError("前取须为 0–60 整秒，后取须为 1–60 整秒")
    clip = Clip(
        clip_id, event.asset_id, event.event_id,
        max(0, event.at_ms - before_ms), min(duration_ms, event.at_ms + after_ms),
        event.created_at_ms,
    )
    clip.validate(duration_ms)
    return clip


def create_manual_clip(
    project: Project, asset_id: int, start_ms: int, end_ms: int, created_at_ms: int,
) -> Project:
    """新建无事件片段。素材、区间或创建时间无效抛 ValueError。"""
    clip_id = max((c.clip_id for c in project.clips), default=0) + 1
    clip = Clip(clip_id, asset_id, None, start_ms, end_ms, created_at_ms)
    clip.validate(project.asset(asset_id).duration_ms)
    return replace(project, clips=(*project.clips, clip))


def trim_clip(
    project: Project, clip_id: int, asset_id: int, start_ms: int, end_ms: int,
) -> Project:
    """应用同一时轴的入出点。非法引用或边界抛 ValueError，保留旧版本。"""
    clip = project.clip(clip_id)
    if clip.asset_id != asset_id:
        raise ValueError("入出点与选中片段须来自同一素材")
    edited = replace(clip, start_ms=start_ms, end_ms=end_ms)
    edited.validate(project.asset(asset_id).duration_ms)
    clips = tuple(edited if c is clip else c for c in project.clips)
    return replace(project, clips=clips)


def delete_manual_clip(project: Project, clip_id: int) -> Project:
    """仅删除手选片段和对应的入选引用。非手选或不存在时抛 ValueError。"""
    clip = project.clip(clip_id)
    if clip.event_id is not None:
        raise ValueError("自动片段请通过删除来源事件移除")
    return replace(
        remove_clip_layers(exclude_clips(project, {clip_id}), {clip_id}),
        clips=tuple(c for c in project.clips if c is not clip),
    )
