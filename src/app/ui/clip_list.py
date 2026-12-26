"""片段库。筛选和当前行与集锦引用分开维护。"""

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHeaderView, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.core.annotations import clip_composed_duration_ms
from app.core.events import EVENT_TYPES
from app.core.filters import filter_clips
from .asset_selector import asset_labels
from app.core.models import Clip, Event, Project
from app.core.timebase import format_time


def player_labels(project: Project, event: Event | None) -> tuple[str, str]:
    """显示前三名球员，悬停展开全部号码与姓名。"""
    players = [p for p in project.event_players if event and p.event_id == event.event_id]
    labels = [str(p.shirt_no) if p.shirt_no is not None else p.name for p in players]
    short = "、".join(labels[:3]) or "—"
    if len(labels) > 3:
        short += f" +{len(labels) - 3}"
    full = "、".join((f"{p.shirt_no} " if p.shirt_no is not None else "") + p.name
                    for p in players)
    return short, full.strip() or "—"


class ClipList(QWidget):
    """区分程序选中新标记和用户点击回看，前者不改变播放位置。"""

    filter_changed = Signal()
    filters_cleared = Signal()
    selection_changed = Signal()
    locate_requested = Signal()
    preview_requested = Signal()
    export_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.title = QLabel()
        self.title.setObjectName("heading")
        self._rows: tuple[Clip, ...] = ()
        self.loop = QPushButton("循环   L")
        self.loop.setCheckable(True)
        self.preview_button = QPushButton("预览所选   P")
        self.export_button = QPushButton("导出单段   Ctrl+Shift+E")
        self.export_button.setObjectName("primary")
        self.preview_button.clicked.connect(self.preview_requested)
        self.export_button.clicked.connect(self.export_requested)
        row.addWidget(self.title, 1)
        row.addWidget(self.loop)
        row.addWidget(self.preview_button)
        row.addWidget(self.export_button)
        layout.addLayout(row)
        filters = QHBoxLayout()
        self.team = QLineEdit()
        self.team.setPlaceholderText("球队")
        self.player = QLineEdit()
        self.player.setPlaceholderText("号码或姓名")
        self.category = QComboBox()
        self.category.addItem("全部事件", None)
        for key, spec in EVENT_TYPES.items():
            self.category.addItem(spec.name, key)
        self.clear_button = QPushButton("清除筛选")
        self.clear_button.setEnabled(False)
        self.clear_button.clicked.connect(self.reset_filters)
        self.clear_button.clicked.connect(self.filters_cleared)
        self.team.textChanged.connect(self.filter_changed)
        self.player.textChanged.connect(self.filter_changed)
        self.category.currentIndexChanged.connect(self.filter_changed)
        for control in (self.team, self.player, self.category, self.clear_button):
            filters.addWidget(control)
        layout.addLayout(filters)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels([
            "事件", "球队", "球员", "素材", "入点–出点", "成片时长", "标注/定格",
        ])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header = self.table.horizontalHeader()
        for column in (4, 5, 6):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.table.cellClicked.connect(lambda *_: self.locate_requested.emit())
        self.table.cellDoubleClicked.connect(lambda *_: self.preview_requested.emit())
        self.table.setMinimumHeight(74)
        layout.addWidget(self.table)

    @property
    def selected_row(self) -> int:
        """返回实际选中行，清空选择时为 -1。"""
        return self.table.currentRow() if self.table.selectedItems() else -1

    @property
    def selected(self) -> Clip | None:
        """按筛选后的映射返回当前片段，未选中时返回 None。"""
        index = self.selected_row
        return self._rows[index] if index >= 0 else None

    def reset_filters(self) -> None:
        """一次性清除所有条件。"""
        with (QSignalBlocker(self.team), QSignalBlocker(self.player),
              QSignalBlocker(self.category)):
            self.team.clear()
            self.player.clear()
            self.category.setCurrentIndex(0)
        self.filter_changed.emit()

    def _write(
        self, index: int, clip: Clip, event: Event | None, label: str, project: Project,
    ) -> None:
        players, full = player_labels(project, event)
        drawings = sum(a.clip_id == clip.clip_id for a in project.annotations)
        freezes = sum(f.clip_id == clip.clip_id for f in project.freeze_frames)
        values = (
            EVENT_TYPES[event.event_type].name if event else "手选",
            (event.team if event else "") or "—", players, label,
            f"{format_time(clip.start_ms)}–{format_time(clip.end_ms)}",
            format_time(clip_composed_duration_ms(project, clip)),
            f"✎{drawings}  ❄{freezes}",
        )
        for column, text in enumerate(values):
            item = QTableWidgetItem(text)
            item.setToolTip(full if column == 2 else text)
            if column == 0 and event:
                item.setToolTip(f"{text} · 事件点 {format_time(event.at_ms)}")
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(index, column, item)

    def populate(self, project: Project, clip_id: int | None = None) -> None:
        """刷新筛选结果，优先定位指定片段。行号不能用作项目下标。"""
        events = {e.event_id: e for e in project.events}
        labels = asset_labels(project)
        self._rows = filter_clips(
            project, team=self.team.text(), player=self.player.text(),
            event_type=self.category.currentData(),
        )
        count = sum((bool(self.team.text().strip()), bool(self.player.text().strip()),
                     self.category.currentData() is not None))
        self.clear_button.setEnabled(bool(count))
        self.clear_button.setText(f"清除筛选 ({count})" if count else "清除筛选")
        row = -1
        with QSignalBlocker(self.table):
            self.table.setCurrentCell(-1, -1)
            self.table.clearSelection()
            self.table.setRowCount(len(self._rows))
            for index, clip in enumerate(self._rows):
                self._write(index, clip, events.get(clip.event_id), labels[clip.asset_id], project)
                if clip.clip_id == clip_id:
                    row = index
            if self._rows and row >= 0:
                self.table.setCurrentCell(row, 0)
        self.title.setText(f"片段库   {len(self._rows)} / {len(project.clips)}")
        self.selection_changed.emit()
