"""在调用线程读写 .fproj 快照。每次操作各自持有并关闭 SQLite 连接。"""

from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import astuple, replace
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from app.core.models import (
    Annotation, AssetRecord, Clip, Event, EventPlayer, FreezeFrame, PlaylistItem, Project,
)
from .database import SIDECARS, ProjectError, connect
from .migrations import check_integrity
from .settings import default_path


@contextmanager
def _operation(action: str) -> Iterator[None]:
    try:
        yield
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError) as exc:
        raise ProjectError(
            f"{action}失败，请检查文件、写入权限和项目数据后重试。{exc}"
        ) from exc


def _assets(db: sqlite3.Connection) -> tuple[AssetRecord, ...]:
    return tuple(
        AssetRecord(*row[:7], bool(row[7]), row[8])
        for row in db.execute("SELECT * FROM assets ORDER BY id")
    )


def _read(db: sqlite3.Connection) -> Project:
    db.execute("BEGIN")
    try:
        check_integrity(db)
        project = Project(
            assets=_assets(db),
            events=tuple(
                Event(*row[:5], tuple(json.loads(row[5])), *row[6:])
                for row in db.execute("SELECT * FROM events ORDER BY id")
            ),
            event_players=tuple(
                EventPlayer(*row)
                for row in db.execute("SELECT * FROM event_players ORDER BY id")
            ),
            clips=tuple(
                Clip(*row) for row in db.execute("SELECT * FROM clips ORDER BY id")
            ),
            freeze_frames=tuple(
                FreezeFrame(*row[:4], bool(row[4]), row[5])
                for row in db.execute("SELECT * FROM freeze_frames ORDER BY id")
            ),
            annotations=tuple(
                Annotation(*row[:7], bool(row[7]), bool(row[8]),
                           json.loads(row[9]), json.loads(row[10]), row[11])
                for row in db.execute("SELECT * FROM annotations ORDER BY id")
            ),
            playlist_items=tuple(
                PlaylistItem(*row) for row in db.execute(
                    "SELECT * FROM playlist_items ORDER BY position"
                )
            ),
        )
        project.validate()
        return project
    finally:
        db.rollback()  # 结束只读快照


def _append_assets(db: sqlite3.Connection, project: Project) -> None:
    # 仅路径允许变化。重连后到保存前文件仍可能被替换。
    existing = {record.sha256: record for record in _assets(db)}
    added = []
    for record in project.assets:
        previous = existing.pop(record.sha256, None)
        if previous is None:
            added.append(record)
        elif replace(previous, path=record.path) != record:
            raise ProjectError("已有原片身份发生变化，请重新打开项目核对")
        elif previous.path != record.path:
            with Path(record.path).open("rb") as source:
                if (os.fstat(source.fileno()).st_size != record.size_bytes
                        or hashlib.file_digest(source, "sha256").hexdigest() != record.sha256):
                    raise ProjectError("重连的原片已变化，请重新核对素材")
            db.execute("UPDATE assets SET path=? WHERE id=?", (record.path, record.asset_id))
    if existing:
        raise ProjectError("项目缺少已保存的原片记录，请重新打开项目核对")
    db.executemany(
        "INSERT INTO assets VALUES (?,?,?,?,?,?,?,?,?)", map(astuple, added),
    )


def _sync_events(db: sqlite3.Connection, events: tuple[Event, ...]) -> None:
    retained = {event.event_id for event in events}
    removed = [
        row for row in db.execute("SELECT id FROM events") if row[0] not in retained
    ]
    db.executemany("DELETE FROM events WHERE id=?", removed)
    # 删除末条事件再打标可能复用编号，须一并写入新素材、时刻和创建时间。
    db.executemany(
        """INSERT INTO events
           (id, asset_id, at_ms, event_type, team, tags_json, note, created_at_ms)
           VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET
               asset_id=excluded.asset_id, at_ms=excluded.at_ms,
               event_type=excluded.event_type, team=excluded.team,
               tags_json=excluded.tags_json, note=excluded.note,
               created_at_ms=excluded.created_at_ms""",
        ((e.event_id, e.asset_id, e.at_ms, e.event_type, e.team,
          json.dumps(e.tags, ensure_ascii=False), e.note, e.created_at_ms)
         for e in events),
    )


