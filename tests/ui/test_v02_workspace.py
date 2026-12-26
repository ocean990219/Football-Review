"""使用真实播放器、视频帧和主窗体检查原位操作。"""

from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
from time import monotonic

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QInputMethodEvent, QKeyEvent, QRawFont, QWheelEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QWidget

from app.__main__ import build_window
from app.core.geometry import (
    arrow_points, label_size, lens_rects, norm_to_px, px_to_norm, shape_box,
)
from app.core.models import Project
from app.core.players import add_player
from app.rendering.renderer import label_font_family, label_font_registration, render_overlay_png

pytestmark = [pytest.mark.gui, pytest.mark.media]
K = Qt.Key
LEFT = Qt.MouseButton.LeftButton
CTRL = Qt.KeyboardModifier.ControlModifier


def wait(check, seconds=10):
    limit = monotonic() + seconds
    while not check():
        assert monotonic() < limit
        QTest.qWait(10)


@pytest.fixture
def empty_window(media_tmp):
    app = QApplication.instance() or QApplication([])
    view = build_window(settings_path=str(media_tmp / "settings.sqlite"))
    view.show()
    view.activateWindow()
    try:
        assert QTest.qWaitForWindowActive(view)
        yield view
    finally:
        view.shutdown()
        view.wait_for_shutdown()
        view.close()
        view.deleteLater()
        app.processEvents()


@pytest.fixture
def window(empty_window, samples):
    empty_window.files.import_paths([str(samples["A"]), str(samples["B"])])
    wait(lambda: empty_window.player.can_mark)
    return empty_window


def key(w, k, modifiers=Qt.KeyboardModifier.NoModifier):
    w.setFocus()
    QTest.keyClick(w, k, modifiers)


def jump(w, ms):
    w.player.target.setValue(ms)
    w.player.jump_button.click()
    wait(lambda: w.player.ready and w.player.position_ms == ms)


def test_target_drafts_and_filter(window):
    w = window
    assert w.windowTitle().endswith("足球复盘 V0.2")
    lib, editor, player = w.clips, w.editor, w.player
    for value, ms in (("02:37", 157000), ("02:37.125", 157125), ("157000", 157000)):
        player.target.setText(value)
        assert player.target.value() == ms
    player.target.setFocus()
    QTest.keyClick(player.target, K.Key_F)
    assert not w.project.freeze_frames
    key(w, K.Key_0)
    key(w, K.Key_1)
    assert lib.table.columnCount() == 7 and not lib.clear_button.isEnabled()
    jump(w, 1000)
    key(w, K.Key_I)
    assert not editor.apply_button.isEnabled()
    jump(w, 2000)
    key(w, K.Key_O)
    assert editor.apply_button.isEnabled()
    table = lib.table
    QTest.mouseClick(table.viewport(), LEFT, pos=table.visualItemRect(table.item(0, 0)).center())
    wait(lambda: player.ready and player.position_ms == 0)
    assert editor.interval() == (1000, 2000)
    editor.load_button.click()
    wait(lambda: player.ready)
    assert editor.interval() == (0, 8000) and not editor.apply_button.isEnabled()
    jump(w, 1000)
    key(w, K.Key_I)
    assert editor.apply_button.isEnabled()
    table.setCurrentCell(1, 0)
    assert not editor.apply_button.isEnabled()
    lib.category.setCurrentIndex(lib.category.findData(0))
    assert lib.selected is None and lib.clear_button.text() == "清除筛选 (1)"
    key(w, K.Key_6)
    assert "不可见" in w.statusBar().currentMessage() and lib.selected is None
    lib.clear_button.click()
    assert "恢复全部 3" in w.statusBar().currentMessage()
    assert not lib.clear_button.isEnabled()
    player.selector.setCurrentIndex(1)
    wait(lambda: player.can_mark)
    assert editor.start_ms is editor.end_ms is None


def test_overlay_and_freeze_preview(window):
    w = window
    player = w.player
    key(w, K.Key_6)
    key(w, K.Key_A)
    canvas = player.canvas
    assert w.tabs.count() == 2 and w.tabs.tabText(1) == "战术标注"
    player.tools.buttons["ellipse"].click()
    assert w.tabs.currentIndex() == 1
    center = canvas.rect().center()
    QTest.mousePress(canvas, LEFT, pos=center - QPoint(35, 25))
    QTest.mouseRelease(canvas, LEFT, pos=center + QPoint(35, 25))
    assert len(w.project.annotations) == 1 and len(canvas.layers) == 1
    key(w, K.Key_D, CTRL)
    assert len(w.project.annotations) == 2
    key(w, K.Key_Z, CTRL)
    assert len(w.project.annotations) == 1
    w.tactics.visibility.click()
    assert not canvas.layers
    w.tactics.visibility.click()
    assert len(canvas.layers) == 1
    jump(w, 3000)
    assert not canvas.layers
    jump(w, 1000)
    key(w, K.Key_F)
    assert w.project.freeze_frames[0].duration_ms == 3000
    assert not canvas.layers
    w.tactics.presets[1].click()
    assert w._plan(False).duration_ms == 6000
    assert "06.000" in w.playlist.list.item(0).text()
    w.tactics.enabled.click()
    assert w._plan(False).duration_ms == 5000
    w.tactics.enabled.click()
    QTest.mouseClick(canvas, LEFT, pos=center)
    assert w.project.annotations[-1].freeze_id == 1
    key(w, K.Key_Tab)
    assert not w.tabs.isVisible() and not w.clips.isVisible() and canvas.isVisible()
    key(w, K.Key_Tab)
    assert w.tabs.isVisible() and w.clips.isVisible()
    key(w, K.Key_P)
    wait(lambda: player.session.holding is not None)
    start = monotonic()
    assert player.position_ms == 1000 and not player._playing
    assert canvas.layers == (w.project.annotations[-1],)
    if player._player.info.name == "Qt FFmpeg":
        assert player._player._audio.isMuted()
    wait(lambda: player.position_ms > 1000)
    assert 0.90 < monotonic() - start < 2.0
    assert player.session.holding is None
    assert canvas.layers == (w.project.annotations[0],)
    key(w, K.Key_Escape)
    assert not player.previewing
    jump(w, 1000)
    key(w, K.Key_F)
    assert len(w.project.freeze_frames) == 1
    w.tactics.delete_freeze.click()
    assert not w.project.freeze_frames and len(w.project.annotations) == 1


