"""Qt 视频输出与两种播放器共用的异步帧校准。"""

from concurrent.futures import Future, ThreadPoolExecutor
import os

from PySide6.QtCore import QObject, QRect, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QStackedWidget, QWidget

from app.core.geometry import compute_content_rect
from app.core.models import Asset, BackendInfo, EventKind, MediaError, PlayerEvent
from app.core.ports import PlayerListener
from .frames import FFmpegFrameStepper


class _Surface(QWidget):
    """只保留已确认的显示帧。原生解码器清空缓冲时仍绘制上一幅画面。"""

    def __init__(self) -> None:
        super().__init__()
        from PySide6.QtMultimedia import QVideoFrame, QVideoSink

        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._sink = QVideoSink(self)
        self._options = QVideoFrame.PaintOptions()
        self._options.aspectRatioMode = Qt.AspectRatioMode.IgnoreAspectRatio
        self.info = None

    def videoSink(self):
        return self._sink

    def present(self, frame) -> None:
        self._sink.setVideoFrame(frame)
        self.update()

    def still(self, image: QImage, start_us: int) -> None:
        from PySide6.QtMultimedia import QVideoFrame

        frame = QVideoFrame(image)
        frame.setStartTime(start_us)
        self.present(frame)

    def paintEvent(self, event) -> None:
        with QPainter(self) as painter:
            frame = self._sink.videoFrame()
            painter.fillRect(self.rect(), Qt.GlobalColor.black)
            info = self.info
            if frame.isValid() and info and min(self.width(), self.height()) >= 2:
                r = compute_content_rect(info.width, info.height, self.width(), self.height(),
                                         info.sar_num, info.sar_den, info.rotation)
                frame.paint(painter, QRect(r.x, r.y, r.width, r.height), self._options)


def _decode(asset: Asset, target_ms: int, direction: int) -> tuple[int, QImage]:
    position_ms, data = FFmpegFrameStepper().locate_bmp(asset, target_ms, direction)
    image = QImage.fromData(data, "BMP")
    if image.isNull():
        raise MediaError("无法读取静帧，请检查 FFmpeg 解码器。")
    return position_ms, image


