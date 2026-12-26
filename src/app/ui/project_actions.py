"""串行运行项目读写和素材探测，管理项目切换及破坏性操作的确认。"""

from collections.abc import Callable
from pathlib import Path
from time import time_ns
from typing import Generic, TYPE_CHECKING, TypeVar

from PySide6.QtCore import QObject, QThread, Qt, Slot
from PySide6.QtWidgets import QFileDialog, QMessageBox

from app.core.clips import delete_manual_clip
from app.core.events import EventType, delete_event, event_window
from app.core.models import Asset, Clip, MediaError, Project
from app.core.ports import AssetVerifier, MediaProber, ProjectRepository, SettingsRepository
from app.core.timebase import format_time

from .relink_dialog import RelinkDialog, describe_issue
from .settings_dialog import SettingsDialog

if TYPE_CHECKING:
    from .main_window import MainWindow


T = TypeVar("T")
Scan = tuple[dict[int, Asset], dict[int, str]]


class _Task(QThread, Generic[T]):
    """单次工作。仅在 finished 回到主线程后读取结果。"""

    def __init__(
        self, operation: str, work: Callable[[], T], done: Callable[[T], None],
    ) -> None:
        super().__init__()
        self.operation = operation
        self.work = work
        self.done = done
        self.failure = ""
        self.result: T

    def run(self) -> None:
        try:
            self.result = self.work()
        except Exception as exc:
            self.failure = f"{self.operation}失败，请检查所选文件后重试。\n{exc}"


