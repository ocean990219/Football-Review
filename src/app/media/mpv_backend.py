"""只在找到受信的 Windows DLL 后导入 python-mpv。"""

from importlib import import_module
import os
from pathlib import Path
import sys
from types import ModuleType

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from app.core.models import BackendInfo, MediaError
from app.core.ports import PlayerListener
from app.core.timebase import ms_to_seconds, seconds_to_ms
from .qt_backend import CalibratedBackend

DLL_NAMES = ("mpv-2.dll", "libmpv-2.dll")


def dll_directories() -> tuple[Path, ...]:
    """只搜索应用目录、解释器目录和 PATH 的绝对项，忽略隐含当前目录。"""
    app = Path(__file__).resolve().parents[1]
    executable = Path(sys.executable).parent
    directories = [app, app / "bin", executable, executable / "bin"]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        directory = Path(entry.strip('"'))
        if directory.is_absolute():
            directories.append(directory)
    return tuple(dict.fromkeys(directories))


def find_mpv_dlls(search_dirs: tuple[Path, ...] | None = None) -> tuple[Path, ...]:
    """按查找顺序列出候选文件。传空目录列表可独立验证无 DLL 场景。"""
    directories = dll_directories() if search_dirs is None else search_dirs
    return tuple(
        directory / name
        for directory in directories if directory.is_absolute()
        for name in DLL_NAMES if (directory / name).is_file()
    )


def _binding(dll: Path) -> ModuleType:
    # python-mpv 通过 ctypes.util.find_library 在 PATH 查找 DLL。
    # 仅在启动导入期间限定候选目录，并验证已缓存的绑定也指向该文件。
    previous = os.environ.get("PATH")
    try:
        os.environ["PATH"] = str(dll.parent)
        module = import_module("mpv")
    finally:
        if previous is None:
            del os.environ["PATH"]
        else:
            os.environ["PATH"] = previous
    if not dll.samefile(module.backend._name):
        raise MediaError("绑定实际加载的 DLL 与候选路径不符")
    return module


class _MpvWindow(QWidget):
    """mpv 直接绘制到子窗口。仅显式截图时才从原生输出取像素。"""

    def grab(self, rectangle: QRect = QRect(0, 0, -1, -1)) -> QPixmap:
        # QWidget.grab 无法重绘由外部 HWND 合成的画面。
        raw = self.player.command("screenshot-raw", "video")
        if raw["format"] != "bgr0":
            raise MediaError("无法读取 mpv 当前画面，请检查视频输出格式。")
        image = QImage(raw["data"], raw["w"], raw["h"], raw["stride"],
                       QImage.Format.Format_RGB32)
        area = image.rect()
        area.setSize(image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio))
        area.moveCenter(self.rect().center())
        result = QPixmap(self.size())
        result.fill(Qt.GlobalColor.black)
        with QPainter(result) as painter:
            painter.drawImage(area, image)
        return result.copy(rectangle) if rectangle.isValid() else result


class MpvBackend(CalibratedBackend):
    """每次换片重建 mpv 会话，事件线程只投递带加载序号的通知。"""

    def __init__(self, listener: PlayerListener, dll: Path) -> None:
        self._binding = _binding(dll)
        self._video = self._player = None
        super().__init__(listener, BackendInfo("libmpv", dll_path=str(dll)))

    def _create_native(self) -> None:
        self._video = _MpvWindow()
        self._video.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.widget.insertWidget(0, self._video)
        # 在 __init__ 前保存引用，确保设置选项或启动线程失败也可释放句柄。
        cls = self._binding.MPV
        self._player = cls.__new__(cls)
        self._video.player = self._player
        cls.__init__(
            self._player, wid=str(int(self._video.winId())), config=False,
            pause=True, keep_open=True, idle=True, osc=False, ytdl=False,
            input_default_bindings=False, input_vo_keyboard=False,
        )

    def _open(self, path: str, serial: int) -> None:
        player = self._player
        request = pending = self._native_request
        restarting = True

        # 将编号放在 mpv 自己的事件队列里，避免旧帧读到 UI 已更新的请求号。
        @player.message_handler("review-seek")
        def mark_request(number) -> None:
            nonlocal pending
            pending = int(number)

        @player.event_callback("seek")
        def seeking(event) -> None:
            nonlocal request, restarting
            request = pending
            restarting = True

        @player.event_callback("playback-restart")
        def restarted(event) -> None:
            nonlocal restarting
            restarting = False
            # 原生属性必须在主线程校验加载号后读取，避免与 terminate 并发。
            self._native.emit(serial, request, "frame", None)

        @player.event_callback("end-file")
        def ended(event) -> None:
            data = event.data
            if data.reason == data.ERROR:
                self._native.emit(serial, request, "error", f"libmpv 错误 {data.error}")
            elif data.reason == data.EOF:
                self._native.emit(serial, request, "ended", None)

        @player.property_observer("video-pts")
        def position(name, value) -> None:
            if not restarting and value is not None and value >= 0:
                self._native.emit(serial, request, "frame", seconds_to_ms(str(value)))

        @player.property_observer("eof-reached")
        def eof(name, value) -> None:
            if value:
                self._native.emit(serial, request, "ended", None)

        player.loadfile(str(Path(path).resolve(strict=True)))

    def _frame(self, value: int | None) -> None:
        if value is None:
            try:
                if not self._ready and (not self._player.seekable or not self._player.vid):
                    raise MediaError("视频流缺失或不可定位")
                pts = self._player.video_pts
                if pts is None or pts < 0:
                    return
                value = seconds_to_ms(str(pts))
            except Exception as exc:
                self._receive(self._load_id, self._request_id, "error", str(exc))
                return
        if not self._ready:
            self._origin_us = value * 1000
        self._display(value - self._origin_us // 1000)

    def set_muted(self, muted: bool) -> None:
        """仅控制本次播放会话的静音。"""
        self._player.mute = muted

    def _set_rate(self, num: int, den: int) -> None:
        self._player.speed = num / den

    def _set_playing(self, playing: bool) -> None:
        self._player.pause = not playing

    def _sync(self, position_ms: int) -> None:
        self._player.command("script-message", "review-seek", str(self._native_request))
        target = ms_to_seconds(self._origin_us // 1000 + position_ms)
        self._player.seek(target, "absolute", "exact")

    def _dispose_native(self) -> None:
        try:
            if self._player is not None and vars(self._player).get("handle"):
                self._player.terminate()
        finally:
            self._player = None
            if self._video is not None:
                self.widget.removeWidget(self._video)
                self._video.deleteLater()
                self._video = None
