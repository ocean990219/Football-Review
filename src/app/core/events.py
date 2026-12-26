"""数字事件、默认取段时间窗与打标用例。"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType

from .clips import default_clip
from .models import Event, Project
from .players import PlayerConflict
from .annotations import remove_clip_layers
from .playlist import exclude_clips


@dataclass(frozen=True, slots=True)
class EventType:
    name: str
    before_ms: int
    after_ms: int


EVENT_TYPES = MappingProxyType({
    1: EventType("进攻", 12000, 5000),
    2: EventType("防守", 8000, 5000),
    3: EventType("攻转守", 5000, 8000),
    4: EventType("守转攻", 5000, 10000),
    5: EventType("定位球", 8000, 7000),
    6: EventType("进球", 12000, 5000),
    7: EventType("射门", 8000, 4000),
    8: EventType("高位压迫", 6000, 6000),
    9: EventType("传球", 4000, 4000),
    0: EventType("后场组织进攻", 12000, 8000),
})


def event_window(key: int, before: int, after: int) -> EventType:
    """将有效的整数秒转换为事件时间窗，非法类别、类型或范围抛 ValueError。"""
    if type(key) is not int or key not in EVENT_TYPES:
        raise ValueError("请选择现有事件类别")
    spec = EVENT_TYPES[key]
    if (type(before) is not int or type(after) is not int
            or not 0 <= before <= 60 or not 1 <= after <= 60):
        raise ValueError(f"{spec.name}需填写整数秒，前取 0–60，后取 1–60")
    return EventType(spec.name, before * 1000, after * 1000)


def mark(
    project: Project, asset_id: int, at_ms: int, event_type: int, created_at_ms: int,
    *, windows: Mapping[int, EventType] = EVENT_TYPES,
) -> Project:
    """用一次已确认的位置同时创建事件与片段。非法输入抛 ValueError。"""
    asset = project.asset(asset_id)
    event = Event(
        max((e.event_id for e in project.events), default=0) + 1,
        asset_id, at_ms, event_type, "", (), "", created_at_ms,
    )
    event.validate(asset.duration_ms)
    spec = windows[event_type]
    clip_id = max((c.clip_id for c in project.clips), default=0) + 1
    clip = default_clip(
        event, clip_id, asset.duration_ms, spec.before_ms, spec.after_ms,
    )
    return replace(
        project, events=(*project.events, event), clips=(*project.clips, clip),
    )


def update_event(
    project: Project, event_id: int, *, event_type: int | None = None,
    note: str | None = None, team: str | None = None, tags: str | None = None,
    confirmed: bool = False,
) -> Project:
    """仅改所选事件的资料。无效输入抛 ValueError，有球员时换队须确认。"""
    event = project.event(event_id)
    if any(v is not None and not isinstance(v, str) for v in (team, tags, note)):
        raise ValueError("球队、标签与备注须为文本")
    owner = event.team if team is None else team.strip()
    if not confirmed and owner != event.team:
        if any(p.event_id == event_id for p in project.event_players):
            raise PlayerConflict(
                f"更换球队会将本事件所有球员从“{event.team or '未指定'}”"
                f"改归“{owner or '未指定'}”，确认更改吗？"
            )
    labels = event.tags
    if tags is not None:
        parts = (part.strip() for part in tags.replace("，", ",").split(","))
        labels = tuple(dict.fromkeys(part for part in parts if part))
    edited = replace(
        event, team=owner, tags=labels,
        event_type=event.event_type if event_type is None else event_type,
        note=event.note if note is None else note,
    )
    edited.validate(project.asset(event.asset_id).duration_ms)
    if edited == event:
        return project
    events = tuple(edited if e is event else e for e in project.events)
    return replace(project, events=events)


def delete_event(project: Project, event_id: int) -> Project:
    """删除事件及关联球员、片段和入选引用。事件不存在抛 ValueError。"""
    event = project.event(event_id)
    clip_ids = {c.clip_id for c in project.clips if c.event_id == event_id}
    return replace(
        remove_clip_layers(exclude_clips(project, clip_ids), clip_ids),
        events=tuple(e for e in project.events if e is not event),
        event_players=tuple(p for p in project.event_players if p.event_id != event_id),
        clips=tuple(c for c in project.clips if c.clip_id not in clip_ids),
    )
