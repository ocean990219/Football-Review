"""复盘工作区。项目版本、素材播放会话和筛选视图分别维护。"""

from collections.abc import Callable
from concurrent.futures import Future
from functools import partial
from pathlib import Path
from time import time_ns
from typing import Protocol

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QMainWindow, QMessageBox, QScrollArea,
    QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from app.core.clips import create_manual_clip, trim_clip
from app.core.events import EVENT_TYPES, EventType, mark, update_event
from app.core.models import Asset, Clip, ExportOptions, Project, ReviewPlan
from app.core.plan import MissingAsset, playlist_plan, single_plan
from app.core.playlist import add_clip, find_overlaps, move_item, remove_item
from app.core.ports import (
    AssetVerifier, ClipExporter, MediaProber, ProjectRepository, SettingsRepository,
)
from app.core.timebase import format_time
from .clip_editor import ClipEditor
from .clip_list import ClipList
from .event_panel import EventPanel
from .export_dialog import ExportDialog
from .player_view import PlayerFactory, PlayerView
from .playlist_view import PlaylistView
from .project_actions import ProjectActions
from .shortcuts import ShortcutRouter
from .tactics import TacticsPanel


class PreviewService(Protocol):
    """后台合成单段快照，结果只供当前会话播放。"""

    def request(self, plan: ReviewPlan, version: int) -> Future[Asset]: ...
    def cancel(self) -> None: ...
    def clear(self) -> None: ...
    def shutdown(self) -> None: ...
    def wait_for_shutdown(self) -> None: ...


