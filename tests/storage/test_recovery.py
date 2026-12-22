"""真实写锁、进程中断及未来版本升级演练。"""

from contextlib import closing
from dataclasses import replace
import sqlite3
import subprocess
import sys

import pytest

from app.core.models import AssetRecord, Clip, Project
from app.storage.database import ProjectError, connect
from app.storage.migrations import migrate
from app.storage.project import ProjectStore


@pytest.fixture
def saved(media_tmp):
    path = media_tmp / "上次成功.fproj"
    store = ProjectStore(str(media_tmp / "prefs.sqlite"))
    snapshot = Project(
        (AssetRecord(1, "A.mp4", 42, "e" * 64, 9000, 20, 10, True, 1),),
        clips=(Clip(1, 1, None, 1000, 3000, 2),),
    )
    store.save_new(str(path), snapshot)
    return path, store, snapshot


def _intact(saved):
    path, store, snapshot = saved
    assert store.open(str(path)) == snapshot
    with closing(connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert db.execute("PRAGMA user_version").fetchone() == (1,)


def test_abrupt_exit_and_locked_writer(saved):
    path, store, snapshot = saved
    result = subprocess.run([sys.executable, "-c", """
from app.storage.database import connect
import os, sys
db = connect(sys.argv[1])
db.execute('PRAGMA cache_size=1')
db.execute('BEGIN IMMEDIATE')
db.execute('DELETE FROM clips')
db.execute('DELETE FROM assets')
db.execute('CREATE TABLE unfinished AS SELECT zeroblob(100000)')
os._exit(23)
""", str(path)], timeout=20)
    assert result.returncode == 23
    _intact(saved)
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            with pytest.raises(ProjectError, match="locked"):
                store.save(str(path), replace(snapshot, clips=()))
        finally:
            db.rollback()
    _intact(saved)


@pytest.mark.parametrize("failure", ["ddl", "foreign_key", "missing"])
def test_migration_failure_rolls_back_every_step(saved, failure):
    path, _, _ = saved

    def second(db):
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
        if failure == "ddl":
            db.execute("DROP TABLE missing")
        db.execute("PRAGMA defer_foreign_keys=ON")
        db.execute("INSERT INTO playlist_items VALUES (0, 999)")

    steps = {1: lambda db: db.execute("DELETE FROM clips"), 2: second}
    if failure == "missing":
        del steps[2]
    with closing(connect(path)) as db:
        with pytest.raises((ProjectError, sqlite3.Error)):
            migrate(db, path, 3, steps)
        assert not db.in_transaction
    _intact(saved)


def test_online_backup_includes_wal_and_steps_are_atomic(saved):
    path, store, snapshot = saved
    with closing(connect(path)) as db:
        db.execute("INSERT INTO clips VALUES (2,1,NULL,0,500,3)")
        backup = migrate(db, path, 3, {
            1: lambda conn: conn.execute("CREATE TABLE future (id INTEGER)"),
            2: lambda conn: conn.execute("INSERT INTO future VALUES (42)"),
        })
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        assert db.execute("SELECT * FROM future").fetchall() == [(42,)]
    with closing(connect(backup)) as db:
        assert db.execute("SELECT count(*) FROM clips").fetchone() == (2,)
    before = path.read_bytes()
    with pytest.raises(ProjectError):
        store.save(str(path), snapshot)
    assert path.read_bytes() == before
