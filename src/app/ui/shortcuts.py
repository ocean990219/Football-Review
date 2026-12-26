"""只在所属主窗口内分派应用快捷键，编辑器保留正常输入。"""

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QInputMethodEvent, QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView, QAbstractSpinBox, QApplication, QComboBox,
    QLineEdit, QPlainTextEdit, QTextEdit, QWidget,
)


_KEY = Qt.Key
_NONE = Qt.KeyboardModifier.NoModifier
_CTRL = Qt.KeyboardModifier.ControlModifier
_SHIFT = Qt.KeyboardModifier.ShiftModifier
_ALT = Qt.KeyboardModifier.AltModifier
_KEYPAD = Qt.KeyboardModifier.KeypadModifier

_ACTIONS = {
    (_KEY.Key_N, _CTRL): "new",
    (_KEY.Key_O, _CTRL): "open",
    (_KEY.Key_S, _CTRL): "save",
    (_KEY.Key_I, _CTRL): "import",
    (_KEY.Key_E, _CTRL | _SHIFT): "export",
    (_KEY.Key_Space, _NONE): "play",
    (_KEY.Key_Left, _NONE): "back",
    (_KEY.Key_Right, _NONE): "forward",
    (_KEY.Key_Left, _SHIFT): "back30",
    (_KEY.Key_Right, _SHIFT): "forward30",
    (_KEY.Key_Comma, _NONE): "previous_frame",
    (_KEY.Key_Period, _NONE): "next_frame",
    (_KEY.Key_BracketLeft, _NONE): "slower",
    (_KEY.Key_BracketRight, _NONE): "faster",
    (_KEY.Key_P, _NONE): "preview",
    (_KEY.Key_Escape, _NONE): "escape",
}


_WORKFLOW = {
    (_KEY.Key_F, _NONE): "freeze",
    (_KEY.Key_Tab, _NONE): "expand",
    (_KEY.Key_V, _NONE): "select",
    (_KEY.Key_T, _NONE): "text",
    (_KEY.Key_M, _NONE): "magnifier",
    (_KEY.Key_D, _CTRL): "duplicate",
    (_KEY.Key_Z, _CTRL): "undo",
    (_KEY.Key_Y, _CTRL): "redo",
    (_KEY.Key_I, _NONE): "in",
    (_KEY.Key_O, _NONE): "out",
    (_KEY.Key_A, _NONE): "add",
    (_KEY.Key_Delete, _NONE): "remove",
    (_KEY.Key_Up, _ALT): "up",
    (_KEY.Key_Down, _ALT): "down",
    (_KEY.Key_L, _NONE): "loop",
    (_KEY.Key_P, _SHIFT): "play_all",
    (_KEY.Key_E, _CTRL): "export_all",
}
for _key, _extra in (
    (_KEY.Key_Return, _NONE), (_KEY.Key_Enter, _NONE), (_KEY.Key_Enter, _KEYPAD),
):
    _WORKFLOW[_key, _CTRL | _extra] = "manual"
    _WORKFLOW[_key, _CTRL | _SHIFT | _extra] = "trim"


def _action(event: QKeyEvent, playlist: QWidget | None) -> str | None:
    key, modifiers = event.key(), event.modifiers()
    if _KEY.Key_0 <= key <= _KEY.Key_9 and modifiers in (_NONE, _KEYPAD):
        return str(key - _KEY.Key_0)
    if playlist is not None:
        action = _WORKFLOW.get((key, modifiers))
        if action == "remove" and not playlist.hasFocus():
            focus = QApplication.focusWidget()
            return "delete_layer" if focus and focus.objectName() == "videoOverlay" else None
        if action:
            return action
    return _ACTIONS.get((key, modifiers))


def _editing(widget: QWidget | None) -> bool:
    current = widget
    while current is not None:
        if isinstance(current, (QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox)):
            return True
        if isinstance(current, QComboBox) and current.isEditable():
            return True
        if isinstance(current, QAbstractItemView):
            # 常驻单元格编辑器有时不设置 EditingState，检查视口内部的子控件。
            if (current.state() == QAbstractItemView.State.EditingState
                    or current.viewport().isAncestorOf(widget)):
                return True
        current = current.parentWidget()
    return False


class ShortcutRouter(QObject):
    """绑定 window 的事件过滤器，向 dispatch 同步传递单个动作名。"""

    comparison_ended = Signal()

    def __init__(
        self, window: QWidget, dispatch: Callable[[str], None],
        playlist: QWidget | None = None,
    ) -> None:
        super().__init__(window)
        self._playlist = playlist
        self._window = window
        self._dispatch = dispatch
        self._composing: QWidget | None = None
        self._space_held = False
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """仅吞掉已匹配的按键及其自动重复，其余事件继续交给 Qt。"""
        kind = event.type()
        if watched is self._composing and kind in (
            QEvent.Type.FocusOut, QEvent.Type.Hide, QEvent.Type.WindowDeactivate,
        ):
            self._composing = None
        if kind not in (QEvent.Type.InputMethod, QEvent.Type.KeyPress, QEvent.Type.KeyRelease,
                        QEvent.Type.FocusOut, QEvent.Type.WindowDeactivate, QEvent.Type.Hide):
            return False
        if not isinstance(watched, QWidget) or watched.window() is not self._window:
            return False
        lost_window = watched is self._window and kind in (
            QEvent.Type.WindowDeactivate, QEvent.Type.Hide,
        )
        if kind == QEvent.Type.FocusOut or lost_window:
            self._space_held = False
            self.comparison_ended.emit()
            return False
        if isinstance(event, QInputMethodEvent):
            self._composing = watched if event.preeditString() else None
            return False
        if not isinstance(event, QKeyEvent):
            return False
        if kind == QEvent.Type.KeyRelease:
            if self._space_held and event.key() == _KEY.Key_Space and not event.isAutoRepeat():
                self._space_held = False
                self.comparison_ended.emit()
            return False
        action = _action(event, self._playlist)
        if (action is None or self._composing is not None
                or QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None):
            return False
        focus = QApplication.focusWidget()
        if _editing(focus) or _editing(watched):
            # 只允许原位编辑器取消自身。组字时 Esc 先交给输入法。
            if not (action == "escape" and watched is focus
                    and watched.objectName() == "annotationText"):
                return False
        if not event.isAutoRepeat():
            if action == "play":
                self._space_held = True
            self._dispatch(action)
        return True
