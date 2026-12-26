"""集锦列表只发出重排请求，引用和顺序由核心层维护。"""

from PySide6.QtCore import QModelIndex, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QVBoxLayout, QWidget,
)

from app.core.annotations import clip_composed_duration_ms
from .clip_list import player_labels
from app.core.events import EVENT_TYPES
from app.core.models import Project
from app.core.timebase import format_time
from .asset_selector import asset_labels


class PlaylistView(QWidget):
    """支持拖动和按钮重排。位置从 0 开始，界面项号从 1 开始。"""

    moved = Signal(int, int)

    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        header = QHBoxLayout()
        self.title = QLabel()
        self.title.setObjectName("heading")
        self.play_button = QPushButton("连播")
        self.play_button.setToolTip("从头以 1× 连播   Shift+P")
        self.export_button = QPushButton("导出整集")
        self.export_button.setObjectName("primary")
        self.export_button.setToolTip("Ctrl+E")
        header.addWidget(self.title, 1)
        header.addWidget(self.play_button)
        header.addWidget(self.export_button)
        layout.addLayout(header)
        self.list = QListWidget()
        self.list.setAlternatingRowColors(True)
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setMinimumHeight(75)
        self.list.model().rowsMoved.connect(self._dragged)
        layout.addWidget(self.list, 1)
        controls = QHBoxLayout()
        self.add_button = QPushButton("加入   A")
        self.remove_button = QPushButton("移出")
        self.remove_button.setToolTip("聚焦集锦后按 Delete")
        self.up_button = QPushButton("↑")
        self.up_button.setToolTip("Alt+↑")
        self.down_button = QPushButton("↓")
        self.down_button.setToolTip("Alt+↓")
        for button in (self.add_button, self.remove_button, self.up_button,
                       self.down_button):
            controls.addWidget(button)
        controls.addStretch()
        controls.addWidget(QLabel("可拖动排序"))
        layout.addLayout(controls)
        self.list.currentRowChanged.connect(self._buttons)

    def _buttons(self, index: int) -> None:
        self.up_button.setEnabled(index > 0)
        self.down_button.setEnabled(0 <= index < self.list.count() - 1)
        self.remove_button.setEnabled(index >= 0)

    def _dragged(
        self, parent: QModelIndex, first: int, last: int,
        destination: QModelIndex, row: int,
    ) -> None:
        # Qt 的目标行是移动前的插入位置。此时不要重建拖动中的模型。
        self.moved.emit(first, row - 1 if row > first else row)

    def populate(self, project: Project, index: int | None = None) -> None:
        """保持当前选中项，或定位刚操作的项。"""
        if index is None:
            index = self.list.currentRow()
        self.list.clear()
        for _ in project.playlist_items:
            self.list.addItem(QListWidgetItem())
        self.describe(project)
        self.list.setCurrentRow(min(max(index, 0), self.list.count() - 1))
        self._buttons(self.list.currentRow())

    def describe(self, project: Project) -> None:
        """原位刷新文字，避免清空 Qt 正在处理的拖动选择。"""
        labels = asset_labels(project)
        clips = {c.clip_id: c for c in project.clips}
        events = {e.event_id: e for e in project.events}
        total_ms = 0
        for ref in project.playlist_items:
            clip = clips[ref.clip_id]
            event = events.get(clip.event_id)
            name = EVENT_TYPES[event.event_type].name if event else "手选"
            duration_ms = clip_composed_duration_ms(project, clip)
            total_ms += duration_ms
            players, full = player_labels(project, event)
            team = event.team if event else ""
            times = format_time(duration_ms)
            if duration_ms != clip.duration_ms:
                times = (f"{format_time(clip.duration_ms)} + "
                         f"{format_time(duration_ms - clip.duration_ms)} = {times}")
            item = self.list.item(ref.position)
            label = labels[clip.asset_id]
            item.setText(
                f"{ref.position + 1}   {name}   {team}   {players}   {label}\n{times}"
            )
            item.setToolTip(
                f"{team}  {full}\n{label}\n{format_time(clip.start_ms)} – {format_time(clip.end_ms)}"
            )
        self.title.setText(f"集锦   {self.list.count()}   ·   {format_time(total_ms)}")
        self._buttons(self.list.currentRow())
