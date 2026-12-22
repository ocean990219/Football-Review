"""列出本次后台检查发现的异常及受影响片段。"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from app.core.models import Project


def describe_issue(project: Project, key: int, reason: str) -> str:
    """返回素材路径、全部受影响片段编号和检查结果。"""
    clips = "、".join(str(c.clip_id) for c in project.clips if c.asset_id == key)
    return f"{project.asset(key).path}（影响片段 {clips or '无'}）\n{reason}"


class RelinkDialog(QDialog):
    """只选择需要修复的素材，候选核验在窗口外的后台任务中执行。"""

    def __init__(self, project: Project, issues: dict[int, str], parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("重新关联素材")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"发现 {len(issues)} 份异常素材。请选择一份，再指定原文件的新位置。"))
        self.selector = QComboBox()
        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.descriptions = {}
        for key, reason in issues.items():
            self.selector.addItem(f"{key}   {project.asset(key).path}", key)
            self.descriptions[key] = describe_issue(project, key, reason)
        self.selector.currentIndexChanged.connect(self._display)
        self._display()
        layout.addWidget(self.selector)
        layout.addWidget(self.details)
        layout.addWidget(QLabel("仅接受内容完全相同的文件。重连后请保存项目。"))
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        choose = QPushButton("选择候选文件…")
        choose.setDefault(True)
        choose.setObjectName("primary")
        choose.clicked.connect(self.accept)
        buttons.addWidget(choose)
        layout.addLayout(buttons)

    def _display(self) -> None:
        self.details.setText(self.descriptions[self.selector.currentData()])
