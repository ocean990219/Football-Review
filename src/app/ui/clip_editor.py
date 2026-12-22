"""暂存入出点。更改暂存值不会触碰项目或播放计划。"""

from PySide6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from app.core.models import Clip
from app.core.timebase import format_time


class ClipEditor(QWidget):
    """暂存值始终属于当前素材。切换时由主窗口清空。"""

    def __init__(self) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.start_ms = self.end_ms = None
        self.in_button = QPushButton()
        self.out_button = QPushButton()
        self.load_button = QPushButton("载入边界")
        self.apply_button = QPushButton("应用微调")
        self.apply_button.setToolTip("应用到所选片段   Ctrl+Shift+Enter")
        self.create_button = QPushButton("新建手选段")
        self.create_button.setToolTip("Ctrl+Enter")
        self.clear_button = QPushButton("清除")
        self.clear_button.setToolTip("Esc")
        self.delete_button = QPushButton("删除手选段")
        for button in (self.in_button, self.out_button, self.clear_button,
                       self.load_button, self.apply_button, self.create_button,
                       self.delete_button):
            layout.addWidget(button)
        self.clear_button.clicked.connect(self.clear)
        self.clear()

    def set_point(self, start: bool, position_ms: int) -> None:
        """记下已确认的入点或者排他出点。"""
        if start:
            self.start_ms = position_ms
        else:
            self.end_ms = position_ms
        self._display()

    def load(self, clip: Clip) -> None:
        """载入所选片段的当前边界。"""
        self.start_ms, self.end_ms = clip.start_ms, clip.end_ms
        self._display()

    def clear(self) -> None:
        """放弃暂存的两端。"""
        self.start_ms = self.end_ms = None
        self._display()

    def interval(self) -> tuple[int, int]:
        """两端未设齐时抛 ValueError，边界合法性由核心层判断。"""
        if self.start_ms is None or self.end_ms is None:
            raise ValueError("请先用 I 和 O 记录入点和出点，或载入片段边界。")
        return self.start_ms, self.end_ms

    def _display(self) -> None:
        for button, label, value in (
            (self.in_button, "I  入点", self.start_ms),
            (self.out_button, "O  出点", self.end_ms),
        ):
            time = format_time(value) if value is not None else "--:--:--.---"
            button.setText(f"{label}   {time}")
