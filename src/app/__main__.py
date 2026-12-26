"""Windows 桌面应用组装和生命周期。"""

import json
import os
from pathlib import Path
import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QRawFont
from PySide6.QtWidgets import QApplication, QMessageBox

from app.ui.export_dialog import ExportDialog

from app.rendering import renderer
from app.media.export import FFmpegExporter
from app.media.player_factory import create_player
from app.media.preview_cache import PreviewCache
from app.media.probe import FFmpegProber
from app.media.relink import verify_asset
from app.storage.project import ProjectStore
from app.storage.settings import SettingsStore
from app.ui.main_window import MainWindow


def build_window(*, settings_path: str | None = None) -> MainWindow:
    """在已有 QApplication 内组装窗口。允许注入隔离的偏好库路径。"""
    # QtMultimedia 由播放工厂首次创建 Qt 后端时延迟导入。
    os.environ["QT_MEDIA_BACKEND"] = "ffmpeg"
    settings = SettingsStore(settings_path)
    path = str(settings.path)
    window = MainWindow(
        ProjectStore(path), FFmpegProber(), create_player, FFmpegExporter(renderer),
        path, settings, verify_asset, renderer.render_annotations, PreviewCache(renderer),
    )
    # 在主线程完成字体注册，画布命中、原位编辑与后台合成使用同一字族。
    window.player.canvas.label_family = renderer.label_font_family()
    if settings.path.exists():
        window.files.load_settings()
    return window


def _smoke(app: QApplication, window: MainWindow, source: str, output: Path) -> None:
    """在独占目录驱动真实窗口，等待播放器、保存和导出各自的完成通知。"""
    timer = QTimer(window)
    timer.setInterval(50)
    player = window.player
    phase = "load"
    report = {}

    def finish(error: str = "") -> None:
        timer.stop()
        if error:
            report["error"] = error
        try:
            with (output / "result.json").open("x", encoding="utf-8") as stream:
                json.dump(report, stream, ensure_ascii=False)
        finally:
            app.exit(int(bool(error)))

    def advance() -> None:
        nonlocal phase
        modal = app.activeModalWidget()
        if isinstance(modal, QMessageBox):
            finish(modal.text())
        elif phase == "load" and player.can_mark:
            report.update(backend=player.backend_label.text().removeprefix("播放后端  "),
                          reason=player.backend_label.toolTip())
            phase = "seek"
            player.seek_ms(161000)
        elif phase == "seek" and player.can_mark and player.position_ms == 161000:
            report["position_ms"] = player.position_ms
            window.events.buttons[6].click()
            phase = "freeze"
            player.seek_ms(157000)
        elif phase == "freeze" and player.can_mark and player.position_ms == 157000:
            player.freeze_button.click()
            freeze = window.tactics.freeze
            if not freeze or freeze.at_ms != 157000 or freeze.duration_ms != 3000:
                raise ValueError("未能在 157000 ms 插入 3 秒定格")
            label = "前插接应"
            family, path = renderer.label_font_registration()
            # 直接查注册成功的文件，避免其他同名字族补字掩盖离线包问题。
            raw = QRawFont(str(path), 32) if path else QRawFont()
            report.update(font_family=family, font_path=str(path) if path else "",
                          chinese_glyphs=raw.isValid() and all(
                              raw.supportsCharacter(ord(c)) for c in label))
            canvas = player.canvas
            canvas.created.emit("text", {"x": 1000, "y": 1500, "text": label},
                                {"font_size": 32, "color": "#ffdc38"})
            canvas.created.emit("ellipse", {"x": 4000, "y": 6000, "w": 2000, "h": 1200},
                                {"width": 8, "color": "#ffdc38"})
            if (len(canvas.layers) != 2
                    or any(a.freeze_id != freeze.freeze_id for a in canvas.layers)):
                raise ValueError("定格未同时显示文字与圆环")
            phase = "save"
            window.files.save(new_path=str(output / "goal.fproj"))
        elif phase == "save" and not window.files.job:
            phase = "export"
            window._start_export(window._plan(False), "冒烟导出", str(output / "goal.mp4"))
        elif phase == "export" and isinstance(modal, ExportDialog) and not modal.running:
            finish("" if modal.bar.value() == 100 else modal.summary.text())

    def tick() -> None:
        try:
            advance()
        except Exception as exc:
            finish(str(exc))

    timer.timeout.connect(tick)
    QTimer.singleShot(150000, lambda: finish(f"{phase} 超时"))
    window.files.import_paths([source])
    timer.start()


def main() -> int:
    """启动主窗口，退出事件循环后收回仍在工作的后台任务。"""
    os.environ["QT_MEDIA_BACKEND"] = "ffmpeg"
    app = QApplication(sys.argv)
    app.setApplicationName("足球复盘")
    smoke = len(sys.argv) == 4 and sys.argv[1] == "--smoke"
    if smoke:
        output = Path(sys.argv[3]).resolve()
        output.mkdir(exist_ok=False)
        window = build_window(settings_path=str(output / "settings.sqlite"))
    else:
        window = build_window()
    app.aboutToQuit.connect(window.shutdown)
    try:
        window.show()
        if smoke:
            _smoke(app, window, sys.argv[2], output)
        return app.exec()
    finally:
        window.shutdown()
        window.wait_for_shutdown()


if __name__ == "__main__":
    sys.exit(main())
