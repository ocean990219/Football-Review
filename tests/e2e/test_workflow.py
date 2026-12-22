"""M3 实际桌面、上下半场、项目和成片的连续验收。"""

from contextlib import contextmanager
import json
from pathlib import Path
import shutil
import subprocess
from time import monotonic

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QLineEdit, QMessageBox

from app.__main__ import build_window
from app.ui.export_dialog import ExportDialog

pytestmark = [pytest.mark.gui, pytest.mark.media]
K = Qt.Key
CTRL = Qt.KeyboardModifier.ControlModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
ALT = Qt.KeyboardModifier.AltModifier
LEFT = Qt.MouseButton.LeftButton


def wait(condition, description, timeout=15):
    deadline = monotonic() + timeout
    while not condition():
        if monotonic() > deadline:
            modal = QApplication.activeModalWidget()
            hint = modal.text() if isinstance(modal, QMessageBox) else modal
            pytest.fail(f"等待{description}超时，当前对话框 {hint}")
        QTest.qWait(10)


def choose(*paths):
    wait(lambda: isinstance(QApplication.activeModalWidget(), QFileDialog), "选文件")
    dialog = QApplication.activeModalWidget()
    dialog.setDirectory(str(paths[0].parent))
    if len(paths) > 1:
        assert dialog.fileMode() == QFileDialog.FileMode.ExistingFiles
        edit = dialog.findChild(QLineEdit, "fileNameEdit")
        edit.setText(" ".join(f'"{path.name}"' for path in paths))
    else:
        dialog.selectFile(paths[0].name)
    assert [Path(name) for name in dialog.selectedFiles()] == list(paths)
    dialog.accept()
    assert not dialog.isVisible()


def answer(label, *messages):
    wait(lambda: isinstance(QApplication.activeModalWidget(), QMessageBox), "确认")
    box = QApplication.activeModalWidget()
    for message in messages:
        assert message in box.text(), box.text()
    button = next(b for b in box.buttons() if b.text() == label)
    QTest.mouseClick(button, LEFT)


@contextmanager
def desktop(directory):
    app = QApplication.instance() or QApplication([])
    window = build_window(settings_path=str(directory / "settings.sqlite"))
    window.show()
    window.activateWindow()
    try:
        assert QTest.qWaitForWindowActive(window)
        yield window
    finally:
        window.shutdown()
        window.wait_for_shutdown()
        window.close()
        window.deleteLater()
        app.processEvents()


def key(window, code, modifiers=Qt.KeyboardModifier.NoModifier):
    window.setFocus()
    QTest.keyClick(window, code, modifiers)


def jump(window, target_ms):
    player = window.player
    player.target.setValue(target_ms)
    QTest.mouseClick(player.jump_button, LEFT)
    wait(lambda: player.ready and player.position_ms == target_ms, f"定位 {target_ms}")


def click_row(window, row):
    table = window.clips.table
    item = table.item(row, 0)
    table.scrollToItem(item)
    QTest.mouseClick(table.viewport(), LEFT, pos=table.visualItemRect(item).center())


def player_entry(window, number, name):
    editor = window.events.players
    editor.number.setFocus()
    QTest.keyClicks(editor.number, number)
    editor.name.setFocus()
    QTest.keyClicks(editor.name, name)
    QTest.mouseClick(editor.add_button, LEFT)


def published(path, frames):
    choose(path)
    wait(lambda: isinstance(QApplication.activeModalWidget(), ExportDialog), "整集导出")
    dialog = QApplication.activeModalWidget()
    wait(lambda: not dialog.running, "发布", 120)
    assert dialog.bar.value() == 100, dialog.summary.text()
    QTest.mouseClick(dialog.button, LEFT)
    wait(lambda: not QApplication.activeModalWidget(), "关闭导出窗口")
    data = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-count_frames", "-show_streams",
        "-of", "json", str(path),
    ]))
    video, audio = data["streams"]
    assert int(video["nb_read_frames"]) == frames
    assert audio["codec_name"] == "aac"
    return video


