"""从真实桌面按键、项目读写到已发布 MP4 的独立验收。"""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import struct
import subprocess
from time import monotonic, sleep

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QWidget

from app.__main__ import build_window
from app.ui.export_dialog import ExportDialog

pytestmark = [pytest.mark.gui, pytest.mark.media]
KEY = Qt.Key
CTRL = Qt.KeyboardModifier.ControlModifier
LEFT = Qt.MouseButton.LeftButton


def _wait(condition, operation, timeout=15):
    deadline = monotonic() + timeout
    while not condition():
        if monotonic() > deadline:
            pytest.fail(f"等待{operation}超时，当前对话框 {QApplication.activeModalWidget()}")
        QApplication.processEvents()
        sleep(0.005)


def _select(path: Path):
    _wait(lambda: isinstance(QApplication.activeModalWidget(), QFileDialog), "文件选择")
    dialog = QApplication.activeModalWidget()
    dialog.setDirectory(str(path.parent))
    dialog.selectFile(path.name)
    assert Path(dialog.selectedFiles()[0]) == path
    dialog.accept()
    assert not dialog.isVisible()


def _digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _answer(label):
    _wait(lambda: isinstance(QApplication.activeModalWidget(), QMessageBox), "未保存提示")
    box = QApplication.activeModalWidget()
    buttons = {button.text(): button for button in box.buttons()}
    assert set(buttons) == {"保存", "放弃", "取消"}
    QTest.mouseClick(buttons[label], LEFT)


def _check_mp4(path):
    data = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-count_frames", "-show_streams",
        "-show_format", "-of", "json", str(path),
    ]))
    video, audio = data["streams"]
    assert int(video["nb_read_frames"]) == 510
    assert (video["width"], video["height"]) == (1920, 1080)
    assert video["avg_frame_rate"] == video["r_frame_rate"] == "30/1"
    assert video["pix_fmt"] == "yuv420p" and video["codec_name"] == "h264"
    assert data["format"]["duration"] == "17.000000"
    assert video["duration"] == "17.000000"
    assert audio["codec_name"] == "aac" and audio["sample_rate"] == "48000"
    assert audio["channels"] == 2 and audio["channel_layout"] == "stereo"
    atoms = []
    size = path.stat().st_size
    with path.open("rb") as stream:
        while (start := stream.tell()) < size:
            length, name = struct.unpack(">I4s", stream.read(8))
            if length == 1:
                length, = struct.unpack(">Q", stream.read(8))
            elif length == 0:
                length = size - start
            assert stream.tell() <= start + length <= size
            stream.seek(start + length)
            atoms.append(name)
    assert atoms.index(b"moov") < atoms.index(b"mdat")


def _export(window, path, mode):
    window.setFocus()
    if mode == "success":
        QTest.mouseClick(window.clips.export_button, LEFT)
    else:
        QTest.keyClick(window, KEY.Key_E, CTRL | Qt.KeyboardModifier.ShiftModifier)
    _select(path)
    _wait(lambda: isinstance(QApplication.activeModalWidget(), ExportDialog), "导出窗口")
    dialog = QApplication.activeModalWidget()
    progress = []

    def on_progress(percent):
        if 0 < percent < 99 and not progress:
            progress.append(percent)
            if mode == "cancel":
                QTest.mouseClick(dialog.button, LEFT)
            elif mode == "race":
                # 真编码期间有别的程序新建同名文件，发布必须失败。
                path.write_bytes(b"other process")

    dialog.bar.valueChanged.connect(on_progress)
    _wait(lambda: not dialog.running, "编码和验片", timeout=120)
    message = dialog.summary.text()
    if mode == "protected":
        assert "禁止覆盖" in message, message
    else:
        assert progress, message
    if mode == "success":
        assert dialog.bar.value() == 100 and str(path) in message
    else:
        assert dialog.bar.value() < 100
        if mode == "cancel":
            assert "取消" in message and not path.exists()
        if mode == "race":
            assert "目标" in message and path.read_bytes() == b"other process"
    QTest.mouseClick(dialog.button, LEFT)
    _wait(lambda: not QApplication.activeModalWidget(), "关闭导出窗口")


