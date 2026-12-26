"""真实播放器与单片段百图层压测。设置 FR_STRESS_SECONDS=1800 可持续审计半小时。"""

from collections import deque
import gc
import os
import subprocess
from time import perf_counter
import tracemalloc

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from app.core.geometry import shape_box
from app.rendering.renderer import detect_grass_rgb
from tests.ui.test_v02_workspace import CTRL, LEFT, empty_window, key, wait

pytestmark = [pytest.mark.gui, pytest.mark.media]


def _layers():
    """每行含六类图形，最后一格的圈人图层用于拖动。"""
    for row in range(10):
        y = row * 1000 + 150
        for col, kind in enumerate((
            "path", "rect", "text", "magnifier", "path",
            "ellipse", "polygon", "text", "path", "ellipse",
        )):
            x = col * 1000 + 150
            style = {"color": "#ffdc38", "width": 5}
            if kind == "text":
                geometry = {"x": x, "y": y, "text": f"{row + 1}号"}
                style["font_size"] = 24
            elif kind == "path":
                points = [(x, y + 600), (x + 650, y + 200)]
                if col == 8:
                    points.insert(1, (x + 300, y))
                geometry = {"points": points}
                style["dashed"] = col == 4
            elif kind == "polygon":
                geometry = {"points": [(x, y), (x + 650, y + 300), (x, y + 650)]}
            else:
                geometry = {"x": x, "y": y, "w": 650, "h": 650}
            yield kind, geometry, style


@pytest.fixture
def scene(empty_window, media_tmp):
    w = empty_window
    source = media_tmp / "百图层 球场.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        "color=c=0x34842a:s=640x360:r=30:d=4,drawbox=310:100:20:120:blue:t=fill",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", source,
    ], check=True, timeout=30)
    w.files.import_paths([str(source)])
    wait(lambda: w.player.can_mark)
    key(w, Qt.Key.Key_6)
    key(w, Qt.Key.Key_Tab)
    canvas = w.player.canvas
    failed = QSignalSpy(canvas.failed)
    snapshots = [w.project]
    for kind, geometry, style in _layers():
        canvas.created.emit(kind, geometry, style)
        snapshots.append(w.project)
    QApplication.processEvents()
    assert len(w.project.clips) == 1 and len(canvas.layers) == 100
    assert canvas.layers == w.project.annotations
    assert detect_grass_rgb(w.player._raw_frame(), canvas.content) is not None
    assert not canvas.grab().isNull()
    yield w, snapshots
    assert failed.count() == 0, failed.at(0)


def test_drag_100_layers_at_30_fps(scene):
    w, snapshots = scene
    canvas = w.player.canvas
    before = snapshots[-1]
    x, y, width, height = shape_box(before.annotations[-1].geometry, canvas.content)
    start = QPoint(x + width // 2, y + height // 2)
    QTest.mousePress(canvas, LEFT, pos=start)
    assert canvas.dragging and w.tactics.selected == before.annotations[-1]
    previous = canvas.grab().toImage()
    # 每个移动事件都同步绘制一帧，不能只计 update() 请求或被合并的事件。
    total = 60
    began = perf_counter()
    for step in range(1, total + 1):
        end = start - QPoint(step, step // 2)
        QTest.mouseMove(canvas, end, delay=0)
        image = canvas.grab().toImage()
        assert not image.isNull() and image != previous
        previous = image
    elapsed = perf_counter() - began
    QTest.mouseRelease(canvas, LEFT, pos=end)
    assert w.project.annotations[:-1] == before.annotations[:-1]
    assert w.project.annotations[-1].geometry != before.annotations[-1].geometry
    key(canvas, Qt.Key.Key_Z, CTRL)
    assert w.project == before
    print(f"{total} frames, {elapsed * 1000 / total:.2f} ms/frame, {total / elapsed:.1f} fps")
    assert elapsed / total <= 1 / 30


def test_100_undo_then_100_redo_restore_every_snapshot(scene):
    w, snapshots = scene
    assert [len(p.annotations) for p in snapshots] == list(range(101))
    for shortcut, states in ((Qt.Key.Key_Z, reversed(snapshots[:-1])),
                             (Qt.Key.Key_Y, snapshots[1:])):
        for expected in states:
            key(w.player.canvas, shortcut, CTRL)
            assert w.project == expected
            assert w.player.canvas.layers == expected.annotations


def test_repeated_render_retained_memory(scene):
    w, _ = scene
    canvas = w.player.canvas
    # 与计时分开，避免 tracemalloc 的分配跟踪拖慢帧率测量。
    seconds = int(os.environ.get("FR_STRESS_SECONDS", "0"))
    start = perf_counter()
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        # 长时间运行只保留相邻两次采样，审计本身不能造成持续增长。
        retained = deque(maxlen=2)
        batches = 0
        while batches < 6 or perf_counter() - start < seconds:
            for i in range(24):
                assert not canvas.grab().isNull()
                if i % 4 == 3:
                    QApplication.processEvents()
            gc.collect()
            retained.append(tracemalloc.get_traced_memory()[0])
            batches += 1
            # 预热一批后以第 2、3 批的较小值为基线，容许 64 KiB 的运行时波动。
            if batches == 3:
                baseline = min(retained)
            elif batches >= 6:
                growth = min(retained) - baseline
                assert growth <= 64 * 1024, (batches, baseline, retained)
        print(f"{batches * 24} frames, retained growth={growth} bytes")
    finally:
        if not tracing:
            tracemalloc.stop()