def test_two_halves_review(samples, media_tmp):
    path = media_tmp / "第 1 场.fproj"
    with desktop(media_tmp) as window:
        player = window.player
        key(window, K.Key_I, CTRL)
        choose(samples["A"], samples["B"])
        wait(lambda: player.can_mark and player.selector.count() == 2, "双素材")
        a, b = window.project.assets
        assert [Path(x.path) for x in (a, b)] == [samples["A"], samples["B"]]
        jump(window, 161000)
        key(window, K.Key_1)
        editor = window.events.players
        editor.team.setText(" 主队 ")
        editor.tags.setText("传中，禁区,传中")
        window.events.note.setPlainText("回合一")
        player_entry(window, "11", "Lee")
        player_entry(window, "011", "Lee")
        player_entry(window, "9", "Wu")
        assert [p.shirt_no for p in window.project.event_players] == [11, 9]
        assert window.project.events[0].tags == ("传中", "禁区")
        key(window, K.Key_A)
        key(window, K.Key_A)
        assert len(window.project.playlist_items) == 1
        key(window, K.Key_7)  # 同一回合的重叠段
        key(window, K.Key_I)
        player.selector.setCurrentIndex(1)
        wait(lambda: player.can_mark and player.position_ms == 0, "换片归零")
        assert window.editor.start_ms is None
        jump(window, 5000)
        key(window, K.Key_1)
        editor.number.setFocus()
        QTest.keyClicks(editor.number, "1")
        wait(lambda: editor.suggestions.count() == 1, "跨半场联想")
        assert "主队" in editor.suggestions.itemText(0)
        QTest.keyClick(editor.number, K.Key_Down)
        QTest.keyClick(editor.number, K.Key_Return)
        QTest.mouseClick(editor.add_button, LEFT)
        assert window.project.events[-1].team == "主队"
        assert window.project.event_players[-1].shirt_no == 11
        key(window, K.Key_A)
        items = window.project.playlist_items
        library = window.clips
        library.player.setText("11")
        library.category.setCurrentIndex(library.category.findData(1))
        assert library.table.rowCount() == 2
        assert [library.table.item(i, 1).text() for i in range(2)] == [
            samples["A"].name, samples["B"].name,
        ]
        QTest.mouseClick(library.clear_button, LEFT)
        assert library.table.rowCount() == 3
        assert items == window.project.playlist_items

        click_row(window, 2)
        wait(lambda: player.ready and player.position_ms == 0, "载入片段")
        jump(window, 1000)
        key(window, K.Key_I)
        jump(window, 9000)
        key(window, K.Key_O)
        key(window, K.Key_Return, CTRL | SHIFT)
        clip = window.project.clips[-1]
        assert (clip.start_ms, clip.end_ms) == (1000, 9000)
        assert window.project.events[-1].at_ms == 5000
        playlist = window.playlist.list
        playlist.setFocus()
        QTest.keyClick(playlist, K.Key_Up, ALT)
        saved = window.project
        assert [i.clip_id for i in saved.playlist_items] == [3, 1]
        key(window, K.Key_Delete)
        assert window.project == saved
        key(window, K.Key_S, CTRL)
        choose(path)
        wait(lambda: not window.dirty and path.exists(), "保存")
        assert window.close()

    with desktop(media_tmp) as window:
        player = window.player
        key(window, K.Key_O, CTRL)
        choose(path)
        wait(lambda: player.can_mark and window.project == saved, "完整重开")
        key(window, K.Key_BracketRight)
        key(window, K.Key_P, SHIFT)
        wait(lambda: player.previewing and player.selector.currentIndex() == 1
             and 1000 < player.position_ms < 9000, "B 入点")
        assert not player.can_mark and player.rate.currentText() == "1×"
        key(window, K.Key_6)
        key(window, K.Key_L)
        assert not window.clips.loop.isChecked() and window.project == saved
        wait(lambda: player.previewing and player.selector.currentIndex() == 0
             and 149000 < player.position_ms < 166000, "A 入点", 25)
        wait(lambda: not player.previewing and player.ready, "末项停止", 32)
        assert 166000 <= player.position_ms < 166500
        assert player.rate.currentIndex() == 2
        click_row(window, 1)
        key(window, K.Key_A)
        key(window, K.Key_E, CTRL)
        answer("返回编辑", "2", "3", "00:02:33.000", "00:02:45.000")
        assert not QApplication.activeModalWidget()
        key(window, K.Key_E, CTRL)
        answer("继续原样导出", "2", "3")
        published(media_tmp / "保留重叠.mp4", 1110)
        playlist = window.playlist.list
        wait(playlist.isEnabled, "导出对话框关闭后恢复主窗体")
        window.activateWindow()
        playlist.setFocus()
        wait(playlist.hasFocus, "导出对话框关闭后集锦列表重新获得焦点")
        QTest.keyClick(playlist, K.Key_Delete)
        assert window.project == saved
        key(window, K.Key_E, CTRL)
        target = media_tmp / "下半场 先播.mp4"
        assert published(target, 750)["duration"] == "25.000000"
        pixels = subprocess.check_output([
            "ffmpeg", "-v", "error", "-i", str(target), "-an",
            "-vf", "crop=1920:2:0:134", "-pix_fmt", "gray", "-f", "rawvideo", "-",
        ])
        assert len(pixels) == 750 * 3840
        assert list(pixels[48::3840][i] > 128 for i in range(750)) == (
            [False] * 240 + [True] * 510
        )
        assert [v > 128 for v in pixels[348::3840]] == [True] * 240 + [False] * 510
        print("B → A 25000 ms，逐帧解码 240 + 510，保留重叠 1110 帧")


