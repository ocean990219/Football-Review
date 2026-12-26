"""原视频上的透明交互面。鼠标坐标始终为 Qt 逻辑像素。"""

from collections.abc import Callable
from dataclasses import dataclass, replace

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, Qt, Signal
from PySide6.QtGui import (
    QColor, QFocusEvent, QFont, QFontMetrics, QImage, QMouseEvent, QPainter,
    QPainterPath, QPainterPathStroker, QPen, QPolygon, QResizeEvent, QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QLineEdit, QMenu, QPushButton, QScrollArea, QVBoxLayout,
    QWidget,
)

from app.core.annotations import handle_geometry, translated_geometry
from app.core.geometry import (
    LABEL_FONT, ContentRect, Point, arrow_points, compute_content_rect, dragged_box,
    drawing_scale, label_origin, label_size, lens_rects, norm_to_px, px_to_norm,
    quadratic_control, shape_box,
)
from app.core.models import Annotation, MediaError, MediaProbeInfo


TOOLS = {
    "select": "选择", "pass": "传球", "run": "跑位", "curve": "弧线",
    "ellipse": "圈人", "rect": "框选", "polygon": "区域",
    "magnifier": "放大", "text": "文字", "player": "球员标",
}


class TacticTools(QWidget):
    """可收起的 50 逻辑像素工具条。"""

    chosen = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.toggle = QPushButton("‹")
        self.toggle.setToolTip("收起或展开战术工具")
        self.toggle.setCheckable(True)
        self.toggle.setFixedHeight(18)
        self.toggle.setStyleSheet("padding: 0; font-weight: bold;")
        layout.addWidget(self.toggle)
        area = QScrollArea()
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        strip = QWidget()
        column = QVBoxLayout(strip)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        self.buttons = {}
        self.group = QButtonGroup(self)
        for name, label in TOOLS.items():
            button = QPushButton(label)
            button.setCheckable(True)
            button.setFixedHeight(24)
            button.setStyleSheet("""
                QPushButton { padding: 0; font-size: 12px; border-radius: 4px; }
                QPushButton:enabled:hover { background: #e0f2ee; border-color: #57ae9c; }
                QPushButton:enabled:checked { background: #087a60; border-color: #066c55;
                                              color: white; font-weight: bold; }
                QPushButton:disabled { background: #edf1f5; border-color: #cad6df;
                                       color: #758394; }
            """)
            button.setToolTip(label)
            self.buttons[name] = button
            self.group.addButton(button)
            column.addWidget(button)
            button.clicked.connect(lambda _, tool=name: self.chosen.emit(tool))
        column.addStretch()
        self.buttons["select"].setChecked(True)
        area.setWidget(strip)
        layout.addWidget(area)
        self.setFixedWidth(50)
        self.toggle.toggled.connect(lambda hide: (
            area.setVisible(not hide), self.setFixedWidth(16 if hide else 50),
            self.toggle.setText("›" if hide else "‹")))

    def set_disabled_reason(self, reason: str) -> None:
        """空提示恢复绘图，收起和展开始终独立可用。"""
        for button in self.buttons.values():
            button.setEnabled(not reason)
            button.setToolTip(reason or button.text())


@dataclass
class _Drag:
    start: QPointF
    layer: Annotation | None = None
    handle: int | None = None


def _label_rect(a: Annotation, rect: ContentRect, family: str) -> QRect:
    size, pad = label_size(a.style, rect)
    font = QFont(family)
    font.setPixelSize(size)
    font.setBold(True)
    metrics = QFontMetrics(font)
    w = metrics.horizontalAdvance(a.geometry.get("text", "")) + 2 * pad
    h = metrics.height() + 2 * pad
    return QRect(*label_origin(a.geometry, rect, w, h), w, h)


