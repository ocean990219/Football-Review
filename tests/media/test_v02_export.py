"""解码真实 MP4 检验全部帧序号、区间像素、声脉冲和补边。"""

from dataclasses import replace
import subprocess

import pytest

from app.core.annotations import update_freeze_frame
from app.core.models import (
    Annotation, Asset, AssetRecord, Clip, ClipSegment, FreezeFrame, ReviewPlan, Project,
)
from app.core.plan import single_plan
from app.storage.project import ProjectStore
from app.media.probe import probe
from test_concat import _check_sync, _decode, _export, _pcm, _video

pytestmark = pytest.mark.media


def _layer(freeze=False):
    return Annotation(
        1 + int(freeze), 1, 1 if freeze else None, None if freeze else 156000,
        None if freeze else 158000, "rect", 0, True, False,
        {"x": 100, "y": 200, "w": 1000, "h": 1000},
        {"fill": "#00ff00" if freeze else "#ff0000"}, 0,
    )


def _pixels(path):
    rgb = _decode(path, "-an", "-vf", "crop=4:4:50:64", "-pix_fmt", "rgb24",
                  "-fps_mode", "passthrough", "-f", "rawvideo")
    return [tuple(rgb[k:k+3]) for k in range(0, len(rgb), 48)]


@pytest.fixture
def moving_pitch(media_tmp):
    source = media_tmp / "移动球员 原片.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        "color=c=0x34842a:s=640x360:r=30:d=1,drawbox=320:0:320:360:0x56a843:t=fill",
        "-f", "lavfi", "-i", "color=c=0x2968ef:s=120x160:r=30:d=1,"
        "drawbox=20:72:24:20:0x79cef5:t=fill,drawbox=48:72:24:20:white:t=fill,"
        "drawbox=76:72:24:20:0xd39a75:t=fill",
        "-filter_complex", "[0:v][1:v]overlay=x='160+6*(n-1)':y=100",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source),
    ], check=True)
    asset = Asset(1, str(source), probe(source))
    line = Annotation(1, 1, None, 101, 899, "path", 3, True, False,
                      {"points": [(500, 5000), (9500, 5000)]},
                      {"color": "#ffff00", "width": 30}, 0)
    return asset, line