class ProjectActions(QObject):
    """主窗口持有当前编辑版本，后台线程只接收不可变快照。"""

    def __init__(
        self, window: "MainWindow", repository: ProjectRepository, prober: MediaProber,
        settings: SettingsRepository, verify: AssetVerifier,
    ) -> None:
        super().__init__(window)
        self.window = window
        self._store = repository
        self._prober = prober
        self._settings = settings
        self._verify = verify
        self.job: _Task | None = None

    def choose(
        self, title: str, pattern: str, selected: Callable[[str], None],
        suffix: str = "", *, multiple: Callable[[list[str]], None] | None = None,
    ) -> None:
        dialog = QFileDialog(self.window, title)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog)
        dialog.setNameFilter(pattern)
        dialog.setLabelText(QFileDialog.DialogLabel.LookIn, "位置")
        dialog.setLabelText(QFileDialog.DialogLabel.FileName, "文件名")
        dialog.setLabelText(QFileDialog.DialogLabel.FileType, "文件类型")
        dialog.setLabelText(QFileDialog.DialogLabel.Reject, "取消")
        if suffix:
            dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
            dialog.setDefaultSuffix(suffix)
            # 项目只允许新路径。导出先检查原片和项目保护，再请求替换。
            dialog.setOption(QFileDialog.Option.DontConfirmOverwrite)
        else:
            mode = QFileDialog.FileMode
            dialog.setFileMode(mode.ExistingFiles if multiple else mode.ExistingFile)
        dialog.setLabelText(QFileDialog.DialogLabel.Accept, "保存" if suffix else "打开")
        if multiple:
            dialog.filesSelected.connect(multiple)
        else:
            dialog.fileSelected.connect(selected)
        dialog.open()

    def error(self, reason: str) -> None:
        self.window.statusBar().showMessage(reason.splitlines()[0])
        box = QMessageBox(QMessageBox.Icon.Warning, "足球复盘", reason, parent=self.window)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.open()

    def _run(
        self, operation: str, work: Callable[[], T], done: Callable[[T], None],
    ) -> None:
        self.window.statusBar().showMessage(f"{operation}中，请稍候…")
        self.job = _Task(operation, work, done)
        self.job.finished.connect(self._completed, Qt.ConnectionType.QueuedConnection)
        self.window.refresh()
        self.job.start()

    @Slot()
    def _completed(self) -> None:
        job, self.job = self.job, None
        job.deleteLater()
        if self.window.closed:
            return
        self.window.refresh()
        if job.failure:
            self.error(job.failure)
        else:
            job.done(job.result)

    def import_files(self) -> None:
        """在一次选择中按顺序导入多份录像。"""
        self.choose(
            "打开比赛录像", "视频 (*.mp4 *.mov *.mkv *.avi *.m4v);;所有文件 (*)",
            lambda path: self.import_paths([path]), multiple=self.import_paths,
        )

    def import_paths(self, paths: list[str]) -> None:
        """后台校验后再导入，探测失败时保留原有素材。"""
        snapshot = self.window.project

        def work() -> tuple[Project, tuple[Asset, ...]]:
            sources = []
            for path in paths:
                source = str(Path(path).resolve(strict=True))
                try:
                    sources.append((source, self._prober.probe(source)))
                except MediaError as exc:
                    raise MediaError(f"{source}\n{exc}") from exc
            return snapshot.register_assets(sources, time_ns() // 1_000_000)

        def loaded(result: tuple[Project, tuple[Asset, ...]]) -> None:
            project, assets = result
            if assets:
                self.window.imported(project, assets)
            self.window.statusBar().showMessage(
                f"新增 {len(assets)} 份录像，跳过 {len(paths) - len(assets)} 份相同内容"
            )

        self._run("探测录像", work, loaded)

    def new(self) -> None:
        """处理未保存确认后重置工作区。"""
        self.confirm(lambda: self.window.switch("", Project(), {}))

    def open(self) -> None:
        """校验项目后才替换当前工作区。"""
        self.confirm(lambda: self.choose(
            "打开项目", "足球复盘项目 (*.fproj)", self._read,
        ))

    def load_settings(self) -> None:
        """启动时异步读取本机时间窗。"""
        self._run("读取事件时间窗", self._settings.load, self.window.set_windows)

    def edit_settings(self) -> None:
        """保存成功后才切换当前时间窗。"""
        dialog = SettingsDialog(self.window.windows, self.window)

        def submit() -> None:
            changes = dialog.changes

            def work() -> dict[int, EventType]:
                self._settings.save(changes)
                return {k: event_window(k, *pair) for k, pair in changes.items()}

            self._run("保存事件时间窗", work, self.window.set_windows)

        dialog.accepted.connect(submit)
        dialog.open()

    def _scan(self, project: Project) -> Scan:
        assets, issues = {}, {}
        for record in project.assets:
            try:
                assets[record.asset_id] = self._verify(record, None)
            except (OSError, MediaError, ValueError) as exc:
                issues[record.asset_id] = str(exc)
        return assets, issues

    def _read(self, path: str) -> None:
        def work() -> tuple[Project, Scan]:
            project = self._store.open(path)
            return project, self._scan(project)

        def loaded(result: tuple[Project, Scan]) -> None:
            project, (assets, issues) = result
            self.window.switch(path, project, assets)
            if issues:
                details = "\n".join(describe_issue(project, k, v) for k, v in issues.items())
                self.error("部分原片不可用，仍可编辑资料。请使用“项目 → 重新关联素材”。\n" + details)

        self._run("打开项目", work, loaded)

    def relink(self) -> None:
        """包含打开后才移走或被替换的文件。失败保留原路径与所有资料。"""
        snapshot = self.window.project

        def scanned(result: Scan) -> None:
            assets, issues = result
            self.window.update_available(assets)
            if not issues:
                self.window.statusBar().showMessage("所有素材均已核验，未发现异常")
                return
            dialog = RelinkDialog(snapshot, issues, self.window)

            def choose_candidate() -> None:
                record = snapshot.asset(dialog.selector.currentData())

                def check(path: str) -> None:
                    def work() -> tuple[Project, Asset]:
                        asset = self._verify(record, path)
                        return snapshot.relink(asset), asset

                    self._run("核验候选原片", work, lambda pair: self.window.relinked(*pair))

                self.choose("选择原片的新位置", "所有文件 (*)", check)

            dialog.accepted.connect(choose_candidate)
            dialog.open()

        self._run("检查项目素材", lambda: self._scan(snapshot), scanned)

    def save(
        self, after: Callable[[], None] | None = None, *, new_path: str = "",
    ) -> None:
        """首次保存可预先指定新路径。写入失败不清除未保存状态。"""
        snapshot = self.window.project
        write = self._store.save if self.window.project_path else self._store.save_new

        def save_to(path: str) -> None:
            def done(_: None) -> None:
                self.window.project_path = path
                self.window.dirty = self.window.project is not snapshot
                self.window.statusBar().showMessage(f"已保存到 {path}")
                self.window.refresh()
                if after and not self.window.dirty:
                    after()

            self._run("保存项目", lambda: write(path, snapshot), done)

        if self.window.project_path or new_path:
            save_to(self.window.project_path or new_path)
        else:
            self.choose("首次保存到新文件", "足球复盘项目 (*.fproj)", save_to, "fproj")

    def confirm(self, proceed: Callable[[], None]) -> None:
        if not self.window.dirty:
            proceed()
            return
        box = QMessageBox(
            QMessageBox.Icon.Question, "项目尚未保存", "要保存当前项目的更改吗？",
            parent=self.window,
        )
        role = QMessageBox.ButtonRole
        save = box.addButton("保存", role.AcceptRole)
        discard = box.addButton("放弃", role.DestructiveRole)
        box.addButton("取消", role.RejectRole)
        box.setDefaultButton(save)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        def decide(_: int) -> None:
            if box.clickedButton() is save:
                self.save(proceed)
            elif box.clickedButton() is discard:
                proceed()

        box.finished.connect(decide)
        box.open()

    def delete(self, clip: Clip) -> None:
        """显示实际受影响的片段、球员和集锦项，确认后才应用级联。"""
        project = self.window.project
        refs = "、".join(
            f"第 {item.position + 1} 项" for item in project.playlist_items
            if item.clip_id == clip.clip_id
        )
        freezes = sum(f.clip_id == clip.clip_id for f in project.freeze_frames)
        layers = sum(a.clip_id == clip.clip_id for a in project.annotations)
        title = "删除手选片段"
        if clip.event_id is not None:
            count = sum(p.event_id == clip.event_id for p in project.event_players)
            title = f"删除事件 {clip.event_id} 及其 {count} 条球员关联"
        box = QMessageBox(
            QMessageBox.Icon.Warning, "确认删除",
            f"{title}？\n片段 {clip.clip_id}  "
            f"[{format_time(clip.start_ms)}, {format_time(clip.end_ms)})\n"
            f"同时删除 {freezes} 个定格与 {layers} 条标注。\n"
            f"同时移除集锦引用   {refs or '未入选'}",
            parent=self.window,
        )
        remove = box.addButton("删除", QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        def decide(_: int) -> None:
            if box.clickedButton() is remove:
                updated = (delete_manual_clip(project, clip.clip_id)
                           if clip.event_id is None else delete_event(project, clip.event_id))
                self.window.deleted(updated)

        box.finished.connect(decide)
        box.open()
