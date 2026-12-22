"""单段与整集导出。文件检查、编码和验片均在后台执行。"""

from dataclasses import replace
from threading import Event, Thread

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from app.core.models import ExportCancelled, ExportOptions, ExportResult, ReviewPlan
from app.core.ports import ClipExporter


class _ExportTask(QObject):
    """只共享取消和确认信号。工作线程不持有窗口或控件。"""

    confirmation = Signal()
    progress = Signal(int)
    completed = Signal(object)

    def __init__(
        self, exporter: ClipExporter, plan: ReviewPlan, options: ExportOptions,
    ) -> None:
        super().__init__()
        self.exporter = exporter
        self.plan = plan
        self.options = options
        self.cancelled = Event()
        self.decision = Event()

    def run(self) -> None:
        try:
            identity = self.exporter.inspect_target(self.options)
            if identity is not None:
                self.confirmation.emit()
                self.decision.wait()
            if self.cancelled.is_set():
                raise ExportCancelled("已取消导出")
            options = replace(
                self.options, overwrite=identity is not None, confirmed_identity=identity,
            )
            result = self.exporter.export(
                self.plan, options, self.progress.emit, self.cancelled.is_set,
            )
        except Exception as exc:
            self.completed.emit(exc)
        else:
            self.completed.emit(result)


class ExportDialog(QDialog):
    """调用 open() 启动一次导出。失败和取消保留结果提示供用户查看。"""

    def __init__(
        self, exporter: ClipExporter, plan: ReviewPlan, options: ExportOptions,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("导出所选片段")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        self.summary = QLabel("正在检查导出位置和原片…")
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.bar = QProgressBar()
        self.bar.setValue(0)
        layout.addWidget(self.summary)
        layout.addWidget(self.bar)
        actions = QHBoxLayout()
        actions.addStretch()
        self._replace = QPushButton("确认替换")
        self._replace.setAutoDefault(False)
        self._replace.hide()
        self.button = QPushButton("取消")
        self.button.setDefault(True)
        actions.addWidget(self._replace)
        actions.addWidget(self.button)
        layout.addLayout(actions)

        self.running = False
        self._task = _ExportTask(exporter, plan, options)
        self._task.confirmation.connect(self._ask_replace)
        self._task.progress.connect(self._progress)
        self._task.completed.connect(self._complete)
        self._thread = Thread(target=self._task.run, name="export")
        self._replace.clicked.connect(self._confirm_replace)
        self.button.clicked.connect(self.reject)

    def open(self) -> None:
        """显示模态进度窗口并立即返回，不阻塞 Qt 事件循环。"""
        super().open()
        if self._thread.ident is None:
            self.running = True
            self._thread.start()

    @Slot()
    def _ask_replace(self) -> None:
        if not self._task.cancelled.is_set():
            self.summary.setText(f"目标文件已存在，确认替换吗？\n{self._task.options.target}")
            self._replace.show()

    @Slot()
    def _confirm_replace(self) -> None:
        self._replace.hide()
        self.summary.setText("正在检查原片和导出条件…")
        self._task.decision.set()

    @Slot(int)
    def _progress(self, percent: int) -> None:
        if self._task.cancelled.is_set() or not self.running:
            return
        if percent >= 99:
            self.summary.setText("正在验片并保存成片…")
        elif percent:
            self.summary.setText("正在按预览顺序编码…")
        self.bar.setValue(min(99, percent))

    @Slot(object)
    def _complete(self, result: ExportResult | Exception) -> None:
        self.running = False
        if isinstance(result, ExportResult):
            self.summary.setText(f"导出成功，成片已保存至\n{result.path}")
            self.bar.setValue(100)
        elif isinstance(result, ExportCancelled):
            self.summary.setText("导出已取消。可重新选择导出位置后重试。")
        else:
            self.summary.setText(f"导出失败。{result}\n请核对目标位置及文件占用。如原片已移动，请在项目菜单重新关联素材。")
        self._replace.hide()
        self.button.setText("关闭")
        self.button.setEnabled(True)

    def reject(self) -> None:
        """关闭按钮、Esc 和标题栏关闭都须先等后台清理完毕。"""
        if self.running:
            self.shutdown()
        else:
            super().reject()

    def shutdown(self) -> None:
        """请求取消，唤醒等待覆盖确认的任务，然后立即返回。"""
        if self.running:
            self._task.cancelled.set()
            self._task.decision.set()
            self._replace.hide()
            self.summary.setText("正在取消并清理临时文件…")
            self.button.setEnabled(False)

    def wait_for_shutdown(self) -> None:
        """仅供 Qt 事件循环退出后，在 shutdown() 已调用时回收工作线程。"""
        if self._thread.ident is not None:
            self._thread.join()
