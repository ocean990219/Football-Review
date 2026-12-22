"""本机时间窗覆盖。读取不存在的偏好文件时直接使用冻结默认值。"""

from collections.abc import Mapping
from contextlib import closing
import os
from pathlib import Path
import sqlite3

from app.core.events import EVENT_TYPES, EventType, event_window
from .database import ProjectError, connect


def default_path() -> Path:
    """返回 Windows 当前用户的偏好库路径。"""
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    return local / "FootballReview" / "settings.sqlite"


class SettingsStore:
    """按类别增量保存，默认值不占行。每次操作在调用线程内独立连接。"""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path or default_path()).absolute()

    def _open(self, initialize: bool) -> sqlite3.Connection:
        if self.path.is_symlink() or (self.path.exists() and self.path.stat().st_nlink > 1):
            raise ProjectError("偏好库存在文件别名，请检查偏好路径")
        return connect(self.path, initialize=initialize)

    def load(self) -> dict[int, EventType]:
        """返回十类有效时间窗。读库失败抛 ProjectError。"""
        windows = dict(EVENT_TYPES)
        try:
            if self.path.exists():
                with closing(self._open(False)) as db:
                    for key, before, after in db.execute(
                        "SELECT event_type,before_ms,after_ms FROM app_settings"
                    ):
                        windows[key] = event_window(key, before // 1000, after // 1000)
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise ProjectError(f"读取时间窗失败，请检查偏好库。{exc}") from exc
        return windows

    def save(self, changes: Mapping[int, tuple[int, int]]) -> None:
        """前后整秒非法时抛 ValueError。写库失败回滚并抛 ProjectError。"""
        values = {k: event_window(k, *pair) for k, pair in changes.items()}
        rows = [(k, v.before_ms, v.after_ms) for k, v in values.items()
                if v != EVENT_TYPES[k]]
        try:
            if not rows and not self.path.exists():
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(self._open(True)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.executemany("DELETE FROM app_settings WHERE event_type=?",
                               ((k,) for k in values))
                db.executemany("INSERT INTO app_settings VALUES (?,?,?)", rows)
        except (OSError, sqlite3.Error) as exc:
            raise ProjectError(f"保存时间窗失败，请检查偏好库权限和占用。{exc}") from exc

    def reset(self, key: int | None = None) -> None:
        """删除单类或全部覆盖。未知类别抛 ValueError，存储失败抛 ProjectError。"""
        if key is not None and (type(key) is not int or key not in EVENT_TYPES):
            raise ValueError("未知事件类别")
        self.save({k: (v.before_ms // 1000, v.after_ms // 1000)
                   for k, v in EVENT_TYPES.items() if key is None or key == k})