@pytest.mark.gui
def test_live_overlay_moves_with_video_frame(moving_pitch):
    from time import monotonic

    from PySide6.QtTest import QSignalSpy, QTest
    from PySide6.QtWidgets import QApplication

    from app.media.player_factory import create_player
    from app.rendering.renderer import render_annotations
    from app.ui.player_view import PlayerView

    app = QApplication.instance() or QApplication([])
    asset, line = moving_pitch
    player = PlayerView(create_player, render=render_annotations)
    canvas = player.canvas
    failed = QSignalSpy(canvas.failed)
    try:
        player.resize(1100, 780)
        player.show()
        player.load(asset)
        for ms in (0, 200, 800):
            if ms:
                player.seek_ms(ms)
            limit = monotonic() + 10
            while not player.ready or player.position_ms != ms:
                assert monotonic() < limit
                QTest.qWait(10)
            if not ms:
                continue
            canvas.show_layers((line,))
            app.processEvents()
            rect = canvas.content
            image = canvas.grab().toImage().scaled(canvas.size())
            for x, on_grass in ((240, ms == 800), (370, ms == 200)):
                color = image.pixelColor(rect.x + x * rect.width // 640, rect.y + rect.height // 2)
                assert (color.red() > 210 and color.green() > 210 and color.blue() < 55) == on_grass
        assert failed.count() == 0
    finally:
        player.shutdown()
        player.close()
        player.deleteLater()
        app.processEvents()


@pytest.mark.gui
@pytest.mark.parametrize("mode", ["定格", "播放", "混排精确预览"])
def test_grass_foreground_tracks_moving_player_and_frame_gates(media_tmp, moving_pitch, mode):
    from PySide6.QtWidgets import QApplication

    from app.media.preview_cache import PreviewCache
    from app.rendering import renderer

    app = QApplication.instance() or QApplication([])
    asset, line = moving_pitch
    label = Annotation(2, 1, None, 400, 700, "text", 0, True, False,
                       {"x": 4375, "y": 3750, "text": "18"},
                       {"color": "#ff0000", "font_size": 64}, 0)
    layers = () if mode == "定格" else (line, label)
    holds = ()
    if mode != "播放":
        holds = (FreezeFrame(1, 1, 500, 500, True, 0),)
        layers += tuple(replace(a, annotation_id=a.annotation_id + 2, freeze_id=1,
                                show_start_ms=None, show_end_ms=None) for a in (line, label))
    plan = ReviewPlan((ClipSegment(1, asset, 0, 1000, holds, layers),))
    count = 45 if holds else 30

    def decode(path):
        return _decode(path, "-an", "-vf", "scale=640:360,crop=640:60:0:130",
                       "-pix_fmt", "rgb24", "-fps_mode", "passthrough", "-f", "rawvideo")

    if mode == "混排精确预览":
        cache = PreviewCache(renderer)
        try:
            frames = decode(cache.request(plan, 1).result(timeout=30).path)
        finally:
            cache.wait_for_shutdown()
    else:
        path = media_tmp / f"{mode} 贴地.mp4"
        _export(plan, path, count, False)
        frames = decode(path)
    stride = 640 * 60 * 3
    assert app and len(frames) == count * stride
    for frame in range(count):
        held = bool(holds) and 15 <= frame < 30
        n = 15 if held else frame - (15 if holds and frame >= 30 else 0)
        active = held or (mode != "定格" and 4 <= n < 27)
        text = held or (mode != "定格" and 12 <= n < 21)

        def pixel(x, y):
            pos = frame * stride + ((y - 130) * 640 + x) * 3
            return frames[pos:pos+3]

        left = 160 + 6 * n
        for x in (100, left - 24, left + 144, 540):
            r, g, b = pixel(x, 180)
            if active:
                assert r > 210 and g > 210 and b < 55, (frame, x, r, g, b)
            else:
                assert g > r + 40 and g > b + 40, (frame, x, r, g, b)
        for offset, rgb in ((10, (41, 104, 239)), (32, (121, 206, 245)),
                            (60, (255, 255, 255)), (88, (211, 154, 117))):
            actual = pixel(left + offset, 180)
            assert max(abs(c - v) for c, v in zip(actual, rgb)) < 20, (frame, offset, tuple(actual))
        # 红色字形在蓝色球衣上，文字的 z_index 刻意低于贴地线。
        region = (pixel(x, y) for y in range(135, 169) for x in range(280, 317))
        red = sum(r > 175 and g < 85 and b < 85 for r, g, b in region)
        assert (red > 30) == text, (frame, red)


@pytest.mark.parametrize("mode", ["开启", "关闭", "重开", "播放", "混排"])
def test_goal(samples, media_tmp, mode):
    source = Asset(1, str(samples["A"]), probe(samples["A"]))
    freeze = FreezeFrame(1, 1, 157000, 3000, mode != "关闭", 0)
    layers = [_layer(True)]
    holds = (freeze,)
    if mode in ("播放", "混排"):
        layers.append(_layer())
    if mode == "播放":
        holds = ()
    if not holds:
        layers = [a for a in layers if a.freeze_id is None]
    clip = Clip(1, 1, None, 149000, 166000, 0)
    project = Project((AssetRecord.from_asset(source, 0),), clips=(clip,),
                      freeze_frames=holds, annotations=tuple(layers))
    if mode == "重开":
        store = ProjectStore(str(media_tmp / "settings.sqlite"))
        saved = str(media_tmp / "定格.fproj")
        store.save_new(saved, update_freeze_frame(project, 1, enabled=False))
        disabled = store.open(saved)
        assert single_plan(clip, source, disabled).duration_ms == 17000
        store.save(saved, update_freeze_frame(disabled, 1, enabled=True))
        project = store.open(saved)
    segment, = single_plan(clip, source, project).segments
    inserted = 0 if mode in ("关闭", "播放") else 90
    path = media_tmp / f"{mode}.mp4"
    _export(ReviewPlan((segment,)), path, 510 + inserted, True)
    frames = _video(path, *([1920] * (510 + inserted)))
    assert frames[:240] + frames[240 + inserted:] == [(1, n) for n in range(4470, 4980)]
    assert frames[240:240 + inserted] == [(1, 4710)] * inserted
    pixels = _pixels(path)
    for i, (r, g, b) in enumerate(pixels):
        if 240 <= i < 240 + inserted:
            assert g > 215 and r < 40 and b < 40
        elif mode in ("播放", "混排") and 210 <= i < 270 + inserted:
            assert r > 215 and g < 40 and b < 40, (i, r, g, b)
        else:
            assert min(r, g, b) > 215, (i, r, g, b)
    pcm = _pcm(path)
    if inserted:
        assert max(map(abs, pcm[8100 * 48:10900 * 48])) == 0
    _check_sync(pcm, [60, 150, 240 + inserted, 330 + inserted, 420 + inserted])
    expected = {path}
    if mode == "重开":
        expected.add(media_tmp / "定格.fproj")
    assert set(media_tmp.iterdir()) == expected


def test_portrait(media_tmp):
    path = media_tmp / "竖屏.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "color=white:s=240x320:r=30:d=1", "-c:v", "libx264", str(path)],
                   check=True)
    layer = replace(_layer(), show_start_ms=0, show_end_ms=1000,
                    geometry={"x": 0, "y": 0, "w": 10000, "h": 2000})
    asset = Asset(1, str(path), probe(path))
    segment = ClipSegment(1, asset, 0, 1000, annotations=(layer,))
    out = media_tmp / "竖屏成片.mp4"
    _export(ReviewPlan((segment,)), out, 30, False)
    for y in (90, 500):
        line = _decode(out, "-an", "-vf", f"crop=1920:2:0:{y}", "-frames:v", "1",
                       "-pix_fmt", "gray", "-f", "rawvideo")[:1920]
        content = [x for x, value in enumerate(line) if value > 40]
        assert (min(content), max(content)) == (554, 1363)
        assert (line[960] < 150) == (y == 90)


