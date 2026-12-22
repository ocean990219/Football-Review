"""数字事件按钮与当前事件的属性编辑器。"""

from collections.abc import Mapping

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QGridLayout, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from app.core.events import EVENT_TYPES, EventType
from app.core.models import Event, Project
from app.core.timebase import format_time
from .player_editor import PlayerEditor


class EventPanel(QWidget):
    """发出数字类别，或选中事件的新类别与备注。载入资料不触发编辑。"""

    marked = Signal(int)
    edited = Signal(int, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("events")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setMinimumWidth(350)
        self.setMaximumWidth(400)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(5)
        title = QLabel("事件标记")
        title.setObjectName("heading")
        layout.addWidget(title)
        grid = QGridLayout()
        grid.setVerticalSpacing(4)
        self.buttons: dict[int, QPushButton] = {}
        self.category = QComboBox()
        for index, (key, spec) in enumerate(EVENT_TYPES.items()):
            button = QPushButton(f"{key}   {spec.name}")
            button.setObjectName("goal" if key == 6 else "event")
            button.clicked.connect(lambda checked=False, k=key: self.marked.emit(k))
            self.buttons[key] = button
            grid.addWidget(button, *divmod(index, 2))
            self.category.addItem(spec.name, key)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        details = QHBoxLayout()
        self.point = QLabel()
        details.addWidget(self.point, 1)
        details.addWidget(self.category)
        self.delete_button = QPushButton("删除事件")
        details.addWidget(self.delete_button)
        layout.addLayout(details)
        self.players = PlayerEditor()
        layout.addWidget(self.players)
        self.note = QPlainTextEdit()
        self.note.setTabChangesFocus(True)
        self.note.setAccessibleName("事件备注")
        self.note.setMinimumHeight(54)
        layout.addWidget(self.note, 1)
        self.note.textChanged.connect(self._apply)
        self.category.currentIndexChanged.connect(self._apply)
        self.set_windows(EVENT_TYPES)
        self.set_marking_enabled(False)
        self.select(None)

    def set_windows(self, windows: Mapping[int, EventType]) -> None:
        """提示新标记将采用的实际时间窗。"""
        for key, button in self.buttons.items():
            spec = windows[key]
            button.setToolTip(
                f"按 {key} 标记{spec.name}，前取 {spec.before_ms // 1000} 秒，"
                f"后取 {spec.after_ms // 1000} 秒"
            )

    def set_marking_enabled(self, enabled: bool) -> None:
        """定位未确认、预览或片尾时统一禁用按钮。"""
        for button in self.buttons.values():
            button.setEnabled(enabled)

    def select(self, event: Event | None, project: Project = Project()) -> None:
        """切换到所选事件，没有关联事件时禁用属性区。"""
        self.point.setText(format_time(event.at_ms) if event else "未选中事件")
        self.delete_button.setEnabled(event is not None)
        self.players.select(event, project)
        with QSignalBlocker(self.category), QSignalBlocker(self.note):
            self.category.setEnabled(event is not None)
            self.note.setEnabled(event is not None)
            self.note.setPlaceholderText(
                "填写事件备注，按 Tab 结束输入" if event else "选中事件后，在这里填写备注"
            )
            self.category.setCurrentIndex(
                self.category.findData(event.event_type) if event else -1
            )
            self.note.setPlainText(event.note if event else "")

    def _apply(self) -> None:
        if self.category.currentIndex() >= 0:
            self.edited.emit(self.category.currentData(), self.note.toPlainText())
