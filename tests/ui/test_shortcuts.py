"""用真实控件、焦点和 Qt 键盘事件验证 M2 动作边界。"""

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QInputMethodEvent, QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDoubleSpinBox, QLineEdit, QMenu,
    QPlainTextEdit, QSpinBox, QTableWidget, QTableWidgetItem, QTextEdit,
    QVBoxLayout, QWidget,
)

from app.core.events import EVENT_TYPES, mark
from app.core.models import AssetRecord, Project
from app.ui.event_panel import EventPanel
from app.ui.shortcuts import ShortcutRouter

pytestmark = pytest.mark.gui
KEY = Qt.Key
NONE = Qt.KeyboardModifier.NoModifier
CTRL = Qt.KeyboardModifier.ControlModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
KEYPAD = Qt.KeyboardModifier.KeypadModifier


@pytest.fixture(scope="module")
def desktop():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(desktop):
    widget = QWidget()
    QVBoxLayout(widget)
    widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    widget.show()
    widget.activateWindow()
    try:
        assert QTest.qWaitForWindowActive(widget)
        widget.setFocus()
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        desktop.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _repeat(widget, key, modifiers):
    repeated = QKeyEvent(QEvent.Type.KeyPress, key, modifiers, "", True)
    assert repeated.isAutoRepeat()
    QApplication.sendEvent(widget, repeated)


@pytest.mark.parametrize("digit", range(10))
def test_one_mark_per_click_or_press(window, digit):
    panel = EventPanel()
    window.layout().addWidget(panel)
    panel.set_marking_enabled(True)
    panel.show()
    assert set(panel.buttons) == set(range(10))
    asset = AssetRecord(1, "test.mp4", 100, "a" * 64, 5400000, 320, 180, True, 0)
    project = Project(assets=(asset,))

    def record(category):
        nonlocal project
        project = mark(project, 1, 161000, category, 0)

    panel.marked.connect(record)
    ShortcutRouter(window, lambda action: panel.buttons[int(action)].click())
    button = panel.buttons[digit]
    assert str(digit) in button.text() and EVENT_TYPES[digit].name in button.text()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert len(project.events) == len(project.clips) == 1
    panel.select(project.events[0])
    panel.note.setFocus()
    QTest.keyClicks(panel.note, "6 11")
    assert panel.note.toPlainText() == "6 11"
    assert len(project.events) == len(project.clips) == 1
    button.setFocus()
    key = KEY(KEY.Key_0 + digit)
    for count, modifiers in enumerate((NONE, KEYPAD), start=2):
        QTest.keyPress(button, key, modifiers)
        _repeat(button, key, modifiers)
        QTest.keyRelease(button, key, modifiers)
        assert len(project.events) == len(project.clips) == count
    assert [event.event_type for event in project.events] == [digit] * 3
    assert [clip.event_id for clip in project.clips] == [
        event.event_id for event in project.events
    ]


def test_exact_bindings_ignore_repeat_and_unassigned_chords(window):
    actions = []
    ShortcutRouter(window, actions.append)
    for key, modifiers, expected in (
        (KEY.Key_N, CTRL, "new"), (KEY.Key_O, CTRL, "open"),
        (KEY.Key_S, CTRL, "save"), (KEY.Key_I, CTRL, "import"),
        (KEY.Key_E, CTRL | SHIFT, "export"), (KEY.Key_Space, NONE, "play"),
        (KEY.Key_Left, NONE, "back"), (KEY.Key_Right, NONE, "forward"),
        (KEY.Key_Left, SHIFT, "back30"), (KEY.Key_Right, SHIFT, "forward30"),
        (KEY.Key_Comma, NONE, "previous_frame"),
        (KEY.Key_Period, NONE, "next_frame"),
        (KEY.Key_BracketLeft, NONE, "slower"),
        (KEY.Key_BracketRight, NONE, "faster"),
        (KEY.Key_P, NONE, "preview"), (KEY.Key_Escape, NONE, "escape"),
    ):
        QTest.keyClick(window, key, modifiers)
        _repeat(window, key, modifiers)
        assert actions == [expected]
        actions.clear()
    for key, modifiers in (
        (KEY.Key_6, SHIFT), (KEY.Key_6, CTRL | KEYPAD), (KEY.Key_Left, CTRL),
        (KEY.Key_S, SHIFT | CTRL), (KEY.Key_E, CTRL), (KEY.Key_P, SHIFT),
        (KEY.Key_Delete, NONE), (KEY.Key_I, NONE), (KEY.Key_O, NONE),
    ):
        QTest.keyClick(window, key, modifiers)
    assert actions == []


