"""M2 打标、属性编辑和单段计划。全部样例仅用内存数据。"""

from dataclasses import FrozenInstanceError, replace

import pytest

from app.core.clips import default_clip
from app.core.events import EVENT_TYPES, mark, update_event
from app.core.models import Asset, AssetRecord, MediaProbeInfo, Project
from app.core.plan import single_plan

INFO = MediaProbeInfo(5_400_000, 320, 180, 30, 1, 1, 90000, 0, True, 99, "a" * 64)
SOURCE = Asset(7, "上半场.mp4", INFO)
PROJECT = Project(assets=(AssetRecord.from_asset(SOURCE, 1000),))


@pytest.mark.parametrize("key, name, before, after", [
    (1, "进攻", 12000, 5000), (2, "防守", 8000, 5000),
    (3, "攻转守", 5000, 8000), (4, "守转攻", 5000, 10000),
    (5, "定位球", 8000, 7000), (6, "进球", 12000, 5000),
    (7, "射门", 8000, 4000), (8, "高位压迫", 6000, 6000),
    (9, "传球", 4000, 4000), (0, "后场组织进攻", 12000, 8000),
])
def test_defaults(key, name, before, after):
    spec = EVENT_TYPES[key]
    assert (spec.name, spec.before_ms, spec.after_ms) == (name, before, after)
    project = mark(PROJECT, 7, 161000, key, 1001)
    project.validate()
    event, = project.events
    clip, = project.clips
    assert event.event_type == key and event.at_ms == 161000
    assert event.asset_id == clip.asset_id == 7
    assert event.event_id == clip.event_id
    assert event.created_at_ms == clip.created_at_ms == 1001
    assert (clip.start_ms, clip.end_ms) == (161000 - before, 161000 + after)
    assert not project.playlist_items and not PROJECT.events


@pytest.mark.parametrize("at_ms, start, end", [
    (161000, 149000, 166000), (5000, 0, 10000), (5398000, 5386000, 5400000),
    (0, 0, 5000), (5399999, 5387999, 5400000),
])
def test_goal_plan(at_ms, start, end):
    project = mark(PROJECT, 7, at_ms, 6, 1001)
    clip, = project.clips
    plan = single_plan(clip, SOURCE)
    segment, = plan.segments
    assert (segment.start_ms, segment.end_ms) == (start, end)
    assert segment.asset == SOURCE and segment.clip_id == clip.clip_id
    assert plan.duration_ms == clip.duration_ms == end - start
    with pytest.raises(FrozenInstanceError):
        segment.end_ms = 0


@pytest.mark.parametrize("asset_id, at_ms, key, created", [
    (7, 5400000, 6, 1), (7, 5400001, 6, 1), (7, -1, 6, 1),
    (7, 12.0, 6, 1), (7, False, 6, 1), (7, 0, -1, 1), (7, 0, 10, 1),
    (7, 0, 6.0, 1), (7, 0, True, 1), (7, 0, "6", 1), (7, 0, 6, -1),
    (7, 0, 6, 1.1), (99, 0, 6, 1), (7.0, 0, 6, 1),
])
def test_reject_mark(asset_id, at_ms, key, created):
    with pytest.raises(ValueError):
        mark(PROJECT, asset_id, at_ms, key, created)


@pytest.mark.parametrize("start, end", [
    (-1, 2), (1, 1), (2, 1), (0, 5400001), (1.0, 2), (0, False),
])
def test_invalid_interval(start, end):
    clip, = mark(PROJECT, 7, 0, 1, 1).clips
    with pytest.raises(ValueError):
        single_plan(replace(clip, start_ms=start, end_ms=end), SOURCE)


def test_repeat_mark_edit_and_wrong_asset():
    first = mark(PROJECT, 7, 5000, 6, 1001)
    second = mark(first, 7, 5000, 6, 1001)
    a, b = second.events
    assert a.event_id != b.event_id
    assert len({clip.clip_id for clip in second.clips}) == 2
    edited = update_event(second, a.event_id, event_type=9, note="远射")
    assert edited.events == (replace(a, event_type=9, note="远射"), b)
    assert edited.clips == second.clips
    with pytest.raises(ValueError):
        update_event(second, a.event_id, event_type=20, note="")
    with pytest.raises(ValueError):
        single_plan(first.clips[0], replace(SOURCE, asset_id=8))
    with pytest.raises(ValueError):
        default_clip(a, 1, 5000, 12000, 5000)
    with pytest.raises(ValueError):
        PROJECT.assets[0].verified(replace(INFO, sha256="f" * 64))


@pytest.mark.parametrize("before, after", [
    (-1000, 5000), (0, 0), (61000, 1000), (0, 61000), (1, 5000), (0, 1000.0),
])
def test_invalid_window(before, after):
    event, = mark(PROJECT, 7, 5000, 6, 1).events
    with pytest.raises(ValueError):
        default_clip(event, 1, 10000, before, after)