def _write(db: sqlite3.Connection, project: Project) -> None:
    db.execute("BEGIN IMMEDIATE")
    try:
        _append_assets(db, project)
        # 先撤销旧次序和关联，避免交换位置或号码时暂时违反唯一约束。
        db.execute("DELETE FROM annotations")
        db.execute("DELETE FROM freeze_frames")
        db.execute("DELETE FROM playlist_items")
        db.execute("DELETE FROM clips")
        db.execute("DELETE FROM event_players")
        _sync_events(db, project.events)
        db.executemany(
            "INSERT INTO event_players VALUES (?,?,?,?)",
            map(astuple, project.event_players),
        )
        db.executemany(
            "INSERT INTO clips VALUES (?,?,?,?,?,?)", map(astuple, project.clips),
        )
        db.executemany(
            "INSERT INTO playlist_items(position, clip_id) VALUES (?,?)",
            ((i, item.clip_id) for i, item in enumerate(project.playlist_items)),
        )
        db.executemany(
            "INSERT INTO freeze_frames VALUES (?,?,?,?,?,?)",
            map(astuple, project.freeze_frames),
        )
        db.executemany(
            "INSERT INTO annotations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ((a.annotation_id, a.clip_id, a.freeze_id, a.show_start_ms, a.show_end_ms,
              a.shape_type, a.z_index, a.visible, a.locked,
              json.dumps(a.geometry, ensure_ascii=False, allow_nan=False),
              json.dumps(a.style, ensure_ascii=False, allow_nan=False), a.created_at_ms)
             for a in project.annotations),
        )
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _protect(path: Path, other: Path) -> None:
    other = other.resolve()
    if (path == other or any(Path(str(path) + s) == other for s in SIDECARS)
            or (path.exists() and other.exists() and path.samefile(other))):
        raise ProjectError(f"禁止覆盖原片或偏好库 {other}，请另选项目路径")


def _check_new(path: Path) -> None:
    # 即使主文件已移走也不接管其他库遗留的日志。
    for suffix in ("", *SIDECARS):
        if os.path.lexists(str(path) + suffix):
            raise ProjectError("目标已有文件或数据库日志，请选择新的项目路径")


def _publish(path: Path, project: Project) -> os.stat_result:
    _check_new(path)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".football-", suffix=".fproj", delete=False,
    ) as out:
        temp = Path(out.name)
        identity = os.fstat(out.fileno())
    try:
        with closing(connect(temp, initialize=True)) as db:
            _write(db, project)
            check_integrity(db)
            if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() != (0, 0, 0):
                raise ProjectError("项目检查点未完成，请关闭占用程序后重试")
        if not os.path.samestat(temp.lstat(), identity):
            raise ProjectError("临时项目已变化，请重试")
        _check_new(path)
        if os.name == "nt":
            temp.rename(path)  # Windows 同卷重命名，遇到新出现的目标即失败。
        else:
            os.link(temp, path)
        return identity
    finally:
        if temp.exists() and os.path.samestat(temp.lstat(), identity):
            temp.unlink()


class ProjectStore:
    """只允许原地更新本实例成功打开或发布过的文件。"""

    def __init__(self, settings_path: str | None = None) -> None:
        self._settings = Path(settings_path or default_path()).absolute()
        self._opened: dict[Path, os.stat_result] = {}

    def _target(self, path: str) -> Path:
        target = Path(path)
        if (target.suffix.lower() != ".fproj" or target.is_symlink()
                or (os.name == "nt" and ":" in target.name)):
            raise ProjectError("请使用普通 .fproj 项目文件")
        target = target.resolve()
        for suffix in ("", *SIDECARS):
            _protect(target, Path(str(self._settings) + suffix))
        return target

    def _write_target(self, path: str, project: Project) -> Path:
        target = self._target(path)
        project.validate()
        for asset in project.assets:
            _protect(target, Path(asset.path))
        return target

    def open(self, path: str) -> Project:
        """返回已校验的项目，文件缺失、版本或数据异常时抛 ProjectError。"""
        with _operation("打开项目"):
            target = self._target(path)
            identity = target.stat()
            with closing(connect(target)) as db:
                project = _read(db)
            for asset in project.assets:
                _protect(target, Path(asset.path))
            if not os.path.samestat(target.stat(), identity):
                raise ProjectError("项目文件已变化，请重新打开")
            self._opened[target] = identity
            return project

    def save_new(self, path: str, project: Project) -> None:
        """首次保存并原子发布，路径冲突或写入失败抛 ProjectError。"""
        with _operation("新建项目"):
            target = self._write_target(path, project)
            self._opened[target] = _publish(target, project)

    def save(self, path: str, project: Project) -> None:
        """更新已打开的项目，文件身份变化或事务失败抛 ProjectError。"""
        with _operation("保存项目"):
            target = self._write_target(path, project)
            identity = self._opened.get(target)
            if identity is None or not os.path.samestat(target.stat(), identity):
                raise ProjectError("项目文件未打开或已被替换，请重新打开")
            with closing(connect(target)) as db:
                _write(db, project)
