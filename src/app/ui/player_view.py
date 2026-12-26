"""播放器控件。后端确认显示位置后才允许打标，预览按冻结计划顺序调度。"""

from collections.abc import Callable
import re
from typing import Protocol

from PySide6.QtCore import QPoint, QRect, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFocusEvent, QImage, QMouseEvent, QPainter, QPaintEvent, QPen, QPolygon, QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QPushButton, QScrollBar, QSlider,
    QLineEdit, QStackedLayout, QStackedWidget, QStyle, QStyleOptionSlider, QVBoxLayout, QWidget,
)

from app.core.models import (
    Annotation, Asset, Clip, ClipSegment, FreezeFrame, MediaError, PlayerEvent, ReviewPlan,
)
from app.core.plan import MissingAsset
from app.core.ports import PlayerBackend, PlayerListener
from app.core.timebase import format_time
from .asset_selector import AssetSelector
from .preview import Preview
from .overlay import TacticTools, VideoOverlayCanvas


class VideoBackend(PlayerBackend, Protocol):
    """播放协议的桌面输出。部件随播放器 close 一同释放。"""

    def set_muted(self, muted: bool) -> None: ...

    @property
    def widget(self) -> QWidget: ...


PlayerFactory = Callable[[PlayerListener], VideoBackend]
RATES = ((1, 2), (1, 1), (3, 2), (2, 1))
JUMPS_MS = {
    "back": -5000, "forward": 5000, "back30": -30000, "forward30": 30000,
}
SCRUB_INTERVAL_MS = 70


class TimeInput(QLineEdit):
    """支持毫秒与分钟时码。非法输入时 value 抛 ValueError。"""

    def __init__(self) -> None:
        super().__init__("0")
        self.setRange(0, 0)
        self.setMaxLength(18)
        self.setToolTip("输入分钟:秒、分钟:秒.毫秒或整数毫秒，如 02:37.125")

    def setRange(self, minimum: int, maximum: int) -> None:
        self._min, self._max = minimum, maximum

    def setValue(self, value: int) -> None:
        self.setText(str(max(self._min, min(value, self._max))))

    def value(self) -> int:
        text = self.text().strip()
        match = re.fullmatch(r"(\d+):([0-5]\d)(?:\.(\d{1,3}))?", text)
        if match:
            minutes, seconds, fraction = match.groups()
            ms = (int(minutes) * 60 + int(seconds)) * 1000
            ms += int((fraction or "").ljust(3, "0"))
        elif text.isdecimal():
            ms = int(text)
        else:
            raise ValueError("定位格式无效，请输入 02:37、02:37.125 或整数毫秒")
        return max(self._min, min(ms, self._max))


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


