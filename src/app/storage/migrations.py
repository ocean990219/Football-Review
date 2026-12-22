"""按已知版本升级文件库。V0.1 尚无已发布的更早版本。"""

from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile


CURRENT_VERSION = 1
Migration = Callable[[sqlite3.Connection], object]
STEPS: dict[int, Migration] = {}


class ProjectError(RuntimeError):
    """项目文件或快照不符合约定，操作未完成。"""


def _definitions(script: str) -> set[str]:
    # 只读取建表、触发器和索引定义作比较。触发器体内也有分号。
    definitions = set()
    statement = ""
    for line in script.splitlines():
        if not line.strip() or line.lstrip().startswith("--"):
            continue
        statement += line + "\n"
        if sqlite3.complete_statement(statement):
            sql = statement.strip().removesuffix(";")
            if sql.startswith("CREATE "):
                definitions.add(" ".join(sql.split()))
            statement = ""
    return definitions


def check_integrity(db: sqlite3.Connection) -> None:
    """数据损坏或外键失配时抛出 ProjectError 或 sqlite3.Error。"""
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ProjectError("项目完整性检查失败，请使用完好的项目文件")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ProjectError("项目存在无效关联，请使用完好的项目文件")


def _check_schema(db: sqlite3.Connection, script: str) -> None:
    objects = db.execute(
        "SELECT sql FROM sqlite_schema "
        "WHERE sql IS NOT NULL AND name NOT GLOB 'sqlite_*'"
    )
    if {" ".join(sql.split()) for sql, in objects} != _definitions(script):
        raise ProjectError("项目结构未知，请选用兼容的项目文件")


def _backup(path: Path, version: int) -> Path:
    # 主连接已持有写锁，另一个只读连接备份含 WAL 的最新已提交视图。
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=f"{path.name}.v{version}-", suffix=".bak", delete=False,
    ) as file:
        backup = Path(file.name)
    try:
        with (closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as reader,
              closing(sqlite3.connect(backup)) as dest):
            for connection in (reader, dest):
                connection.execute("PRAGMA foreign_keys=ON")
                if connection.execute("PRAGMA foreign_keys").fetchone() != (1,):
                    raise ProjectError("备份无法启用外键")
            if reader.execute("PRAGMA journal_mode").fetchone() != ("wal",):
                raise ProjectError("备份源未使用 WAL")
            dest.execute("PRAGMA synchronous=FULL")
            reader.backup(dest)
            if dest.execute("PRAGMA journal_mode").fetchone() != ("wal",):
                raise ProjectError("备份未使用 WAL")
            check_integrity(dest)
        return backup
    except BaseException:
        backup.unlink(missing_ok=True)
        raise


def migrate(
    db: sqlite3.Connection, path: Path, target: int, steps: Mapping[int, Migration],
    *, validate: Callable[[sqlite3.Connection], None] | None = None,
) -> Path:
    """升级已核验的连接，返回备份路径。步骤仅执行单句 SQL，不自行提交。

    缺少升级步骤、版本变化或校验失败抛 ProjectError，SQLite/文件错误原样上抛。
    """
    version, = db.execute("PRAGMA user_version").fetchone()
    if (type(target) is not int or not 1 <= version < target <= 2**31 - 1
            or any(n not in steps for n in range(version, target))):
        raise ProjectError("没有可用的逐级迁移路径，请使用兼容的版本")
    path = path.resolve(strict=True)
    if not path.samefile(db.execute("PRAGMA database_list").fetchone()[2]):
        raise ProjectError("迁移项目路径已变化，请重新打开")
    db.execute("BEGIN IMMEDIATE")
    try:
        if db.execute("PRAGMA user_version").fetchone() != (version,):
            raise ProjectError("项目版本已变化，请重新打开")
        backup = _backup(path, version)
        for current in range(version, target):
            steps[current](db)
            check_integrity(db)
            if current + 1 == target and validate:
                validate(db)
            # PRAGMA 不接受占位符，版本严格来自上述整数范围。
            db.execute(f"PRAGMA user_version={current + 1}")
        db.commit()
        return backup
    except BaseException:
        db.rollback()
        raise


def prepare(
    db: sqlite3.Connection, path: Path, script: str, *, initialize: bool,
) -> None:
    """只初始化版本 0 的空库。拒绝未知结构、高版本或缺少迁移契约的旧库。"""
    version, = db.execute("PRAGMA user_version").fetchone()
    if version == 0 and initialize and not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'"
    ).fetchone():
        db.executescript(script)
        version, = db.execute("PRAGMA user_version").fetchone()
    if not 1 <= version <= CURRENT_VERSION:
        raise ProjectError(f"不支持项目版本 {version}，请选用兼容的文件")
    if db.execute("PRAGMA journal_mode").fetchone() != ("wal",):
        raise ProjectError("项目未使用 WAL，请检查数据库格式")
    if version < CURRENT_VERSION:
        # 未来的每个起始版本须同时注册结构校验器和升级步骤。
        if version not in LEGACY_CHECKS:
            raise ProjectError("旧项目结构未知，无法迁移")
        LEGACY_CHECKS[version](db)
        migrate(db, path, CURRENT_VERSION, STEPS,
                validate=lambda conn: _check_schema(conn, script))
    else:
        _check_schema(db, script)


LEGACY_CHECKS: dict[int, Callable[[sqlite3.Connection], None]] = {}
