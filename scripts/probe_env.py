"""M1 本机自检。实际初始化播放器并运行短时编码，不生成文件。"""

from importlib.metadata import PackageNotFoundError, version
import os
import platform
import shutil
import sys

from app.core.models import MediaError
from app.media.probe import run_tool


def _tool_version(name: str) -> None:
    path = shutil.which(name)
    if not path:
        raise MediaError(f"找不到 {name}，请检查 PATH。")
    result = run_tool([path, "-version"], f"读取 {name} 版本")
    print(f"{result.decode('utf-8', 'replace').splitlines()[0]}\n  {path}")


def _codecs() -> None:
    # 实际启动三个组件，检查运行时初始化，空输出不占用磁盘。
    run_tool([
        "ffmpeg", "-v", "error", "-nostdin",
        "-f", "lavfi", "-i", "color=s=160x90:r=30:d=0.1",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=0.1",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        "-f", "null", "-",
    ], "验证 libx264、aac 和 anullsrc")
    print("FFmpeg 实测通过  libx264 / aac 48 kHz 双声道 / anullsrc")


def _player() -> None:
    os.environ["QT_MEDIA_BACKEND"] = "ffmpeg"
    import PySide6
    from PySide6 import QtMultimedia
    from PySide6.QtCore import qVersion
    from PySide6.QtWidgets import QApplication

    from app.media.mpv_backend import dll_directories, find_mpv_dlls
    from app.media.player_factory import create_player

    print(f"PySide6 {PySide6.__version__} / Qt {qVersion()}")
    print(f"QtMultimedia  {QtMultimedia.__file__}")
    print(f"QT_MEDIA_BACKEND={os.environ['QT_MEDIA_BACKEND']}")
    try:
        print(f"python-mpv {version('python-mpv')}")
    except PackageNotFoundError:
        print("python-mpv 未安装，将检查自动降级")
    print("libmpv-2.dll / mpv-2.dll 探测目录（按顺序）")
    for directory in dll_directories():
        print(f"  {directory}")
    found = find_mpv_dlls()
    if found:
        for path in found:
            print(f"发现 DLL  {path}")
    else:
        print("未发现 DLL，libmpv 播放未验证")

    app = QApplication([])
    player = create_player(print)
    try:
        print(f"实际选中后端  {player.info.name}")
        if player.info.dll_path:
            print(f"已加载 DLL  {player.info.dll_path}")
        if player.info.reason:
            print(f"降级原因  {player.info.reason}")
    finally:
        player.close()
        app.processEvents()


def main() -> int:
    """必需组件缺失或初始化失败时返回 1，正常降级返回 0。"""
    print(f"Python {platform.python_version()} ({platform.machine()})")
    print(f"  {sys.executable}")
    failed = sys.version_info < (3, 11)
    if failed:
        print("请改用 Python 3.11 或更新版本。")
    for name in ("ffmpeg", "ffprobe"):
        try:
            _tool_version(name)
            if name == "ffmpeg":
                _codecs()
        except MediaError as error:
            print(error, file=sys.stderr)
            failed = True
    try:
        _player()
    except (ImportError, OSError, RuntimeError) as error:
        print(f"播放探测失败，请检查依赖和 Qt 插件。{error}", file=sys.stderr)
        failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
