from contextlib import closing
from dataclasses import replace
import sqlite3

import pytest

from app.core.annotations import (
    add_annotation, add_freeze_frame, effective_freezes, effective_playback_annotations,
)
from app.core.clips import trim_clip
from app.storage.database import SCHEMA, ProjectError, connect
from app.storage.project import ProjectStore
from app.storage.settings import SettingsStore


def legacy(path):
    sql = SCHEMA.read_text(encoding="utf-8").split("CREATE TABLE freeze_frames")[0]
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.executescript(sql + "\nPRAGMA user_version=1;\nCOMMIT;")
        assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)


@pytest.mark.parametrize("name", ["settings.sqlite", "旧项目.fproj"])
def test_backup_live_v1(media_tmp, name):
    path = media_tmp / name
    legacy(path)
    with closing(sqlite3.connect(path, isolation_level=None)) as old:
        old.execute("PRAGMA foreign_keys=ON")
        if name.endswith("sqlite"):
            old.execute("INSERT INTO app_settings VALUES(6,2000,3000)")
            assert SettingsStore(path).load()[6].before_ms == 2000
            table = "app_settings"
        else:
            old.execute("INSERT INTO assets VALUES(1,'A',1,?,9000,100,80,1,0)",
                        ("e"*64,))
            old.execute("INSERT INTO clips VALUES(1,1,NULL,0,8000,0)")
            table = "clips"
            assert ProjectStore(str(media_tmp / "s")).open(str(path)).clip(1).end_ms == 8000
    backup, = media_tmp.glob(name + ".v1-*.bak")
    with closing(sqlite3.connect(backup)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM sqlite_schema WHERE type='table'").fetchone() == (6,)
    with closing(connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert list(media_tmp.glob(name + ".v1-*.bak")) == [backup]


def test_ten_saves_and_reversible_visibility(media_tmp):
    path = media_tmp / "片段.fproj"
    legacy(path)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("INSERT INTO assets VALUES(1,'A',1,?,9000,100,80,1,0)", ("e"*64,))
        db.execute("INSERT INTO clips VALUES(1,1,NULL,0,8000,0)")
    store = ProjectStore(str(media_tmp / "s"))
    p = add_freeze_frame(store.open(str(path)), 1, 4000, 500, 0)
    p = add_annotation(p, 1, "text", {"text": "传球"}, {}, 0, freeze_id=1)
    p = add_annotation(p, 1, "ellipse", {"x": 300}, {}, 1,
                       show_start_ms=4000, show_end_ms=6000)
    for i in range(10):
        end = 4000 if i % 2 == 0 else 8000
        expected = trim_clip(p, 1, 1, 0, end)
        store.save(str(path), expected)
        current = store.open(str(path))
        assert current == expected and current.annotations == p.annotations
        assert bool(effective_freezes(current, current.clip(1))) == bool(i % 2)
        assert bool(effective_playback_annotations(current, current.clip(1))) == bool(i % 2)
    with pytest.raises(ProjectError):
        store.save(str(path), replace(p, annotations=(
            replace(p.annotations[0], created_at_ms=2**64),)))
    assert store.open(str(path)) == p
    with closing(connect(path)) as db:
        for sql in ("UPDATE annotations SET show_start_ms=1 WHERE id=1",
                    "UPDATE annotations SET show_end_ms=NULL WHERE id=2",
                    "UPDATE annotations SET style_json='[]'",
                    "UPDATE freeze_frames SET duration_ms=550"):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql)