def _type_chords(target):
    for key, modifiers in (
        (KEY.Key_6, NONE), (KEY.Key_6, KEYPAD), (KEY.Key_Space, NONE),
        (KEY.Key_Delete, NONE), (KEY.Key_Left, NONE), (KEY.Key_S, CTRL),
        (KEY.Key_E, CTRL | SHIFT),
    ):
        QTest.keyClick(target, key, modifiers)


def _check_recovery(window, actions):
    assert actions == []
    window.setFocus()
    assert window.hasFocus()
    _type_chords(window)
    assert actions == ["6", "6", "play", "back", "save", "export"]


@pytest.mark.parametrize("kind", [
    QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox,
    QComboBox, QTableWidget,
])
def test_editor_keeps_input_until_focus_leaves(window, kind):
    actions = []
    ShortcutRouter(window, actions.append)
    editor = kind()
    if isinstance(editor, QComboBox):
        editor.setEditable(True)
    window.layout().addWidget(editor)
    editor.show()
    editor.setFocus()
    if isinstance(editor, QTableWidget):
        editor.setColumnCount(1)
        editor.setRowCount(1)
        item = QTableWidgetItem("")
        editor.setItem(0, 0, item)
        editor.editItem(item)
        assert isinstance(QApplication.focusWidget(), QLineEdit)
    target = QApplication.focusWidget()
    assert target is editor or editor.isAncestorOf(target)
    _type_chords(target)
    if isinstance(editor, QLineEdit):
        assert editor.text().startswith("6")
    # 接收者是窗口时也要以当前输入焦点为准。
    QTest.keyClick(window, KEY.Key_6)
    _check_recovery(window, actions)


@pytest.mark.parametrize("container", [QTextEdit, QTableWidget])
def test_nested_editor_child_with_focus(window, container):
    actions = []
    ShortcutRouter(window, actions.append)
    editor = container()
    child = QWidget()
    if isinstance(editor, QTableWidget):
        editor.setColumnCount(1)
        editor.setRowCount(1)
        editor.setCellWidget(0, 0, child)
    else:
        child.setParent(editor.viewport())
    window.layout().addWidget(editor)
    editor.show()
    child.setFocus()
    assert child.hasFocus()
    _type_chords(child)
    _check_recovery(window, actions)


@pytest.mark.parametrize("commit", [True, False])
def test_preedit_blocks_until_commit_or_focus_out(window, commit):
    actions = []
    ShortcutRouter(window, actions.append)
    target = QWidget()
    target.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled)
    window.layout().addWidget(target)
    target.show()
    target.setFocus()
    assert target.hasFocus()
    QApplication.sendEvent(target, QInputMethodEvent("jin", []))
    _type_chords(target)
    if commit:
        event = QInputMethodEvent()
        event.setCommitString("进")
        QApplication.sendEvent(target, event)
        _check_recovery(target, actions)
        return
    _check_recovery(window, actions)


def test_modal_and_popup_block_shortcuts(window):
    actions = []
    ShortcutRouter(window, actions.append)
    dialog = QDialog(window)
    dialog.setModal(True)
    dialog.show()
    assert QApplication.activeModalWidget() is dialog
    _type_chords(window)
    dialog.close()
    window.activateWindow()
    assert QTest.qWaitForWindowActive(window)
    menu = QMenu(window)
    menu.addAction("测试")
    menu.popup(window.pos())
    assert QApplication.activePopupWidget() is menu
    _type_chords(window)
    menu.close()
    _check_recovery(window, actions)


def test_navigation_in_table_and_foreign_window_isolation(window):
    actions = []
    ShortcutRouter(window, actions.append)
    table = QTableWidget(1, 1)
    window.layout().addWidget(table)
    table.show()
    table.setFocus()
    assert table.hasFocus()
    QTest.keyClick(table, KEY.Key_6)
    assert actions == ["6"]
    other = QWidget()
    QTest.keyClick(other, KEY.Key_P)
    assert actions == ["6"]
