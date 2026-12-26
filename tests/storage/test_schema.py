"""真实文件库、约束和原子保存。media_tmp 只创建独立目录，无需媒体工具。"""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3

import pytest

from app.core.models import (
    AssetRecord, Clip, Event, EventPlayer, PlaylistItem, Project,
)
from app.storage.database import ProjectError, connect
from app.storage.project import ProjectStore


@pytest.fixture
def project(media_tmp: Path) -> Project:
    return Project(
        assets=(AssetRecord(1, str(media_tmp / "原片 A.mp4"), 100, "a" * 64,
                            180000, 640, 360, True, 1),),
        events=(Event(1, 1, 161000, 6, "蓝队", ("进球", "射门"), "远射", 2),),
        event_players=(EventPlayer(1, 1, 11, "小王"),),
        clips=(Clip(1, 1, 1, 149000, 166000, 2),),
        playlist_items=(PlaylistItem(0, 1),),
    )


def test_create_once_and_reopen(media_tmp, monkeypatch):
    monkeypatch.chdir(media_tmp)
    path = media_tmp / "比赛 资料.fproj"
    for attempt in range(2):
        with closing(connect(path, initialize=True)) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (2,)
            assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
            assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            assert db.execute("PRAGMA synchronous").fetchone() == (2,)
            tables = db.execute(
                "SELECT name FROM pragma_table_list WHERE schema='main' AND strict=1"
            )
            assert {name for name, in tables} == {
                "assets", "events", "event_players", "clips", "playlist_items",
                "app_settings", "freeze_frames", "annotations",
            }
            if not attempt:
                db.execute("INSERT INTO app_settings VALUES(6,12000,5000)")
            assert db.execute("SELECT * FROM app_settings").fetchall() == [
                (6, 12000, 5000)
            ]


@pytest.mark.parametrize("operation", ["insert", "update"])
@pytest.mark.parametrize("table,values", [
    ("events", (1, -1, 6)), ("events", (1, 180000, 6)),
    ("events", (1, 1.5, 6)), ("events", (99, 1, 6)),
    ("events", (1, 1, 10)),
    ("clips", (1, None, -1, 1)), ("clips", (1, None, 1, 1)),
    ("clips", (1, None, 2, 1)), ("clips", (1, None, 1, 180001)),
    ("clips", (1, None, 0.5, 1)), ("clips", (1, None, 0, 1.5)),
    ("clips", (99, None, 0, 1)), ("clips", (1, 99, 0, 1)),
    ("clips", (2, 1, 0, 1)),
    ("event_players", (99, 11)), ("playlist_items", (0, 99)),
])
def test_constraints(media_tmp, project, table, values, operation):
    with closing(connect(media_tmp / "约束.fproj", initialize=True)) as db:
        for asset in (project.assets[0], replace(
            project.assets[0], asset_id=2, path="B", sha256="b" * 64,
        )):
            db.execute("INSERT INTO assets VALUES (?,?,100,?,180000,640,360,1,0)",
                       (asset.asset_id, asset.path, asset.sha256))
        db.execute("INSERT INTO events(id,asset_id,at_ms,event_type,created_at_ms) "
                   "VALUES (1,1,0,6,0)")
        db.execute("INSERT INTO clips VALUES (1,1,NULL,0,180000,0)")
        fields, valid = {
            "events": ("asset_id,at_ms,event_type,created_at_ms", (1, 1, 6, 0)),
            "clips": ("asset_id,event_id,start_ms,end_ms,created_at_ms",
                      (1, 1, 0, 180000, 0)),
            "event_players": ("event_id,shirt_no", (1, 11)),
            "playlist_items": ("position,clip_id", (0, 1)),
        }[table]
        if table in ("events", "clips"):
            values = (*values, 0)
        params = ",".join("?" for _ in valid)
        sql = f"INSERT INTO {table} ({fields}) VALUES ({params})"
        if operation == "update":
            row = db.execute(sql, valid)
            key = "position" if table == "playlist_items" else "id"
            values = (*values, 0 if key == "position" else row.lastrowid)
            sql = f"UPDATE {table} SET ({fields})=({params}) WHERE {key}=?"
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql, values)


@pytest.mark.parametrize("version", [0, 1, 2, 99])
def test_unknown_database_untouched(media_tmp, version):
    path = media_tmp / "未知.fproj"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
        db.execute("CREATE TABLE unrelated (id INTEGER)")
        db.execute(f"PRAGMA user_version={version}")
    before = path.read_bytes()
    with pytest.raises(ProjectError):
        connect(path, initialize=True)
    assert path.read_bytes() == before


