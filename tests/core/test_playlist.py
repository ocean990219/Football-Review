"""入选只管理有序引用，计划冻结对应时轴上的区间与身份。"""

from dataclasses import replace

import pytest

from app.core.clips import create_manual_clip, trim_clip
from app.core.events import mark
from app.core.models import MediaProbeInfo, PlaylistItem, Project
from app.core.plan import MissingAsset, playlist_plan, single_plan
from app.core.playlist import Overlap, add_clip, find_overlaps, move_item, remove_item


INFO = MediaProbeInfo(180000, 320, 180, 30, 1, 1, 90000, 0, True, 99, "a" * 64)
OTHER = replace(INFO, sha256="b" * 64, has_audio=False)


@pytest.fixture
def match():
    project, assets = Project().register_assets(
        (("A", INFO), ("A copy", INFO), ("B", OTHER)), 1,
    )
    project = mark(project, 1, 161000, 1, 2)
    project = create_manual_clip(project, 2, 149000, 157000, 3)
    project = create_manual_clip(project, 1, 166000, 169000, 4)
    for clip_id in (1, 2, 3):
        project, _ = add_clip(project, clip_id)
    return project, {asset.asset_id: asset for asset in assets}


def test_register_uniqueness_within_and_across_batches(match):
    project, assets = match
    assert [a.path for a in project.assets] == ["A", "B"]
    assert [a.path for a in assets.values()] == ["A", "B"]
    assert project.register_assets((("copy", OTHER),), 2) == (project, ())
    with pytest.raises(ValueError):
        project.register_assets((("A", replace(INFO, sha256="c" * 64)),), 2)
    with pytest.raises(ValueError):
        replace(project, assets=(*project.assets, replace(
            project.asset(1), asset_id=3, path="C",
        ))).validate()


def test_reorder_remove_and_duplicate_selection(match):
    project, _ = match
    assert add_clip(project, 2) == (project, 1)
    moved = move_item(project, 2, 0)
    assert [item.clip_id for item in moved.playlist_items] == [3, 1, 2]
    assert move_item(moved, 0, 2) == project
    removed = remove_item(moved, 1)
    assert removed.playlist_items == (PlaylistItem(0, 3), PlaylistItem(1, 2))
    assert removed.events == project.events and removed.clips == project.clips
    removed.validate()
    with pytest.raises(ValueError):
        remove_item(project, -1)
    with pytest.raises(ValueError):
        move_item(project, 0, 3)
    with pytest.raises(ValueError):
        add_clip(project, 42)
    with pytest.raises(ValueError):
        duplicate = (PlaylistItem(0, 1), PlaylistItem(1, 1))
        replace(project, playlist_items=duplicate).validate()


def test_all_pairs_including_non_adjacent_no_merge(match):
    project, _ = match
    assert not find_overlaps(project)  # 1 与 2 跨素材，1 与 3 相接。
    project = create_manual_clip(project, 1, 155000, 167000, 5)
    project, _ = add_clip(project, 4)
    assert find_overlaps(project) == (
        Overlap(1, 4, 155000, 166000), Overlap(3, 4, 166000, 167000),
    )
    assert len(project.playlist_items) == 4


def test_frozen_order_shared_by_preview_and_export(match):
    project, assets = match
    project = move_item(remove_item(project, 2), 1, 0)
    preview = playlist_plan(project, assets)
    export = playlist_plan(project, assets)
    assert preview == export and preview.duration_ms == 25000
    assert [(s.asset.asset_id, s.start_ms, s.end_ms) for s in preview.segments] == [
        (2, 149000, 157000), (1, 149000, 166000),
    ]
    assert single_plan(project.clip(1), assets[1]).segments == preview.segments[1:]
    edited = trim_clip(project, 2, 2, 150000, 157000)
    assert playlist_plan(edited, assets).duration_ms == 24000
    assert preview.duration_ms == export.duration_ms == 25000


def test_no_silent_skip_or_substitution(match):
    project, assets = match
    for available in ({1: assets[1]}, {1: assets[1], 2: replace(assets[2], info=INFO)}):
        with pytest.raises(MissingAsset, match="第 2 项") as exc:
            playlist_plan(project, available)
        assert exc.value.index == 1
        assert exc.value.prefix == single_plan(project.clip(1), assets[1])
    with pytest.raises(ValueError):
        playlist_plan(Project(), {})