def test_freeze_at_in_point_can_be_cancelled(window):
    w = window
    key(w, K.Key_6)
    key(w, K.Key_F)
    w.tactics.duration.setValue(500)
    w.player.tools.buttons["ellipse"].click()
    canvas = w.player.canvas
    QTest.mouseClick(canvas, LEFT, pos=canvas.rect().center())
    key(w, K.Key_P)
    wait(lambda: w.player.session.holding is not None)
    assert w.player.position_ms == 0 and len(canvas.layers) == 1
    key(w, K.Key_Escape)
    QTest.qWait(650)
    assert not w.player.previewing and not w.player._playing
    assert w.player.position_ms == 0
    if w.player._player.info.name == "Qt FFmpeg":
        assert not w.player._player._audio.isMuted()


def test_player_labels_and_drag_history(window):
    from app.core.events import update_event
    from app.core.models import EventPlayer

    w = window
    key(w, K.Key_6)
    players = tuple(EventPlayer(i, 1, i, f"球员{i}") for i in (7, 9, 11, 21))
    w._metadata(replace(update_event(w.project, 1, team="蓝队"), event_players=players))
    key(w, K.Key_A)
    item = w.clips.table.item(0, 2)
    assert item.text() == "7、9、11 +1" and "球员21" in item.toolTip()
    assert w.clips.table.item(0, 1).text() == "蓝队"
    assert "蓝队" in w.playlist.list.item(0).text()
    w.player.tools.buttons["player"].click()
    canvas = w.player.canvas
    center = canvas.rect().center()
    QTest.mouseClick(canvas, LEFT, pos=center)
    a, = w.project.annotations
    assert a.shape_type == "text" and "球员21" in a.geometry["text"]
    key(w, K.Key_V)
    QTest.mousePress(canvas, LEFT, pos=center)
    for offset in range(5, 25, 5):
        QTest.mouseMove(canvas, center + QPoint(offset, 0))
    QTest.mouseRelease(canvas, LEFT, pos=center + QPoint(25, 0))
    assert w.project.annotations[0].geometry["x"] > a.geometry["x"]
    key(w, K.Key_Z, CTRL)
    assert w.project.annotations == (a,)
    key(w, K.Key_Y, CTRL)
    assert w.project.annotations[0].geometry["x"] > a.geometry["x"]


def start_drawing(window, tool):
    key(window, K.Key_6)
    window.player.tools.buttons[tool].click()
    canvas = window.player.canvas
    assert canvas.editable and canvas.tool == tool
    return canvas, canvas.rect().center()


def drag(canvas, start, end, modifiers=Qt.KeyboardModifier.NoModifier, button=LEFT):
    QTest.mousePress(canvas, button, modifiers, start)
    QTest.mouseMove(canvas, (start + end) / 2)
    QTest.mouseRelease(canvas, button, modifiers, end)


def assert_drawing_controls(w, reason=""):
    player = w.player
    assert player.tools.toggle.isEnabled()
    assert player.can_mark == player.canvas.editable == (not reason)
    for button in (*player.tools.buttons.values(), player.freeze_button, w.tactics.insert):
        assert button.isEnabled() == (not reason)
        if reason:
            assert reason in button.toolTip()


def test_drawing_controls_follow_import_preview_and_end(empty_window, samples):
    w = empty_window
    player = w.player
    assert_drawing_controls(w, "导入视频")
    assert "未选片段时将自动创建手选片段" in w.tactics.hint.text()
    w.files.import_paths([str(samples["A"])])
    wait(lambda: player.can_mark)
    assert_drawing_controls(w)
    player.tools.buttons["ellipse"].click()
    QTest.mouseClick(player.canvas, LEFT, pos=player.canvas.rect().center())
    key(w, K.Key_P)
    wait(lambda: player.previewing and player.playing)
    assert_drawing_controls(w, "退出预览")
    player.tools.toggle.click()
    assert not player.tools.buttons["ellipse"].isVisible()
    player.tools.toggle.click()
    key(w, K.Key_Escape)
    wait(lambda: player.can_mark)
    assert_drawing_controls(w)
    jump(w, player.slider.maximum())
    assert_drawing_controls(w, "片尾")
    key(w, K.Key_F)
    assert not w.project.freeze_frames and "片尾" in w.statusBar().currentMessage()
    jump(w, 0)
    assert_drawing_controls(w)


@pytest.mark.parametrize("tool", [
    "ellipse", "run", "text", "magnifier", "pass", "curve", "rect", "polygon",
])
def test_draw_directly_then_reuse_manual_clip(window, tool):
    w = window
    player, canvas = w.player, w.player.canvas
    failed = QSignalSpy(canvas.failed)
    player.tools.buttons[tool].click()
    assert not w.project.clips and canvas.editable and canvas.tool == tool
    center = canvas.rect().center()
    start, end = center - QPoint(80, 20), center - QPoint(36, -16)
    if tool == "text":
        QTest.mouseClick(canvas, LEFT, pos=start)
        line = canvas.findChild(QLineEdit)
        assert line.hasFocus() and not w.project.clips
        line.setText("前插")
        QTest.keyClick(line, K.Key_Return)
    elif tool == "polygon":
        for pt in (start, end, QPoint(start.x(), end.y())):
            QTest.mouseClick(canvas, LEFT, pos=pt)
        assert not w.project.clips
        QTest.mouseClick(canvas, Qt.MouseButton.RightButton, pos=end)
    else:
        drag(canvas, start, end)
    clip, = w.project.clips
    assert clip.event_id is None and not w.project.events
    assert (clip.asset_id, clip.start_ms, clip.end_ms) == (player.asset_id, 0, 10000)
    assert w.clips.selected == w.tactics.clip == player.timeline.clip == clip
    assert w.statusBar().currentMessage() == f"已自动创建手选片段 #{clip.clip_id} 并添加标注"
    a, = w.project.annotations
    assert a.shape_type == ("path" if tool in ("pass", "run", "curve") else tool)
    assert a.clip_id == clip.clip_id and a.freeze_id is None
    assert (a.show_start_ms, a.show_end_ms) == (0, 3000)
    assert w.tactics.selected == a and canvas.layers == (a,)
    assert not canvas.grab().isNull() and failed.count() == 0
    player.tools.buttons["rect"].click()
    QTest.mouseClick(canvas, LEFT, pos=center + QPoint(65, 0))
    assert player.position_ms == 0 and w.project.clips == (clip,)
    assert len(w.project.annotations) == 2 and canvas.layers == w.project.annotations
    assert all(layer.clip_id == clip.clip_id for layer in canvas.layers)


