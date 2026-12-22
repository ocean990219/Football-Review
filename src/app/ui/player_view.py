"""播放器控件。后端确认显示位置后才允许打标，预览按冻结计划顺序调度。"""

from collections.abc import Callable
from typing import Protocol

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QPushButton, QSlider,
    QSpinBox, QStackedWidget, QStyle, QStyleOptionSlider, QVBoxLayout, QWidget,
)

from app.core.models import (
    Asset, ClipSegment, MediaError, PlayerEvent, ReviewPlan,
)
from app.core.plan import MissingAsset
from app.core.ports import PlayerBackend, PlayerListener
from app.core.timebase import format_time
from .asset_selector import AssetSelector
from .preview import Preview


class VideoBackend(PlayerBackend, Protocol):
    """播放协议的桌面输出。部件随播放器 close 一同释放。"""

    @property
    def widget(self) -> QWidget: ...


PlayerFactory = Callable[[PlayerListener], VideoBackend]
RATES = ((1, 2), (1, 1), (3, 2), (2, 1))
JUMPS_MS = {
    "back": -5000, "forward": 5000, "back30": -30000, "forward30": 30000,
}
SCRUB_INTERVAL_MS = 70


class SeekSlider(QSlider):
    """点击轨道按滑块中心定位，拖动滑块保留按下时的抓取偏移。"""

    def __init__(self) -> None:
        super().__init__(Qt.Orientation.Horizontal)
        self._offset = 0
        self._last_x: int | None = None

    def _drag(self, event: QMouseEvent, *, pressed: bool = False) -> None:
        point = event.position().toPoint()
        if not pressed and point.x() == self._last_x:
            return
        self._last_x = point.x()
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        rect = self.style().subControlRect
        control = QStyle.ComplexControl.CC_Slider
        handle = rect(control, option, QStyle.SubControl.SC_SliderHandle, self)
        if pressed:
            if handle.contains(point):
                self._offset = point.x() - handle.left()
                return
            self._offset = handle.width() // 2
        groove = rect(control, option, QStyle.SubControl.SC_SliderGroove, self)
        self.setSliderPosition(QStyle.sliderValueFromPosition(
            self.minimum(), self.maximum(), point.x() - self._offset - groove.x(),
            groove.width() - handle.width(), option.upsideDown,
        ))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        self.setSliderDown(True)
        self._drag(event, pressed=True)
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self.isSliderDown():
            return super().mouseMoveEvent(event)
        self._drag(event)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or not self.isSliderDown():
            return super().mouseReleaseEvent(event)
        self._drag(event)
        self.setSliderDown(False)
        event.accept()


