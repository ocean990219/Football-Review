"""跨素材混排后逐帧复核草皮遮挡、定格插入和两端的声画同步。"""

from dataclasses import replace
from pathlib import Path
import subprocess

import pytest

from app.core.models import Annotation, Clip, FreezeFrame, PlaylistItem, Project
from app.core.plan import playlist_plan
from app.media.probe import probe
from test_concat import _check_sync, _decode, _export, _pcm

pytestmark = pytest.mark.media


def _check_pitch(frames: bytes, stride: int) -> None:
    # 45 帧无声原片。第 12、30 帧前分别插入 15、21 帧，复播要保留锚点帧。
    timeline = (
        [(n, None) for n in range(12)] + [(12, 1)] * 15
        + [(n, None) for n in range(12, 30)] + [(30, 2)] * 21
        + [(n, None) for n in range(30, 45)]
    )
    grass, shirt = (52, 132, 42), (41, 104, 239)
    yellow, red = (255, 255, 0), (255, 0, 0)
    for frame, (n, hold) in enumerate(timeline, start=30):
        left = 120 + 6 * n
        # 播放时两条黄线有交集，定格时只允许另一高度的红线出现。
        for y, active, owner in ((162, 3 <= n < 27, 2), (198, 21 <= n < 39, 1)):
            field = grass
            if hold == owner:
                field = red
            elif hold is None and active:
                field = yellow
            for x, expected in ((left - 4, field), (left + 4, shirt),
                                (left + 76, shirt), (left + 84, field)):
                pos = frame * stride + ((y - 160) * 640 + x) * 3
                rgb = tuple(frames[pos:pos + 3])
                assert max(abs(a - b) for a, b in zip(rgb, expected)) < 30, (
                    frame, n, hold, x, y, rgb, expected,
                )


def test_mixed_playlist_freezes_overlays_and_sync(
    media_tmp: Path, samples: dict[str, Path],
) -> None:
    pitch = media_tmp / "无声 球场.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        "color=c=0x34842a:s=640x360:r=30:d=1.5", "-f", "lavfi", "-i",
        "color=c=0x2968ef:s=80x160:r=30:d=1.5", "-filter_complex",
        "[0:v][1:v]overlay=x='120+6*(n-1)':y=100",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(pitch),
    ], check=True)
    project, assets = Project().register_assets(
        [(str(p), probe(p)) for p in (pitch, samples["sync"])], 0,
    )
    upper = Annotation(
        1, 1, None, 100, 900, "path", 0, True, False,
        {"points": [(500, 4500), (9500, 4500)]}, {"color": "#ffff00", "width": 30}, 0,
    )
    lower = replace(upper, annotation_id=2, show_start_ms=700, show_end_ms=1300,
                    geometry={"points": [(500, 5500), (9500, 5500)]})
    held = tuple(
        replace(line, annotation_id=i + 2, freeze_id=i, show_start_ms=None,
                show_end_ms=None, style={"color": "#ff0000", "width": 30})
        for i, line in enumerate((lower, upper), 1)
    )
    project = replace(
        project,
        clips=(Clip(1, 1, None, 0, 1500, 0), Clip(2, 2, None, 500, 1500, 0),
               Clip(3, 2, None, 3500, 4500, 0)),
        playlist_items=(PlaylistItem(0, 2), PlaylistItem(1, 1), PlaylistItem(2, 3)),
        freeze_frames=(FreezeFrame(1, 1, 400, 500, True, 0),
                       FreezeFrame(2, 1, 1000, 700, True, 0),
                       FreezeFrame(3, 3, 3700, 500, True, 0)),
        annotations=(upper, lower, *held),
    )
    plan = playlist_plan(project, {a.asset_id: a for a in assets})
    path = media_tmp / "跨素材 混排.mp4"
    # _export 运行 ffprobe -count_frames。两段闪光素材夹住球场，末段闪光前另有定格。
    count = 30 + (45 + 15 + 21) + (30 + 15)
    data = _export(plan, path, count, True)
    assert data["streams"][0]["duration"] == "5.200000"
    frames = _decode(path, "-an", "-vf", "scale=640:360,crop=640:40:0:160",
                     "-pix_fmt", "rgb24", "-fps_mode", "passthrough", "-f", "rawvideo")
    stride = 640 * 40 * 3
    assert len(frames) == count * stride
    _check_pitch(frames, stride)

    # 以真实解码的白闪上升沿为基准，与 48 kHz PCM 脉冲逐一比较，容差 50 ms。
    white = [min(frames[i:i + 3]) > 230 for i in range(0, len(frames), stride)]
    flashes = [i for i, lit in enumerate(white) if lit and (not i or not white[i - 1])]
    assert flashes == [15, 141]
    pcm = _pcm(path)
    assert max(map(abs, pcm[1000 * 48:4200 * 48])) == 0
    _check_sync(pcm, flashes)