def test_sar_rotation(media_tmp):
    path = media_tmp / "横.mp4"
    rotated = media_tmp / "旋转.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "color=white:s=360x288:d=1", "-vf", "setsar=16/15", str(path)],
                   check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-display_rotation", "90", "-i",
                    str(path), "-c", "copy", str(rotated)], check=True)
    info = probe(rotated)
    assert (info.sar_num, info.sar_den, info.rotation % 180) == (16, 15, 90)


def test_multiple_anchors_lens_and_silent_track(samples, media_tmp):
    # 定格在首帧、末帧和同一输出帧的两个原片时刻。镜面内部不能二次采样红色框。
    b = Asset(1, str(samples["B"]), probe(samples["B"]))
    holds = tuple(FreezeFrame(i, 1, ms, 500, True, 0)
                  for i, ms in enumerate((0, 500, 501, 999), 1))
    geometry = {"x": 0, "y": 0, "w": 10000, "h": 10000}
    red = replace(_layer(), show_start_ms=0, show_end_ms=1000,
                  geometry=geometry, style={"fill": "#ff0000"})
    lens = replace(red, annotation_id=2, shape_type="magnifier", style={"zoom": 2},
                   geometry={"x": 4500, "y": 4500, "w": 1000, "h": 1000})
    segment = ClipSegment(1, b, 0, 1000, holds, (red, lens))
    path = media_tmp / "多定格无轨.mp4"
    _export(ReviewPlan((segment,)), path, 90, False)
    for x, is_red in ((960, False), (600, True)):
        rgb = _decode(path, "-an", "-vf", f"crop=4:4:{x}:540", "-pix_fmt", "rgb24",
                      "-fps_mode", "passthrough", "-f", "rawvideo")
        r, g, blue = rgb[15 * 48:15 * 48 + 3]
        assert (r > 220 and g < 40 and blue < 40) == is_red


