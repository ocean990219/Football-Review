"""通过实际窗口验证设置、部分失联、重连与保存重开。"""

from contextlib import contextmanager
from dataclasses import replace
import shutil
from time import monotonic, sleep

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from app.__main__ import build_window
from app.core.models import Clip, Event, EventPlayer, PlaylistItem, Project
from app.media.probe import probe
from app.storage.project import ProjectStore
from app.storage.settings import SettingsStore
from app.ui.export_dialog import ExportDialog
from app.ui.relink_dialog import RelinkDialog
from app.ui.settings_dialog import SettingsDialog

pytestmark = [pytest.mark.gui, pytest.mark.media]


def wait(condition):
    deadline = monotonic() + 30
    while not condition():
        if monotonic() > deadline:
            pytest.fail(f"等待窗口超时 {QApplication.activeModalWidget()}")
        QApplication.processEvents()
        sleep(0.005)


def modal(kind):
    wait(lambda: isinstance(QApplication.activeModalWidget(), kind))
    return QApplication.activeModalWidget()


def choose(path):
    dialog = modal(QFileDialog)
    dialog.setDirectory(str(path.parent))
    dialog.selectFile(path.name)
    dialog.accept()


@contextmanager
def desktop(settings):
    app = QApplication.instance() or QApplication([])
    window = build_window(settings_path=str(settings))
    window.show()
    try:
        wait(lambda: not window.files.job)
        yield window
    finally:
        window.shutdown()
        window.wait_for_shutdown()
        window.close()
        window.deleteLater()
        app.processEvents()


def test_settings_apply_only_to_future_marks(samples, media_tmp):
    settings = media_tmp / "偏好.sqlite"
    with desktop(settings) as window:
        window.files.import_files()
        choose(samples["A"])
        wait(lambda: window.player.can_mark)
        window.events.buttons[6].click()
        first, = window.project.clips
        assert first.end_ms == 5000
        window.actions["settings"].trigger()
        dialog = modal(SettingsDialog)
        assert len(dialog.fields) == 10
        after = dialog.fields[6][1]
        for invalid in ("1.5", "", "0", "61", "oops"):
            after.setText(invalid)
            dialog.accept()
            assert dialog.isVisible() and dialog.error.text() and not settings.exists()
        after.setText("3")
        dialog.accept()
        wait(lambda: not window.files.job)
        window.events.buttons[6].click()
        assert window.project.clips[0] == first
        assert window.project.clips[1].end_ms == 3000
        window.files.new()
        box = modal(QMessageBox)
        next(b for b in box.buttons() if b.text() == "放弃").click()
        assert not window.project.assets
    with desktop(settings) as window:
        window.files.import_files()
        choose(samples["B"])
        wait(lambda: window.player.can_mark)
        window.events.buttons[6].click()
        assert window.project.clips[0].end_ms == 3000
        window.actions["settings"].trigger()
        dialog = modal(SettingsDialog)
        dialog.reset_buttons[6].click()
        assert dialog.fields[6][1].text() == "5"
        dialog.reject()
        assert SettingsStore(settings).load()[6].after_ms == 3000
        window.actions["settings"].trigger()
        dialog = modal(SettingsDialog)
        dialog.reset_all.click()
        dialog.accept()
        wait(lambda: not window.files.job)
        assert SettingsStore(settings).load()[6].after_ms == 5000


def test_relink_and_export_with_missing_asset(samples, media_tmp):
    settings = media_tmp / "偏好.sqlite"
    target = media_tmp / "复盘.fproj"
    source = media_tmp / "原片 B.mp4"
    shutil.copyfile(samples["B"], source)
    game, _ = Project().register_assets(
        [(str(path), probe(path)) for path in (samples["A"], source)], 1,
    )
    game = replace(
        game,
        events=(Event(7, 2, 350, 6, "主队", ("反击",), "旧备注", 2),),
        event_players=(EventPlayer(3, 7, 11, "李"),),
        clips=(Clip(1, 1, None, 0, 500, 1), Clip(2, 2, 7, 0, 600, 2)),
        playlist_items=(PlaylistItem(0, 1), PlaylistItem(1, 2)),
    )
    store = ProjectStore(str(settings))
    store.save_new(str(target), game)
    moved = source.rename(media_tmp / "正确 新路径.mp4")
    with desktop(settings) as window:
        window.files.open()
        choose(target)
        warning = modal(QMessageBox)
        assert "片段 2" in warning.text()
        warning.accept()
        wait(lambda: window.player.can_mark)
        assert window.project == game and not window.dirty
        window.clips.table.setCurrentCell(1, 0)
        window.events.note.setPlainText("失联时修改的备注")
        game = replace(game, events=(replace(game.events[0], note="失联时修改的备注"),))
        assert window.project == game and window.dirty
        window.files.save()
        wait(lambda: not window.files.job)
        assert not window.dirty and store.open(str(target)) == game
        window.actions["export_all"].trigger()
        error = modal(QMessageBox)
        assert "第 2 项" in error.text()
        error.accept()
        window.clips.table.setCurrentCell(0, 0)
        window.actions["export"].trigger()
        output = media_tmp / "仅 A.mp4"
        choose(output)
        dialog = modal(ExportDialog)
        wait(lambda: not dialog.running)
        assert dialog.bar.value() == 100, dialog.summary.text()
        dialog.reject()
        assert probe(output).duration_ms == 500
        for path in (samples["A"], moved):
            window.actions["relink"].trigger()
            dialog = modal(RelinkDialog)
            assert "片段 2" in dialog.details.text()
            dialog.accept()
            choose(path)
            wait(lambda: not window.files.job)
            if path != moved:
                modal(QMessageBox).accept()
                assert window.project == game and not window.dirty
        expected = replace(
            game, assets=(game.assets[0], replace(game.assets[1], path=str(moved))),
        )
        assert window.project == expected and window.dirty
        window.files.save()
        wait(lambda: not window.files.job)
        assert not window.dirty and store.open(str(target)) == expected
