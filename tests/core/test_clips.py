"""两条独立时轴上的手选、事件微调、删除和筛选。"""

from dataclasses import replace

import pytest

from app.core.clips import create_manual_clip, delete_manual_clip, trim_clip
from app.core.events import delete_event, mark, update_event
from app.core.filters import filter_clips
from app.core.models import AssetRecord, PlaylistItem, Project
from app.core.players import add_player
from app.core.playlist import add_clip


@pytest.fixture
def match():
    first = AssetRecord(1, "A", 100, "a" * 64, 60000, 320, 180, True, 1)
    second = replace(first, asset_id=2, path="B", sha256="b" * 64)
    project = Project(assets=(first, second))
    for i, (source, team, category) in enumerate((
        (1, "蓝", 1), (1, "蓝", 7), (2, "蓝", 1), (2, "红", 1),
    ), 1):
        project = mark(project, source, 30000, category, i)
        project = update_event(project, i, team=team)
        project = add_player(project, i, 11 if i < 4 else 110, "Lee")
    project = add_player(project, 1, 9, "Lee B")
    project = create_manual_clip(project, 1, 0, 60000, 5)
    for clip_id in (3, 5, 1):
        project, _ = add_clip(project, clip_id)
    return project


def test_trim_and_edit_preserve_anchor(match):
    manual = match.clip(5)
    assert manual.event_id is None and len(match.events) == 4
    project = trim_clip(match, 1, 1, 120, 5600)
    assert project.clip(1) == replace(match.clip(1), start_ms=120, end_ms=5600)
    assert project.events == match.events and project.event(1).at_ms == 30000
    assert project.playlist_items == match.playlist_items
    edited = update_event(project, 1, event_type=9, tags=" 反击,,  ， 防守,反击，", note="回看")
    assert edited.event(1) == replace(
        match.event(1), tags=("反击", "防守"), event_type=9, note="回看",
    )
    assert edited.clips == project.clips
    assert update_event(edited, 1, tags="").event(1).tags == ()
    assert trim_clip(edited, 5, 1, 59999, 60000).clip(5).duration_ms == 1


@pytest.mark.parametrize("start,end", [
    (0, 0), (5, 4), (-1, 3), (2, 60001), (1.0, 3), (True, 2),
])
def test_invalid_boundaries_keep_old_values(match, start, end):
    previous = match.clip(1)
    with pytest.raises(ValueError):
        trim_clip(match, 1, 1, start, end)
    with pytest.raises(ValueError):
        create_manual_clip(match, 1, start, end, 4)
    assert match.clip(1) == previous
    assert len(match.clips) == 5


def test_wrong_asset_and_wrong_delete_kind_rejected(match):
    with pytest.raises(ValueError):
        trim_clip(match, 1, 2, 0, 1)
    with pytest.raises(ValueError):
        delete_manual_clip(match, 1)
    with pytest.raises(ValueError):
        delete_event(match, 99)


def test_delete_cascades_only_to_own_references(match):
    project = delete_event(match, 1)
    assert project.events == match.events[1:]
    assert project.event_players == tuple(
        p for p in match.event_players if p.event_id != 1
    )
    assert project.clips == match.clips[1:]
    assert project.playlist_items == (PlaylistItem(0, 3), PlaylistItem(1, 5))
    project = delete_manual_clip(project, 5)
    assert project.playlist_items == (PlaylistItem(0, 3),)
    assert project.events == match.events[1:]
    assert project.clips == match.clips[1:-1]
    project.validate()


def test_filter_intersection_uses_exact_shirt_and_distinct_clips(match):
    initial = match.playlist_items
    assert filter_clips(match, player="０１１", event_type=1) == (
        match.clip(1), match.clip(3),
    )
    assert filter_clips(match, team=" 蓝 ", player="9", event_type=1) == (match.clip(1),)
    assert filter_clips(match, player="lee") == match.clips[:4]
    assert filter_clips(match, team="红", player="11") == ()
    assert filter_clips(match, event_type=0) == ()
    assert filter_clips(match, team="红") == (match.clip(4),)
    assert filter_clips(match) == match.clips
    assert match.playlist_items == initial


def test_filter_zero_shirt_and_category_are_active(match):
    project = add_player(match, 1, 0)
    project = update_event(project, 1, event_type=0)
    assert filter_clips(project, player=0, event_type=0) == (project.clip(1),)
    assert filter_clips(project, player="０", event_type=1) == ()
