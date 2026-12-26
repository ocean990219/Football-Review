"""单工作区的战术标注面板。仅保存选择和会话历史，数据归属项目快照。"""

from dataclasses import replace
from time import time_ns

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QSizePolicy, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from app.core.annotations import (
    add_annotation, add_freeze_frame, delete_annotation, delete_freeze_frame,
    translated_geometry, update_annotation, update_freeze_frame,
)
from app.core.clips import create_manual_clip
from app.core.geometry import px_to_norm
from app.core.models import Annotation, Clip, FreezeFrame, Project
from app.core.timebase import format_time
from .overlay import TOOLS
from .player_view import PlayerView


_DEFAULT_STYLE = {
    "color": "#ffdc38", "width": 5, "opacity": 1.0, "font_size": 18, "zoom": 2.0,
}


class _StyleControls(QWidget):
    """样式按钮不抢走画布文字的焦点。选中旧图形时只回显，不改绘图偏好。"""

    edited = Signal(dict)

    def __init__(self) -> None:
        super().__init__()
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        self.options = {}
        for row, (key, title, items) in enumerate((
            ("color", "配色", (("明黄", "#ffdc38"), ("青蓝", "#24cfff"),
                             ("品红", "#ff53af"), ("翠绿", "#39e698"),
                             ("亮橙", "#ff9438"), ("纯白", "#ffffff"))),
            ("width", "线宽", (("细", 3), ("中", 5), ("粗", 8))),
            ("font_size", "字号", (("小 14", 14), ("中 18", 18),
                                  ("大 24", 24), ("特大 32", 32))),
            ("zoom", "倍率", tuple((f"{n:.1f}×", n) for n in (1.5, 2.0, 2.5, 3.0))),
        )):
            grid.addWidget(QLabel(title), row, 0)
            buttons = self.options[key] = {}
            line = QHBoxLayout()
            line.setSpacing(3)
            for label, value in items:
                button = QPushButton(label)
                button.setCheckable(True)
                button.setStyleSheet("padding: 3px; font-size: 13px;")
                if key == "color":
                    button.setStyleSheet(f"""
                        QPushButton {{ background: {value}; color: #152d44; padding: 3px;
                                       font-size: 12px; border: 2px solid #cad6df; }}
                        QPushButton:checked {{ border-color: #152d44; font-weight: bold; }}
                    """)
                buttons[value] = button
                button.clicked.connect(lambda _, k=key, v=value: self._choose(k, v))
                line.addWidget(button, 1)
            grid.addLayout(line, row, 1, 1, 2)
        self.opacity = QSlider(Qt.Orientation.Horizontal)
        self.opacity.setRange(0, 100)
        self.percent = QLabel()
        self.percent.setMinimumWidth(self.percent.fontMetrics().horizontalAdvance("100%"))
        grid.addWidget(QLabel("不透明度"), 4, 0)
        grid.addWidget(self.opacity, 4, 1)
        grid.addWidget(self.percent, 4, 2)
        self.opacity.valueChanged.connect(self._opacity)
        for widget in (*self.findChildren(QPushButton), self.opacity):
            widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            widget.setProperty("annotationStyle", True)

    def _opacity(self, value: int) -> None:
        self.percent.setText(f"{value}%")
        self.edited.emit({"opacity": value / 100})

    def _choose(self, key: str, value: object) -> None:
        for option, button in self.options[key].items():
            button.setChecked(option == value)
        self.edited.emit({key: value})

    def display(self, style: dict) -> None:
        """兼容早期项目省略的渲染参数。"""
        for key, buttons in self.options.items():
            for value, button in buttons.items():
                button.setChecked(style.get(key, _DEFAULT_STYLE[key]) == value)
        with QSignalBlocker(self.opacity):
            self.opacity.setValue(round(style.get("opacity", 1.0) * 100))
        self.percent.setText(f"{self.opacity.value()}%")


