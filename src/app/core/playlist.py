"""集锦只保存有序片段引用，内部索引从 0 起，提示项号从 1 起。"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from itertools import combinations

from .models import PlaylistItem, Project


@dataclass(frozen=True, slots=True)
class Overlap:
    first: int
    second: int
    start_ms: int
    end_ms: int


def _ordered(project: Project, ids: Iterable[int]) -> Project:
    items = tuple(PlaylistItem(i, clip_id) for i, clip_id in enumerate(ids))
    return replace(project, playlist_items=items)


def _check_index(project: Project, index: int) -> None:
    if type(index) is not int or not 0 <= index < len(project.playlist_items):
        raise ValueError("请选择集锦中的有效位置")


def add_clip(project: Project, clip_id: int) -> tuple[Project, int]:
    """追加或定位已有入选项，返回快照和索引。片段不存在抛 ValueError。"""
    project.clip(clip_id)
    items = project.playlist_items
    for item in items:
        if item.clip_id == clip_id:
            return project, item.position
    index = len(items)
    updated = (*items, PlaylistItem(index, clip_id))
    return replace(project, playlist_items=updated), index


def move_item(project: Project, index: int, target: int) -> Project:
    """移动到最终索引 target。原位置或目标越界抛 ValueError。"""
    _check_index(project, index)
    _check_index(project, target)
    if index == target:
        return project
    ids = [item.clip_id for item in project.playlist_items]
    ids.insert(target, ids.pop(index))
    return _ordered(project, ids)


def exclude_clips(project: Project, clip_ids: set[int]) -> Project:
    """删除指定片段的入选引用并连续编号，未入选的编号不影响次序。"""
    return _ordered(project, (
        item.clip_id for item in project.playlist_items if item.clip_id not in clip_ids
    ))


def remove_item(project: Project, index: int) -> Project:
    """仅移出指定引用。索引无效时抛 ValueError。"""
    _check_index(project, index)
    return exclude_clips(project, {project.playlist_items[index].clip_id})


def find_overlaps(project: Project) -> tuple[Overlap, ...]:
    """检查所有同素材入选对，返回项号和交叠区间。无重叠返回空元组。"""
    clips = {c.clip_id: c for c in project.clips}
    ordered = [clips[item.clip_id] for item in project.playlist_items]
    overlaps = []
    for (first, a), (second, b) in combinations(enumerate(ordered, 1), 2):
        if a.asset_id != b.asset_id:
            continue
        start_ms = max(a.start_ms, b.start_ms)
        end_ms = min(a.end_ms, b.end_ms)
        if start_ms < end_ms:
            overlaps.append(Overlap(first, second, start_ms, end_ms))
    return tuple(overlaps)