def _handles(a: Annotation, rect: ContentRect) -> tuple[Point, ...]:
    g = a.geometry
    if a.shape_type == "path":
        start, end, apex = arrow_points(g, rect)
        return (start, end, apex) if apex else (start, end)
    if a.shape_type == "polygon":
        return tuple(norm_to_px(*p, rect) for p in g["points"])
    if a.shape_type == "magnifier":
        (x, y, w, h), _ = lens_rects(g, a.style, rect)
        return ((x + w, y + h // 2), (x, y + h // 2),
                (x + w // 2, y), (x + w // 2, y + h))
    if a.shape_type in ("rect", "ellipse"):
        x, y, w, h = shape_box(g, rect)
        return (x, y), (x + w, y), (x, y + h), (x + w, y + h)
    return ()


def _contains(a: Annotation, point: QPointF, rect: ContentRect, family: str) -> bool:
    """按实际轮廓命中，斜线和弧线外接框内的空白仍可落笔。"""
    g = a.geometry
    path = QPainterPath()
    if a.shape_type == "path":
        start, end, apex = arrow_points(g, rect)
        path.moveTo(*start)
        if apex:
            path.quadTo(*quadratic_control(start, end, apex), *end)
        else:
            path.lineTo(*end)
    elif a.shape_type == "polygon":
        points = _handles(a, rect)
        path.moveTo(*points[0])
        for vertex in points[1:]:
            path.lineTo(*vertex)
        path.closeSubpath()
    elif a.shape_type == "text":
        return _label_rect(a, rect, family).adjusted(-3, -3, 3, 3).contains(point.toPoint())
    elif a.shape_type == "rect":
        path.addRect(*shape_box(g, rect))
    elif a.shape_type == "magnifier":
        path.addEllipse(*lens_rects(g, a.style, rect)[0])
    else:
        path.addEllipse(*shape_box(g, rect))
    if a.shape_type != "path" and path.contains(point):
        return True
    stroke = QPainterPathStroker()
    stroke.setWidth(10 + a.style.get("width", 5) * drawing_scale(rect))
    return stroke.createStroke(path).contains(point)


class _InlineEdit(QLineEdit):
    """未改字时 Qt 不发 editingFinished，失焦也要收起编辑框。"""

    finished = Signal()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # 工具栏空白、只读标签等不取得焦点，点击时也应定稿。
        if (event.type() == QEvent.Type.MouseButtonPress and isinstance(watched, QWidget)
                and watched.window() is self.window()
                and not watched.property("annotationStyle")
                and watched is not self and watched is not self.parentWidget()
                and not self.isAncestorOf(watched)):
            self.clearFocus()
        return super().eventFilter(watched, event)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        if event.reason() != Qt.FocusReason.PopupFocusReason:
            self.finished.emit()


class VideoOverlayCanvas(QWidget):
    """原帧、标注和命中共享逻辑像素内容区。一次手势只在结束时提交。"""

    created = Signal(str, dict, dict)
    selected = Signal(object)
    moved = Signal(int, int)
    geometry_changed = Signal(int, dict)
    text_edited = Signal(int, str, dict)
    command = Signal(str)
    failed = Signal(str)
    interaction = Signal()

    def __init__(self, render: Callable, raw_frame: Callable[[], QImage]) -> None:
        super().__init__()
        self.setObjectName("videoOverlay")
        self._render = render
        self._raw = raw_frame
        self.label_family = LABEL_FONT
        self._info: MediaProbeInfo | None = None
        self.layers: tuple[Annotation, ...] = ()
        self.selected_id: int | None = None
        self._tool = "select"
        self.editable = False
        self.disabled_reason = ""
        self.comparing = False
        self.current_style: dict = {}
        self._drag: _Drag | None = None
        self._preview: Annotation | None = None
        self._polygon: list[Point] = []
        self._hover: Point | None = None
        self._label: dict | None = None
        self._editing: Annotation | None = None
        self._text_style: dict = {}
        self._text = _InlineEdit(self)
        self._text.setObjectName("annotationText")
        self._text.setPlaceholderText("输入讲解文字")
        self._text.hide()
        self._text.returnPressed.connect(self._finish_text)
        self._text.finished.connect(self._finish_text)
        self._text.textChanged.connect(self._place_editor)
        self._zoom = 1.0
        self._pan = QPointF()
        self._pan_start: QPointF | None = None
        self.fit_button = QPushButton("适应窗口", self)
        self.fit_button.setFixedSize(72, 24)
        self.fit_button.setStyleSheet("padding: 0; font-size: 12px;")
        self.fit_button.hide()
        self.fit_button.clicked.connect(self.fit_to_window)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setMouseTracking(True)

    @property
    def info(self) -> MediaProbeInfo | None:
        return self._info

    @info.setter
    def info(self, value: MediaProbeInfo | None) -> None:
        self._info = value
        self.fit_to_window()

    @property
    def tool(self) -> str:
        return self._tool

    @tool.setter
    def tool(self, value: str) -> None:
        if self._tool != value:
            self.cancel()
            self._tool = value

    @property
    def dragging(self) -> bool:
        return self._drag is not None or bool(self._polygon) or self._pan_start is not None

    @property
    def editing_text(self) -> bool:
        return self._label is not None

    @property
    def zoom(self) -> float:
        return self._zoom

    @property
    def _base(self) -> ContentRect:
        i = self.info
        return compute_content_rect(i.width, i.height, max(2, self.width()), max(2, self.height()),
                                    i.sar_num, i.sar_den, i.rotation)

    @property
    def content(self) -> ContentRect:
        """当前视图内的内容区。缩放时原点可在窗口外，鼠标无需再乘 DPR。"""
        base = self._base
        w = 2 * round(base.width * self._zoom / 2)
        h = 2 * round(base.height * self._zoom / 2)
        dx, dy = (w - base.width) // 2, (h - base.height) // 2
        return ContentRect(base.x - dx + round(self._pan.x()),
                           base.y - dy + round(self._pan.y()), w, h)

    def _pan_by(self, delta: QPointF) -> None:
        base, rect = self._base, self.content
        dx, dy = (rect.width - base.width) / 2, (rect.height - base.height) / 2
        self._pan = QPointF(max(-dx, min(dx, self._pan.x() + delta.x())),
                            max(-dy, min(dy, self._pan.y() + delta.y())))
        if self._label is not None and self.info:
            self._style_editor()
        self.update()

    def fit_to_window(self) -> None:
        """回到播放器原始内容区，不改动图形。"""
        self._zoom = 1.0
        self._pan = QPointF()
        self._pan_start = None
        self.fit_button.hide()
        if self._label is not None and self.info:
            self._style_editor()
        self.update()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.fit_button.move(max(0, self.width() - 80), 8)
        if self.info:
            self._pan_by(QPointF())

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self.info or not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            event.ignore()
            return
        event.accept()
        if self._drag or self._pan_start is not None:
            return
        steps = event.angleDelta().y() / 120
        zoom = min(4.0, max(1.0, self._zoom + steps * 0.25))
        if zoom == self._zoom:
            return
        if zoom == 1.0:
            self.fit_to_window()
            return
        old, pos = self.content, event.position()
        self._zoom = zoom
        self._pan = QPointF()
        new = self.content
        # 将原来指针下的同一视频坐标移回指针下。
        self._pan_by(QPointF(
            pos.x() - new.x - (pos.x() - old.x) * new.width / old.width,
            pos.y() - new.y - (pos.y() - old.y) * new.height / old.height,
        ))
        self.fit_button.show()

    def show_layers(self, layers: tuple[Annotation, ...]) -> None:
        """贴地蒙版、放大镜和缩放跟随原帧，纯文字只在图层变化时刷新。"""
        target = self._drag.layer if self._drag else self._editing
        if (target and target not in layers) or (
                not self.editable and (self._drag or self._polygon or self._label)):
            self.cancel()
        if self.comparing:
            layers = ()
        if self.layers != layers or self._needs_frame(layers):
            self.layers = layers
            self.update()

    def _needs_frame(self, layers: tuple[Annotation, ...] | list[Annotation]) -> bool:
        return self.zoom > 1 or any(a.visible and a.shape_type != "text" for a in layers)

    def cancel(self) -> None:
        """放弃尚未提交的手势或文字。"""
        self._drag = self._preview = self._pan_start = None
        self._polygon.clear()
        self._hover = None
        self._close_editor()
        self.update()

    def _selection(self, painter: QPainter, a: Annotation, rect: ContentRect) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(Qt.GlobalColor.white, 1, Qt.PenStyle.DashLine))
        if a.shape_type == "text":
            painter.drawRect(_label_rect(a, rect, self.label_family).adjusted(-2, -2, 2, 2))
        elif a.shape_type in ("ellipse", "rect"):
            painter.drawRect(*shape_box(a.geometry, rect))
        if a.locked:
            return
        painter.setPen(QPen(QColor("#172d45"), 1.5))
        for i, (x, y) in enumerate(_handles(a, rect)):
            if a.shape_type == "path" and i == 2:
                painter.setBrush(QColor("#ffdc38"))
                painter.drawPolygon(QPolygon([QPoint(x, y - 7), QPoint(x + 7, y),
                                              QPoint(x, y + 7), QPoint(x - 7, y)]))
            else:
                painter.setBrush(Qt.GlobalColor.white)
                painter.drawRect(x - 4, y - 4, 8, 8)

    def paintEvent(self, event) -> None:
        if not self.info:
            return
        with QPainter(self) as painter:
            try:
                rect = self.content
                layers = [a for a in self.layers if a.visible and a != self._editing]
                if self._preview and not self.comparing:
                    layers = [a for a in layers if a.annotation_id != self._preview.annotation_id]
                    layers.append(self._preview)
                zoomed = self.zoom > 1
                raw = None
                if self._needs_frame(layers):
                    raw = self._raw()
                    if raw.isNull():
                        raw = None
                if zoomed and raw is not None:
                    base = self._base
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                    painter.fillRect(self.rect(), Qt.GlobalColor.black)
                    painter.drawImage(QRect(rect.x, rect.y, rect.width, rect.height), raw,
                                      QRect(base.x, base.y, base.width, base.height))
                if layers:
                    if zoomed and raw is not None:
                        self._render(painter, rect, layers, raw, raw_content_rect=base)
                    else:
                        self._render(painter, rect, layers, raw)
                if not self.editable or self.comparing:
                    return
                if self._polygon:
                    vertices = [QPoint(*norm_to_px(*p, rect)) for p in self._polygon]
                    painter.setPen(QPen(QColor(self.current_style.get("color", "#ffdc38")), 2))
                    painter.drawPolyline(QPolygon(vertices))
                    for vertex in vertices:
                        painter.drawEllipse(vertex, 3, 3)
                    if self._hover:
                        painter.drawLine(vertices[-1], QPoint(*norm_to_px(*self._hover, rect)))
                for a in layers:
                    if a.annotation_id == self.selected_id:
                        self._selection(painter, a, rect)
            except (MediaError, ValueError, KeyError, TypeError, IndexError) as exc:
                self.failed.emit(str(exc))

    def _hit(self, point: QPointF) -> tuple[Annotation | None, int | None]:
        rect = self.content
        selected = next((a for a in self.layers if a.visible and not a.locked
                         and a.annotation_id == self.selected_id), None)
        if selected:
            for i, (x, y) in enumerate(_handles(selected, rect)):
                if abs(x - point.x()) <= 7 and abs(y - point.y()) <= 7:
                    return selected, i
        for a in reversed(self.layers):
            if a.visible and _contains(a, point, rect, self.label_family):
                return a, None
        return None, None

    def _select(self, a: Annotation | None) -> None:
        self.selected_id = a.annotation_id if a else None
        self.selected.emit(self.selected_id)
        self.update()

    def _menu(self, event: QMouseEvent) -> None:
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        for label, action in (("置于顶层", "top"), ("置于底层", "bottom"),
                              ("复制", "duplicate"), ("删除", "delete")):
            menu.addAction(label, lambda _, cmd=action: self.command.emit(cmd))
        menu.popup(event.globalPosition().toPoint())

    def _finish_polygon(self) -> None:
        if len(self._polygon) < 3:
            self.failed.emit("多边形至少需要三个顶点，请继续单击落点")
            return
        points = tuple(self._polygon)
        self._polygon.clear()
        self._hover = None
        self.created.emit("polygon", {"points": points}, self.current_style.copy())
        self.update()

    def _add_vertex(self, point: QPointF) -> None:
        vertex = px_to_norm(point.x(), point.y(), self.content)
        if vertex not in self._polygon:
            self._polygon.append(vertex)
            self.update()

    def set_style(self, style: dict) -> None:
        """设置后续绘制样式，同时刷新编辑中的字号与颜色。"""
        self.current_style.update(style)
        if self._label is not None:
            self._text_style.update(style)
            self._style_editor()
        self.update()

    def _style_editor(self) -> None:
        size, _ = label_size(self._text_style, self.content)
        color = QColor(self._text_style.get("color", "#ffdc38")).name()
        self._text.setStyleSheet(f"""
            QLineEdit {{
                font: bold {size}px "{self.label_family}"; color: {color};
                border: 1px dashed {color}; padding: 1px 3px;
                background: rgba(8, 14, 24, 220); border-radius: 2px;
            }}
        """)
        self._place_editor()

    def _place_editor(self) -> None:
        if self._label is None or not self.info:
            return
        metrics = self._text.fontMetrics()
        w = min(self.width(), max(152, metrics.horizontalAdvance(self._text.text()) + 18))
        h = metrics.height() + 10
        x, y = label_origin(self._label, self.content, w, h)
        self._text.setGeometry(max(0, min(x, self.width() - w)),
                               max(0, min(y, self.height() - h)), w, h)

    def _edit_text(self, point: QPointF, layer: Annotation | None = None) -> None:
        self._editing = layer
        x, y = px_to_norm(point.x(), point.y(), self.content)
        self._label = dict(layer.geometry) if layer else {"x": x, "y": y}
        self._text_style = dict(layer.style if layer else self.current_style)
        self._text.setText(self._label.get("text", ""))
        self._style_editor()
        self._text.show()
        QApplication.instance().installEventFilter(self._text)
        self._text.setFocus()
        self._text.selectAll()
        self.update()

    def _close_editor(self) -> None:
        if self._label is None:
            return
        QApplication.instance().removeEventFilter(self._text)
        self._label = self._editing = None
        self._text.hide()
        self._text.clear()

    def _finish_text(self) -> None:
        if self._label is None:
            return
        text = self._text.text().strip()
        layer, style = self._editing, self._text_style
        geometry = {**self._label, "text": text}
        pressed_return = self._text.hasFocus()
        self._close_editor()
        if pressed_return:
            self.setFocus()
        self.update()
        if not text or not self.editable:
            return
        if layer is None:
            self.created.emit("text", geometry, style)
        elif geometry != layer.geometry or style != layer.style:
            self._display_change(replace(layer, geometry=geometry, style=style))
            self.text_edited.emit(layer.annotation_id, text, style)

    def _display_change(self, layer: Annotation) -> None:
        """显示本次定稿，后续 show_layers 仍以面板传入的项目快照为准。"""
        self.layers = tuple(layer if a.annotation_id == layer.annotation_id else a
                            for a in self.layers)
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        editing = self._label is not None
        self.setFocus()
        if self.comparing or not self.info or editing or self._drag or self._pan_start is not None:
            return
        point, button = event.position(), event.button()
        if button == Qt.MouseButton.MiddleButton:
            if self.zoom > 1:
                self._pan_start = point
            return
        if button not in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            return
        if not self.editable:
            if self.disabled_reason:
                self.failed.emit(self.disabled_reason)
            return
        rect = self.content
        inside = (rect.x <= point.x() <= rect.x + rect.width
                  and rect.y <= point.y() <= rect.y + rect.height)
        if self._polygon:
            if button == Qt.MouseButton.RightButton:
                self._finish_polygon()
            elif inside:
                self._add_vertex(point)
            return
        hit, handle = self._hit(point)
        if not inside and handle is None:
            return
        self.interaction.emit()
        if hit or self.tool == "select" or button == Qt.MouseButton.RightButton:
            self._select(hit)
            if not hit or hit.locked:
                return
            if button == Qt.MouseButton.RightButton:
                self._menu(event)
            else:
                self._drag = _Drag(point, hit, handle)
            return
        if self.selected_id is not None:
            self._select(None)
        if self.tool == "text":
            self._edit_text(point)
        elif self.tool == "polygon":
            self._add_vertex(point)
        elif self.tool == "player":
            x, y = px_to_norm(point.x(), point.y(), rect)
            self.created.emit("player", {"x": x, "y": y}, self.current_style.copy())
        else:
            self._drag = _Drag(point)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if self.comparing or not self.info or event.button() != Qt.MouseButton.LeftButton:
            return
        point = event.position()
        if self.editable and self._polygon:
            self._add_vertex(point)
            self._finish_polygon()
            return
        self._drag = self._preview = None
        hit, _ = self._hit(point)
        if self.editable and hit and hit.shape_type == "text" and not hit.locked:
            self.interaction.emit()
            self._select(hit)
            self._edit_text(point, hit)
        else:
            self.fit_to_window()

    def _new_layer(self, start: QPointF, end: QPointF, shift: bool) -> Annotation | None:
        rect = self.content
        kind, style = self.tool, self.current_style.copy()
        if (start - end).manhattanLength() < 4:
            end = start + QPointF(28, 28)
            start = start - QPointF(28, 28)
        first = px_to_norm(start.x(), start.y(), rect)
        last = px_to_norm(end.x(), end.y(), rect)
        if kind in ("pass", "run", "curve"):
            points = [first, last]
            if kind == "curve":
                x, y = first
                u, v = last
                points.insert(1, ((x + u) // 2, max(0, (y + v) // 2 - 1000)))
            style["dashed"] = kind == "run"
            kind, geometry = "path", {"points": points}
        else:
            geometry = dragged_box(first, last, rect, square=shift or kind == "magnifier")
            if not geometry["w"] or not geometry["h"]:
                return None
        # 仅供共用渲染器绘制草稿，实际归属与时间由 created 的接收方决定。
        z = max((a.z_index for a in self.layers), default=-1) + 1
        return Annotation(0, 0, None, 0, self.info.duration_ms, kind, z,
                          True, False, geometry, style, 0)

    def _change(self, drag: _Drag, event: QMouseEvent) -> tuple[Annotation | None, Point]:
        point, rect = event.position(), self.content
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        a = drag.layer
        if a is None:
            return self._new_layer(drag.start, point, shift), (0, 0)
        if point == drag.start:
            return a, (0, 0)
        if drag.handle is not None:
            g = handle_geometry(a, drag.handle, point.x(), point.y(), rect, square=shift)
            return replace(a, geometry=g), (0, 0)
        if a.shape_type == "text":
            # 靠边文字的可见左上角可能已被夹紧，应从底板实际位置起拖。
            origin = _label_rect(a, rect, self.label_family).topLeft()
            target = QPointF(origin) + point - drag.start
            u, v = px_to_norm(target.x(), target.y(), rect)
            delta = u - a.geometry["x"], v - a.geometry["y"]
        else:
            x, y = px_to_norm(drag.start.x(), drag.start.y(), rect)
            u, v = px_to_norm(point.x(), point.y(), rect)
            delta = u - x, v - y
        return replace(a, geometry=translated_geometry(a, *delta)), delta

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        point = event.position()
        if self._pan_start is not None:
            self._pan_by(point - self._pan_start)
            self._pan_start = point
        elif self._polygon:
            self._hover = px_to_norm(point.x(), point.y(), self.content)
            self.update()
        elif self._drag and self.info and self.editable:
            self._preview, _ = self._change(self._drag, event)
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton and self._pan_start is not None:
            self._pan_by(event.position() - self._pan_start)
            self._pan_start = None
            return
        if event.button() != Qt.MouseButton.LeftButton or not self._drag:
            return
        drag = self._drag
        self._drag = self._preview = None
        self.update()
        if not self.info or not self.editable:
            return
        layer, delta = self._change(drag, event)
        if layer is None or layer == drag.layer:
            return
        if drag.layer is None:
            self.created.emit(layer.shape_type, dict(layer.geometry), dict(layer.style))
        elif drag.handle is None:
            self.moved.emit(*delta)
        else:
            self._display_change(layer)
            self.geometry_changed.emit(layer.annotation_id, dict(layer.geometry))