class CalibratedBackend(QObject):
    """统一播放状态机。调用约定见 PlayerBackend，widget 可嵌入验证窗口。

    每次换片创建独立的原生会话。原生回调捕获加载号，定位结果另核对
    请求号。仅确认后的帧才能改写 position_ms，旧任务不触碰新输出。
    """

    _decoded = Signal(int, int, object)
    _native = Signal(int, int, str, object)

    def __init__(self, listener: PlayerListener, info: BackendInfo) -> None:
        super().__init__()
        self.info = info
        self.widget = QStackedWidget()
        self._listener = listener
        self._asset: Asset | None = None
        self._load_id = self._request_id = self._position_ms = 0
        self._native_request = self._origin_us = 0
        self._closed = self._ready = self._playing = self._seeking = False
        self._failed = False
        self._rate = (1, 1)
        self._queue = ThreadPoolExecutor(max_workers=1, thread_name_prefix="frame")
        self._future: Future | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._seek_native)
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(self._submit)
        self._decoded.connect(self._present, Qt.ConnectionType.QueuedConnection)
        self._native.connect(self._receive, Qt.ConnectionType.QueuedConnection)
        self._surface = _Surface()
        self.widget.addWidget(self._surface)
        try:
            self._create_native()
        except Exception:
            self.close()
            raise

    def _create_native(self) -> None:
        raise NotImplementedError

    def _dispose_native(self) -> None:
        raise NotImplementedError

    def _open(self, path: str, serial: int) -> None:
        raise NotImplementedError

    def _set_playing(self, playing: bool) -> None:
        raise NotImplementedError

    def _set_rate(self, num: int, den: int) -> None:
        raise NotImplementedError

    def _sync(self, position_ms: int) -> None:
        raise NotImplementedError

    def _frame(self, value: object) -> None:
        raise NotImplementedError

    def _notify(self, kind: EventKind, detail: str = "") -> None:
        asset = self._asset
        if not self._closed and asset is not None:
            self._listener(PlayerEvent(
                self._load_id, asset.asset_id, self._request_id, kind,
                self._position_ms, asset.info.duration_ms, detail,
            ))

    def _check_ready(self) -> None:
        if self._closed or not self._ready:
            raise MediaError("播放器尚未就绪，请先加载视频并等待首帧。")

    def _invalidate(self) -> None:
        self._timer.stop()
        self._timeout.stop()
        if self._future is not None:
            self._future.cancel()
            self._future = None
        self._seeking = False

    def load(self, asset: Asset) -> int:
        """异步换片，返回加载号。关闭后拒绝重用。"""
        if self._closed:
            raise MediaError("播放器已关闭，请重新创建播放会话。")
        self._load_id += 1
        self._invalidate()
        self._failed = False
        self._ready = self._playing = False
        self._position_ms = 0
        previous, self._asset = self._asset, asset
        self._native_request = self._request_id
        self._origin_us = 0
        self._surface.info = asset.info
        self._surface.still(QImage(), 0)
        self._notify("loading")
        try:
            if previous is not None:
                self._dispose_native()
                self._create_native()
            self.widget.setCurrentIndex(0)
            self._open(asset.path, self._load_id)
        except Exception as exc:
            self._native.emit(self._load_id, self._request_id, "error", str(exc))
        return self._load_id

    @Slot(int, int, str, object)
    def _receive(self, serial: int, request: int, kind: str, value: object) -> None:
        if (self._closed or self._failed or serial != self._load_id or self._asset is None
                or request != self._request_id):
            return
        if kind == "error":
            self._failed = True
            self._invalidate()
            self._ready = self._playing = False
            self._notify("error", f"播放失败，请检查视频或重新加载。{value}")
        elif kind == "frame":
            self._frame(value)
        elif kind == "ended" and self._playing and not self._seeking:
            self._playing = False
            self._position_ms = self._asset.info.duration_ms
            self._notify("ended")

    def _display(self, position_ms: int, frame=None, end_ms: int = -1) -> None:
        if not 0 <= position_ms < self._asset.info.duration_ms:
            return
        if self._seeking:
            # 只允许正在等待原生出帧的请求完成。逐帧和超时校准另走 _present。
            if not self._timeout.isActive():
                return
            info = self._asset.info
            if end_ms > position_ms:
                if not position_ms <= self._target_ms < end_ms:
                    return
            elif (abs(position_ms - self._target_ms) * info.fps_num
                  > 1000 * info.fps_den):
                return
        elif self._ready and (not self._playing or position_ms < self._position_ms):
            return
        if frame is not None:
            self._surface.present(frame)
        self._position_ms = position_ms
        if not self._ready:
            self._set_rate(*self._rate)
            self._ready = True
            self._notify("ready")
        elif self._seeking:
            self.widget.setCurrentIndex(0)
            self._complete()
        else:
            self._notify("position")

    def play(self) -> None:
        self._check_ready()
        if self._playing:
            return
        self._playing = True
        if self._seeking:
            return
        if self._position_ms == self._asset.info.duration_ms:
            self.seek_ms(0)
            return
        self.widget.setCurrentIndex(0)
        self._set_playing(True)
        self._notify("playing")

    def pause(self) -> None:
        self._check_ready()
        self._playing = False
        self._set_playing(False)
        self._notify("paused")

    def set_rate(self, num: int, den: int) -> None:
        if type(num) is not int or type(den) is not int or min(num, den) <= 0:
            raise ValueError("倍速必须是正有理数")
        self._check_ready()
        self._set_rate(num, den)
        self._rate = num, den

    def position_ms(self) -> int:
        return self._position_ms

    def seek_ms(self, target_ms: int) -> int:
        if type(target_ms) is not int:
            raise ValueError("跳转位置必须是整数毫秒")
        self._check_ready()
        return self._schedule(target_ms)

    def step_frame(self, direction: int) -> int:
        if type(direction) is not int or direction not in (-1, 1):
            raise ValueError("逐帧方向必须是 ±1")
        self.pause()
        if direction == -1 and self._position_ms >= self._asset.info.duration_ms:
            return self._schedule(self._asset.info.duration_ms - 1, 0)
        return self._schedule(self._position_ms, direction)

    def _schedule(self, target_ms: int, direction: int | None = None) -> int:
        self._invalidate()
        self._request_id += 1
        self._seeking = True
        self._target_ms = max(0, min(target_ms, self._asset.info.duration_ms - 1))
        if direction is None:
            # 同一轮事件循环内的连续请求只下发最后一个，无固定等待。
            self._timer.start(0)
        else:
            self._submit(direction)
        self._notify("seeking")
        return self._request_id

    def _seek_native(self) -> None:
        self._native_request = self._request_id
        try:
            self._set_playing(False)
            self._timeout.start(2000)
            self._sync(self._target_ms)
        except Exception as exc:
            self._receive(self._load_id, self._request_id, "error", f"定位失败。{exc}")

    def _submit(self, direction: int = 0) -> None:
        serial, request = self._load_id, self._request_id
        self._future = self._queue.submit(
            _decode, self._asset, self._target_ms, direction
        )
        self._future.add_done_callback(
            lambda job: self._decoded.emit(serial, request, job)
        )

    @Slot(int, int, object)
    def _present(self, serial: int, request: int, job: Future) -> None:
        if (self._closed or not self._seeking or serial != self._load_id
                or request != self._request_id or job is not self._future):
            return
        self._future = None
        try:
            position_ms, image = job.result()
            self._native_request = request
            self._sync(position_ms)
        except Exception as exc:
            self._receive(serial, request, "error", f"定位失败。{exc}")
            return
        self._position_ms = position_ms
        self._surface.still(image, self._origin_us + position_ms * 1000)
        self.widget.setCurrentWidget(self._surface)
        self._complete()

    def _complete(self) -> None:
        self._timeout.stop()
        self._seeking = False
        resume = self._playing
        self._notify("seeked")
        if resume and self._playing and not self._closed and not self._seeking:
            self.widget.setCurrentIndex(0)
            self._set_playing(True)
            self._notify("playing")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._invalidate()
        self._queue.shutdown(wait=False, cancel_futures=True)
        try:
            self._dispose_native()
        finally:
            self.widget.close()
            self.widget.deleteLater()
            self._asset = None