class TacticsPanel(QWidget):
    changed = Signal(object)
    activated = Signal()
    message = Signal(str)
    locate_requested = Signal(int)

    def __init__(self, player: PlayerView) -> None:
        super().__init__()
        self.player = player
        self.canvas = player.canvas
        self.project = Project()
        self.clip: Clip | None = None
        self._undo, self._redo = [], []
        self._clip_layers = ()
        self._layers = ()
        self._choosing = False
        self._opacity_drag: int | None = None
        self._players = ()
        self.canvas.set_style(_DEFAULT_STYLE)
        layout = QVBoxLayout(self)
        layout.setSpacing(5)
        heading = QHBoxLayout()
        self.title = QLabel("原片绘图")
        self.title.setObjectName("heading")
        heading.addWidget(self.title, 1)
        self.fit = QPushButton("适应窗口")
        self.fit.clicked.connect(self.canvas.fit_to_window)
        heading.addWidget(self.fit)
        layout.addLayout(heading)
        self.mode = QComboBox()
        layout.addWidget(self.mode)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        row = QHBoxLayout()
        self.insert = QPushButton("❄ 插入定格 (F)")
        self.insert.setObjectName("primary")
        self.delete_freeze = QPushButton("删除定格")
        self.enabled = QCheckBox("启用")
        row.addWidget(self.insert)
        row.addWidget(self.delete_freeze)
        row.addWidget(self.enabled)
        layout.addLayout(row)
        self.duration = QSpinBox()
        self.duration.setRange(500, 30000)
        self.duration.setSingleStep(100)
        self.duration.setPrefix("定格时长   ")
        self.duration.setSuffix(" ms")
        self.duration.setKeyboardTracking(False)
        self.freeze_options = QWidget()
        options = QVBoxLayout(self.freeze_options)
        options.setContentsMargins(0, 0, 0, 0)
        options.addWidget(self.duration)
        self.presets = {}
        times = QHBoxLayout()
        for n in (1, 2, 3, 5, 8):
            button = QPushButton(f"{n}s")
            button.clicked.connect(lambda _, t=n: self.duration.setValue(t * 1000))
            self.presets[n] = button
            times.addWidget(button)
        options.addLayout(times)
        layout.addWidget(self.freeze_options)
        self.styles = _StyleControls()
        self.styles.edited.connect(self._style)
        self.styles.opacity.sliderReleased.connect(self._end_opacity)
        layout.addWidget(self.styles)
        self.chips = QGridLayout()
        self.player_buttons = {}
        layout.addLayout(self.chips)
        layout.addWidget(QLabel("图层  ·  顶层在上"))
        self.layers = QListWidget()
        self.layers.setMinimumHeight(72)
        layout.addWidget(self.layers, 1)
        controls = QHBoxLayout()
        self.visibility = QPushButton("隐藏")
        self.lock = QPushButton("锁定")
        self.up = QPushButton("上移")
        self.down = QPushButton("下移")
        self.duplicate = QPushButton("复制")
        self.remove = QPushButton("删除标注")
        for button, action in (
            (self.visibility, "visibility"), (self.lock, "lock"),
            (self.up, "up"), (self.down, "down"),
            (self.duplicate, "duplicate"), (self.remove, "delete"),
        ):
            button.setStyleSheet("padding: 4px;")
            controls.addWidget(button)
            button.clicked.connect(lambda _, name=action: self.command(name))
        layout.addLayout(controls)
        self.hint = QLabel(
            "导入视频后可直接用左侧工具画图，未选片段时将自动创建手选片段。"
            "在所选片段外落笔也会自动建段。原片叠加默认持续 3 秒。"
        )
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        player.tools.chosen.connect(self.choose)
        self.canvas.created.connect(self._create)
        self.canvas.selected.connect(self._select)
        self.canvas.moved.connect(self._move)
        self.canvas.geometry_changed.connect(self._geometry)
        self.canvas.text_edited.connect(self._text)
        self.canvas.command.connect(self.command)
        self.canvas.failed.connect(self.message)
        self.canvas.interaction.connect(player.pause)
        self.layers.currentRowChanged.connect(self._row)
        self.insert.clicked.connect(self.insert_freeze)
        player.freeze_button.clicked.connect(self.insert_freeze)
        player.compare_button.pressed.connect(self.begin_comparison)
        player.compare_button.released.connect(self.end_comparison)
        player.timeline.seek_requested.connect(self._seek)
        player.timeline.layer_pressed.connect(self._timeline_layer)
        player.timeline.freeze_clicked.connect(self._timeline_freeze)
        player.timeline.interval_changed.connect(self._interval)
        player.span_clip.clicked.connect(self._span_clip)
        self.delete_freeze.clicked.connect(self._delete_freeze)
        self.enabled.clicked.connect(lambda checked: self._update(enabled=checked))
        self.duration.valueChanged.connect(self._duration)
        player.frame_changed.connect(self.present)

    @property
    def freeze(self) -> FreezeFrame | None:
        key = self.mode.currentData()
        return next((f for f in self.project.freeze_frames if f.freeze_id == key), None)

    @property
    def selected(self) -> Annotation | None:
        key = self.canvas.selected_id
        return next((a for a in self._layers if a.annotation_id == key), None)

    def reset(self) -> None:
        """切换项目或删除片段时清空历史，避免编号复用。"""
        self._undo.clear()
        self._redo.clear()
        self._end_opacity()
        self.end_comparison()
        self.clip = None
        self.canvas.selected_id = None
        self.canvas.cancel()
        self.choose("select")

    def bind(self, project: Project, clip: Clip | None) -> None:
        """刷新项目与选中片段，不改变原片播放位置。"""
        if self.clip == clip and self.project is project and self.mode.count():
            self.present()
            return
        mode = self.mode.currentData()
        if not self.clip or not clip or self.clip.clip_id != clip.clip_id:
            mode = None
            self.canvas.selected_id = None
            self.canvas.cancel()
        self.project, self.clip = project, clip
        self.title.setText(f"片段 #{clip.clip_id}" if clip else "原片绘图")
        self._refresh_players()
        layers = tuple(sorted(
            (a for a in project.annotations if clip and a.clip_id == clip.clip_id),
            key=lambda a: (a.z_index, a.annotation_id), reverse=True))
        freezes = tuple(sorted(
            (f for f in project.freeze_frames if clip and f.clip_id == clip.clip_id),
            key=lambda f: f.at_ms))
        self._clip_layers = layers
        self.player.timeline.bind(clip, layers, freezes)
        with QSignalBlocker(self.mode):
            self.mode.clear()
            self.mode.addItem("原片播放叠加", None)
            for f in freezes:
                state = "" if f.is_effective(clip) else "  ·  已停用" if not f.enabled else "  ·  越界"
                self.mode.addItem(f"定格讲解   {format_time(f.at_ms)}{state}", f.freeze_id)
            self.mode.setCurrentIndex(max(0, self.mode.findData(mode)))
        self._refresh()

    def _mode_changed(self) -> None:
        self.canvas.selected_id = None
        self.canvas.cancel()
        f = self.freeze
        if f and self.clip:
            self._choosing = True
            try:
                if (self.player.asset_id == self.clip.asset_id and self.player.ready
                        and self.player.position_ms == f.at_ms):
                    self.player.pause()
                else:
                    self.locate_requested.emit(f.at_ms)
            finally:
                self._choosing = False
        self._refresh()

    def _refresh(self) -> None:
        f = self.freeze
        self.freeze_options.setVisible(f is not None)
        for widget in (self.enabled, self.delete_freeze, self.duration, *self.presets.values()):
            widget.setEnabled(f is not None)
        self.enabled.setChecked(bool(f and f.enabled))
        with QSignalBlocker(self.duration):
            self.duration.setValue(f.duration_ms if f else 3000)
        mode = self.mode.currentData()
        self._layers = tuple(a for a in self._clip_layers if a.freeze_id == mode)
        with QSignalBlocker(self.layers):
            self.layers.clear()
            row = -1
            for k, a in enumerate(self._layers):
                name = TOOLS.get(a.shape_type, "路线")
                if a.shape_type == "text":
                    name = a.geometry.get("text", name)
                label = f"{'●' if a.visible else '○'}   {'[锁] ' if a.locked else ''}{name}"
                if not f:
                    label += f"   {format_time(a.show_start_ms)}–{format_time(a.show_end_ms)}"
                self.layers.addItem(QListWidgetItem(label))
                if self.canvas.selected_id == a.annotation_id:
                    row = k
            self.layers.setCurrentRow(row)
        self._row(row)
        self.present()

    def _row(self, row: int) -> None:
        a = self._layers[row] if row >= 0 else None
        self.canvas.selected_id = a.annotation_id if a else None
        editable = a is not None and not a.locked
        for widget in (self.visibility, self.duplicate, self.remove):
            widget.setEnabled(editable)
        self.visibility.setText("显示" if a and not a.visible else "隐藏")
        self.lock.setEnabled(a is not None)
        self.lock.setText("解锁" if a and a.locked else "锁定")
        self.up.setEnabled(editable and row > 0)
        self.down.setEnabled(editable and row < len(self._layers) - 1)
        self.player.timeline.select(self.canvas.selected_id, self.mode.currentData())
        self.player.span_clip.setEnabled(editable and a.freeze_id is None)
        self.styles.setEnabled(a is None or not a.locked)
        style = self.canvas.current_style
        if a:
            style = {"zoom": a.geometry.get("zoom", 2), **a.style}
        self.styles.display(style)
        self.canvas.update()

    def _select(self, key: int | None) -> None:
        self.activated.emit()
        self.layers.setCurrentRow(next((i for i, a in enumerate(self._layers)
                                        if a.annotation_id == key), -1))

    def _refresh_players(self) -> None:
        players = tuple(p for p in self.project.event_players
                        if self.clip and p.event_id == self.clip.event_id)
        if self._players == players:
            return
        self._players = players
        for button in self.player_buttons.values():
            self.chips.removeWidget(button)
            button.hide()
            button.deleteLater()
        self.player_buttons.clear()
        for index, p in enumerate(players):
            label = (f"{p.shirt_no} " if p.shirt_no is not None else "") + p.name
            label = label.strip()
            button = QPushButton("+ " + label.replace("&", "&&"))
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setToolTip(f"添加球员标  {label}")
            button.setStyleSheet("padding: 3px; border-radius: 10px; color: #075e50;")
            button.clicked.connect(lambda _, name=label: self._add_player(name))
            self.player_buttons[p.player_id] = button
            self.chips.addWidget(button, index // 3, index % 3)

    def _add_player(self, name: str) -> None:
        if not self.canvas.editable or not self._in_selected_clip(self.player.position_ms):
            self.message.emit(self.canvas.disabled_reason or "请先定位到所选片段内再添加球员标")
            return
        self.player.pause()
        self.canvas.cancel()
        center = self.canvas.rect().center()
        x, y = px_to_norm(center.x(), center.y(), self.canvas.content)
        self._create("text", {"x": x, "y": y, "text": name}, self.canvas.current_style)
        self.canvas.setFocus()

    def _geometry(self, key: int, geometry: dict) -> None:
        self._edit_layer(key, geometry=geometry)

    def _text(self, key: int, text: str, style: dict) -> None:
        a = self.selected
        if a and a.annotation_id == key:
            self._edit_layer(key, geometry={**a.geometry, "text": text}, style=style)

    def _edit_layer(self, key: int, **changes: object) -> None:
        a = self.selected
        if a and not a.locked and a.annotation_id == key and not self.player.previewing:
            self._commit(update_annotation(self.project, key, **changes))

    def _style(self, change: dict) -> None:
        self.canvas.set_style(change)
        a = self.selected
        if not a or a.locked or self.canvas.editing_text:
            return
        project = update_annotation(self.project, a.annotation_id, style={**a.style, **change})
        sliding = "opacity" in change and self.styles.opacity.isSliderDown()
        self._commit(project, slider_key=a.annotation_id if sliding else None)

    def _end_opacity(self) -> None:
        if (self._opacity_drag is not None and self._undo
                and self._undo[-1][1] == self.project.annotations):
            self._undo.pop()
        self._opacity_drag = None

    def _timeline_layer(self, key: int) -> None:
        self.player.pause()
        self.mode.setCurrentIndex(0)
        self._select(key)

    def _timeline_freeze(self, key: int) -> None:
        self.activated.emit()
        self.player.pause()
        self.mode.setCurrentIndex(self.mode.findData(key))

    def _seek(self, at_ms: int) -> None:
        self.mode.setCurrentIndex(0)
        self.locate_requested.emit(at_ms)

    def _interval(self, key: int, start_ms: int, end_ms: int) -> None:
        if self.mode.currentIndex() == 0:
            self._edit_layer(key, show_start_ms=start_ms, show_end_ms=end_ms)

    def _span_clip(self) -> None:
        a = self.selected
        if a and self.clip:
            self._interval(a.annotation_id, self.clip.start_ms, self.clip.end_ms)

    def begin_comparison(self) -> None:
        """仅切换显示，不改变选择、原片位置及用户的图层显隐。"""
        self.canvas.comparing = True
        self.present()
        self.canvas.update()

    def end_comparison(self) -> None:
        """松手或失焦时恢复当前帧的图层。"""
        if self.canvas.comparing:
            self.canvas.comparing = False
            self.present()
            self.canvas.update()

    def escape(self) -> bool:
        """每次只退出一级，均未命中时交还原有 I/O 快捷键。"""
        if self.player.timeline.dragging:
            self.player.timeline.cancel()
        elif self.canvas.dragging or self.canvas.editing_text:
            self.canvas.cancel()
            self._row(self.layers.currentRow())
            self.canvas.setFocus()
        elif self.selected:
            self.layers.setCurrentRow(-1)
        elif self.canvas.tool != "select":
            self.choose("select")
        else:
            return False
        return True

    def present(self) -> None:
        """仅依照播放器确认的位置决定当前层。预览全程读取启动时的快照。"""
        player = self.player
        session = player.session
        clip = session.segment if session.active else self.clip
        at = player.position_ms
        same = bool(clip and (clip.asset.asset_id if session.active else clip.asset_id)
                    == player.asset_id)
        same_clip = same and self.clip and clip.clip_id == self.clip.clip_id
        player.timeline.set_position(at if same_clip else None)
        inside = same and clip.start_ms <= at < clip.end_ms
        self.insert.setEnabled(player.can_mark)
        self.insert.setToolTip(player.marking_hint)
        if session.active:
            layers = clip.annotations if clip else ()
            f = session.holding
        else:
            layers = reversed(self._layers)
            f = self.freeze
            if (f and not self._choosing and player.ready and not player.previewing
                    and (not same or at != f.at_ms)):
                self.mode.setCurrentIndex(0)
                return
        # 片段范围决定已存图层的显示，落笔时才按需创建归属片段。
        inactive = f is not None and not f.is_effective(clip)
        self.canvas.editable = player.can_mark and not inactive
        self.canvas.disabled_reason = player.marking_hint or (
            "当前定格已停用或越界，请先启用或切回原片播放叠加" if inactive else ""
        )
        if not inside or inactive:
            visible = ()
        elif f:
            visible = tuple(a for a in layers if a.visible and a.freeze_id == f.freeze_id)
        else:
            visible = tuple(a for a in layers if a.visible and a.freeze_id is None
                            and a.show_start_ms <= at < a.show_end_ms)
        self.canvas.show_layers(visible)

    def _commit(self, project: Project, *, slider_key: int | None = None) -> None:
        if project == self.project:
            return
        if slider_key is None or slider_key != self._opacity_drag:
            index = self.layers.currentRow()
            key = self._layers[index].annotation_id if index >= 0 else None
            self._undo.append((self.project.freeze_frames, self.project.annotations, key))
        self._opacity_drag = slider_key
        self._redo.clear()
        self.changed.emit(project)

    def _duration(self, ms: int) -> None:
        rounded = (ms + 50) // 100 * 100
        if rounded != ms:
            self.duration.setValue(rounded)
        else:
            self._update(duration_ms=ms)

    def _update(self, **changes: object) -> None:
        if self.freeze:
            self._commit(update_freeze_frame(self.project, self.freeze.freeze_id, **changes))

    def _delete_freeze(self) -> None:
        if self.freeze:
            self._commit(delete_freeze_frame(self.project, self.freeze.freeze_id))

    def _in_selected_clip(self, at_ms: int) -> bool:
        clip = self.clip
        return (clip is not None and clip.asset_id == self.player.asset_id
                and clip.start_ms <= at_ms < clip.end_ms)

    def _drawing_target(self, at_ms: int, created_at_ms: int) -> tuple[Project, Clip]:
        """先在临时快照中建段，标注或定格通过校验后一起提交。"""
        if self._in_selected_clip(at_ms):
            return self.project, self.clip
        asset = self.project.asset(self.player.asset_id)
        project = create_manual_clip(
            self.project, asset.asset_id, max(0, at_ms - 5000),
            min(asset.duration_ms, at_ms + 10000), created_at_ms,
        )
        return project, project.clips[-1]

    def insert_freeze(self) -> None:
        """F 暂停并定位已有定格，同一时刻不会重复创建。"""
        if not self.player.can_mark:
            self.message.emit(self.player.marking_hint)
            return
        self.player.pause()
        self.activated.emit()
        at = self.player.position_ms
        now = time_ns() // 1_000_000
        try:
            project, clip = self._drawing_target(at, now)
            found = next((f for f in project.freeze_frames
                          if f.clip_id == clip.clip_id and f.at_ms == at), None)
            if not found:
                project = add_freeze_frame(project, clip.clip_id, at, 3000, now)
                found = project.freeze_frames[-1]
        except ValueError as exc:
            self.message.emit(f"无法插入定格。{exc}")
            return
        self._commit(project)
        self.mode.setCurrentIndex(self.mode.findData(found.freeze_id))

    def choose(self, tool: str) -> None:
        """选择工具，绘制完保持选择以便连续操作。"""
        self.canvas.tool = tool
        self.player.tools.buttons[tool].setChecked(True)
        if tool != "select":
            self.activated.emit()
        self.canvas.setFocus()
        self.canvas.update()

    def _create(self, shape: str, geometry: dict, style: dict) -> None:
        if not self.canvas.editable:
            self.message.emit(self.canvas.disabled_reason)
            return
        at = self.player.position_ms
        if shape == "player":
            names = [(f"{p.shirt_no} " if p.shirt_no is not None else "") + p.name
                     for p in self._players]
            if not names:
                self.message.emit("请先在事件标记中关联球员")
                return
            if not self._in_selected_clip(at):
                self.message.emit("请先定位到所选片段内再添加球员标")
                return
            geometry["text"] = "、".join(n.strip() for n in names)
            shape = "text"
        now = time_ns() // 1_000_000
        try:
            project, clip = self._drawing_target(at, now)
            mode = self.mode.currentData() if clip == self.clip else None
            project = add_annotation(
                project, clip.clip_id, shape, geometry, style, now,
                freeze_id=mode, show_start_ms=at if mode is None else None,
                show_end_ms=min(at + 3000, clip.end_ms) if mode is None else None,
            )
        except ValueError as exc:
            self.message.emit(f"无法添加标注。{exc}")
            return
        self._commit(project)
        self._select(project.annotations[-1].annotation_id)

    def _move(self, dx: int, dy: int) -> None:
        a = self.selected
        if a and not a.locked:
            self._commit(update_annotation(self.project, a.annotation_id,
                                           geometry=translated_geometry(a, dx, dy)))

    def command(self, action: str) -> None:
        """执行图层操作，撤销只替换战术数据，不回滚其它编辑。"""
        if self.player.previewing:
            return
        if action in ("undo", "redo"):
            self._end_opacity()
            source, dest = ((self._undo, self._redo) if action == "undo"
                            else (self._redo, self._undo))
            if source:
                dest.append((self.project.freeze_frames, self.project.annotations,
                             self.canvas.selected_id))
                freezes, annotations, self.canvas.selected_id = source.pop()
                self.changed.emit(replace(self.project, freeze_frames=freezes,
                                          annotations=annotations))
            return
        a = self.selected
        if not a:
            return
        if action == "lock":
            self._commit(update_annotation(self.project, a.annotation_id, locked=not a.locked))
            return
        if a.locked:
            return
        if action == "delete":
            self._commit(delete_annotation(self.project, a.annotation_id))
        elif action == "duplicate":
            project = add_annotation(
                self.project, a.clip_id, a.shape_type, translated_geometry(a, 150, 150),
                a.style, time_ns() // 1_000_000, freeze_id=a.freeze_id,
                show_start_ms=a.show_start_ms, show_end_ms=a.show_end_ms,
            )
            self.canvas.selected_id = project.annotations[-1].annotation_id
            self._commit(project)
        elif action == "visibility":
            self._commit(update_annotation(self.project, a.annotation_id, visible=not a.visible))
        elif action in ("top", "bottom"):
            z = self._layers[0].z_index + 1 if action == "top" else self._layers[-1].z_index - 1
            self._commit(update_annotation(self.project, a.annotation_id, z_index=z))
        elif action in ("up", "down"):
            row = self.layers.currentRow()
            other = row + (-1 if action == "up" else 1)
            if 0 <= other < len(self._layers):
                ordered = list(self._layers)
                ordered[row], ordered[other] = ordered[other], ordered[row]
                # 尽量只交换相邻两层。旧项目若有同级，则在当前归属内消除并列。
                levels = [layer.z_index for layer in self._layers]
                if len(set(levels)) != len(levels):
                    levels = range(len(ordered) - 1, -1, -1)
                indices = {layer.annotation_id: z for layer, z in zip(ordered, levels)
                           if layer.z_index != z}
                self._commit(replace(self.project, annotations=tuple(
                    replace(layer, z_index=indices[layer.annotation_id])
                    if layer.annotation_id in indices else layer
                    for layer in self.project.annotations
                )))