class MainWindow(QMainWindow):
    """入口注入所有服务。操作失败保留现有编辑版本并显示原因。"""

    _cache_done = Signal(int, int, object)

    def __init__(
        self, repository: ProjectRepository, prober: MediaProber,
        factory: PlayerFactory, exporter: ClipExporter, settings_path: str,
        settings: SettingsRepository, verify: AssetVerifier, render: Callable,
        preview_cache: PreviewService,
    ) -> None:
        super().__init__()
        self._exporter = exporter
        self._settings_path = settings_path
        self._export: ExportDialog | None = None
        self.closed = False
        self.project = Project()
        self.project_path = ""
        self.dirty = False
        self._assets: dict[int, Asset] = {}
        self._event_id: int | None = None
        self._hidden_tactics_clip: Clip | None = None
        self._cache = preview_cache
        self._version = self._request = 0
        self._pending_plan: ReviewPlan | None = None
        self._autoplay = False
        self._fallback_reason = ""
        self._preheat = QTimer(self)
        self._preheat.setSingleShot(True)
        self._preheat.setTimerType(Qt.TimerType.PreciseTimer)
        self._preheat.setInterval(400)
        self._preheat.timeout.connect(self._warm_preview)
        self._cache_done.connect(self._preview_ready, Qt.ConnectionType.QueuedConnection)

        self.windows = dict(EVENT_TYPES)
        self.files = ProjectActions(self, repository, prober, settings, verify)
        self.player = PlayerView(factory, render=render)
        self.tactics = TacticsPanel(self.player)
        self.events = EventPanel()
        self.clips = ClipList()
        self.editor = ClipEditor()
        self.playlist = PlaylistView()
        self._layout()
        self.actions: dict[str, QAction] = {}
        self._menus()
        self._router = ShortcutRouter(self, self._dispatch, self.playlist.list)
        self._router.comparison_ended.connect(self.tactics.end_comparison)
        self.player.expand.toggled.connect(self._expand)
        self.tactics.changed.connect(self._tactics_changed)
        self.tactics.locate_requested.connect(lambda ms: self._locate(at_ms=ms))
        self.tactics.activated.connect(lambda: self.tabs.setCurrentIndex(1))
        self.tactics.message.connect(self._tactics_message)
        self.player.import_requested.connect(self.files.import_files)
        self.player.precise_button.clicked.connect(self._precise)
        self.player.precise_failed.connect(self._fallback)
        self.player.state_changed.connect(self.refresh)
        self.player.error.connect(self.files.error)
        self.player.selector.currentIndexChanged.connect(self._switch_asset)
        self.player.asset_changed.connect(self.editor.clear)
        self.player.item_changed.connect(self.playlist.list.setCurrentRow)
        self.events.marked.connect(self._mark)
        self.events.edited.connect(self._edit)
        self.events.players.changed.connect(self._metadata)
        self.events.delete_button.clicked.connect(self._delete)
        self.clips.selection_changed.connect(self._selection)
        self.clips.locate_requested.connect(self._locate)
        self.clips.filter_changed.connect(self._filter)
        self.clips.preview_requested.connect(self._preview)
        self.clips.export_requested.connect(self._choose_export)
        self.clips.loop.toggled.connect(self._toggle_loop)
        self.clips.filters_cleared.connect(lambda: self.statusBar().showMessage(
            f"已清除筛选，恢复全部 {len(self.project.clips)} 个片段"))
        self.editor.load_button.clicked.connect(lambda: self._locate(load=True))
        self.editor.changed.connect(self.refresh)
        self.editor.in_button.clicked.connect(lambda: self._point(True))
        self.editor.out_button.clicked.connect(lambda: self._point(False))
        self.editor.apply_button.clicked.connect(lambda: self._apply(True))
        self.editor.create_button.clicked.connect(lambda: self._apply(False))
        self.editor.delete_button.clicked.connect(self._delete)
        self.playlist.add_button.clicked.connect(self._add)
        self.playlist.remove_button.clicked.connect(self._remove)
        self.playlist.up_button.clicked.connect(lambda: self._move(-1))
        self.playlist.down_button.clicked.connect(lambda: self._move(1))
        self.playlist.moved.connect(self._dragged)
        self.playlist.play_button.clicked.connect(lambda: self._preview(True))
        self.playlist.export_button.clicked.connect(lambda: self._choose_export(True))
        self.playlist.populate(self.project)
        self.clips.populate(self.project)
        self.statusBar().showMessage("按 Ctrl+I 导入比赛录像，按数字键或点击右侧按钮标记事件")

    def _layout(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(14, 8, 14, 8)
        area = QSplitter(Qt.Orientation.Vertical)
        area.setChildrenCollapsible(False)
        upper = QWidget()
        row = QHBoxLayout(upper)
        row.setSpacing(14)
        row.setContentsMargins(0, 0, 0, 4)
        row.addWidget(self.player, 3)
        side = QScrollArea()
        side.setWidgetResizable(True)
        side.setFrameShape(QScrollArea.Shape.NoFrame)
        side.setWidget(self.events)
        self.tabs = QTabWidget()
        self.tabs.setMinimumWidth(390)
        self.tabs.addTab(side, "事件标记")
        tactics = QScrollArea()
        # 点击不接收焦点的样式按钮时，滚动容器也不能抢走原位编辑焦点。
        tactics.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        tactics.setWidgetResizable(True)
        tactics.setFrameShape(QScrollArea.Shape.NoFrame)
        tactics.setWidget(self.tactics)
        self.tabs.addTab(tactics, "战术标注")
        row.addWidget(self.tabs, 1)
        area.addWidget(upper)
        lower = self.lower = QWidget()
        bottom = QVBoxLayout(lower)
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.addWidget(self.editor)
        lists = QSplitter(Qt.Orientation.Horizontal)
        lists.setChildrenCollapsible(False)
        lists.addWidget(self.clips)
        lists.addWidget(self.playlist)
        lists.setSizes([820, 390])
        bottom.addWidget(lists, 1)
        area.addWidget(lower)
        area.setStretchFactor(0, 3)
        area.setStretchFactor(1, 1)
        area.setSizes([530, 272])
        layout.addWidget(area)
        self._saved = QLabel()
        self.statusBar().addPermanentWidget(self._saved)
        screen = self.screen().availableGeometry()
        self.resize(min(1320, screen.width() - 32), min(900, screen.height() - 64))
        self.setStyleSheet("""
            QMainWindow, QStatusBar { background: #f3f6fa; }
            QStatusBar, QMenuBar, QMenu, QHeaderView::section {
                font-size: 14px; color: #40556a;
            }
            QLabel, QPushButton, QComboBox, QSpinBox, QPlainTextEdit, QLineEdit, QListWidget, QTableWidget {
                color: #152d44; font-size: 14px;
            }
            QLabel#backend {
                color: #075e50; background: #d9efe9; border-radius: 5px;
                padding: 4px 8px;
            }
            QLabel#heading { font-size: 16px; font-weight: bold; }
            QWidget#events { background: white; border-radius: 6px; }
            QPushButton, QComboBox, QSpinBox, QPlainTextEdit, QLineEdit, QListWidget, QTableWidget {
                background: white; border: 1px solid #cad6df; border-radius: 5px;
                padding: 5px 9px;
            }
            QTableWidget, QListWidget {
                padding: 0; alternate-background-color: #f6f9fb;
                selection-background-color: #d8f3ea; selection-color: #064f43;
            }
            QHeaderView::section {
                background: #e3eaf1; color: #40556a; border: none; padding: 5px;
            }
            QPushButton#event, QPushButton#goal { text-align: left; padding: 4px 8px; }
            QListWidget::item { padding: 4px 6px; }
            QPushButton:checked, QPushButton#primary:enabled, QPushButton#goal:enabled {
                color: white; background: #087a60; border-color: #087a60;
            }
            QPushButton:hover { background: #e3edf4; }
            QPushButton#primary:hover, QPushButton#goal:hover {
                background: #05604b; color: white;
            }
            QLineEdit:focus, QPushButton:focus, QPlainTextEdit:focus, QSpinBox:focus {
                border-color: #087a60;
            }
            QPushButton:disabled, QComboBox:disabled, QSpinBox:disabled {
                background: #edf1f5; color: #758394;
            }
        """)

    def _expand(self, expanded: bool) -> None:
        self.tabs.setVisible(not expanded)
        self.lower.setVisible(not expanded)
        self.player.expand.setText("⛶ 还原画布 (Tab)" if expanded else "⛶ 放大画布 (Tab)")

    def _menus(self) -> None:
        project = self.menuBar().addMenu("项目")
        clip = self.menuBar().addMenu("片段")
        playlist = self.menuBar().addMenu("集锦")
        settings = self.menuBar().addMenu("设置")
        # 菜单只展示提示，键盘分派统一经过焦点和输入法检查。
        for menu, name, label, command in (
            (project, "new", "新建项目\tCtrl+N", self.files.new),
            (project, "open", "打开项目…\tCtrl+O", self.files.open),
            (project, "save", "保存项目\tCtrl+S", self.files.save),
            (project, "import", "导入视频…\tCtrl+I", self.files.import_files),
            (project, "relink", "重新关联素材…", self.files.relink),
            (settings, "settings", "事件时间窗…", self.files.edit_settings),
            (project, "exit", "退出", self.close),
            (clip, "in", "记入点\tI", self.editor.in_button.click),
            (clip, "out", "记出点\tO", self.editor.out_button.click),
            (clip, "manual", "新建手选片段\tCtrl+Enter", self.editor.create_button.click),
            (clip, "trim", "应用微调\tCtrl+Shift+Enter", self.editor.apply_button.click),
            (clip, "preview", "预览所选片段\tP", self._preview),
            (clip, "loop", "切换单段循环\tL", self.clips.loop.click),
            (clip, "export", "导出单段…\tCtrl+Shift+E", self._choose_export),
            (playlist, "add", "加入集锦\tA", self.playlist.add_button.click),
            (playlist, "remove", "移出当前项\tDelete", self.playlist.remove_button.click),
            (playlist, "up", "上移\tAlt+↑", self.playlist.up_button.click),
            (playlist, "down", "下移\tAlt+↓", self.playlist.down_button.click),
            (playlist, "play_all", "从头连播\tShift+P", partial(self._preview, True)),
            (playlist, "export_all", "导出整集…\tCtrl+E", partial(self._choose_export, True)),
        ):
            action = menu.addAction(label)
            action.triggered.connect(lambda checked=False, fn=command: fn())
            self.actions[name] = action

    def _dispatch(self, action: str) -> None:
        if self.closed or self.files.job or self._export:
            return
        if action == "escape" and self._autoplay:
            self._cancel_precise()
            return
        if action == "expand":
            self.player.expand.click()
            return
        if not self.player.previewing:
            canvas = self.player.canvas
            if action == "escape" and self.tactics.escape():
                return
            if (action == "play" and canvas.hasFocus()
                    and (canvas.tool != "select" or self.tactics.selected)):
                self.tactics.begin_comparison()
                return
            if canvas.dragging or self.player.timeline.dragging:
                return
            if action == "freeze":
                self.tactics.insert_freeze()
                return
            if action in ("select", "text", "magnifier"):
                if self.player.can_mark:
                    self.tactics.choose(action)
                else:
                    self._tactics_message(self.player.marking_hint)
                return
            if action == "delete_layer":
                self.tactics.command("delete")
                return
            if action in ("duplicate", "undo", "redo"):
                self.tactics.command(action)
                return
        if (action == "trim" and self.clips.selected and self.player.ready
                and not self.player.previewing and not self.editor.apply_button.isEnabled()):
            self.files.error("无法应用区间。请核对草稿归属，并设置不同且有效的入出点。")
            return
        if action in self.actions:
            if self.actions[action].isEnabled():
                self.actions[action].trigger()
        elif action.isdigit():
            self.events.buttons[int(action)].click()
        elif action == "escape" and not self.player.previewing:
            self.editor.clear()
        else:
            self.player.handle(action)

    def refresh(self) -> None:
        """依照后台任务、预览状态和选择刷新可用操作。"""
        if self.closed:
            return
        name = Path(self.project_path).name if self.project_path else "未命名项目"
        self.setWindowTitle(f"{'* ' if self.dirty else ''}{name}  ·  足球复盘 V0.2")
        self._saved.setText("有未保存的更改" if self.dirty else (
            "已保存" if self.project_path else "新项目"
        ))
        available = not self.files.job and not self._export
        self.centralWidget().setEnabled(available)
        self.menuBar().setEnabled(available)
        self.events.set_marking_enabled(self.player.can_mark)
        clip = self.clips.selected
        selected = clip is not None
        normal = not self.player.previewing
        ready = normal and self.player.ready
        if not self.player.session.active:
            self._fallback_reason = ""
        if not available or not ready or self.player.playing:
            self._cancel_precise()
        self.player.precise_button.setEnabled(
            ready and selected and clip.asset_id in self._assets)
        populated = bool(self.project.playlist_items)
        self.tactics.setEnabled(normal)
        self.tactics.present()
        self.editor.setEnabled(normal)
        self.playlist.setEnabled(normal)
        self.events.delete_button.setEnabled(normal and self._event_id is not None)
        self.editor.delete_button.setEnabled(selected and clip.event_id is None)
        self.editor.load_button.setEnabled(selected)
        self.player.open_button.setEnabled(normal)
        self.actions["import"].setEnabled(normal)
        self.actions["relink"].setEnabled(normal and bool(self.project.assets))
        for action, button, enabled in (
            ("in", self.editor.in_button, ready),
            ("out", self.editor.out_button, ready),
            ("manual", self.editor.create_button, ready),
            ("trim", self.editor.apply_button,
             ready and self.editor.can_apply(clip, self.player.asset_id)),
            ("preview", self.clips.preview_button, selected and normal),
            ("export", self.clips.export_button, selected and normal),
            ("loop", self.clips.loop, not self.player.session.collection),
            ("add", self.playlist.add_button, selected and normal),
            ("play_all", self.playlist.play_button, populated and normal),
            ("export_all", self.playlist.export_button, populated and normal),
        ):
            button.setEnabled(enabled)
            self.actions[action].setEnabled(enabled)
        for action in ("remove", "up", "down"):
            self.actions[action].setEnabled(populated and normal)

    def _filter(self) -> None:
        clip = self.clips.selected or self._hidden_tactics_clip
        self.clips.populate(self.project, clip.clip_id if clip else None)

    def _selection(self) -> None:
        clip = self.clips.selected
        if clip:
            self._hidden_tactics_clip = None
        if clip != self.tactics.clip:
            self._cancel_precise()
        self.tactics.bind(self.project, clip or self._hidden_tactics_clip)
        event_id = clip.event_id if clip else None
        if self._event_id != event_id:
            self._event_id = event_id
            event = self.project.event(event_id) if event_id is not None else None
            self.events.select(event, self.project)
        self.refresh()

    def _changed(self, project: Project) -> None:
        if self.project != project:
            self._version += 1
            self._cancel_precise()
            self.dirty = True
        if self.project.clips != project.clips:
            self._hidden_tactics_clip = None
        self.project = project
        self.events.players.set_project(project)
        self.tactics.bind(project, self.clips.selected or self._hidden_tactics_clip)
        self.refresh()

    def _metadata(self, project: Project) -> None:
        self._changed(project)
        self._filter()
        self.playlist.describe(project)

    def _tactics_changed(self, project: Project) -> None:
        if len(project.clips) > len(self.project.clips):
            clip = project.clips[-1]
            action = "插入定格" if project.freeze_frames != self.project.freeze_frames else "添加标注"
            self._changed(project)
            # 筛选可能隐藏新行，保留战术编辑归属，避免连续落笔反复建段。
            self._hidden_tactics_clip = clip
            self.clips.populate(project, clip.clip_id)
            message = f"已自动创建手选片段 #{clip.clip_id} 并{action}"
            if self.clips.selected is None:
                message += "，当前筛选条件下不可见，请点击清除筛选查看"
            self._tactics_message(message)
        elif (self.project.freeze_frames != project.freeze_frames
              or len(self.project.annotations) != len(project.annotations)):
            self._metadata(project)
        else:
            # 拖动透明度等操作不改变列表统计，避免逐帧重建整张片段表。
            self._changed(project)
        self._preheat.start()

    def set_windows(self, windows: dict[int, EventType]) -> None:
        """时间窗独立于项目编辑版本，变更不触碰项目或已有片段。"""
        self.windows = windows
        self.events.set_windows(windows)
        self.statusBar().showMessage("事件时间窗已生效，仅影响后续新标记")

    def update_available(self, assets: dict[int, Asset]) -> None:
        """检查后停止使用失联的原片，保留项目编辑状态。"""
        self._assets = assets
        if self.player.asset_id not in assets:
            self.player.clear()
            self.editor.clear()
            if assets:
                self.player.load(next(iter(assets.values())))
        self.refresh()

    def relinked(self, project: Project, asset: Asset) -> None:
        """只应用已通过验证的路径，并加载对应素材。"""
        self._assets[asset.asset_id] = asset
        self._metadata(project)
        self.player.selector.populate(project)
        self.player.load(asset)
        self.statusBar().showMessage("已重新关联素材，请保存项目")

    def _mark(self, category: int) -> None:
        if not self.player.can_mark:
            return
        try:
            project = mark(
                self.project, self.player.asset_id, self.player.position_ms,
                category, time_ns() // 1_000_000, windows=self.windows,
            )
        except ValueError as exc:
            self.files.error(str(exc))
            return
        self._changed(project)
        self.clips.populate(project, project.clips[-1].clip_id)
        if self.clips.selected is None:
            self.statusBar().showMessage(
                f"已记录{EVENT_TYPES[category].name}，当前筛选条件下不可见。点击“清除筛选”查看")
            return
        self.statusBar().showMessage("已标记  ·  按 P 预览，按 A 加入集锦，按 Ctrl+S 保存")

    def _edit(self, category: int, note: str) -> None:
        if self._event_id is None:
            return
        event = self.project.event(self._event_id)
        edited = update_event(
            self.project, event.event_id, event_type=category, note=note,
        )
        if event.event_type == category:
            self._changed(edited)
        else:
            self._metadata(edited)

    def _switch_asset(self) -> None:
        key = self.player.selector.currentData()
        asset = self._assets.get(key)
        if asset:
            self.player.load(asset)
        else:
            self.player.selector.display(self.player.asset_id)
            self.files.error("该素材不可用。请使用“项目 → 重新关联素材”。")

    def _locate(self, load: bool = False, *, at_ms: int | None = None) -> None:
        clip = self.clips.selected
        if clip is None and at_ms is not None:
            clip = self._hidden_tactics_clip
        if clip is None:
            return
        asset = self._assets.get(clip.asset_id)
        if asset is None:
            self.files.error("该片段原片不可用，请使用“项目 → 重新关联素材”。")
            return
        self.player.locate(asset, clip.start_ms if at_ms is None else at_ms)
        if load:
            self.editor.load(clip)

    def _point(self, start: bool) -> None:
        self.editor.set_point(start, self.player.position_ms)

    def _apply(self, trim: bool) -> None:
        clip = self.clips.selected
        asset_id = self.player.asset_id
        try:
            start_ms, end_ms = self.editor.interval()
            if trim:
                project = trim_clip(self.project, clip.clip_id, asset_id, start_ms, end_ms)
            else:
                project = create_manual_clip(
                    self.project, asset_id, start_ms, end_ms, time_ns() // 1_000_000,
                )
                clip = project.clips[-1]
        except ValueError as exc:
            self.files.error(f"无法应用区间。{exc}\n请调整入点或出点后重试。")
            return
        self._changed(project)
        self.clips.populate(project, clip.clip_id)
        self.playlist.describe(project)
        if trim:
            self._preheat.start()
        self.statusBar().showMessage("已更新片段边界" if trim else "已新建手选片段")

    def _delete(self) -> None:
        if self.clips.selected:
            self.files.delete(self.clips.selected)

    def deleted(self, project: Project) -> None:
        """提交确认后的删除，清空不再对应选中段的暂存值。"""
        self.tactics.reset()
        self._changed(project)
        self.editor.clear()
        self.playlist.populate(project)
        self.clips.populate(project)

    def _add(self) -> None:
        project, index = add_clip(self.project, self.clips.selected.clip_id)
        self._changed(project)
        self.playlist.populate(project, index)
        self.playlist.list.setFocus()

    def _remove(self) -> None:
        index = self.playlist.list.currentRow()
        self._changed(remove_item(self.project, index))
        self.playlist.populate(self.project, index)

    def _move(self, delta: int) -> None:
        index = self.playlist.list.currentRow()
        self._changed(move_item(self.project, index, index + delta))
        self.playlist.populate(self.project, index + delta)

    def _dragged(self, index: int, target: int) -> None:
        self._changed(move_item(self.project, index, target))
        self.playlist.describe(self.project)

    def _toggle_loop(self, enabled: bool) -> None:
        self.player.session.loop = enabled

    def _plan(self, collection: bool) -> ReviewPlan:
        if collection:
            return playlist_plan(self.project, self._assets)
        clip = self.clips.selected
        if clip is None or clip.asset_id not in self._assets:
            raise ValueError("请选择有可用原片的片段")
        return single_plan(clip, self._assets[clip.asset_id], self.project)

    def _cancel_precise(self) -> None:
        self._preheat.stop()
        if self._pending_plan is not None:
            self._request += 1
            self._cache.cancel()
            self._pending_plan = None
            if self._autoplay:
                self._autoplay = False
                self.player.precise_button.setText("精确预览")
                self.statusBar().showMessage("已取消精确预览", 2500)

    def _warm_preview(self) -> None:
        player = self.player
        if (self.closed or self.files.job or self._export or player.previewing
                or not player.ready or player.playing or not self.clips.selected
                or self.clips.selected.asset_id != player.asset_id):
            return
        if (player.canvas.dragging or player.canvas.editing_text or player.timeline.dragging
                or self.tactics.styles.opacity.isSliderDown()):
            self._preheat.start()
            return
        plan = self._plan(False)
        if plan.segments[0].freeze_frames:
            self._request_preview(plan)

    def _precise(self) -> None:
        if self._autoplay:
            self._cancel_precise()
            return
        self._preheat.stop()
        self.player.pause()
        plan = self._plan(False)
        # 已在预热同一快照时，沿用当前任务和请求号。
        if self._pending_plan != plan:
            self._request_preview(plan)
        self._autoplay = True
        self.player.precise_button.setText("取消生成")
        self.statusBar().showMessage("正在生成精确预览，完成后自动播放。按 Esc 取消")

    def _request_preview(self, plan: ReviewPlan) -> None:
        self._request += 1
        version, request = self._version, self._request
        self._pending_plan = plan
        job = self._cache.request(plan, version)
        job.add_done_callback(lambda result: self._cache_done.emit(version, request, result))

    def _preview_ready(self, version: int, request: int, job: Future[Asset]) -> None:
        if self.closed or version != self._version or request != self._request:
            return
        self._pending_plan = None
        play, self._autoplay = self._autoplay, False
        self.player.precise_button.setText("精确预览")
        try:
            movie = job.result()
        except Exception as exc:
            if play:
                self._fallback(str(exc))
            else:
                self.statusBar().showMessage(f"预热失败，可点精确预览重试。{exc}")
            return
        if play:
            self.statusBar().showMessage("精确预览 · 可暂停逐帧复核，按 Esc 返回原片", 5000)
            self.player.play_precise(movie)

    def _fallback(self, reason: str) -> None:
        self._preview()
        self._fallback_reason = reason
        self._tactics_message("")

    def _tactics_message(self, message: str) -> None:
        # 画布重绘可能再次报告同一标注错误，保留本次回退的原因和播放模式。
        if self._fallback_reason:
            detail = self._fallback_reason
            if message and message not in detail:
                detail += f"  {message}"
            message = f"精确预览失败，已切回即时混合预览。{detail}"
        self.statusBar().showMessage(message)

    def _preview(self, collection: bool = False) -> None:
        self._cancel_precise()
        try:
            plan = self._plan(collection)
        except MissingAsset as exc:
            self.player.preview(exc.prefix, collection=True, missing=exc)
        except ValueError as exc:
            self.files.error(str(exc))
        else:
            self.player.preview(plan, collection=collection)

    def _choose_export(self, collection: bool = False) -> None:
        try:
            plan = self._plan(collection)
        except ValueError as exc:
            self.files.error(str(exc))
            return

        def choose() -> None:
            title = "导出整集" if collection else "导出单段"
            self.files.choose(
                title, "MP4 视频 (*.mp4)", partial(self._start_export, plan, title), "mp4",
            )

        overlaps = find_overlaps(self.project) if collection else ()
        if not overlaps:
            choose()
            return
        details = "\n".join(
            f"第 {o.first} 项与第 {o.second} 项   "
            f"[{format_time(o.start_ms)}, {format_time(o.end_ms)})"
            for o in overlaps
        )
        box = QMessageBox(
            QMessageBox.Icon.Warning, "集锦包含重叠区间",
            f"以下画面将按入选顺序重复播放。\n{details}", parent=self,
        )
        back = box.addButton("返回编辑", QMessageBox.ButtonRole.RejectRole)
        proceed = box.addButton("继续原样导出", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(back)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.finished.connect(lambda _: choose() if box.clickedButton() is proceed else None)
        box.open()

    def _start_export(self, plan: ReviewPlan, title: str, target: str) -> None:
        protected = [a.path for a in self.project.assets]
        for path in (self.project_path, self._settings_path):
            if path:
                protected.extend(path + suffix for suffix in ("", "-wal", "-shm", "-journal"))
        options = ExportOptions(target, tuple(protected))
        dialog = ExportDialog(self._exporter, plan, options, self)
        dialog.setWindowTitle(title)
        self._export = dialog
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.finished.connect(self._export_closed)
        dialog.open()
        self.refresh()

    def _export_closed(self) -> None:
        self._export = None
        self.refresh()

    def imported(self, project: Project, assets: tuple[Asset, ...]) -> None:
        """追加新素材，首次定位到本批第一份新原片。"""
        self._assets.update((asset.asset_id, asset) for asset in assets)
        self._changed(project)
        self.player.selector.populate(project)
        self.player.load(assets[0])
        self.playlist.describe(project)
        self._filter()

    def switch(self, path: str, project: Project, assets: dict[int, Asset]) -> None:
        """清空旧项目的播放会话、筛选与编辑状态，切换至校验过的快照。"""
        self._version += 1
        self._cancel_precise()
        self.player.clear()
        self._cache.clear()
        self.tactics.reset()
        self._hidden_tactics_clip = None
        self.tabs.setCurrentIndex(0)
        self.project_path, self.project, self._assets = path, project, assets
        self.dirty = False
        self._event_id = None
        self.events.select(None, project)
        self.editor.clear()
        self.clips.loop.setChecked(False)
        with QSignalBlocker(self.clips):
            self.clips.reset_filters()
        self.clips.populate(project, project.clips[0].clip_id if project.clips else None)
        self.playlist.populate(project, 0)
        self.player.selector.populate(project)
        self.statusBar().showMessage("项目已打开" if path else "新建项目  ·  Ctrl+I 打开录像")
        if assets:
            self.player.load(next(iter(assets.values())))
        self.player.open_button.setFocus()
        self.refresh()

    def closeEvent(self, event: QCloseEvent) -> None:
        """未保存先确认，工作中的连接和后台线程不随窗口提前销毁。"""
        if self.closed:
            event.accept()
            return
        if self.files.job or self._export:
            if self._export:
                self._export.shutdown()
            self.statusBar().showMessage("请等待当前任务结束后再退出")
            event.ignore()
        elif self.dirty:
            event.ignore()
            self.files.confirm(self._exit)
        else:
            self.shutdown()
            event.accept()

    def _exit(self) -> None:
        self.shutdown()
        self.close()

    def shutdown(self) -> None:
        """停止发起任务并释放播放输出，可多次调用。"""
        if not self.closed:
            self.closed = True
            self._cancel_precise()
            self.player.shutdown()
            self._cache.shutdown()
            if self._export:
                self._export.shutdown()

    def wait_for_shutdown(self) -> None:
        """仅在应用事件循环结束后回收意外退出时仍活跃的工作。"""
        self._cache.wait_for_shutdown()
        if self.files.job:
            self.files.job.wait()
        if self._export:
            self._export.wait_for_shutdown()
