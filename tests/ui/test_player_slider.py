"""用真实鼠标事件、Qt 解码和播放器回调检查进度条。"""

from time import monotonic

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.models import Asset
from app.media.player_factory import create_player
from app.media.probe import probe
from app.ui.player_view import PlayerView

pytestmark = [pytest.mark.gui, pytest.mark.media]
LEFT = Qt.MouseButton.LeftButton


def _wait(condition):
    deadline = monotonic() + 5
    while not condition():
        assert monotonic() < deadline, "等待进度条定位超时"
        QTest.qWait(5)


@pytest.fixture(scope="module")
def desktop():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def playback(samples, desktop):
    events = []

    def factory(listener):
        def receive(event):
            events.append(event)
            listener(event)

        return create_player(receive, search_dirs=())

    view = PlayerView(factory)
    view.resize(1000, 600)
    view.show()
    try:
        view.load(Asset(1, str(samples["A"]), probe(samples["A"])))
        _wait(lambda: view.can_mark)
        yield view, events
    finally:
        view.shutdown()
        view.close()
        view.deleteLater()
        desktop.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _point(slider, percent):
    return QPoint(slider.width() * percent // 100, slider.height() // 2)


def test_track_click_jumps_once_to_each_fraction(playback):
    view, events = playback
    slider = view.slider
    for index, percent in enumerate((50, 80), start=1):
        QTest.mouseClick(slider, LEFT, pos=_point(slider, percent))
        _wait(lambda: view.ready)
        assert abs(view.position_ms - slider.maximum() * percent // 100) < 2000
        assert view.can_mark and slider.value() == view.position_ms
        assert sum(e.kind == "seeking" for e in events) == index


def test_scrub_throttles_previews_and_commits_release(playback):
    view, events = playback
    slider = view.slider
    QTest.mousePress(slider, LEFT, pos=_point(slider, 20))
    assert slider.isSliderDown() and not view.can_mark
    _wait(lambda: abs(view.position_ms - 34000) < 2000)
    assert not view.ready and not view.can_mark

    for percent in range(25, 65, 5):
        QTest.mouseMove(slider, _point(slider, percent), delay=0)
        assert not view.can_mark
    target = slider.value()
    assert abs(target - 102000) < 2000
    _wait(lambda: abs(view.position_ms - target) <= 34)
    assert 2 <= sum(e.kind == "seeking" for e in events) < 9
    assert not view.can_mark and slider.isSliderDown()

    QTest.mouseMove(slider, _point(slider, 75), delay=0)
    final = slider.value()
    QTest.mouseRelease(slider, LEFT, pos=_point(slider, 75))
    _wait(lambda: view.ready)
    assert abs(final - 127500) < 2000
    assert abs(view.position_ms - final) <= 34
    assert view.can_mark and slider.value() == view.position_ms
    count = len(events)
    QTest.qWait(100)
    assert len(events) == count


def test_scrub_resumes_playback_after_latest_target(playback):
    view, events = playback
    view.handle("play")
    _wait(lambda: view.position_ms > 0)
    slider = view.slider
    # 前一次点击的定位可能还在进行中，连续按住时仍要暂停原生播放。
    QTest.mouseClick(slider, LEFT, pos=_point(slider, 40))
    QTest.mousePress(slider, LEFT, pos=_point(slider, 50))
    _wait(lambda: abs(view.position_ms - 85000) < 2000)
    position_ms = view.position_ms
    QTest.qWait(100)
    assert view.position_ms == position_ms
    assert not view.can_mark
    # 最后一次鼠标移动可能只随释放事件送达。
    QTest.mouseRelease(slider, LEFT, pos=_point(slider, 25))
    _wait(lambda: events[-1].kind == "position" and view.can_mark)
    assert abs(view.position_ms - 42500) < 2000


def test_switch_while_dragging_cancels_pending_target(playback, samples):
    view, events = playback
    other = Asset(2, str(samples["B"]), probe(samples["B"]))
    slider = view.slider
    QTest.mousePress(slider, LEFT, pos=_point(slider, 40))
    QTest.mouseMove(slider, _point(slider, 80), delay=0)
    view.load(other)
    _wait(lambda: view.can_mark)
    QTest.mouseRelease(slider, LEFT, pos=_point(slider, 80))
    QTest.qWait(100)
    assert not slider.isSliderDown() and view.position_ms == 0
    assert not any(e.asset_id == 2 and e.kind == "seeking" for e in events)


def test_release_at_end_stops_and_disables_marking(playback):
    view, events = playback
    slider = view.slider
    view.handle("play")
    _wait(lambda: view.position_ms > 0)
    end = QPoint(slider.width() - 1, slider.height() // 2)
    QTest.mouseClick(slider, LEFT, pos=end)
    _wait(lambda: view.ready)
    assert view.position_ms == slider.maximum()
    assert not view.can_mark and events[-1].kind == "seeked"
