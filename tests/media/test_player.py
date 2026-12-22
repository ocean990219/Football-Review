"""通过真实播放器、窗口像素和解码时间戳验证同一份播放契约。"""

import os
from pathlib import Path
from statistics import mean
import subprocess
import time

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.models import Asset, MediaError
from app.core.ports import PlayerBackend
from app.media.mpv_backend import find_mpv_dlls
from app.media.player_factory import create_player
from app.media.probe import probe, read_frames

pytestmark = [pytest.mark.gui, pytest.mark.media]


@pytest.fixture(scope="module")
def desktop():
    return QApplication.instance() or QApplication([])


def _wait(events, predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while not predicate():
        if events and events[-1].kind == "error":
            pytest.fail(events[-1].detail)
        if time.monotonic() > deadline:
            pytest.fail(f"等待后端超时，最近通知 {events[-4:]}")
        QApplication.processEvents()
        time.sleep(0.005)


def _barcode(image):
    # 从暂停后实际绘制的 16:9 部件采样，避免只验证 seek 的回显值。
    assert not image.isNull()
    code = sum(
        (image.pixelColor(image.width() * (2 * i + 1) // 40,
                          image.height() // 8).red() > 128) << i
        for i in range(20)
    )
    return code & 15, code >> 4


def _asset(samples: dict[str, Path], name: str, number: int) -> Asset:
    return Asset(number, str(samples[name]), probe(samples[name]))


@pytest.mark.parametrize("backend", ["Qt FFmpeg", "libmpv"])
def test_backend_contract(desktop, samples, backend, monkeypatch):
    dlls = find_mpv_dlls()
    if backend == "libmpv" and not dlls:
        pytest.skip("受信目录及 PATH 无 libmpv-2.dll / mpv-2.dll，未验证 libmpv")
    events = []
    seeked_at = {}
    tools = []
    popen = subprocess.Popen

    def listen(event):
        if event.kind == "seeked":
            seeked_at[event.request_id] = time.perf_counter_ns()
        events.append(event)

    def record_process(args, *rest, **kwargs):
        # 包括工作线程的 run/check_output。保留真实进程、输出和退出码。
        program = kwargs.get("executable") or (
            args if isinstance(args, (str, Path)) else args[0]
        )
        name = Path(program).stem.lower()
        if name in ("ffprobe", "ffmpeg"):
            tools.append(name)
        return popen(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", record_process)
    # 有 DLL 的机器上，另用空搜索目录验证真实的无 DLL 路径。
    search = () if backend == "Qt FFmpeg" and dlls else None
    player = create_player(listen, search_dirs=search)
    try:
        assert isinstance(player, PlayerBackend)
        assert player.info.name == backend, player.info.reason
        if backend == "Qt FFmpeg":
            assert os.environ["QT_MEDIA_BACKEND"] == "ffmpeg"
            assert "DLL" in player.info.reason
        else:
            assert Path(player.info.dll_path) in dlls
        player.widget.resize(480, 270)
        player.widget.show()
        _exercise(player, events, samples, seeked_at, tools)
    finally:
        player.close()
        player.close()
    count = len(events)
    QTest.qWait(100)
    assert len(events) == count
    with pytest.raises(MediaError):
        player.play()


def _exercise(player, events, samples, seeked_at, tools):
    long = _asset(samples, "long", 1)
    vfr = _asset(samples, "vfr", 2)
    a = _asset(samples, "A", 3)
    assert "ffprobe" in tools  # 计数器确实覆盖真实探测。

    def measure(label, targets):
        start = len(tools)
        elapsed = []
        for target in targets:
            before = time.perf_counter_ns()
            request = player.seek_ms(target)
            source, number = confirmed(request)
            elapsed.append((seeked_at[request] - before) / 1_000_000)
            yield target, source, number
        calls = tools[start:]
        print(f"{player.info.name} {label} n={len(elapsed)} "
              f"avg={mean(elapsed):.2f} ms max={max(elapsed):.2f} ms "
              f"ffprobe={calls.count('ffprobe')} ffmpeg={calls.count('ffmpeg')}")
        assert not calls

    def load(asset):
        serial = player.load(asset)
        _wait(events, lambda: any(e.kind == "ready" and e.load_id == serial
                                  for e in events))
        assert player.position_ms() == 0
        assert events[-1].duration_ms == asset.info.duration_ms
        return serial

    def confirmed(request):
        _wait(events, lambda: events[-1].kind == "seeked"
              and events[-1].request_id == request)
        assert player.position_ms() == events[-1].position_ms
        surface = player.widget.currentWidget()
        barcode = _barcode(surface.grab().toImage())
        if player.info.name == "Qt FFmpeg":
            assert player.widget.currentIndex() == 0
            frame = surface.videoSink().videoFrame()
            assert _barcode(frame.toImage()) == barcode
            assert frame.startTime() // 1000 == player.position_ms()
        return barcode

    player.load(a)
    first = len(events)
    serial = load(long)
    assert long.info.duration_ms == 5_400_000
    errors = []
    targets = [target for index in range(10) for target in
               (index * 1700, 2_700_000 + index * 1300, 5_399_900 - index * 1900)]
    for target, source, number in measure("long GOP", targets):
        assert source == 3
        assert player.position_ms() == number * 100
        errors.append(abs(number - target // 100))
    assert len(errors) == 30 and max(errors) <= 1
    start = len(tools)
    assert confirmed(player.seek_ms(-10)) == (3, 0)
    assert confirmed(player.seek_ms(5_400_001)) == (3, 53_999)
    assert not tools[start:]
    assert confirmed(player.step_frame(1)) == (3, 53_999)
    # 连续拖动只接收最后一次，恢复播放后还要从原生解码器收到新画面。
    start = len(tools)
    previous = player.seek_ms(100)
    assert confirmed(player.seek_ms(2_715_000)) == (3, 27_150)
    assert not any(e.request_id == previous and e.kind == "seeked"
                   for e in events[first:])
    player.set_rate(3, 2)
    player.play()
    _wait(events, lambda: player.position_ms() > 2_715_000)
    player.pause()
    assert player.position_ms() < 2_717_000
    assert any(e.kind == "position" for e in events[first:])
    if player.info.name == "Qt FFmpeg":
        native = player.widget.widget(0).videoSink().videoFrame()
        source, number = _barcode(native.toImage())
        assert source == 3 and abs(number * 100 - player.position_ms()) <= 100

    # 原生播放过程中向后跳，旧位置不能把新一次定位又推回原处。
    player.play()
    backwards = player.seek_ms(12_000)
    _wait(events, lambda: any(e.kind == "position" and e.request_id == backwards
                              and e.position_ms > 12_000 for e in events))
    player.pause()
    assert 12_000 < player.position_ms() < 14_000
    assert all(e.position_ms < 14_000 for e in events
               if e.request_id == backwards and e.kind == "position")
    assert not tools[start:]

    player.seek_ms(5_371_000)
    QTest.qWait(35)
    player.step_frame(1)  # 换片时同时废弃尚未完成的静帧任务。
    switch = len(events)
    new_serial = load(vfr)
    assert new_serial > serial
    frames = read_frames(vfr.path, "%")
    stamps = [(f["pts"] - vfr.info.first_pts) * 1000 * vfr.info.time_base_num
              // vfr.info.time_base_den for f in frames]
    index = 40
    assert confirmed(player.seek_ms(stamps[index])) == (4, index)
    original = player.position_ms()
    sequence = [original]
    for direction in (1, 1, -1, -1):
        index += direction
        assert confirmed(player.step_frame(direction)) == (4, index)
        assert player.position_ms() == stamps[index]
        sequence.append(player.position_ms())
    assert sequence == [2000, 2033, 2100, 2033, 2000]
    assert confirmed(player.seek_ms(0)) == (4, 0)
    assert confirmed(player.step_frame(-1)) == (4, 0)
    with pytest.raises(ValueError):
        player.step_frame(0)
    with pytest.raises(ValueError):
        player.set_rate(1, 0)
    assert all(e.load_id == serial and e.asset_id == long.asset_id
               for e in events[first:switch])
    assert all(e.load_id == new_serial and e.asset_id == vfr.asset_id
               for e in events[switch:])
    load(a)
    targets = (33, 12345, 149000, 161000, 165966)
    for target, source, number in measure("30fps", targets):
        assert source == 1 and abs(number * 1000 - target * 30) <= 1000
        assert player.position_ms() == number * 1000 // 30
    player.set_rate(2, 1)
    confirmed(player.seek_ms(169500))
    player.play()
    _wait(events, lambda: events[-1].kind == "ended")
    assert player.position_ms() == a.info.duration_ms
    assert confirmed(player.step_frame(-1)) == (1, 5099)
    start = len(tools)
    assert confirmed(player.seek_ms(5000)) == (1, 150)
    assert not tools[start:]
    bounds = [e for e in events if type(e.position_ms) is not int
              or not 0 <= e.position_ms <= e.duration_ms]
    assert not bounds
    print(f"{player.info.name} long seeks={len(errors)}, "
          f"max frame error={max(errors)}, out of bounds={len(bounds)}, "
          f"stale=0, VFR ms={sequence}")


def test_failed_native_initialization_releases_and_falls_back(desktop, media_tmp):
    # 不依赖系统 DLL 的存在。损坏的文件必须在导入绑定前被实际装载检查。
    (media_tmp / "libmpv-2.dll").write_bytes(b"not a PE image")
    player = create_player(lambda event: None, search_dirs=(media_tmp,))
    try:
        assert player.info.name == "Qt FFmpeg"
        assert "libmpv-2.dll" in player.info.reason
    finally:
        player.close()


def test_qt_audio_begins_before_video(desktop, samples, media_tmp):
    path = media_tmp / "音频提前一秒.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
        "-i", "sine=duration=7", "-itsoffset", "1", "-i", str(samples["B"]),
        "-map", "1:v:0", "-map", "0:a:0", "-t", "7", "-c:v", "libx264",
        "-fps_mode", "passthrough", "-c:a", "aac", str(path),
    ], check=True)
    asset = Asset(11, str(path), probe(path))
    assert asset.info.first_pts * asset.info.time_base_num == asset.info.time_base_den
    events = []
    player = create_player(events.append, search_dirs=())
    try:
        player.widget.show()
        player.load(asset)
        _wait(events, lambda: events[-1].kind == "ready")
        sink = player.widget.widget(0).videoSink()
        first_us = sink.videoFrame().startTime()
        player.seek_ms(4000)
        _wait(events, lambda: events[-1].kind == "seeked")
        assert player.position_ms() == 4000
        assert sink.videoFrame().startTime() - first_us == 4_000_000
        assert _barcode(sink.videoFrame().toImage()) == (2, 100)
        player.play()
        _wait(events, lambda: sink.videoFrame().startTime() > first_us + 4_000_000)
        player.pause()
        source, number = _barcode(sink.videoFrame().toImage())
        assert source == 2 and abs(number - 100) <= 1
    finally:
        player.close()