def test_damaged_schema_not_rebuilt(media_tmp, project):
    path = media_tmp / "缺失触发器.fproj"
    store = ProjectStore(str(media_tmp / "settings.sqlite"))
    store.save_new(str(path), project)
    with closing(connect(path)) as db:
        db.execute("DROP TRIGGER clips_check_update")
    before = path.read_bytes()
    with pytest.raises(ProjectError, match="结构"):
        store.open(str(path))
    assert path.read_bytes() == before


def test_save_roundtrip_and_rollback(media_tmp, project):
    path = media_tmp / "比赛 复盘.fproj"
    store = ProjectStore(str(media_tmp / "settings.sqlite"))
    store.save_new(str(path), project)
    assert list(media_tmp.iterdir()) == [path]
    assert store.open(str(path)) == project
    changed = replace(project, events=(replace(project.events[0], note="新备注"),))
    store.save(str(path), changed)
    assert store.open(str(path)) == changed
    # 已有素材身份不可变。失败后必须连同子表一起回滚。
    invalid = replace(project, assets=(replace(project.assets[0], width=1),))
    with pytest.raises(ProjectError):
        store.save(str(path), invalid)
    # 写完事件，插入第二条同号关联才触发真实 SQL 唯一性错误。
    duplicate = replace(project, event_players=(
        *project.event_players, EventPlayer(2, 1, 11, "同号"),
    ))
    with pytest.raises(ProjectError, match="UNIQUE"):
        store.save(str(path), duplicate)
    with pytest.raises(ProjectError, match="UNIQUE"):
        store.save_new(str(media_tmp / "失败.fproj"), duplicate)
    assert list(media_tmp.iterdir()) == [path]
    assert store.open(str(path)) == changed
    with closing(connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_protected_targets_and_first_save(media_tmp, project):
    target = media_tmp / "比赛.fproj"
    settings = media_tmp / "偏好.fproj"
    store = ProjectStore(str(settings))
    with pytest.raises(ProjectError):
        store.save_new(str(settings), project)
    with pytest.raises(ProjectError):
        store.save_new(str(target), replace(project, assets=(
            replace(project.assets[0], path=str(target)),
        )))
    assert not list(media_tmp.iterdir())
    store.save_new(str(target), project)
    original = target.read_bytes()
    with pytest.raises(ProjectError):
        store.save_new(str(target), Project())
    with pytest.raises(ProjectError):
        ProjectStore(str(settings)).save(str(target), Project())
    source = Path(project.assets[0].path)
    source.hardlink_to(target)
    with pytest.raises(ProjectError, match="原片"):
        store.save(str(target), project)
    settings.hardlink_to(target)
    with pytest.raises(ProjectError):
        store.open(str(target))
    assert target.read_bytes() == original


def test_existing_wal_name_is_protected(media_tmp, project):
    store = ProjectStore(str(media_tmp / "settings.sqlite"))
    path = media_tmp / "原项目.fproj"
    wal = media_tmp / "原项目.fproj-wal"
    wal.write_bytes(b"existing journal")
    with pytest.raises(ProjectError):
        store.save_new(str(path), project)
    assert not path.exists()
    assert wal.read_bytes() == b"existing journal"


def test_sidecar_cannot_alias_source(media_tmp, project):
    store = ProjectStore(str(media_tmp / "settings.sqlite"))
    path = media_tmp / "比赛.fproj"
    store.save_new(str(path), project)
    source = Path(project.assets[0].path)
    source.write_bytes(b"protected")
    (media_tmp / "比赛.fproj-wal").hardlink_to(source)
    with pytest.raises(ProjectError):
        store.save(str(path), project)
    assert source.read_bytes() == b"protected"


def test_replaced_or_upgraded_project_refused(media_tmp, project):
    path = media_tmp / "比赛.fproj"
    store = ProjectStore(str(media_tmp / "settings.sqlite"))
    store.save_new(str(path), project)
    with closing(connect(path)) as db:
        db.execute("PRAGMA user_version=3")
    before = path.read_bytes()
    with pytest.raises(ProjectError):
        store.save(str(path), project)
    with pytest.raises(ProjectError):
        store.open(str(path))
    assert path.read_bytes() == before
    path.rename(media_tmp / "已移动.fproj")
    ProjectStore(str(media_tmp / "settings.sqlite")).save_new(str(path), Project())
    with pytest.raises(ProjectError):
        store.save(str(path), project)
    assert store.open(str(path)) == Project()
