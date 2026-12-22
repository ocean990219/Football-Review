"""保护独立于入选清单的全部项目文件，管理本次成片的生命周期。"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import stat
import tempfile

from app.core.models import ExportCancelled, ExportOptions, MediaError


Identity = tuple[int, ...]


def identity(path: Path) -> Identity:
    """取得文件身份和变更标记，文件不可访问时抛 OSError。"""
    status = path.stat()
    return (status.st_dev, status.st_ino, status.st_size,
            status.st_mtime_ns, status.st_ctime_ns, status.st_nlink)


def _target_path(name: str) -> Path:
    requested = Path(name)
    reserved = getattr(os.path, "isreserved", lambda _: False)
    if os.name == "nt" and (":" in requested.name or reserved(requested.name)):
        raise MediaError("不支持备用数据流或保留名称，请更换成片文件名")
    return requested.parent.resolve(strict=True) / requested.name


def _protected(paths: tuple[str, ...]) -> Iterator[Path]:
    for item in dict.fromkeys(paths):
        path = Path(item).resolve()
        yield path
        if path.suffix.lower() in {".fproj", ".sqlite"}:
            for suffix in ("-wal", "-shm", "-journal"):
                yield Path(str(path) + suffix).resolve()


def _inspect(target: Path, protected: tuple[str, ...]) -> Identity | None:
    try:
        entry = target.lstat()
    except FileNotFoundError:
        entry = None
    if entry and (not stat.S_ISREG(entry.st_mode) or
                  getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise MediaError("请选择普通 MP4 文件，不能写入符号链接或其他特殊文件")
    for other in _protected(protected):
        if str(target).casefold() == str(other).casefold():
            raise MediaError(f"禁止覆盖原片或项目数据 {other}，请另选路径")
        if entry:
            try:
                same = target.samefile(other)
            except FileNotFoundError:
                continue  # 原片可能失联，数据库辅助文件也可能不存在。
            if same:
                raise MediaError(f"禁止覆盖原片或项目数据 {other}，请另选路径")
    if target.suffix.lower() != ".mp4":
        raise MediaError("请选择普通 MP4 文件")
    return identity(target) if entry else None


def inspect_target(options: ExportOptions) -> Identity | None:
    """覆盖确认前检查路径。拒绝受保护文件，检查失败抛 MediaError。"""
    try:
        return _inspect(_target_path(options.target), options.protected_paths)
    except (OSError, ValueError) as exc:
        raise MediaError(f"检查导出位置失败，请核对路径和目录权限。{exc}") from exc


@dataclass(frozen=True)
class Publication:
    options: ExportOptions
    target: Path
    original: Identity | None

    @classmethod
    def prepare(cls, options: ExportOptions, duration_ms: int) -> "Publication":
        """锁定本次确认信息、预检空间。冲突抛 MediaError，文件错误抛 OSError。"""
        target = _target_path(options.target)
        original = _inspect(target, options.protected_paths)
        if original is not None and not options.overwrite:
            raise MediaError("目标已存在，请先确认替换普通文件或另选路径")
        if (options.confirmed_identity is not None
                and original != options.confirmed_identity):
            raise MediaError("目标文件在确认期间已变化，请重新选择并确认")
        # 视频 12 Mbit/s 峰值，另为音频、封装及快速起播留余量。
        if shutil.disk_usage(target.parent).free < duration_ms * 1600 + 4 * 1024**2:
            raise MediaError("预计磁盘空间不足，请清理空间或更换输出目录")
        return cls(options, target, original)

    @contextmanager
    def encoding(self, cancelled: Callable[[], bool]) -> Iterator[Path]:
        """仅在调用方完成编码和验片后发布，退出时只清理本任务的文件。"""
        temp = tempfile.NamedTemporaryFile(
            prefix=".football-", suffix=".mp4", dir=self.target.parent, delete=False,
        )
        path = Path(temp.name)
        initial = os.fstat(temp.fileno())
        try:
            with temp:
                yield path
                if not os.path.samestat(path.lstat(), initial):
                    raise MediaError("临时文件已变化，请重新导出")
                verified = identity(path)
            self._commit(path, verified, cancelled)
        finally:
            if path.exists() and os.path.samestat(path.lstat(), initial):
                path.unlink(missing_ok=True)

    def _commit(
        self, path: Path, verified: Identity, cancelled: Callable[[], bool],
    ) -> None:
        """关闭编码句柄后复查并原子发布。冲突或取消抛 MediaError，系统错误抛 OSError。"""
        if (_target_path(self.options.target) != self.target
                or _inspect(self.target, self.options.protected_paths) != self.original):
            raise MediaError("目标文件已变化，请重新选择并确认")
        if identity(path) != verified:
            raise MediaError("验片后临时文件已变化，请重试")
        if cancelled():
            raise ExportCancelled("已取消导出")
        if self.original is not None:
            os.replace(path, self.target)
        elif os.name == "nt":
            path.rename(self.target)
        else:
            os.link(path, self.target)