class TacticsTimeline(QWidget):
    """一行对应一条播放标注。以原片毫秒为坐标，拖动只在松手时写入。"""

    seek_requested = Signal(int)
    freeze_clicked = Signal(int)
    layer_pressed = Signal(int)
    interval_changed = Signal(int, int, int)
    _ROWS = 3
    _TOP = 18
    _STEP = 12
    _PAD = 9

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(70)
        self.setMinimumWidth(260)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setToolTip("点击定位，拖动绿色条两端调节显示时段。蓝色菱形为定格。")
        self.clip: Clip | None = None
        self.layers: tuple[Annotation, ...] = ()
        self.freezes: tuple[FreezeFrame, ...] = ()
        self._selected: int | None = None
        self._freeze: int | None = None
        self._position_ms: int | None = None
        self._drag: tuple[Annotation, bool, int] | None = None
        self._draft: tuple[int, int] | None = None
        self._scroll = QScrollBar(Qt.Orientation.Vertical, self)
        self._scroll.setPageStep(self._ROWS)
        self._scroll.valueChanged.connect(lambda _: self.update())
        self._scroll.hide()

    def bind(
        self, clip: Clip | None, layers: tuple[Annotation, ...], freezes: tuple[FreezeFrame, ...],
    ) -> None:
        """仅展示与片段相交的部分，裁剪视图不改写标注原值。"""
        if clip != self.clip:
            self._scroll.setValue(0)
        self.cancel()
        self.clip = clip
        self.layers = tuple(a for a in layers if clip and a.freeze_id is None
                            and a.show_start_ms < clip.end_ms and a.show_end_ms > clip.start_ms)
        self.freezes = tuple(f for f in freezes if clip and clip.start_ms <= f.at_ms < clip.end_ms)
        self._scroll.setRange(0, max(0, len(self.layers) - self._ROWS))
        self._scroll.setVisible(len(self.layers) > self._ROWS)
        self.update()

    def select(self, layer_id: int | None, freeze_id: int | None) -> None:
        """选中图层时滚动到对应的时间条。"""
        self._selected, self._freeze = layer_id, freeze_id
        for i, layer in enumerate(self.layers):
            if layer.annotation_id == layer_id:
                first = self._scroll.value()
                if not first <= i < first + self._ROWS:
                    self._scroll.setValue(i)
                break
        self.update()

    def set_position(self, position_ms: int | None) -> None:
        """异源时隐藏播放头。"""
        if position_ms != self._position_ms:
            self._position_ms = position_ms
            self.update()

    @property
    def dragging(self) -> bool:
        return self._drag is not None

    def cancel(self) -> None:
        """丢弃尚未提交的边界。"""
        self._drag = self._draft = None
        self.unsetCursor()
        self.update()

    @property
    def _span(self) -> int:
        margin = 0 if self._scroll.isHidden() else self._scroll.width()
        return self.width() - 2 * self._PAD - margin

    def _x(self, ms: int) -> int:
        length = self.clip.duration_ms
        offset = max(0, min(length, ms - self.clip.start_ms))
        return self._PAD + (offset * self._span + length // 2) // length

    def _time_ms(self, x: int) -> int:
        offset = max(0, min(self._span, x - self._PAD))
        return self.clip.start_ms + (offset * self.clip.duration_ms + self._span // 2) // self._span

    def resizeEvent(self, event: QResizeEvent) -> None:
        width = self._scroll.sizeHint().width()
        self._scroll.setGeometry(self.width() - width, 0, width, self.height())
        super().resizeEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        if self.dragging:
            self.cancel()
        super().focusOutEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self.dragging or self._scroll.isHidden():
            event.ignore()
            return
        self._scroll.setValue(self._scroll.value() + (-1 if event.angleDelta().y() > 0 else 1))
        event.accept()

    def paintEvent(self, event: QPaintEvent) -> None:
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor("#e7eef4"))
            p.setPen(QColor("#40556a"))
            if not self.clip:
                p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "选中片段后显示战术时间条")
                return
            left, right = self._PAD, self._PAD + self._span
            font = p.font()
            font.setPixelSize(11)
            p.setFont(font)
            footer = QRect(left, 54, self._span, 16)
            p.drawText(footer, Qt.AlignmentFlag.AlignLeft, format_time(self.clip.start_ms))
            p.drawText(footer, Qt.AlignmentFlag.AlignRight, format_time(self.clip.end_ms))
            if self._draft:
                label = " – ".join(format_time(ms) for ms in self._draft)
                p.drawText(footer, Qt.AlignmentFlag.AlignCenter, label)
            p.setPen(QColor("#b8cbd9"))
            p.drawLine(left, 9, right, 9)
            for i in range(11):
                x = left + i * self._span // 10
                p.drawLine(x, 6, x, 12)
            start = self._scroll.value()
            for i, a in enumerate(self.layers[start:start + self._ROWS]):
                begin, end = a.show_start_ms, a.show_end_ms
                if self._draft and self._drag[0] == a:
                    begin, end = self._draft
                x, y = self._x(begin), self._TOP + i * self._STEP
                w = max(2, self._x(end) - x)
                p.fillRect(x, y, w, 10, QColor("#209a72" if a.visible else "#9fbeb5"))
                if a.annotation_id == self._selected:
                    p.setPen(QPen(QColor("#064f43"), 2))
                    p.drawRect(x, y, w, 10)
                if not a.locked and w > 6:
                    for edge in (x + 2, x + w - 3):
                        p.fillRect(edge, y + 2, 1, 6, QColor("#ffffff"))
            if (self._position_ms is not None
                    and self.clip.start_ms <= self._position_ms < self.clip.end_ms):
                x = self._x(self._position_ms)
                p.setPen(QPen(QColor("#152d44"), 1))
                p.drawLine(x, 1, x, 54)
            for f in self.freezes:
                x = self._x(f.at_ms)
                p.setPen(QColor("#152d44" if self._freeze == f.freeze_id else "#ffffff"))
                p.setBrush(QColor("#2275cf" if f.enabled else "#9aafc6"))
                p.drawPolygon(QPolygon([QPoint(x, 2), QPoint(x + 7, 9),
                                        QPoint(x, 16), QPoint(x - 7, 9)]))

    def _hit(self, point: QPoint) -> tuple[Annotation | None, bool | None]:
        row = (point.y() - self._TOP) // self._STEP
        index = self._scroll.value() + row
        if not 0 <= row < self._ROWS or index >= len(self.layers):
            return None, None
        a = self.layers[index]
        left, right = self._x(a.show_start_ms), self._x(a.show_end_ms)
        x = point.x()
        if not a.locked and min(abs(x - left), abs(x - right)) <= 5:
            return a, abs(x - left) <= abs(x - right)
        return (a, None) if left <= x <= right else (None, None)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self.clip or event.button() != Qt.MouseButton.LeftButton:
            return
        point = event.position().toPoint()
        if point.y() < self._TOP and self.freezes:
            f = min(self.freezes, key=lambda item: abs(self._x(item.at_ms) - point.x()))
            if abs(self._x(f.at_ms) - point.x()) <= 7:
                self.freeze_clicked.emit(f.freeze_id)
                return
        layer, left = self._hit(point)
        if layer:
            self.layer_pressed.emit(layer.annotation_id)
            if left is not None:
                self._drag = layer, left, point.x()
                return
        self._seek(point.x())

    def _seek(self, x: int) -> None:
        self.seek_requested.emit(min(self.clip.end_ms - 1, self._time_ms(x)))

    def _resize(self, x: int) -> None:
        a, left, origin = self._drag
        start, end = a.show_start_ms, a.show_end_ms
        at = self._time_ms(x)
        if left:
            start = min(at, end - 1, self.clip.end_ms - 1)
        else:
            end = max(at, start + 1, self.clip.start_ms + 1)
        self._draft = (start, end) if x != origin else None
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        point = event.position().toPoint()
        if self.dragging:
            self._resize(point.x())
        elif self.clip:
            _, edge = self._hit(point)
            self.setCursor(Qt.CursorShape.SizeHorCursor if edge is not None
                           else Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self.dragging or event.button() != Qt.MouseButton.LeftButton:
            return
        x = event.position().toPoint().x()
        self._resize(x)
        layer, draft = self._drag[0], self._draft
        self.cancel()
        if draft:
            self.interval_changed.emit(layer.annotation_id, *draft)
        else:
            self._seek(x)


class PlayerView(QWidget):
    """由入口注入播放工厂。失败经 error 报告，未就绪时忽略播控。"""

    state_changed = Signal()
    error = Signal(str)
    import_requested = Signal()
    asset_changed = Signal(int)
    item_changed = Signal(int)
    frame_changed = Signal()
    precise_failed = Signal(str)

    def __init__(
        self, factory: PlayerFactory, parent: QWidget | None = None, *, render: Callable | None = None,
    ) -> None:
        super().__init__(parent)
        self._factory = factory
        self._player: VideoBackend | None = None
        self._asset: Asset | None = None
        self.session = Preview(self._prepare, self._stop_preview, self._preview_error,
                               self._hold)
        self._pending_ms: int | None = None
        self._original_rate = 1
        self._restore: tuple[Asset, int, int] | None = None
        self._closed = False
        self._loaded = self._playing = False
        self._seeking = self._end_requested = False
        self._load_id = self._request_id = 0
        self._position_ms = self._duration_ms = 0
        self.marking_hint = ""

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
        self.expand = QPushButton("⛶ 放大画布 (Tab)")
        self.expand.setCheckable(True)
        heading.addWidget(self.expand)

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
        stage = QHBoxLayout()
        stage.setSpacing(3)
        self.tools = TacticTools()
        self.canvas = VideoOverlayCanvas(render, self._raw_frame)
        self.tools.setVisible(render is not None)
        stage.addWidget(self.tools)
        stack = QStackedLayout()
        stack.setStackingMode(QStackedLayout.StackingMode.StackAll)
        stack.addWidget(self._video)
        stack.addWidget(self.canvas)
        stack.setCurrentWidget(self.canvas)
        stage.addLayout(stack, 1)
        layout.addLayout(stage, 1)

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
        self.freeze_button = QPushButton("❄ 插入定格 (F)")
        self.freeze_button.setVisible(render is not None)
        times.addWidget(self.freeze_button)
        self.compare_button = QPushButton("👁 原图对比")
        self.compare_button.setToolTip("按住对比原图，或在画布绘图、选中图层时按住 Space")
        times.addWidget(self.compare_button)
        self.compare_button.setVisible(render is not None)
        self.precise_button = QPushButton("精确预览")
        self.precise_button.setToolTip("合成所选片段，含定格与标注，可暂停逐帧复核")
        self.precise_button.setEnabled(False)
        self.precise_button.setVisible(render is not None)
        times.addWidget(self.precise_button)
        self.target = TimeInput()
        self.target.setFixedWidth(142)
        self.jump_button = QPushButton("定位")
        self.jump_button.clicked.connect(self._jump)
        self.target.returnPressed.connect(self._jump)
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
        self.timeline_toggle = QPushButton("战术时间条")
        self.timeline_toggle.setToolTip("展开或收起所选片段的战术时间条")
        self.timeline_toggle.setCheckable(True)
        self.timeline_toggle.setChecked(True)
        row.addWidget(self.timeline_toggle)
        self.timeline_toggle.setVisible(render is not None)
        self._strip = QWidget()
        line = QHBoxLayout(self._strip)
        line.setContentsMargins(0, 0, 0, 0)
        self.timeline = TacticsTimeline()
        line.addWidget(self.timeline, 1)
        self.span_clip = QPushButton("贯穿本片段")
        self.span_clip.setToolTip("选中一条播放叠加，将显示范围设为整段")
        self.span_clip.setEnabled(False)
        line.addWidget(self.span_clip)
        layout.addWidget(self._strip)
        self._strip.setVisible(render is not None)
        self.timeline_toggle.toggled.connect(self._strip.setVisible)
        self._update_clock()
        self._update_controls()
        self._create_player()

    def _raw_frame(self) -> QImage:
        # 只抓取下方视频表面。同一显示帧内的拖动复用原图，不启动解码进程。
        if not self._loaded or self._player is None:
            return QImage()
        if not self._raw_image.isNull() and self._raw_image.size() == self.canvas.size():
            return self._raw_image
        surface = self._player.widget.currentWidget()
        if surface is None:
            return QImage()
        image = surface.grab().toImage()
        if image.isNull():
            return image
        image.setDevicePixelRatio(1)
        self._raw_image = image.scaled(self.canvas.size())
        return self._raw_image

    def pause(self) -> None:
        """编辑前保持已确认原帧。"""
        if self.ready and self._playing and not self.previewing:
            self._player.pause()

    def _jump(self) -> None:
        try:
            self.seek_ms(self.target.value())
        except ValueError as exc:
            self.error.emit(str(exc))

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
        return self.session.active or self.precise

    @property
    def precise(self) -> bool:
        """正在加载或播放独立的合成时轴。"""
        return self._restore is not None

    @property
    def playing(self) -> bool:
        return self._playing

    @property
    def asset_id(self) -> int | None:
        """当前文件的独立时轴编号。"""
        return self._asset.asset_id if self._asset and not self.precise else None

    @property
    def position_ms(self) -> int:
        """当前已确认位置。片尾显示排他终点，不能作为新事件点。"""
        return self._position_ms

    def load(self, asset: Asset, target_ms: int | None = None) -> None:
        """手动换片先结束预览。可选传入片段位置，在首帧就绪后定位。"""
        self.session.stop()
        self._restore = None
        self._load(asset, target_ms)

    def _load(
        self, asset: Asset, target_ms: int | None, *, temporary: bool = False,
    ) -> None:
        if self._closed:
            return
        self._cancel_scrub()
        if self._player is None:
            self._create_player()
            if self._player is None:
                self.session.stop()
                return
        self._asset = asset
        self.canvas.info = asset.info
        self.canvas.cancel()
        self._pending_ms = target_ms
        self._loaded = self._playing = False
        self._seeking = self._end_requested = False
        self._duration_ms = asset.info.duration_ms
        self._position_ms = self._request_id = 0
        if not temporary:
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
        self._restore = None
        player, self._player = self._player, None
        self._asset = self._pending_ms = None
        self.canvas.info = None
        self.canvas.cancel()
        self.canvas.show_layers(())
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

    def _update_marking(self) -> None:
        if self.can_mark:
            hint = ""
        elif self.previewing:
            hint = "请先退出预览，再绘图或插入定格"
        elif self._asset is None:
            hint = "请先导入视频，再绘图或插入定格"
        elif not self.ready:
            hint = "请等待视频加载或定位完成，再绘图或插入定格"
        else:
            hint = "已到片尾，请向前定位后再绘图或插入定格"
        if self.marking_hint != hint:
            self.marking_hint = hint
            self.tools.set_disabled_reason(hint)
            self.freeze_button.setEnabled(not hint)
            self.freeze_button.setToolTip(hint)

    def _update_controls(self) -> None:
        self._update_marking()
        normal = self.ready and not self.session.active
        self.compare_button.setEnabled(self._loaded and not self.precise)
        self._strip.setEnabled(not self.previewing)
        self.slider.setEnabled(self._loaded and not self.session.active)
        self.rate.setEnabled(normal)
        self.target.setEnabled(normal)
        self.jump_button.setEnabled(normal)
        for action in ("back", "forward", "previous_frame", "next_frame"):
            self.buttons[action].setEnabled(normal)
        self.buttons["play"].setEnabled(self.ready and not self.session.holding)
        self.buttons["play"].setText("暂停" if self._playing else "播放")
        self.buttons["escape"].setVisible(self.previewing)
        self.buttons["escape"].setEnabled(self.previewing)
        if self._loaded:
            if self.slider.isSliderDown():
                state = f"拖动至 {format_time(self.slider.value())}"
            elif self._seeking:
                state = "定位中…"
            elif self.session.holding:
                state = "定格讲解"
            elif self.position_ms == self._duration_ms:
                state = "已到片尾"
            else:
                state = "播放中" if self._playing else "已暂停"
            label = "精确预览 · " if self.precise else self.session.label
            self.status.setText(label + state)
        self.state_changed.emit()

    def _update_clock(self) -> None:
        self._raw_image = QImage()
        self._update_marking()
        self.frame_changed.emit()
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
        if not self._loaded or self.session.active:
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
        """混合预览由计划调度，精确预览可在合成时轴上定位与逐帧复核。"""
        if action == "escape" and self.precise:
            self._leave_precise()
            return
        if action == "escape" and self.previewing:
            self.session.stop()
            return
        if not self.ready or self.session.holding:
            return
        if action == "play":
            if self._playing:
                self._player.pause()
            else:
                if self.position_ms == self._duration_ms:
                    self.seek_ms(0)
                self._player.play()
        elif self.session.active:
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
        self._restore = None
        self._cue(asset, position_ms)

    def _cue(self, asset: Asset, position_ms: int) -> None:
        self._cancel_scrub()
        if self._asset != asset or not self._loaded:
            self._load(asset, position_ms)
        else:
            self._player.pause()
            self._end_requested = False
            self._player.seek_ms(position_ms)

    def play_precise(self, movie: Asset) -> None:
        """暂用当前输出播放缓存，不切换项目素材，也不覆盖原片入出点草稿。"""
        if not self.ready or self.previewing:
            return
        self._restore = self._asset, self.position_ms, self.rate.currentIndex()
        self._load(movie, None, temporary=True)

    def _leave_precise(self) -> None:
        asset, at_ms, rate = self._restore
        self._restore = None
        self._load(asset, at_ms, temporary=True)
        self.rate.setCurrentIndex(rate)

    def preview(
        self, plan: ReviewPlan, *, collection: bool = False,
        missing: MissingAsset | None = None,
    ) -> None:
        """从头预览。出错通知具体项，退出后恢复原片速度。"""
        self.session.stop()
        self._restore = None
        self._original_rate = self.rate.currentIndex()
        self.rate.setCurrentIndex(1)
        self.session.start(plan, collection, missing)

    def _prepare(self, segment: ClipSegment, index: int) -> None:
        if self.session.collection:
            self.item_changed.emit(index)
        self._cue(segment.asset, segment.start_ms)

    def _hold(self, active: bool) -> None:
        self._player.set_muted(active)
        if active:
            self._player.pause()
            anchor_ms = self.session.holding.at_ms
            if self.position_ms != anchor_ms:
                # 低帧率或排队回调跨过锚点时，用原生定位补回；不能从 EOF 重播。
                self._player.seek_ms(anchor_ms)
            else:
                self.session.anchor_ready()
        else:
            self._player.play()

    def _stop_preview(self) -> None:
        self._pending_ms = None
        if self._player:
            self._player.set_muted(False)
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
        if self.precise:
            self._leave_precise()
            self.precise_failed.emit(reason)
            return
        if self.session.active:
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
            if self.precise:
                self._player.play()
                return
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
        if self.precise and kind == "ended":
            if self.session.loop:
                self._player.play()
            else:
                self._leave_precise()
        elif self.session.active and kind == "seeked" and self.session.holding:
            self.session.anchor_ready()
            self._update_controls()
        elif self.session.active and kind == "seeked":
            self.session.entered()
            self.session.position(event.position_ms)
            if self.previewing and not self.session.holding and not self._seeking:
                self._player.play()
        elif self.session.active and kind in ("position", "ended"):
            self.session.position(event.position_ms)
        elif kind != "position":
            self._update_controls()