def test_manual_loop_and_deletions(samples, media_tmp):
    with desktop(media_tmp) as window:
        player = window.player
        key(window, K.Key_I, CTRL)
        choose(samples["B"])
        wait(lambda: player.can_mark, "B")
        key(window, K.Key_I)
        jump(window, 600)
        key(window, K.Key_O)
        key(window, K.Key_Return, CTRL)
        key(window, K.Key_A)
        saved = window.project
        assert saved.clips[0].event_id is None and not saved.events
        key(window, K.Key_I)
        key(window, K.Key_Return, CTRL | SHIFT)
        wait(lambda: isinstance(QApplication.activeModalWidget(), QMessageBox), "空段")
        QApplication.activeModalWidget().accept()
        assert window.project == saved
        key(window, K.Key_Escape)
        assert window.editor.start_ms is window.editor.end_ms is None
        key(window, K.Key_L)
        key(window, K.Key_P)
        for _ in range(2):
            wait(lambda: player.previewing and player.ready and player.position_ms < 300,
                 "循环回到入点")
            wait(lambda: player.previewing and player.position_ms >= 400, "循环播放")
        key(window, K.Key_Escape)
        assert not player.previewing
        QTest.mouseClick(window.editor.delete_button, LEFT)
        answer("取消", "片段", "第 1 项")
        assert window.project == saved
        QTest.mouseClick(window.editor.delete_button, LEFT)
        answer("删除")
        assert not window.project.clips and not window.project.playlist_items
        key(window, K.Key_6)
        player_entry(window, "9", "Wu")
        key(window, K.Key_A)
        QTest.mouseClick(window.events.delete_button, LEFT)
        answer("删除", "片段", "第 1 项")
        assert not window.project.events and not window.project.event_players
        assert not window.project.clips and not window.project.playlist_items


def test_missing_during_review(samples, media_tmp):
    source = media_tmp / "下半场.mp4"
    shutil.copyfile(samples["B"], source)
    with desktop(media_tmp) as window:
        key(window, K.Key_I, CTRL)
        choose(samples["A"])
        wait(lambda: window.player.can_mark, "A")
        key(window, K.Key_I, CTRL)
        choose(source)
        wait(lambda: window.player.can_mark and len(window.project.assets) == 2, "B")
        key(window, K.Key_1)
        key(window, K.Key_A)
        window.player.selector.setCurrentIndex(0)
        wait(lambda: window.player.can_mark, "A")
        key(window, K.Key_2)
        key(window, K.Key_A)
        file = media_tmp / "缺片.fproj"
        key(window, K.Key_S, CTRL)
        choose(file)
        wait(lambda: not window.dirty, "保存")
        key(window, K.Key_N, CTRL)
        source.rename(media_tmp / "已移走.mp4")
        key(window, K.Key_O, CTRL)
        choose(file)
        wait(lambda: isinstance(QApplication.activeModalWidget(), QMessageBox), "失联")
        QApplication.activeModalWidget().accept()
        wait(lambda: window.player.can_mark, "其余原片")
        key(window, K.Key_P, SHIFT)
        wait(lambda: isinstance(QApplication.activeModalWidget(), QMessageBox), "故障项")
        assert not window.player.previewing and window.playlist.list.currentRow() == 0
        assert "1" in QApplication.activeModalWidget().text()
        QApplication.activeModalWidget().accept()