def test_scrub_outside_clip_and_draw_on_other_asset(window):
    w = window
    player, canvas = w.player, w.player.canvas
    player.tools.buttons["run"].click()
    center = canvas.rect().center()
    QTest.mouseClick(canvas, LEFT, pos=center)
    first, = w.project.clips
    slider = player.slider
    drag(slider, QPoint(2, slider.height() // 2), slider.rect().center())
    wait(lambda: player.can_mark and player.position_ms > first.end_ms)
    at = player.position_ms
    assert canvas.editable and not canvas.layers and w.project.clips == (first,)
    QTest.mouseClick(canvas, LEFT, pos=center)
    second = w.clips.selected
    assert w.project.clips == (first, second) and player.position_ms == at
    assert (second.start_ms, second.end_ms) == (at - 5000, at + 10000)
    assert canvas.layers == (w.project.annotations[-1],)
    assert canvas.layers[0].clip_id == second.clip_id
    jump(w, second.start_ms)
    QTest.mouseClick(canvas, LEFT, pos=center)
    assert w.project.clips == (first, second)
    jump(w, second.end_ms)
    key(w, K.Key_F)
    third = w.clips.selected
    assert len(w.project.clips) == 3 and third.start_ms == second.end_ms - 5000
    assert w.tactics.freeze.clip_id == third.clip_id
    w.clips.table.setCurrentCell(0, 0)
    jump(w, 0)
    key(w, K.Key_F)
    player.selector.setCurrentIndex(1)
    wait(lambda: player.can_mark and player.asset_id == 2)
    assert w.clips.selected == first and not w.tactics.freeze
    jump(w, 9000)
    QTest.mouseClick(canvas, LEFT, pos=canvas.rect().center())
    last = w.clips.selected
    assert len(w.project.clips) == 4 and player.position_ms == 9000
    assert (last.asset_id, last.start_ms, last.end_ms) == (2, 4000, 10000)
    a, = canvas.layers
    assert a.clip_id == last.clip_id and a.freeze_id is None and a.show_end_ms == 10000


@pytest.mark.parametrize("entry", ["key", "player", "panel"])
def test_insert_freeze_without_clip(window, entry):
    w = window
    player = w.player
    assert not w.project.clips
    if entry == "key":
        key(w, K.Key_F)
    elif entry == "player":
        player.freeze_button.click()
    else:
        w.tabs.setCurrentIndex(1)
        w.tactics.insert.click()
    clip, = w.project.clips
    f, = w.project.freeze_frames
    assert w.clips.selected == clip and clip.event_id is None
    assert (clip.start_ms, clip.end_ms) == (0, 10000)
    assert w.tactics.freeze == f and f.clip_id == clip.clip_id and f.duration_ms == 3000
    assert player.position_ms == f.at_ms == 0
    assert w.statusBar().currentMessage() == f"已自动创建手选片段 #{clip.clip_id} 并插入定格"
    key(w, K.Key_F)
    assert w.project.clips == (clip,) and w.project.freeze_frames == (f,)
    player.tools.buttons["ellipse"].click()
    QTest.mouseClick(player.canvas, LEFT, pos=player.canvas.rect().center())
    assert player.canvas.layers == w.project.annotations
    assert player.canvas.layers[0].freeze_id == f.freeze_id


@pytest.mark.parametrize("freeze", [False, True])
def test_hidden_auto_clip_stays_active_until_filters_cleared(window, freeze):
    w = window
    canvas = w.player.canvas
    w.clips.team.setText("蓝队")
    w.player.tools.buttons["ellipse"].click()
    center = canvas.rect().center()
    if freeze:
        key(w, K.Key_F)
    else:
        QTest.mouseClick(canvas, LEFT, pos=center)
    clip, = w.project.clips
    assert w.clips.selected is None and w.clips.table.rowCount() == 0
    assert "请点击清除筛选查看" in w.statusBar().currentMessage()
    assert w.tactics.clip == clip
    QTest.mouseClick(canvas, LEFT, pos=center + QPoint(70, 0))
    assert w.project.clips == (clip,) and canvas.layers == w.project.annotations
    assert len(canvas.layers) == (1 if freeze else 2)
    assert canvas.layers[-1].freeze_id == (w.tactics.freeze.freeze_id if freeze else None)
    assert w.clips.team.text() == "蓝队" and w.clips.selected is None
    w.clips.clear_button.click()
    assert w.clips.selected == clip and canvas.layers == w.project.annotations


@pytest.mark.parametrize("trim", [False, True])
def test_inactive_freeze_explains_blocked_drawing(window, trim):
    w = window
    player, canvas = w.player, w.player.canvas
    jump(w, 4000)
    key(w, K.Key_F)
    if trim:
        jump(w, 0)
        key(w, K.Key_I)
        jump(w, 4000)
        key(w, K.Key_O)
        w.editor.apply_button.click()
        w.tactics.mode.setCurrentIndex(1)
        assert w.clips.selected.end_ms == w.tactics.freeze.at_ms
    else:
        w.tactics.enabled.click()
        assert not w.tactics.freeze.enabled
    assert player.can_mark and not canvas.editable and player.freeze_button.isEnabled()
    player.tools.buttons["ellipse"].click()
    before = w.project
    QTest.mouseClick(canvas, LEFT, pos=canvas.rect().center())
    message = w.statusBar().currentMessage()
    assert "定格" in message and "停用或越界" in message and "原片播放叠加" in message
    assert w.project == before and not canvas.layers
    w.tactics.mode.setCurrentIndex(0)
    assert canvas.editable


def test_free_ellipse_move_resize_and_shift(window):
    canvas, center = start_drawing(window, "ellipse")
    start, end = center - QPoint(92, 28), center + QPoint(12, 14)
    drag(canvas, end, start)
    original, = window.project.annotations
    rect = canvas.content
    assert shape_box(original.geometry, rect) == (start.x(), start.y(), 104, 42)
    moved = QSignalSpy(canvas.moved)
    changed = QSignalSpy(canvas.geometry_changed)
    offset = QPoint(12, 15)
    middle = (start + end) / 2
    drag(canvas, middle, middle + offset)
    translated, = window.project.annotations
    assert moved.count() == 1 and changed.count() == 0
    assert shape_box(translated.geometry, rect) == (start.x() + 12, start.y() + 15, 104, 42)
    key(window, K.Key_Z, CTRL)
    assert window.project.annotations == (original,)
    key(window, K.Key_Y, CTRL)
    corner = end + offset
    QTest.mousePress(canvas, LEFT, pos=corner)
    for i in range(1, 6):
        QTest.mouseMove(canvas, corner + QPoint(i * 4, i))
    assert canvas.layers == (translated,) and changed.count() == 0
    QTest.mouseRelease(canvas, LEFT, pos=corner + QPoint(20, 5))
    assert changed.count() == 1 and moved.count() == 1
    key_id, geometry = changed.at(0)
    assert key_id == translated.annotation_id
    assert shape_box(geometry, rect) == (start.x() + 12, start.y() + 15, 124, 47)
    resized = replace(translated, geometry=geometry)
    assert window.project.annotations == (resized,)
    key(window, K.Key_Z, CTRL)
    assert window.project.annotations == (translated,)
    key(window, K.Key_Y, CTRL)
    assert window.project.annotations == (resized,)
    assert canvas.tool == "ellipse"
    drag(canvas, center + QPoint(65, -42), center + QPoint(127, 0),
         Qt.KeyboardModifier.ShiftModifier)
    assert len(window.project.annotations) == 2
    assert shape_box(window.project.annotations[-1].geometry, rect)[2:] == (42, 42)


def test_curve_diamond_preview_pixels_and_endpoints(window):
    canvas, center = start_drawing(window, "curve")
    drag(canvas, center - QPoint(82, 0), center + QPoint(82, 0))
    a, = window.project.annotations
    rect = canvas.content
    start, end, apex = arrow_points(a.geometry, rect)
    target = center + QPoint(11, 36)
    changed = QSignalSpy(canvas.geometry_changed)
    QTest.mousePress(canvas, LEFT, pos=QPoint(*apex))
    QTest.mouseMove(canvas, center)
    QTest.mouseMove(canvas, target)
    assert changed.count() == 0 and canvas.layers == (a,)
    preview = canvas.grab().toImage().scaled(canvas.size())
    assert preview.pixelColor(target).name() == "#ffdc38"
    QTest.mouseRelease(canvas, LEFT, pos=target)
    assert changed.count() == 1
    key_id, geometry = changed.at(0)
    assert key_id == a.annotation_id
    edited = replace(a, geometry=geometry)
    assert arrow_points(geometry, rect) == (start, end, target.toTuple())
    assert window.project.annotations == (edited,)
    key(window, K.Key_Z, CTRL)
    assert window.project.annotations == (a,)
    key(window, K.Key_Y, CTRL)
    assert window.project.annotations == (edited,)
    # 独立渲染，不绘制任何句柄，防止菱形自身遮住实际曲线误差。
    image = QImage.fromData(render_overlay_png(canvas.width(), canvas.height(), rect, [edited]))
    assert any(image.pixelColor(target + QPoint(dx, dy)).alpha() > 0
               for dx in range(-2, 3) for dy in range(-2, 3) if dx*dx + dy*dy <= 4)
    drag(canvas, QPoint(*start), QPoint(*start) - QPoint(3, 16))
    drag(canvas, QPoint(*end), QPoint(*end) + QPoint(10, 8))
    assert changed.count() == 3
    assert arrow_points(changed.at(2)[1], rect) == (
        (start[0] - 3, start[1] - 16), (end[0] + 10, end[1] + 8), target.toTuple())


def test_magnifier_move_and_resize(window):
    canvas, center = start_drawing(window, "magnifier")
    failed = QSignalSpy(canvas.failed)
    drag(canvas, center - QPoint(30, 30), center + QPoint(30, 30))
    original, = window.project.annotations
    rect = canvas.content
    (x, y, w, h), _ = lens_rects(original.geometry, original.style, rect)
    assert w == h == 60
    drag(canvas, center, center + QPoint(16, -6))
    moved, = window.project.annotations
    box, _ = lens_rects(moved.geometry, moved.style, rect)
    assert box == (x + 16, y - 6, w, h)
    changed = QSignalSpy(canvas.geometry_changed)
    handle = QPoint(box[0] + w, box[1] + h // 2)
    drag(canvas, handle, handle + QPoint(12, 0))
    assert changed.count() == 1
    resized, _ = lens_rects(changed.at(0)[1], moved.style, rect)
    assert resized == (box[0] - 12, box[1] - 12, 84, 84)
    assert not canvas.grab().isNull() and failed.count() == 0


def test_inline_text_return_drag_double_click_and_focus_out(window):
    canvas, center = start_drawing(window, "text")
    created, edited = QSignalSpy(canvas.created), QSignalSpy(canvas.text_edited)
    QTest.mouseClick(canvas, LEFT, pos=center)
    line = canvas.findChild(QLineEdit)
    assert line.hasFocus() and line.isVisible() and "dashed" in line.styleSheet()
    canvas.set_style({"font_size": 32, "color": "#24cfff"})
    assert line.palette().text().color().name() == "#24cfff"
    assert line.font().pixelSize() == label_size(canvas.current_style, canvas.content)[0]
    commit = QInputMethodEvent()
    commit.setCommitString("边路配合")
    QApplication.sendEvent(line, commit)
    QTest.keyClick(line, K.Key_Return)
    assert created.count() == 1 and not line.isVisible()
    a, = window.project.annotations
    assert a.geometry["text"] == "边路配合" and a.style["font_size"] == 32
    offset = QPoint(32, -18)
    drag(canvas, center + QPoint(6, 6), center + QPoint(6, 6) + offset)
    moved, = window.project.annotations
    g = moved.geometry
    assert norm_to_px(g["x"], g["y"], canvas.content) == (center + offset).toTuple()
    QTest.mouseDClick(canvas, LEFT, pos=center + offset + QPoint(5, 5))
    assert line.hasFocus() and line.text() == "边路配合"
    line.setText("快速转移")
    QTest.mouseClick(canvas, LEFT, pos=center - QPoint(60, 0))
    assert not line.isVisible() and created.count() == edited.count() == 1
    assert edited.at(0) == [a.annotation_id, "快速转移", dict(a.style)]
    assert canvas.layers[0].geometry["text"] == "快速转移"
    assert window.project.annotations == canvas.layers
    key(window, K.Key_Z, CTRL)
    assert window.project.annotations == (moved,)
    key(window, K.Key_Y, CTRL)
    assert window.project.annotations[0].geometry["text"] == "快速转移"


def test_text_at_frame_edge_moves_from_visible_plate(window):
    canvas, _ = start_drawing(window, "text")
    rect = canvas.content
    corner = QPoint(rect.x + rect.width, rect.y + rect.height)
    QTest.mouseClick(canvas, LEFT, pos=corner - QPoint(3, 3))
    line = canvas.findChild(QLineEdit)
    line.setText("后场发起进攻")
    QTest.mouseClick(window.player.clock, LEFT)
    assert not line.isVisible()
    a, = window.project.annotations
    _, pad = label_size(a.style, rect)
    width = line.fontMetrics().horizontalAdvance(a.geometry["text"]) + 2 * pad
    height = line.fontMetrics().height() + 2 * pad
    press = corner - QPoint(8, 8)
    drag(canvas, press, press - QPoint(9, 6))
    moved, = window.project.annotations
    x, y = norm_to_px(moved.geometry["x"], moved.geometry["y"], rect)
    assert QPoint(x, y) == corner - QPoint(width + 9, height + 6)


@pytest.mark.parametrize("double_click", [False, True])
def test_polygon_close_and_vertex(window, double_click):
    canvas, center = start_drawing(window, "polygon")
    points = [center + offset for offset in (QPoint(-60, 20), QPoint(0, -36), QPoint(60, 20))]
    for point in points:
        QTest.mouseClick(canvas, LEFT, pos=point)
    assert not window.project.annotations and canvas.dragging
    if double_click:
        QTest.mouseDClick(canvas, LEFT, pos=points[-1])
    else:
        QTest.mouseClick(canvas, Qt.MouseButton.RightButton, pos=center)
    polygon, = window.project.annotations
    vertices = polygon.geometry["points"]
    assert len(vertices) == 3 and not canvas.dragging
    changed = QSignalSpy(canvas.geometry_changed)
    target = points[1] + QPoint(-12, 10)
    drag(canvas, points[1], target)
    assert changed.count() == 1
    assert tuple(changed.at(0)[1]["points"]) == (
        vertices[0], px_to_norm(target.x(), target.y(), canvas.content), vertices[2])


def zoom_at(canvas, point, steps):
    wheel = QWheelEvent(QPointF(point), QPointF(canvas.mapToGlobal(point)), QPoint(),
                        QPoint(0, steps * 120), Qt.MouseButton.NoButton, CTRL,
                        Qt.ScrollPhase.ScrollUpdate, False)
    QApplication.sendEvent(canvas, wheel)
    assert wheel.isAccepted()


def test_zoom_pan_hit_draw_and_reset(window):
    canvas, center = start_drawing(window, "rect")
    failed = QSignalSpy(canvas.failed)
    base = canvas.content
    anchor = center - QPoint(12, 6)
    drag(canvas, anchor - QPoint(12, 10), anchor + QPoint(12, 10))
    zoom_at(canvas, anchor, 4)
    zoomed = canvas.content
    assert canvas.zoom == 2 and zoomed.width == base.width * 2
    assert zoomed.x == 2 * base.x - anchor.x() and zoomed.y == 2 * base.y - anchor.y()
    offset = QPoint(28, 16)
    drag(canvas, center, center + offset, button=Qt.MouseButton.MiddleButton)
    panned = canvas.content
    assert (panned.x, panned.y) == (zoomed.x + 28, zoomed.y + 16)
    at = anchor + offset
    drag(canvas, at, at + QPoint(20, 10))
    first, = window.project.annotations
    assert shape_box(first.geometry, panned) == (at.x() - 4, at.y() - 10, 48, 40)
    drag(canvas, center - QPoint(90, 20), center - QPoint(50, 0))
    second = window.project.annotations[1]
    assert shape_box(second.geometry, panned) == (center.x() - 90, center.y() - 20, 40, 20)
    zoom_at(canvas, anchor, 20)
    assert canvas.zoom == 4 and not canvas.grab().isNull()
    canvas.fit_button.click()
    assert canvas.zoom == 1 and canvas.content == base
    zoom_at(canvas, center, 2)
    QTest.mouseDClick(canvas, LEFT, pos=center)
    assert canvas.content == base and failed.count() == 0
    zoom_at(canvas, center, 2)
    window.tactics.fit.click()
    assert canvas.content == base


def test_styles_live_history_and_project_roundtrip(window, media_tmp):
    w = window
    canvas, center = start_drawing(w, "magnifier")
    panel = w.tactics
    styles = panel.styles
    assert len(styles.options["color"]) == 6
    QTest.mouseClick(canvas, LEFT, pos=center)
    for field, value in (("color", "#24cfff"), ("width", 8), ("font_size", 24), ("zoom", 3.0)):
        QTest.mouseClick(styles.options[field][value], LEFT)
        assert panel.selected.style[field] == value
        assert canvas.layers == w.project.annotations
    before = w.project
    slider = styles.opacity
    slider.setValue(50)
    halfway = w.project
    point = slider.rect().center()
    QTest.mousePress(slider, LEFT, pos=point)
    assert slider.isSliderDown()
    for delta in (10, 20, 30):
        QTest.mouseMove(slider, point + QPoint(delta, 0))
        assert canvas.layers[0].style["opacity"] == slider.value() / 100
    QTest.mouseRelease(slider, LEFT, pos=point + QPoint(35, 0))
    after = w.project
    assert before != after != halfway
    key(w, K.Key_Z, CTRL)
    assert w.project == halfway
    key(w, K.Key_Y, CTRL)
    assert w.project == after
    QTest.mouseClick(canvas, LEFT, pos=center - QPoint(90, 0))
    first, second = w.project.annotations
    assert first.style == second.style == canvas.current_style
    panel.down.click()
    assert panel.layers.currentRow() == 1
    assert canvas.layers[-1].annotation_id == first.annotation_id
    panel.up.click()
    assert panel.layers.currentRow() == 0
    panel.lock.click()
    locked = panel.selected
    assert locked.locked and not panel.remove.isEnabled() and not panel.styles.isEnabled()
    drag(canvas, center - QPoint(90, 0), center - QPoint(70, 0))
    assert panel.selected == locked
    panel.lock.click()
    assert not panel.selected.locked
    panel.down.click()
    panel.lock.click()
    saved = w.project
    path = str(media_tmp / "战术 样式.fproj")
    w.files.save(new_path=path)
    wait(lambda: not w.files.job)
    assert not w.dirty and w.project_path == path
    w.files.new()
    assert not w.project.annotations
    w.files._read(path)
    wait(lambda: not w.files.job and w.player.can_mark, seconds=25)
    assert w.project == saved
    assert canvas.layers == tuple(reversed(saved.annotations))
    assert not canvas.grab().isNull()


def test_inline_styles_cancel_and_player_chips(window):
    w = window
    canvas, center = start_drawing(w, "text")
    panel = w.tactics
    w._metadata(add_player(add_player(w.project, 1, 7, "张三"), 1, 9, "李四"))
    QTest.mouseClick(panel.player_buttons[1], LEFT)
    label, = w.project.annotations
    assert label.geometry["text"] == "7 张三"
    position = center + QPoint(4, 4)
    drag(canvas, position, position + QPoint(-60, 10))
    moved = panel.selected
    assert moved.geometry["x"] < label.geometry["x"]
    QTest.mouseClick(canvas, LEFT, pos=position)
    line = canvas.findChild(QLineEdit)
    assert line.hasFocus()
    line.setText("前插")
    QTest.mouseClick(panel.styles.options["color"]["#24cfff"], LEFT)
    assert line.hasFocus(), QApplication.focusWidget()
    QTest.mouseClick(panel.styles.options["font_size"][32], LEFT)
    assert line.hasFocus() and line.text() == "前插"
    assert line.palette().text().color().name() == "#24cfff"
    assert line.font().family() == label_font_family()
    system_font = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts/NotoSansSC-VF.ttf"
    if system_font.is_file():
        assert label_font_registration() == ("Noto Sans SC", system_font)
        raw = QRawFont(str(system_font), 32)
        assert raw.isValid() and all(raw.supportsCharacter(ord(c)) for c in "前插接应")
    assert line.font().pixelSize() == label_size({"font_size": 32}, canvas.content)[0]
    assert w.project.annotations == (moved,)
    QTest.keyClick(line, K.Key_Return)
    text = panel.selected
    assert text.style["font_size"] == 32 and text.style["color"] == "#24cfff"
    QTest.mouseDClick(canvas, LEFT, pos=position)
    line.setText("回传")
    QTest.mouseClick(panel.styles.options["font_size"][14], LEFT)
    assert line.hasFocus() and panel.selected == text
    QTest.keyClick(line, K.Key_Escape)
    assert not line.isVisible() and panel.selected == text and canvas.tool == "text"
    QTest.keyClick(canvas, K.Key_Escape)
    assert panel.selected is None and canvas.tool == "text"
    QTest.keyClick(canvas, K.Key_Escape)
    assert canvas.tool == "select"
    key(w, K.Key_6)
    assert not panel.player_buttons


def test_timeline_edges_visibility_and_freeze_navigation(window):
    w = window
    player = w.player
    jump(w, 10000)
    key(w, K.Key_9)
    clip = w.clips.selected
    assert (clip.start_ms, clip.end_ms) == (6000, 14000)
    player.tools.buttons["rect"].click()
    canvas = player.canvas
    QTest.mouseClick(canvas, LEFT, pos=canvas.rect().center())
    original, = w.project.annotations
    timeline = player.timeline
    player.timeline_toggle.click()
    assert not timeline.isVisible()
    player.timeline_toggle.click()
    QApplication.processEvents()
    assert timeline.isVisible()

    def point(ms):
        return QPoint(timeline._x(ms), timeline._TOP + 5)

    jump(w, 8000)
    key(w, K.Key_F)
    QTest.mouseClick(canvas, LEFT, pos=canvas.rect().center())
    frozen = w.tactics.selected
    assert not player.span_clip.isEnabled()
    image = timeline.grab().toImage().scaled(timeline.size())
    assert image.pixelColor(timeline._x(8000), 9).name() == "#2275cf"
    assert image.pixelColor(point(11000)).name() == "#209a72"
    jump(w, 10000)
    assert canvas.layers == (original,)
    drag(timeline, point(10000), point(11000))
    changed = w.tactics.selected
    assert abs(changed.show_start_ms - 11000) < 20 and changed.show_end_ms == 13000
    assert not canvas.layers
    drag(timeline, point(13000), point(12000))
    final = w.tactics.selected
    assert abs(final.show_end_ms - 12000) < 20
    assert w.project.annotations == (final, frozen)
    key(w, K.Key_Z, CTRL)
    assert w.project.annotations == (changed, frozen)
    key(w, K.Key_Y, CTRL)
    assert w.project.annotations == (final, frozen)
    QTest.mouseClick(timeline, LEFT, pos=point(11500))
    wait(lambda: player.ready and abs(player.position_ms - 11500) < 40)
    assert canvas.layers == (final,)
    jump(w, 12500)
    assert not canvas.layers
    player.span_clip.click()
    full = replace(original, show_start_ms=6000, show_end_ms=14000)
    assert canvas.layers == (full,) and w.project.annotations == (full, frozen)
    QTest.mouseClick(timeline, LEFT, pos=QPoint(timeline._x(8000), 9))
    wait(lambda: player.ready and player.position_ms == 8000)
    assert w.tactics.freeze.freeze_id == frozen.freeze_id and canvas.layers == (frozen,)
    QTest.mouseClick(timeline, LEFT, pos=point(10000))
    wait(lambda: player.ready and abs(player.position_ms - 10000) < 40)
    assert not w.tactics.freeze and canvas.layers == (full,)
    drag(timeline, point(6000), point(14000) + QPoint(40, 0))
    assert w.tactics.selected.show_start_ms == clip.end_ms - 1
    assert w.project.annotations[-1] == frozen


def test_overlapping_timeline_rows_lock_and_preview(window):
    w = window
    canvas, center = start_drawing(w, "rect")
    QTest.mouseClick(canvas, LEFT, pos=center)
    for _ in range(3):
        key(canvas, K.Key_D, CTRL)
    before = w.project.annotations
    timeline = w.player.timeline
    w.tactics.layers.setCurrentRow(3)
    QApplication.processEvents()
    assert timeline._scroll.isVisible() and timeline._scroll.value() == 1
    y = timeline._TOP + 2 * timeline._STEP + 5
    edge = QPoint(timeline._x(3000), y)
    drag(timeline, edge, QPoint(timeline._x(2000), y))
    assert w.project.annotations[1:] == before[1:]
    assert abs(w.project.annotations[0].show_end_ms - 2000) < 20
    w.tactics.lock.click()
    locked = w.project
    assert not w.player.span_clip.isEnabled()
    drag(timeline, QPoint(timeline._x(2000), y), edge)
    wait(lambda: w.player.ready)
    assert w.project == locked
    w.tactics.lock.click()
    assert w.player.span_clip.isEnabled()
    key(w, K.Key_P)
    wait(lambda: w.player.previewing and w.player._playing)
    assert not timeline.isEnabled() and not w.player.span_clip.isEnabled()
    assert timeline._position_ms == w.player.position_ms
    key(w, K.Key_Escape)
    assert timeline.isEnabled() and w.player.span_clip.isEnabled()


def test_compare_focus_loss_and_escape_during_drag(window):
    w = window
    player = w.player
    canvas, center = start_drawing(w, "ellipse")
    QTest.mouseClick(canvas, LEFT, pos=center)
    saved = w.project
    assert canvas.hasFocus()
    QTest.keyPress(canvas, K.Key_Space)
    assert not canvas.layers and not player._playing
    for kind in (QEvent.Type.KeyRelease, QEvent.Type.KeyPress):
        repeat = QKeyEvent(kind, K.Key_Space, Qt.KeyboardModifier.NoModifier, "", True)
        QApplication.sendEvent(canvas, repeat)
        assert not canvas.layers
    QTest.keyRelease(canvas, K.Key_Space)
    assert canvas.layers == saved.annotations
    QTest.mousePress(player.compare_button, LEFT)
    assert not canvas.layers
    QTest.mouseRelease(player.compare_button, LEFT)
    assert canvas.layers == saved.annotations
    canvas.setFocus()
    QTest.keyPress(canvas, K.Key_Space)
    assert not canvas.layers
    other = QWidget()
    try:
        other.show()
        other.activateWindow()
        assert QTest.qWaitForWindowActive(other)
        assert canvas.layers == saved.annotations
    finally:
        other.close()
        w.activateWindow()
        assert QTest.qWaitForWindowActive(w)
    QTest.keyRelease(canvas, K.Key_Space)
    QTest.mousePress(canvas, LEFT, pos=center)
    QTest.mouseMove(canvas, center + QPoint(10, 0))
    assert canvas.dragging
    QTest.keyClick(canvas, K.Key_Escape)
    QTest.mouseRelease(canvas, LEFT, pos=center + QPoint(20, 0))
    assert not canvas.dragging and w.tactics.selected and w.project == saved
    QTest.keyClick(canvas, K.Key_Escape)
    assert not w.tactics.selected and canvas.tool == "ellipse"
    QTest.keyClick(canvas, K.Key_Escape)
    assert canvas.tool == "select"
    QTest.keyClick(canvas, K.Key_Space)
    wait(lambda: player._playing)
    QTest.keyClick(canvas, K.Key_Space)
    wait(lambda: not player._playing)


def test_tactic_keys_respect_editors_and_preedit(window):
    w = window
    canvas, center = start_drawing(w, "text")
    QTest.mouseClick(canvas, LEFT, pos=center)
    line = canvas.findChild(QLineEdit)
    QApplication.sendEvent(line, QInputMethodEvent("qian", []))
    QTest.keyClick(line, K.Key_Escape)
    assert line.isVisible() and line.hasFocus()
    QApplication.sendEvent(line, QInputMethodEvent())
    QTest.keyClick(line, K.Key_Escape)
    assert not line.isVisible()
    for target in (w.player.target, canvas):
        for k in (K.Key_M, K.Key_F, K.Key_Space, K.Key_Escape, K.Key_Tab):
            target.setFocus()
            if target is canvas:
                QApplication.sendEvent(canvas, QInputMethodEvent("jin", []))
            QTest.keyPress(target, k)
            assert canvas.tool == "text" and not w.project.freeze_frames
            assert not w.player.expand.isChecked() and not w.player._playing
            assert not canvas.comparing
            QTest.keyRelease(target, k)
            if target is canvas:
                QApplication.sendEvent(canvas, QInputMethodEvent())
    key(canvas, K.Key_M)
    assert canvas.tool == "magnifier" and w.player.tools.buttons["magnifier"].isChecked()



@pytest.fixture(scope="module")
def process_log():
    """观察全进程（含后台线程）的真实启动事件，不替换 Popen 或媒体后端。"""
    calls = []

    def record(event, args):
        if event == "subprocess.Popen" and calls is not None:
            command = args[1]
            calls.append(command if isinstance(command, str) else subprocess.list2cmdline(command))

    sys.addaudithook(record)
    yield calls
    calls = None


def test_playback_scrub_no_process_even_with_freeze(window, process_log):
    w = window
    player = w.player
    assert any("ffprobe" in command for command in process_log)
    process_log.clear()
    canvas, center = start_drawing(w, "rect")
    QTest.mouseClick(canvas, LEFT, pos=center)
    QTest.qWait(500)
    assert canvas.layers and not process_log
    key(w, K.Key_F)
    player.buttons["play"].click()
    wait(lambda: player.playing and player.position_ms > 500)
    player.buttons["play"].click()
    slider = player.slider
    drag(slider, slider.rect().center(), slider.rect().center() + QPoint(50, 0))
    wait(lambda: player.ready and player.position_ms > 80000)
    jump(w, 1000)
    key(w, K.Key_P)
    wait(lambda: player.session.holding is not None)
    QTest.qWait(500)
    key(w, K.Key_Escape)
    assert not process_log


def test_preheat_promote_hit_step_restore_and_switch(window, media_tmp, process_log):
    w = window
    player = w.player
    button = player.precise_button
    assert not button.isEnabled()
    key(w, K.Key_6)
    jump(w, 1000)
    key(w, K.Key_I)
    player.rate.setCurrentIndex(2)
    player.tools.buttons["rect"].click()
    key(w, K.Key_F)
    process_log.clear()
    QTest.qWait(200)
    QTest.mouseClick(player.canvas, LEFT, pos=player.canvas.rect().center())
    snapshot = w.project
    QTest.qWait(250)
    assert not process_log and button.text() == "精确预览"
    wait(lambda: w._pending_plan is not None)
    assert not player.previewing and not w._autoplay
    button.click()
    assert button.text() == "取消生成" and "自动播放" in w.statusBar().currentMessage()
    wait(lambda: player.precise and player.playing)
    commands = [command for command in process_log if "libx264" in command]
    assert len(commands) == 1 and "-preset ultrafast" in commands[0]
    assert not player.can_mark and not player.canvas.layers
    assert player.slider.isEnabled() and player.buttons["next_frame"].isEnabled()
    movie = Path(player._asset.path)
    assert movie.is_file() and not list(media_tmp.iterdir())
    player.buttons["play"].click()
    jump(w, 1500)
    player.buttons["next_frame"].click()
    wait(lambda: player.ready and player.position_ms == 1533)
    assert not player.playing and not player.canvas.layers
    key(w, K.Key_Escape)
    wait(lambda: player.can_mark and player.position_ms == 1000)
    assert w.editor.start_ms == 1000 and player.rate.currentIndex() == 2
    assert w.project == snapshot and player.canvas.layers == snapshot.annotations
    process_log.clear()
    button.click()
    wait(lambda: player.precise and player.playing)
    assert Path(player._asset.path) == movie and not process_log
    w.switch("", Project(), {})
    wait(lambda: not movie.parent.exists())
    assert not player.previewing and not player.ready and not list(media_tmp.iterdir())


def test_cancel_and_reject_queued_real_completion(window, media_tmp):
    w = window
    player = w.player
    player.selector.setCurrentIndex(1)
    wait(lambda: player.can_mark and player.asset_id == 2)
    key(w, K.Key_6)
    key(w, K.Key_F)
    button = player.precise_button
    button.click()
    key(w, K.Key_Escape)
    assert not w._autoplay and button.text() == "精确预览"
    wait(lambda: w._pending_plan is None)
    button.click()
    wait(lambda: player.precise and player.playing)
    assert not player._asset.info.has_audio
    movie = Path(player._asset.path)
    key(w, K.Key_Escape)
    wait(lambda: player.can_mark)

    # 等真实命中通知已发出、尚未投递到主线程的间隙，先撤销请求或编辑快照。
    done = Event()
    w._cache_done.connect(lambda *_: done.set(), Qt.ConnectionType.DirectConnection)
    for edit in (False, True):
        done.clear()
        button.click()
        assert done.wait(5)
        if edit:
            w.tactics.duration.setValue(500)
        else:
            button.click()
        QApplication.processEvents()
        assert not player.previewing and player.can_mark and not w._autoplay
        assert "失败" not in w.statusBar().currentMessage()
    button.click()
    wait(lambda: player.precise and player.playing)
    assert player._asset.info.duration_ms == 5500 and Path(player._asset.path) != movie
    w.shutdown()
    w.wait_for_shutdown()
    assert not movie.parent.exists() and not list(media_tmp.iterdir())


def test_real_render_failure_falls_back(window):
    w = window
    player = w.player
    canvas, center = start_drawing(w, "ellipse")
    key(w, K.Key_F)
    QTest.mouseClick(canvas, LEFT, pos=center)
    layer, = w.project.annotations
    w._tactics_changed(replace(w.project, annotations=(replace(layer, geometry={}),)))
    player.precise_button.click()
    wait(lambda: player.session.holding is not None)
    assert not player.precise and player.asset_id == w.clips.selected.asset_id
    message = w.statusBar().currentMessage()
    assert "即时混合预览" in message and "标注" in message
    key(w, K.Key_Escape)


def test_trim_out_save_reopen_expand_restores_every_layer(window, media_tmp):
    w = window
    player = w.player
    canvas, center = start_drawing(w, "ellipse")
    QTest.mouseClick(canvas, LEFT, pos=center)
    jump(w, 4000)
    key(w, K.Key_F)
    QTest.mouseClick(canvas, LEFT, pos=center)
    original = w.project
    plan = w._plan(False)
    overlay, frozen = original.annotations
    assert overlay.show_end_ms == 3000 and canvas.layers == (frozen,)

    def trim(start_ms, end_ms):
        jump(w, start_ms)
        key(w, K.Key_I)
        jump(w, end_ms)
        key(w, K.Key_O)
        assert w.editor.apply_button.isEnabled()
        w.editor.apply_button.click()

    def inactive():
        clip, = w._plan(False).segments
        assert not clip.freeze_frames and not clip.annotations
        assert not player.timeline.layers and not player.timeline.freezes and not canvas.layers
        assert w.project.freeze_frames == original.freeze_frames
        assert w.project.annotations == original.annotations

    trim(3000, 4000)
    inactive()
    path = media_tmp / "可逆越界.fproj"
    w.files.save(new_path=str(path))
    wait(lambda: not w.files.job)
    assert not w.dirty and path.is_file()
    w.files.new()
    w.files._read(str(path))
    wait(lambda: not w.files.job and player.can_mark, seconds=25)
    inactive()
    trim(0, 5000)
    assert w.project == original and w._plan(False) == plan
    assert player.timeline.layers == (overlay,) and player.timeline.freezes == original.freeze_frames
    jump(w, 1000)
    assert canvas.layers == (overlay,)
    w.tactics.mode.setCurrentIndex(1)
    wait(lambda: player.ready and player.position_ms == 4000)
    assert canvas.layers == (frozen,)
    assert list(media_tmp.iterdir()) == [path]


def test_chinese_preedit_suppresses_actions_until_commit(window):
    w = window
    canvas, center = start_drawing(w, "ellipse")
    QTest.mouseClick(canvas, LEFT, pos=center)
    before = w.project
    canvas.setFocus()
    QApplication.sendEvent(canvas, QInputMethodEvent("chuan qiu", []))
    for k in (K.Key_0, K.Key_6, K.Key_F, K.Key_P, K.Key_Space, K.Key_T, K.Key_Delete):
        QTest.keyClick(canvas, k)
        assert not canvas.comparing and not w.player.playing and not w.player.previewing
        assert canvas.tool == "ellipse" and w.project == before
    for k in (K.Key_D, K.Key_Z, K.Key_Y):
        QTest.keyClick(canvas, k, CTRL)
        assert w.project == before
    commit = QInputMethodEvent()
    commit.setCommitString("传球")
    QApplication.sendEvent(canvas, commit)
    QTest.keyClick(canvas, K.Key_T)
    assert canvas.tool == "text"
    QTest.mouseClick(canvas, LEFT, pos=center + QPoint(80, 0))
    line = canvas.findChild(QLineEdit)
    assert line.hasFocus()
    QApplication.sendEvent(line, QInputMethodEvent("chuan qiu", []))
    QTest.keyClick(line, K.Key_Escape)
    assert line.hasFocus() and w.project == before
    QApplication.sendEvent(line, commit)
    QTest.keyClick(line, K.Key_Return)
    assert w.project.annotations[-1].geometry["text"] == "传球"
    assert w.project.events == before.events and not w.project.freeze_frames


def _dpi_case(scale, source, settings):
    """独立进程先设置 Qt 比例，再初始化真实窗口和播放器。"""
    app = QApplication([])
    w = build_window(settings_path=settings)
    try:
        w.show()
        w.activateWindow()
        assert QTest.qWaitForWindowActive(w)
        w.files.import_paths([source])
        wait(lambda: w.player.can_mark)
        canvas, center = start_drawing(w, "pass")
        assert canvas.devicePixelRatioF() == float(scale)
        assert abs(canvas.grab().width() - canvas.width() * float(scale)) <= 1
        first, last = center - QPoint(72, 24), center + QPoint(72, 24)
        drag(canvas, first, last)
        a, = w.project.annotations
        assert arrow_points(a.geometry, canvas.content) == (first.toTuple(), last.toTuple(), None)
        key(w, K.Key_V)
        changed = QSignalSpy(canvas.geometry_changed)
        target = last + QPoint(16, -18)
        drag(canvas, last, target)
        assert changed.count() == 1
        b, = w.project.annotations
        assert arrow_points(b.geometry, canvas.content) == (first.toTuple(), target.toTuple(), None)
        key(w, K.Key_Z, CTRL)
        assert w.project.annotations == (a,)
        key(w, K.Key_Y, CTRL)
        assert w.project.annotations == (b,)
    finally:
        w.shutdown()
        w.wait_for_shutdown()
        w.close()
        w.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("scale", ["1.0", "1.25", "1.5", "1.75"])
def test_native_canvas_dpi(samples, media_tmp, scale):
    # Qt 在 QApplication 构造时确定 DPR，不在同一进程里修改已有窗口的倍率。
    env = dict(os.environ, QT_ENABLE_HIGHDPI_SCALING="0", QT_SCALE_FACTOR=scale,
               QT_SCALE_FACTOR_ROUNDING_POLICY="PassThrough")
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
    subprocess.run([
        sys.executable, "-c",
        "import runpy, sys; runpy.run_path(sys.argv[1])['_dpi_case'](*sys.argv[2:])",
        str(Path(__file__).resolve()), scale, str(samples["A"]), str(media_tmp / "dpi.sqlite"),
    ], check=True, env=env, timeout=45)