class QtBackend(CalibratedBackend):
    """常驻 FFmpeg 解码器。输入 sink 的有效帧通过校验才交给显示表面。"""

    def __init__(self, listener: PlayerListener, reason: str = "") -> None:
        os.environ["QT_MEDIA_BACKEND"] = "ffmpeg"
        self._player = self._audio = None
        super().__init__(listener, BackendInfo("Qt FFmpeg", reason))

    def _create_native(self) -> None:
        from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink

        # 输出窗口与播放器都由 Qt 延迟释放。销毁信号连接可能释放最后一个
        # 后端引用，不让它在 QMediaPlayer 析构中再次析构同一个子对象。
        self._player = QMediaPlayer(self.widget)
        if not self._player.isAvailable():
            raise MediaError("Qt FFmpeg 插件不可用，请检查 Qt Multimedia 安装。")
        self._audio = QAudioOutput(self._player)
        self._player.setAudioOutput(self._audio)
        self._player.setVideoSink(QVideoSink(self._player))
        self._frame_connection = None

    def _open(self, path: str, serial: int) -> None:
        player = self._player
        self._origin_ms = 0

        def status_changed(status) -> None:
            if serial != self._load_id or self._closed:
                return
            if status == player.MediaStatus.LoadedMedia:
                if not player.isSeekable() or not player.hasVideo():
                    self._native.emit(serial, self._native_request, "error",
                                      "视频流缺失或不可定位")
                else:
                    player.pause()
            elif status == player.MediaStatus.EndOfMedia:
                self._native.emit(serial, self._native_request, "ended", None)

        player.mediaStatusChanged.connect(status_changed)
        player.errorOccurred.connect(
            lambda code, message: self._native.emit(
                serial, self._native_request, "error", message
            )
        )
        self._bind_frames()
        player.setSource(QUrl.fromLocalFile(path))

    def _bind_frames(self) -> None:
        # Qt 的信号没有请求号。每次定位更换接收者，使已入队帧保留旧编号。
        # 不能在解码线程直接进入 Python，暂停或换片时可能与主线程互等。
        sink = self._player.videoSink()
        if self._frame_connection is not None:
            sink.disconnect(self._frame_connection)
        serial, request = self._load_id, self._native_request
        self._frame_connection = sink.videoFrameChanged.connect(
            lambda frame: self._receive(serial, request, "frame", frame),
            Qt.ConnectionType.QueuedConnection,
        )

    def _frame(self, frame) -> None:
        if not frame.isValid() or frame.startTime() < 0:
            return
        if not self._ready:
            self._origin_us = frame.startTime()
            self._origin_ms = self._origin_us // 1000
        start_ms = (frame.startTime() - self._origin_us) // 1000
        end_ms = (frame.endTime() - self._origin_us + 999) // 1000
        self._display(start_ms, frame, end_ms)

    def set_muted(self, muted: bool) -> None:
        """定格静音仅影响本播放器。"""
        self._audio.setMuted(muted)

    def _set_rate(self, num: int, den: int) -> None:
        self._player.setPlaybackRate(num / den)

    def _set_playing(self, playing: bool) -> None:
        if playing:
            self._player.play()
        else:
            self._player.pause()

    def _sync(self, position_ms: int) -> None:
        # Qt FFmpeg 也会返回结束时刻恰等于定位值的上一帧。取目标毫秒
        # 的右边界，让 33⅓ ms 和整秒切点均命中正确显示帧，且不跨 EOF。
        target_ms = min(position_ms + 1, self._asset.info.duration_ms - 1)
        self._bind_frames()
        self._player.setPosition(self._origin_ms + target_ms)

    def _dispose_native(self) -> None:
        if self._player is not None:
            # 先屏蔽末尾排队的音视频信号再卸载。直接 stop 会在最后一帧
            # 暂停后立即换片或关窗时与 Qt FFmpeg 输出线程互等。
            self._player.blockSignals(True)
            sink = self._player.videoSink()
            if sink is not None:
                sink.blockSignals(True)
            self._player.setSource(QUrl())
            self._player.setVideoSink(None)
            self._player.setAudioOutput(None)
            self._player.deleteLater()
            self._player = self._audio = None
