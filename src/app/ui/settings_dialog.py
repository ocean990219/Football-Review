"""秒数输入保留原文，避免数值控件把非法输入自动修正为可保存的值。"""

from collections.abc import Mapping
from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
    QWidget,
)

from app.core.events import EVENT_TYPES, EventType, event_window


class SettingsDialog(QDialog):
    """只编辑副本，确认时一次性校验全部输入，持久化由项目控制器调度。"""

    def __init__(self, windows: Mapping[int, EventType], parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("事件时间窗")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMinimumWidth(490)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("本机所有项目共用。保存后只影响新标记，已有片段保持不变。"))
        rows = QGridLayout()
        layout.addLayout(rows)
        for column, label in enumerate(("按键与事件", "前取 0–60 秒", "后取 1–60 秒")):
            rows.addWidget(QLabel(label), 0, column)
        self.fields: dict[int, tuple[QLineEdit, QLineEdit]] = {}
        self.reset_buttons: dict[int, QPushButton] = {}
        self.changes: dict[int, tuple[int, int]] = {}
        for row, (key, default) in enumerate(EVENT_TYPES.items(), 1):
            rows.addWidget(QLabel(f"{key}   {default.name}"), row, 0)
            before, after = QLineEdit(), QLineEdit()
            self.fields[key] = before, after
            self._fill(key, windows[key])
            for column, field in enumerate((before, after), 1):
                field.setAccessibleName(default.name + ("前取秒数" if column == 1 else "后取秒数"))
                field.setMaximumWidth(106)
                rows.addWidget(field, row, column)
            reset = QPushButton("恢复默认")
            reset.setAutoDefault(False)
            reset.clicked.connect(partial(self._fill, key, default))
            self.reset_buttons[key] = reset
            rows.addWidget(reset, row, 3)

        self.error = QLabel()
        self.error.setStyleSheet("color: #ab3028")
        layout.addWidget(self.error)
        buttons = QHBoxLayout()
        self.reset_all = QPushButton("全部恢复默认")
        self.reset_all.setAutoDefault(False)
        self.reset_all.clicked.connect(self._reset_all)
        buttons.addWidget(self.reset_all)
        buttons.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        save = QPushButton("保存")
        save.setDefault(True)
        save.setObjectName("primary")
        save.clicked.connect(self.accept)
        buttons.addWidget(save)
        layout.addLayout(buttons)

    def _fill(self, key: int, spec: EventType) -> None:
        before, after = self.fields[key]
        before.setText(str(spec.before_ms // 1000))
        after.setText(str(spec.after_ms // 1000))

    def _reset_all(self) -> None:
        for key, spec in EVENT_TYPES.items():
            self._fill(key, spec)
        self.error.clear()

    def accept(self) -> None:
        """非法输入保留在对话框内，定位到对应行。"""
        values = {}
        for key, fields in self.fields.items():
            for field in fields:
                text = field.text().strip()
                if not text.isdecimal() or len(text) > 3:
                    self.error.setText(f"{EVENT_TYPES[key].name}需填写整数秒，前取 0–60，后取 1–60")
                    field.setFocus()
                    return
            before, after = (int(field.text()) for field in fields)
            try:
                event_window(key, before, after)
            except ValueError as exc:
                self.error.setText(str(exc))
                fields[0].setFocus()
                return
            values[key] = before, after
        self.changes = values
        super().accept()
