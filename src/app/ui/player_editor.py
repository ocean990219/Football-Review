"""所选事件的球队、标签与逐条确认的球员关联。"""

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QInputMethodEvent, QKeyEvent
from PySide6.QtWidgets import (
    QComboBox, QGridLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QWidget,
)

from app.core.events import update_event
from app.core.models import Event, Project
from app.core.players import (
    PlayerConflict, add_player, remove_player, suggest_players,
)


def _field(placeholder: str) -> QLineEdit:
    edit = QLineEdit()
    edit.setPlaceholderText(placeholder)
    edit.setAccessibleName(placeholder)
    return edit


def _display(field: QLineEdit, value: str) -> None:
    with QSignalBlocker(field):
        field.setText(value)


def _label(number: int | None, name: str) -> str:
    return f"{number} 号  {name}".rstrip() if number is not None else name


class PlayerEditor(QWidget):
    """编辑事件资料，成功后发出新项目。核对期间不写入冲突内容。"""

    changed = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project = Project()
        self._event_id: int | None = None
        self._composing: QObject | None = None
        self.team = _field("球队")
        self.tags = _field("标签，用逗号分隔")
        self.number = _field("号码")
        self.number.setToolTip("球衣号码 0–999，可用全角数字")
        self.name = _field("姓名")
        self.add_button = QPushButton("加入")
        self.add_button.setToolTip("确认加入本事件，号码和姓名至少填写一项")
        self.suggestions = QComboBox()
        self.suggestions.setAccessibleName("本场球员联想")
        self.suggestions.setPlaceholderText("按号码或姓名查找")
        self.suggestions.setToolTip("输入时按 ↓ 选择，回车带入，再点加入")
        self.suggestions.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon,
        )
        self.pick_button = QPushButton("带入")
        self.entries = QListWidget()
        self.entries.setAccessibleName("已关联的球员")
        self.entries.setFixedHeight(54)
        self.remove_button = QPushButton("移除")
        self.remove_button.setToolTip("仅移除本事件中的选中球员")
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        grid.addWidget(self.team, 0, 0, 1, 2)
        grid.addWidget(self.tags, 0, 2, 1, 2)
        grid.addWidget(self.number, 1, 0, 1, 2)
        grid.addWidget(self.name, 1, 2)
        grid.addWidget(self.add_button, 1, 3)
        grid.addWidget(QLabel("联想"), 2, 0)
        grid.addWidget(self.suggestions, 2, 1, 1, 2)
        grid.addWidget(self.pick_button, 2, 3)
        grid.addWidget(QLabel("球员"), 3, 0)
        grid.addWidget(self.entries, 3, 1, 1, 2)
        grid.addWidget(self.remove_button, 3, 3)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 2)

        self.team.textChanged.connect(self._team_edited)
        self.team.editingFinished.connect(self._commit_team)
        self.tags.textChanged.connect(self._edit_tags)
        self.tags.editingFinished.connect(self._show_tags)
        for field in (self.number, self.name):
            field.textChanged.connect(self._suggest)
            field.installEventFilter(self)
        self.suggestions.activated.connect(self._pick)
        self.pick_button.clicked.connect(self._pick)
        self.add_button.clicked.connect(self._add)
        self.entries.currentRowChanged.connect(self._enable_remove)
        self.remove_button.clicked.connect(self._remove)
        self.select(None, self._project)

    def set_project(self, project: Project) -> None:
        """接收其它控件刚提交的版本，保持当前焦点、光标与输入。"""
        self._project = project

    def select(self, event: Event | None, project: Project) -> None:
        """只在切换事件时重新载入全部输入，防止失焦事件误写到新选择。"""
        self._event_id = None
        self.set_project(project)
        _display(self.team, event.team if event else "")
        _display(self.tags, "，".join(event.tags) if event else "")
        self._clear_entry()
        self.setEnabled(event is not None and event in project.events)
        self._event_id = event.event_id if event else None
        self._show_entries()

    def _publish(self, project: Project) -> None:
        if project is not self._project:
            self._project = project
            self.changed.emit(project)

    def _show_entries(self) -> None:
        self.entries.clear()
        for player in self._project.event_players:
            if player.event_id == self._event_id:
                item = QListWidgetItem(_label(player.shirt_no, player.name))
                item.setData(Qt.ItemDataRole.UserRole, player.player_id)
                item.setToolTip(item.text())
                self.entries.addItem(item)
        self.entries.setCurrentRow(self.entries.count() - 1)
        self._enable_remove()

    def _enable_remove(self) -> None:
        self.remove_button.setEnabled(self.entries.currentRow() >= 0)

    def _team_edited(self, text: str) -> None:
        self._suggest("")
        if self._event_id is None:
            return
        try:
            project = update_event(self._project, self._event_id, team=text)
        except PlayerConflict:
            # 换队要等完整输入后再询问，避免每输入一个字就弹窗。
            return
        self._publish(project)

    def _commit_team(self) -> None:
        self._change_team(self.team.text())

    def _change_team(
        self, team: str, *, confirmed: bool = False,
        after: Callable[[], None] | None = None,
    ) -> None:
        if self._event_id is None:
            return
        try:
            project = update_event(
                self._project, self._event_id, team=team, confirmed=confirmed,
            )
        except PlayerConflict as exc:
            _display(self.team, self._project.event(self._event_id).team)
            self._confirm(
                str(exc), lambda: self._change_team(team, confirmed=True, after=after),
            )
            return
        _display(self.team, project.event(self._event_id).team)
        if after:
            after()
        self._publish(project)

    def _edit_tags(self, text: str) -> None:
        if self._event_id is not None:
            self._publish(update_event(self._project, self._event_id, tags=text))

    def _show_tags(self) -> None:
        if self._event_id is not None:
            _display(self.tags, "，".join(self._project.event(self._event_id).tags))

    def _clear_entry(self) -> None:
        _display(self.number, "")
        _display(self.name, "")
        self._suggest("")

    def _suggest(self, prefix: str) -> None:
        self.suggestions.clear()
        if prefix.strip():
            for player in suggest_players(self._project, prefix, self.team.text()):
                label = _label(player.shirt_no, player.name)
                self.suggestions.addItem(f"{player.team or '未指定'} · {label}", player)
        available = self.suggestions.count() > 0
        self.suggestions.setEnabled(available)
        self.pick_button.setEnabled(available)
        self.suggestions.setCurrentIndex(0 if available else -1)

    def _pick(self) -> None:
        player = self.suggestions.currentData()
        if player is None:
            return

        def fill() -> None:
            number = "" if player.shirt_no is None else str(player.shirt_no)
            _display(self.number, number)
            _display(self.name, player.name)
            self._suggest("")

        self._change_team(player.team, after=fill)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """只导航本地联想，输入法组字时由输入控件处理按键。"""
        if isinstance(event, QInputMethodEvent):
            self._composing = watched if event.preeditString() else None
        if event.type() == QEvent.Type.FocusOut and self._composing is watched:
            self._composing = None
        if (event.type() != QEvent.Type.KeyPress or not isinstance(event, QKeyEvent)
                or self._composing is not None or event.modifiers()
                or not self.suggestions.count()):
            return False
        key = event.key()
        if key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            step = 1 if key == Qt.Key.Key_Down else -1
            index = self.suggestions.currentIndex() + step
            last = self.suggestions.count() - 1
            self.suggestions.setCurrentIndex(max(0, min(index, last)))
            return True
        if key in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            self._pick()
            return True
        return False

    def _add(self, *, confirmed: bool = False) -> None:
        if self._event_id is None:
            return
        try:
            project = add_player(
                self._project, self._event_id, self.number.text(), self.name.text(),
                confirmed=confirmed,
            )
        except PlayerConflict as exc:
            self._confirm(str(exc), lambda: self._add(confirmed=True))
            return
        except ValueError as exc:
            box = QMessageBox(QMessageBox.Icon.Warning, "检查球员资料", str(exc), parent=self)
            box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            box.open()
            return
        self._clear_entry()
        self._publish(project)
        self._show_entries()

    def _remove(self) -> None:
        item = self.entries.currentItem()
        if item is not None:
            player_id = item.data(Qt.ItemDataRole.UserRole)
            self._publish(remove_player(self._project, player_id))
            self._show_entries()
            self._suggest("")

    def _confirm(self, reason: str, proceed: Callable[[], None]) -> None:
        snapshot, event_id = self._project, self._event_id
        box = QMessageBox(QMessageBox.Icon.Question, "核对球员", parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(reason)
        accept = box.addButton("确认", QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        def decide(_: int) -> None:
            if (box.clickedButton() is accept and self._project is snapshot
                    and self._event_id == event_id):
                proceed()

        box.finished.connect(decide)
        box.open()
