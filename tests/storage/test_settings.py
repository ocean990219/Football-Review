"""全局覆盖只在用户库中生效，所有值在写事务前验证。"""

from contextlib import closing

import pytest

from app.core.events import EVENT_TYPES, mark
from app.core.models import AssetRecord, Project
from app.storage.database import ProjectError, connect
from app.storage.project import ProjectStore
from app.storage.settings import SettingsStore


def test_global_windows_restart_and_reset(media_tmp, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(media_tmp))
    settings = SettingsStore()
    path = media_tmp / "FootballReview" / "settings.sqlite"
    assert settings.path == path
    assert settings.load() == EVENT_TYPES and not path.exists()
    game = Project((AssetRecord(1, "A.mp4", 10, "a" * 64, 180000, 1, 1, True, 0),))
    old = mark(game, 1, 100000, 6, 1)
    settings.save({6: (0, 1), 0: (60, 60)})
    with closing(connect(path)) as db:
        assert db.execute("SELECT * FROM app_settings ORDER BY event_type").fetchall() == [
            (0, 60000, 60000), (6, 0, 1000),
        ]
        assert not db.execute("SELECT * FROM assets").fetchall()
    windows = SettingsStore().load()
    assert len(windows) == 10
    for i, snapshot in enumerate((old, game)):
        current = mark(snapshot, 1, 100000, 6, 2, windows=windows)
        file = str(media_tmp / f"比赛 {i}.fproj")
        ProjectStore().save_new(file, current)
        assert ProjectStore().open(file) == current
        assert current.clips[:-1] == snapshot.clips
        assert (current.clips[-1].start_ms, current.clips[-1].end_ms) == (100000, 101000)
        with closing(connect(file)) as db:
            assert not db.execute("SELECT * FROM app_settings").fetchall()
    settings.reset(6)
    assert settings.load()[6] == EVENT_TYPES[6]
    assert settings.load()[0].before_ms == 60000
    settings.reset()
    with closing(connect(path)) as db:
        assert not db.execute("SELECT * FROM app_settings").fetchall()
    assert SettingsStore().load() == EVENT_TYPES


@pytest.mark.parametrize("key,before,after", [
    (6, -1, 1), (6, 61, 1), (6, 0, 0), (6, 0, 61), (6, 1.0, 1),
    (6, False, 1), (6, 0, True), (6, 1, "5"), (10, 1, 2), (True, 1, 2),
])
def test_invalid_batch_never_written(media_tmp, key, before, after):
    settings = SettingsStore(media_tmp / "隔离 偏好.sqlite")
    settings.save({7: (3, 4)})
    previous = settings.load()
    with pytest.raises(ValueError):
        settings.save({7: (1, 1), key: (before, after)})
    assert settings.load() == previous


def test_preference_file_and_alias_excluded(media_tmp):
    path = media_tmp / "用户.fproj"
    store = ProjectStore(str(path))
    with pytest.raises(ProjectError):
        store.save_new(str(path.with_suffix(".FPROJ")), Project())
    SettingsStore(path).save({6: (3, 2)})
    alias = media_tmp / "别名.fproj"
    alias.hardlink_to(path)
    before = path.read_bytes()
    for name in (path, alias):
        with pytest.raises(ProjectError):
            store.open(str(name))
        with pytest.raises(ProjectError):
            store.save_new(str(name), Project())
    assert path.read_bytes() == before
