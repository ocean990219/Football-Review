"""M3 在真实文件库上验证跨半场的编辑、排序与重开。"""

from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path

import pytest

from app.core.models import (
    AssetRecord, Clip, Event, EventPlayer, MediaProbeInfo, PlaylistItem, Project,
)
from app.storage.database import ProjectError, connect
from app.storage.project import ProjectStore


@pytest.fixture
def match(media_tmp: Path) -> Project:
    # 同名文件、不同内容。上下半场同一时刻的事件分别引用各自的时轴。
    return Project(
        assets=(
            AssetRecord(1, str(media_tmp / "上半场" / "比赛.mp4"), 101,
                        "a" * 64, 180000, 640, 360, True, 1),
            AssetRecord(2, str(media_tmp / "下半场" / "比赛.mp4"), 102,
                        "b" * 64, 30000, 320, 240, False, 2),
        ),
        events=(
            Event(1, 1, 16000, 1, "主队", ("边路", "传中"), "左路\n传中", 3),
            Event(2, 2, 16000, 1, "主队", ("中路",), '禁区前"二过一"', 4),
        ),
        event_players=(
            EventPlayer(1, 1, 11, "小王"), EventPlayer(2, 1, 9, ""),
            EventPlayer(3, 2, 11, "小王"), EventPlayer(4, 2, None, "李明"),
        ),
        clips=(
            Clip(1, 1, 1, 4000, 21000, 3),
            Clip(2, 2, 2, 4000, 21000, 4),
            Clip(3, 2, None, 22000, 30000, 5),
        ),
        playlist_items=(PlaylistItem(0, 1), PlaylistItem(1, 2), PlaylistItem(2, 3)),
    )


def test_append_half_edit_reorder_and_reopen(media_tmp, match):
    path = media_tmp / "两段 比赛.fproj"
    settings = str(media_tmp / "settings.sqlite")
    store = ProjectStore(settings)
    first = Project(match.assets[:1], match.events[:1], match.event_players[:2],
                    match.clips[:1], match.playlist_items[:1])
    store.save_new(str(path), first)
    store.save(str(path), match)
    reopened = ProjectStore(settings)
    assert reopened.open(str(path)) == match

    updated = replace(
        match,
        events=(replace(match.events[0], tags=("射门", "左路"), note="补充备注"),
                match.events[1]),
        event_players=match.event_players[:-1],
        clips=(match.clips[0], replace(match.clips[1], start_ms=13000), match.clips[2]),
        playlist_items=(PlaylistItem(0, 2), PlaylistItem(1, 1), PlaylistItem(2, 3)),
    )
    reopened.save(str(path), updated)
    assert ProjectStore(settings).open(str(path)) == updated
    with closing(connect(path)) as db:
        assert db.execute(
            "SELECT position, clip_id FROM playlist_items ORDER BY position"
        ).fetchall() == [(0, 2), (1, 1), (2, 3)]
        assert db.execute("SELECT event_id FROM clips WHERE id=3").fetchone() == (None,)
        tags, = db.execute("SELECT tags_json FROM events WHERE id=1").fetchone()
        assert json.loads(tags) == ["射门", "左路"]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]

    # 移除上半场事件和手选片段，第二项的原始 ID 保留，位置重新从零开始。
    remaining = replace(
        updated, events=updated.events[1:], event_players=updated.event_players[2:],
        clips=updated.clips[1:2], playlist_items=(PlaylistItem(0, 2),),
    )
    reopened.save(str(path), remaining)
    assert ProjectStore(settings).open(str(path)) == remaining


def test_same_content_after_reopen_retains_original_identity(media_tmp, match):
    path = str(media_tmp / "内容去重.fproj")
    store = ProjectStore(str(media_tmp / "settings.sqlite"))
    store.save_new(path, match)
    opened = store.open(path)
    duplicate = MediaProbeInfo(
        30000, 320, 240, 25, 1, 1, 12800, 0, False, 102, "b" * 64,
    )
    project, added = opened.register_assets(
        [(str(media_tmp / "下半场 副本.mp4"), duplicate)], 6,
    )
    assert not added and project == match
    store.save(path, project)
    assert store.open(path) == match


def test_new_mark_reusing_deleted_event_id_on_other_half(media_tmp, match):
    path = str(media_tmp / "删除后重新标记.fproj")
    store = ProjectStore(str(media_tmp / "settings.sqlite"))
    store.save_new(path, match)
    # 删掉最后一条事件后，另一时轴的新事件可以合法复用空出的编号。
    marked = replace(
        match,
        events=(match.events[0], Event(2, 1, 161000, 6, "客队", (), "", 6)),
        event_players=match.event_players[:2],
        clips=(match.clips[0], match.clips[2], Clip(4, 1, 2, 149000, 166000, 6)),
        playlist_items=(PlaylistItem(0, 1), PlaylistItem(1, 3)),
    )
    store.save(path, marked)
    assert store.open(path) == marked


def test_late_write_failure_preserves_all_five_tables(media_tmp, match):
    path = str(media_tmp / "事务.fproj")
    store = ProjectStore(str(media_tmp / "settings.sqlite"))
    store.save_new(path, match)
    # 最后一条手选片段的时间戳超出 SQLite INTEGER 范围。
    invalid = replace(
        match, events=(replace(match.events[0], note="未完成"), match.events[1]),
        event_players=(), playlist_items=(),
        clips=(*match.clips[:2], replace(match.clips[2], created_at_ms=2**63)),
    )
    with pytest.raises(ProjectError):
        store.save(path, invalid)
    assert store.open(path) == match