class PlayerView(QWidget):
    """由入口注入播放工厂。失败经 error 报告，未就绪时忽略播控。"""

    state_changed = Signal()
    error = Signal(str)
    import_requested = Signal()
    asset_changed = Signal(int)
    item_changed = Signal(int)

    def __init__(
        self, factory: PlayerFactory, parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._factory = factory
        self._player: VideoBackend | None = None
        self._asset: Asset | None = None
        self.session = Preview(self._prepare, self._stop_preview, self._preview_error)
        self._pending_ms: int | None = None
        self._original_rate = 1
        self._closed = False
        self._loaded = self._playing = False
        self._seeking = self._end_requested = False
        self._load_id = self._request_id = 0
        self._position_ms = self._duration_ms = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        heading = QHBoxLayout()
        layout.addLayout(heading)
        self.open_button = QPushButton("导入视频…")
        self.open_button.setToolTip("打开本地比赛录像  Ctrl+I")
        self.open_button.clicked.connect(self.import_requested)
        self.selector = AssetSelector()
        self.status = QLabel()
        self.backend_label = QLabel()
        self.backend_label.setObjectName("backend")
        heading.addWidget(self.open_button)
        heading.addWidget(self.selector, 1)
        heading.addWidget(self.status)
        heading.addWidget(self.backend_label)

        self._video = QStackedWidget()
        self._video.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._video.setMinimumHeight(120)
        self._video.setObjectName("videoSurface")
        self._video.setStyleSheet("#videoSurface {background: black}")
        self._empty = QLabel("按 Ctrl+I 打开比赛录像")
        self._empty.setStyleSheet("color: #b8c7da; background: #101b2b")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setWordWrap(True)
        self._empty.setTextFormat(Qt.TextFormat.PlainText)
        self._video.addWidget(self._empty)
        layout.addWidget(self._video, 1)

        self.slider = SeekSlider()
        self.slider.setPageStep(5000)
        self.slider.setSingleStep(1000)
        self._scrub_timer = QTimer(self)
        self._scrub_timer.setSingleShot(True)
        self._scrub_timer.timeout.connect(self._scrub)
        self._scrub_ms = 0
        self._resume_after_scrub = False
        self.slider.sliderPressed.connect(self._begin_scrub)
        self.slider.valueChanged.connect(self._slider_changed)
        self.slider.sliderReleased.connect(self._end_scrub)
        layout.addWidget(self.slider)

        times = QHBoxLayout()
        layout.addLayout(times)
        self.clock = QLabel()
        self.clock.setStyleSheet("font-family: Consolas; font-size: 16px")
        times.addWidget(self.clock)
        times.addStretch()
        self.target = QSpinBox()
        self.target.setMinimumWidth(142)
        self.target.setSuffix(" ms")
        self.target.setToolTip("输入要定位的原片毫秒数")
        self.jump_button = QPushButton("定位")
        self.jump_button.clicked.connect(
            lambda: self.seek_ms(self.target.value())
        )
        times.addWidget(self.target)
        times.addWidget(self.jump_button)

        row = QHBoxLayout()
        layout.addLayout(row)
        self.buttons = {}
        for action, label, key in (
            ("play", "播放", "Space"), ("back", "−5 秒", "←"),
            ("forward", "+5 秒", "→"), ("previous_frame", "上一帧", ","),
            ("next_frame", "下一帧", "."), ("escape", "退出预览", "Esc"),
        ):
            button = QPushButton(label)
            button.setToolTip(key)
            button.clicked.connect(
                lambda checked=False, name=action: self.handle(name)
            )
            self.buttons[action] = button
            row.addWidget(button)
        row.addStretch()
        self.rate = QComboBox()
        self.rate.addItems(["0.5×", "1×", "1.5×", "2×"])
        self.rate.setCurrentIndex(1)
        self.rate.setToolTip("播放速度  [ / ]")
        self.rate.currentIndexChanged.connect(self._set_rate)
        row.addWidget(self.rate)
        self._update_clock()
        self._update_controls()
        self._create_player()

    def _create_player(self) -> None:
        try:
            self._player = self._factory(self._on_event)
        except MediaError as exc:
            self.backend_label.setText("播放器不可用")
            self._empty.setText(str(exc))
            self.error.emit(str(exc))
            return
        info = self._player.info
        self.backend_label.setText(f"播放后端  {info.name}")
        self.backend_label.setToolTip(info.reason or info.dll_path)
        self._video.addWidget(self._player.widget)

    @property
    def ready(self) -> bool:
        """已收到首帧，且没有正在拖动或尚未确认的定位请求。"""
        return (self._loaded and not self._seeking
                and not self.slider.isSliderDown())

    @property
    def can_mark(self) -> bool:
        return (self.ready and not self.previewing
                and self.position_ms < self._duration_ms)

    @property
    def previewing(self) -> bool:
        return self.session.active

    @property
    def asset_id(self) -> int | None:
        """当前文件的独立时轴编号。"""
        return self._asset.asset_id if self._asset else None

    @property
    def position_ms(self) -> int:
        """当前已确认位置。片尾显示排他终点，不能作为新事件点。"""
        return self._position_ms

    def load(self, asset: Asset, target_ms: int | None = None) -> None:
        """手动换片先结束预览。可选传入片段位置，在首帧就绪后定位。"""
        self.session.stop()
        self._load(asset, target_ms)

    def _load(self, asset: Asset, target_ms: int | None) -> None:
        if self._closed:
            return
        self._cancel_scrub()
        if self._player is None:
            self._create_player()
            if self._player is None:
                self.session.stop()
                return
        self._asset = asset
        self._pending_ms = target_ms
        self._loaded = self._playing = False
        self._seeking = self._end_requested = False
        self._duration_ms = asset.info.duration_ms
        self._position_ms = self._request_id = 0
        self.selector.display(asset.asset_id)
        self.asset_changed.emit(asset.asset_id)
        with QSignalBlocker(self.slider):
            self.slider.setRange(0, self._duration_ms)
        self.target.setRange(0, self._duration_ms)
        self.target.setValue(0)
        self.rate.setCurrentIndex(1)
        self._video.setCurrentWidget(self._player.widget)
        self.status.setText("正在加载…")
        self._update_clock()
        self._update_controls()
        try:
            self._load_id = self._player.load(asset)
        except MediaError as exc:
            self._failed(str(exc))

    def clear(self) -> None:
        """释放当前会话，下一次加载时重建输出。"""
        self._cancel_scrub()
        self.session.stop()
        player, self._player = self._player, None
        self._asset = self._pending_ms = None
        self._loaded = self._playing = False
        self._seeking = self._end_requested = False
        self._position_ms = self._duration_ms = 0
        if player is not None:
            self._video.removeWidget(player.widget)
            player.close()
        self.selector.display(None)
        self.status.clear()
        self.target.setValue(0)
        self.rate.setCurrentIndex(1)
        self._update_clock()
        self._update_controls()

    def shutdown(self) -> None:
        """停止播放并释放资源，可重复调用。"""
        if not self._closed:
            self._closed = True
            self.clear()

    def _update_controls(self) -> None:
        normal = self.ready and not self.previewing
        self.slider.setEnabled(self._loaded and not self.previewing)
        self.rate.setEnabled(normal)
        self.target.setEnabled(normal)
        self.jump_button.setEnabled(normal)
        for action in ("back", "forward", "previous_frame", "next_frame"):
            self.buttons[action].setEnabled(normal)
        self.buttons["play"].setEnabled(self.ready)
        self.buttons["play"].setText("暂停" if self._playing else "播放")
        self.buttons["escape"].setVisible(self.previewing)
        self.buttons["escape"].setEnabled(self.previewing)
        if self._loaded:
            if self.slider.isSliderDown():
                state = f"拖动至 {format_time(self.slider.value())}"
            elif self._seeking:
                state = "定位中…"
            elif self.position_ms == self._duration_ms:
                state = "已到片尾"
            else:
                state = "播放中" if self._playing else "已暂停"
            self.status.setText(self.session.label + state)
        self.state_changed.emit()

    def _update_clock(self) -> None:
        current = format_time(self.position_ms)
        self.clock.setText(f"{current} / {format_time(self._duration_ms)}")
        if not self.slider.isSliderDown() and not self._seeking:
            with QSignalBlocker(self.slider):
                self.slider.setValue(self.position_ms)

    def _begin_scrub(self) -> None:
        self._scrub_ms = self.slider.value()
        # 上次松手的 play 可能仍在等待 seeked，尚未收到 playing。
        if self._playing or self._resume_after_scrub:
            self._resume_after_scrub = True
            self._player.pause()
        else:
            self._update_controls()

    def _slider_changed(self, target_ms: int) -> None:
        if self.slider.isSliderDown():
            self.status.setText(f"拖动至 {format_time(target_ms)}")
            if not self._scrub_timer.isActive():
                self._scrub()
        else:
            self.seek_ms(target_ms)

    def _scrub(self) -> None:
        # 长 GOP 出帧可能慢于节流间隔。拖动中等上一幅画面到达，
        # 避免反复废弃解码结果。松手则立即提交最后目标。
        if (self.slider.isSliderDown() and not self._seeking
                and self.slider.value() != self._scrub_ms):
            self._scrub_ms = self.slider.value()
            self._scrub_timer.start(SCRUB_INTERVAL_MS)
            self.seek_ms(self._scrub_ms)

    def _end_scrub(self) -> None:
        self._scrub_timer.stop()
        target_ms = self.slider.value()
        if target_ms != self._scrub_ms:
            self.seek_ms(target_ms)
        if target_ms >= self._duration_ms:
            self._resume_after_scrub = False
        elif self._resume_after_scrub:
            self._player.play()
        if not self._seeking:
            self._update_clock()
        self._update_controls()

    def _cancel_scrub(self) -> None:
        self._scrub_timer.stop()
        self._resume_after_scrub = False
        with QSignalBlocker(self.slider):
            self.slider.setSliderDown(False)

    def seek_ms(self, target_ms: int) -> None:
        """原片定位，后一次拖动替代未完成请求。非整数抛 ValueError。"""
        if not self._loaded or self.previewing:
            return
        if type(target_ms) is not int:
            raise ValueError("跳转位置必须是整数毫秒")
        # 后端将片尾定位校准到末帧。只在该请求完成后显示逻辑 EOF。
        self._end_requested = target_ms >= self._duration_ms
        if self._end_requested:
            self._player.pause()
        self._player.seek_ms(max(0, min(target_ms, self._duration_ms)))

    def _set_rate(self, index: int) -> None:
        if self._loaded:
            self._player.set_rate(*RATES[index])

    def handle(self, action: str) -> None:
        """响应本阶段播控动作，预览中仅接受暂停、继续和退出。"""
        if action == "escape" and self.previewing:
            self.session.stop()
            return
        if not self.ready:
            return
        if action == "play":
            if self._playing:
                self._player.pause()
            else:
                if self.position_ms == self._duration_ms:
                    self.seek_ms(0)
                self._player.play()
        elif self.previewing:
            return
        elif action in JUMPS_MS:
            self.seek_ms(self.position_ms + JUMPS_MS[action])
        elif action in ("previous_frame", "next_frame"):
            if self.position_ms == self._duration_ms:
                if action == "previous_frame":
                    self.seek_ms(self._duration_ms - 1)
            else:
                direction = -1 if action == "previous_frame" else 1
                self._player.step_frame(direction)
        elif action in ("slower", "faster"):
            delta = 1 if action == "faster" else -1
            index = self.rate.currentIndex() + delta
            self.rate.setCurrentIndex(max(0, min(index, len(RATES) - 1)))

    def locate(self, asset: Asset, position_ms: int) -> None:
        """暂停后定位，可替代旧的跳转请求，异源时等 ready。"""
        self.session.stop()
        self._cue(asset, position_ms)

    def _cue(self, asset: Asset, position_ms: int) -> None:
        self._cancel_scrub()
        if self._asset != asset or not self._loaded:
            self._load(asset, position_ms)
        else:
            self._player.pause()
            self._end_requested = False
            self._player.seek_ms(position_ms)

    def preview(
        self, plan: ReviewPlan, *, collection: bool = False,
        missing: MissingAsset | None = None,
    ) -> None:
        """从头预览。出错通知具体项，退出后恢复原片速度。"""
        self.session.stop()
        self._original_rate = self.rate.currentIndex()
        self.rate.setCurrentIndex(1)
        self.session.start(plan, collection, missing)

    def _prepare(self, segment: ClipSegment, index: int) -> None:
        if self.session.collection:
            self.item_changed.emit(index)
        self._cue(segment.asset, segment.start_ms)

    def _stop_preview(self) -> None:
        self._pending_ms = None
        if self._loaded:
            self._player.pause()
        self.rate.setCurrentIndex(self._original_rate)
        self._update_controls()

    def _preview_error(self, index: int, reason: str) -> None:
        if index >= 0:
            self.item_changed.emit(index)
            reason = f"连播停在第 {index + 1} 项。{reason}"
        self.error.emit(reason)

    def _failed(self, reason: str) -> None:
        self._cancel_scrub()
        self._loaded = self._playing = self._seeking = False
        self._pending_ms = None
        self.status.setText("播放失败")
        if self.previewing:
            self.session.fail(reason)
        else:
            self.error.emit(reason)
        self._update_controls()

    def _on_event(self, event: PlayerEvent) -> None:
        if (self._closed or self._asset is None
                or event.asset_id != self._asset.asset_id
                or event.load_id != self._load_id
                or event.request_id < self._request_id):
            return
        self._request_id = event.request_id
        kind = event.kind
        if kind == "error":
            self._failed(event.detail)
            return
        if kind == "ready":
            self._loaded = True
            self._set_rate(self.rate.currentIndex())
            if self._pending_ms is not None:
                target_ms, self._pending_ms = self._pending_ms, None
                self._player.seek_ms(target_ms)
                return
        elif kind in ("playing", "paused", "ended"):
            self._playing = kind == "playing"
            if not self.slider.isSliderDown():
                self._resume_after_scrub = False
        elif kind in ("seeking", "seeked"):
            self._seeking = kind == "seeking"
        if kind == "seeked" and self._end_requested:
            self._position_ms = self._duration_ms
            self._end_requested = False
        elif kind != "seeking":
            self._position_ms = event.position_ms
        self._update_clock()
        if kind == "seeked" and not self._scrub_timer.isActive():
            self._scrub()
        if self.previewing and kind == "seeked":
            self.session.entered()
            self._player.play()
        elif self.previewing and kind in ("position", "ended"):
            self.session.position(event.position_ms)
        elif kind != "position":
            self._update_controls()