def test_goal(samples, media_tmp):
    app = QApplication.instance() or QApplication([])
    source = media_tmp / "原片 A.mp4"
    shutil.copyfile(samples["A"], source)
    before = _digest(source)
    project = media_tmp / "比赛 复盘.fproj"
    target = media_tmp / "进球 第 1 段.mp4"
    window = build_window(settings_path=str(media_tmp / "settings.sqlite"))
    window.show()
    window.activateWindow()
    player = window.player
    try:
        assert QTest.qWaitForWindowActive(window)
        QTest.keyClick(window, KEY.Key_I, CTRL)
        _select(source)
        _wait(lambda: player.ready and player.can_mark, "载入首帧")
        player.target.setValue(161000)
        QTest.mouseClick(player.jump_button, LEFT)
        assert not player.can_mark
        QTest.keyClick(window, KEY.Key_6)
        assert not window.project.events
        _wait(lambda: player.can_mark and player.position_ms == 161000, "定位")
        QTest.keyClick(window, KEY.Key_6)
        event, = window.project.events
        clip, = window.project.clips
        assert (event.at_ms, event.event_type) == (161000, 6)
        assert (clip.start_ms, clip.end_ms) == (149000, 166000)
        assert clip.event_id == event.event_id and window.dirty
        note = window.events.note
        note.setFocus()
        QTest.keyClicks(note, "6 11")
        assert window.project.events[0].note == "6 11"
        assert len(window.project.events) == len(window.project.clips) == 1
        surface = player.findChild(QWidget, "videoSurface")
        QTest.mouseClick(surface.childAt(surface.rect().center()), LEFT)
        assert not note.hasFocus()
        QTest.keyClick(app.focusWidget(), KEY.Key_S, CTRL)
        _select(project)
        _wait(lambda: project.exists() and not window.dirty, "首次发布项目")
        with closing(sqlite3.connect(project)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
            assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            assert db.execute("SELECT at_ms,event_type,note FROM events").fetchall() == [
                (161000, 6, "6 11")
            ]
            assert db.execute("SELECT start_ms,end_ms FROM clips").fetchall() == [
                (149000, 166000)
            ]
            assert db.execute("SELECT sha256 FROM assets").fetchone() == (before,)
            assert not db.execute("SELECT * FROM playlist_items").fetchall()
        saved = window.project
        QTest.keyClick(window, KEY.Key_N, CTRL)
        assert not window.project.assets
        QTest.keyClick(window, KEY.Key_O, CTRL)
        _select(project)
        _wait(lambda: player.can_mark and window.project == saved, "重开校验")
        assert note.toPlainText() == "6 11"
        window.clips.table.setFocus()
        QTest.keyClick(window, KEY.Key_P)
        _wait(lambda: player.previewing and 149000 < player.position_ms < 166000,
              "播放单段")
        QTest.keyClick(window, KEY.Key_6)
        assert window.project == saved
        QTest.keyClick(window, KEY.Key_Escape)
        _wait(lambda: not player.previewing and player.can_mark, "退出预览")
        player.seek_ms(169500)
        _wait(lambda: player.can_mark and player.position_ms == 169500, "片尾定位")
        QTest.keyClick(window, KEY.Key_Space)
        _wait(lambda: player.position_ms == 170000, "自然到达 EOF")
        QTest.keyClick(window, KEY.Key_6)
        assert not player.can_mark and window.project == saved
        project_alias = media_tmp / "项目硬链接.mp4"
        project_alias.hardlink_to(project)
        expected = {source, project, project_alias}
        project_hash = _digest(project)
        for mode, output in (
            ("protected", source), ("protected", project_alias), ("success", target),
            ("cancel", media_tmp / "取消.mp4"), ("race", media_tmp / "冲突.mp4"),
        ):
            _export(window, output, mode)
            if mode in ("success", "race"):
                expected.add(output)
            assert _digest(source) == before and _digest(project) == project_hash
            assert set(media_tmp.iterdir()) == expected
            if mode == "success":
                _check_mp4(target)
        print(f"{player.backend_label.text()} 161000 [149000,166000) 17000 ms 510 帧")
    finally:
        window.shutdown()
        window.wait_for_shutdown()
        window.close()
        window.deleteLater()
        app.processEvents()


def test_project_actions(samples, media_tmp):
    app = QApplication.instance() or QApplication([])
    path = media_tmp / "复盘.fproj"
    occupied = media_tmp / "已有.fproj"
    occupied.write_bytes(b"existing")
    window = build_window(settings_path=str(media_tmp / "settings.sqlite"))
    window.show()
    window.activateWindow()
    try:
        assert QTest.qWaitForWindowActive(window)
        QTest.mouseClick(window.player.open_button, LEFT)
        _select(samples["B"])
        _wait(lambda: window.player.can_mark, "载入无声录像")
        QTest.mouseClick(window.events.buttons[6], LEFT)
        snapshot = window.project
        assert snapshot.events[0].event_type == 6
        window.close()
        _answer("取消")
        assert window.isVisible() and window.dirty and window.project == snapshot

        # 失败的首次保存不能触发后续新建，也不能清掉未保存标志。
        QTest.keyClick(window, KEY.Key_N, CTRL)
        _answer("保存")
        _select(occupied)
        _wait(lambda: isinstance(app.activeModalWidget(), QMessageBox), "拒绝覆盖")
        assert "已有" in app.activeModalWidget().text()
        app.activeModalWidget().accept()
        assert occupied.read_bytes() == b"existing"
        assert window.dirty and not window.project_path and window.project == snapshot
        QTest.keyClick(window, KEY.Key_N, CTRL)
        _answer("保存")
        _select(path)
        _wait(lambda: not window.project.assets and not window.dirty, "保存后新建")
        QTest.keyClick(window, KEY.Key_O, CTRL)
        _select(path)
        _wait(lambda: window.project == snapshot and window.player.ready, "重开选段")
        category = window.events.category
        category.setCurrentIndex(category.findData(9))
        assert window.project.events[0].event_type == 9
        assert window.project.clips == snapshot.clips
        assert window.clips.table.item(0, 0).text() == "传球"
        QTest.keyClick(window, KEY.Key_S, CTRL)
        _wait(lambda: not window.dirty, "原地保存")
        QTest.mouseClick(window.events.buttons[7], LEFT)
        assert len(window.project.events) == 2
        window.close()
        _answer("放弃")
        assert not window.isVisible()
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
            assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            assert db.execute("SELECT event_type FROM events").fetchall() == [(9,)]
        assert set(media_tmp.iterdir()) == {occupied, path}
    finally:
        window.shutdown()
        window.wait_for_shutdown()
        window.close()
        window.deleteLater()
        app.processEvents()
