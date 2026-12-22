"""SQLite 连接初始化及版本、结构检查。调用线程负责关闭返回的连接。"""

from pathlib import Path
import sqlite3
import sys

from .migrations import ProjectError, check_integrity, prepare


RESOURCE_ROOT = (Path(sys._MEIPASS) if hasattr(sys, "_MEIPASS")
                 else Path(__file__).resolve().parents[3])
SCHEMA = RESOURCE_ROOT / "docs" / "03_SCHEMA.sql"
SIDECARS = ("-wal", "-shm", "-journal")


def connect(
    path: Path | str, *, initialize: bool = False,
) -> sqlite3.Connection:
    """打开文件库，只有显式 initialize 才允许初始化空库。

    未知版本或结构、连接参数不符时抛 ProjectError。文件及 SQLite
    错误原样抛出，已开启的事务显式回滚，失败的连接不会泄漏。
    """
    mode = "rwc" if initialize else "rw"
    target = Path(path).resolve()
    # SQLite 在连接和恢复期间也可能写入辅助文件。任何项目数据读取前先防别名。
    for suffix in SIDECARS:
        sidecar = Path(str(target) + suffix)
        if sidecar.is_symlink() or (sidecar.exists() and sidecar.stat().st_nlink > 1):
            raise ProjectError("项目日志指向其他文件，请核对项目目录后重试")
    uri = target.as_uri() + "?mode=" + mode
    db = sqlite3.connect(uri, uri=True, isolation_level=None)
    try:
        db.execute("PRAGMA foreign_keys = ON")
        if db.execute("PRAGMA foreign_keys").fetchone() != (1,):
            raise ProjectError("无法启用外键，请检查 SQLite 运行环境")

        db.execute("PRAGMA synchronous = FULL")
        if db.execute("PRAGMA synchronous").fetchone() != (2,):
            raise ProjectError("无法开启 FULL 同步写入，请检查运行环境")
        prepare(db, target, SCHEMA.read_text(encoding='utf-8'), initialize=initialize)
        return db
    except BaseException:
        try:
            db.rollback()
        finally:
            db.close()
        raise