def test_failure_and_cancellation_keep_existing_movie(samples, media_tmp):
    from app.core.models import ExportCancelled, ExportOptions, MediaError
    from app.media.export import FFmpegExporter

    a = Asset(1, str(samples["A"]), probe(samples["A"]))
    freeze = FreezeFrame(1, 1, 0, 500, True, 0)
    segment = ClipSegment(1, a, 0, 1000, (freeze,), (replace(_layer(True), geometry={}),))
    path = media_tmp / "上次.mp4"
    path.write_bytes(b"safe")
    options = ExportOptions(str(path), (), overwrite=True)
    for cancel in (True, False):
        progress = []
        with pytest.raises(ExportCancelled if cancel else MediaError):
            FFmpegExporter().export(ReviewPlan((segment,)), options, progress.append,
                                    lambda: cancel and max(progress or [0]) > 0)
        assert 100 not in progress
        assert path.read_bytes() == b"safe" and list(media_tmp.iterdir()) == [path]



def _draw_720(asset, pixels, left, width):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QImage
    from PySide6.QtTest import QSignalSpy, QTest
    from PySide6.QtWidgets import QApplication

    from app.rendering.renderer import render_annotations
    from app.ui.overlay import VideoOverlayCanvas

    app = QApplication.instance() or QApplication([])
    raw = QImage.fromData(pixels)
    assert (raw.width(), raw.height()) == (1280, 720)
    canvas = VideoOverlayCanvas(render_annotations, lambda: raw)
    canvas.info = asset.info
    canvas.setFixedSize(1280, 720)
    canvas.editable = True
    canvas.set_style({"color": "#ffffff", "width": 4, "zoom": 2})
    created = QSignalSpy(canvas.created)
    moved = QSignalSpy(canvas.geometry_changed)
    layers = []

    def drag(start, end):
        a, b = (QPoint(left + x, y) for x, y in (start, end))
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=a)
        QTest.mouseMove(canvas, (a + b) / 2)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=b)

    def draw(tool, start, end):
        canvas.tool = tool
        drag(start, end)
        assert created.count() == len(layers) + 1
        kind, geometry, style = created.at(len(layers))
        layers.append(Annotation(len(layers) + 1, 1, None, 0, 400, kind, len(layers),
                                 True, False, geometry, style, 0))
        canvas.show_layers(tuple(layers))
        canvas.selected_id = layers[-1].annotation_id

    try:
        canvas.show()
        app.processEvents()
        rect = canvas.content
        assert (rect.x, rect.y, rect.width, rect.height) == (left, 0, width, 720)
        draw("pass", (64, 100), (width - 76, 100))
        draw("curve", (60, 308), (width - 60, 308))
        # 起始菱形位于两端中点上方画面高度的 10%。实际拖动后只导出曲线。
        drag((width // 2, 236), (width // 2, 180))
        assert moved.count() == 1 and moved.at(0)[0] == layers[-1].annotation_id
        layers[-1] = replace(layers[-1], geometry=moved.at(0)[1])
        draw("ellipse", (72, 444), (224, 596))
        draw("magnifier", (width - 224, 440), (width - 64, 600))
        assert not canvas.grab().isNull()
        return tuple(layers)
    finally:
        canvas.close()
        canvas.deleteLater()
        app.processEvents()


@pytest.mark.gui
@pytest.mark.parametrize("source_w,sar,display_w,left720,left1080", [
    (1280, "1/1", 1280, 0, 0),
    (960, "1/1", 960, 160, 240),
    (540, "1/1", 540, 370, 554),
    (900, "16/15", 960, 160, 240),
], ids=["16x9", "4x3", "3x4", "non-square-SAR"])
def test_canvas_to_export_pixels(media_tmp, source_w, sar, display_w, left720, left1080):
    # 镜心两侧放两个原片白点。2× 采样后，两点偏移应翻倍且原位置不残留。
    source = media_tmp / "实测 标尺.mp4"
    cx = display_w - 144
    filters = [f"setsar={sar}"]
    for delta in (-16, 16):
        x = (cx + delta) * source_w // display_w
        filters.append(f"drawbox={x-6}:{520+delta-6}:12:12:white:t=fill")
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        f"color=c=0x303030:s={source_w}x720:r=30:d=0.4", "-vf", ",".join(filters),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source),
    ], check=True)
    asset = Asset(1, str(source), probe(source))
    assert f"{asset.info.sar_num}/{asset.info.sar_den}" == sar
    raw = _decode(source, "-vf", f"scale={display_w}:720,setsar=1,pad=1280:720:{left720}:0",
                  "-frames:v", "1", "-c:v", "png", "-f", "image2pipe")
    layers = _draw_720(asset, raw, left720, display_w)
    path = media_tmp / "实测 成片.mp4"
    _export(ReviewPlan((ClipSegment(1, asset, 0, 400, annotations=layers),)), path, 12, False)
    gray = _decode(path, "-an", "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo")
    assert len(gray) == 1920 * 1080
    # 期望值仅来自落笔逻辑坐标、独立给定的补边及 3:2 缩放，不调用渲染几何函数。
    def target(x, y):
        return left1080 + x * 3 // 2, y * 3 // 2

    def center(values):
        assert values
        return (min(values) + max(values) + 1) / 2

    def close(actual, expected):
        assert sum((a - b) ** 2 for a, b in zip(actual, expected)) <= 4, (actual, expected)

    def row(y):
        return [x for x in range(1920) if gray[y*1920+x] > 150]

    def column(x, lo, hi):
        return [y for y in range(lo, hi) if gray[y*1920+x] > 150]

    content = [i for i, v in enumerate(gray[-1920:]) if v > 24]
    assert (min(content), max(content) + 1) == (left1080, left1080 + display_w * 3 // 2)
    # 4 px 方形线帽向两端各延伸 2 px，另查箭头两翼，防止普通直线冒充箭头。
    shaft = row(150)
    for x, edge in ((64, min(shaft) + 2), (display_w - 76, max(shaft) - 1)):
        y = center(column(edge, 120, 180))
        close((edge, y), target(x, 100))
    assert len(column(max(shaft) - 15, 120, 180)) > 7
    apex_x, apex_y = target(display_w // 2, 180)
    close((center(row(apex_y + 40)), center(column(apex_x, 240, 310))), (apex_x, apex_y))

    for x, radius in ((148, 76), (cx, 80)):
        for sign in (-1, 1):
            tx, ty = target(x + sign * radius, 520)
            close((center([u for u in row(ty) if abs(u - tx) < 12]), ty), (tx, ty))
            tx, ty = target(x, 520 + sign * radius)
            close((tx, center(column(tx, ty - 12, ty + 12))), (tx, ty))
    for delta in (-32, 32):
        tx, ty = target(cx + delta, 520 + delta)
        xs = [u for u in row(ty) if abs(u - tx) < 30]
        ys = column(tx, ty - 30, ty + 30)
        assert 32 <= len(xs) <= 41 and 32 <= len(ys) <= 40
        close((center(xs), center(ys)), (tx, ty))
        x, y = target(cx + delta // 2, 520 + delta // 2)
        assert gray[y*1920+x] < 100
