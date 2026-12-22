"""由入口在 QApplication 就绪后选择播放实现。"""

import os
from pathlib import Path

from app.core.models import MediaError
from app.core.ports import PlayerListener
from .mpv_backend import MpvBackend, find_mpv_dlls
from .qt_backend import CalibratedBackend, QtBackend


def create_player(
    listener: PlayerListener, *, search_dirs: tuple[Path, ...] | None = None,
) -> CalibratedBackend:
    """优先实际初始化 libmpv。两套后端均不可用时抛出 MediaError。"""
    os.environ["QT_MEDIA_BACKEND"] = "ffmpeg"
    failures = []
    for path in find_mpv_dlls(search_dirs):
        try:
            return MpvBackend(listener, path)
        except Exception as exc:
            # 构造器负责释放已创建的原生句柄、输出部件及工作线程。
            failures.append(f"DLL {path} 初始化失败 ({type(exc).__name__}) {exc}")
    reason = "；".join(failures) or "未发现 DLL (libmpv-2.dll / mpv-2.dll)"
    try:
        return QtBackend(listener, reason)
    except Exception as exc:
        raise MediaError(
            f"{reason}。Qt FFmpeg 初始化失败，请检查 PySide6 和多媒体插件。{exc}"
        ) from exc
