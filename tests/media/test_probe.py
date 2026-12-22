"""真实探测、时间原点、夹具帧码与不可用输入。"""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from app.core.models import MediaError
from app.media.probe import probe

pytestmark = pytest.mark.media


@pytest.mark.parametrize(
    "name,width,height,fps,duration_ms,audio,offset_ms",
    [
        ("A", 320, 180, 30, 170_000, True, 0),
        ("B", 240, 180, 25, 10_000, False, 0),
        ("long", 160, 90, 10, 5_400_000, False, 0),
        ("sync", 320, 180, 30, 8_000, True, 2_000),
    ],
)
def test_metadata_and_full_identity(
    samples, name, width, height, fps, duration_ms, audio, offset_ms
):
    path = samples[name]
    assert " " in path.name and not path.name.isascii()
    info = probe(path)
    assert (info.width, info.height) == (width, height)
    assert info.fps_num == fps * info.fps_den > 0
    assert info.duration_ms == duration_ms
    assert type(info.duration_ms) is int
    assert info.has_audio is audio
    assert info.time_base_num > 0 and info.time_base_den > 0
    assert info.first_pts * info.time_base_num * 1000 == (
        offset_ms * info.time_base_den
    )
    assert info.size_bytes == path.stat().st_size
    with path.open("rb") as source:
        assert info.sha256 == hashlib.file_digest(source, "sha256").hexdigest()


def _frames(path: Path, interval: str) -> list[dict]:
    output = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-read_intervals", interval, "-show_entries", "frame=pts,key_frame",
        "-of", "json", str(path),
    ])
    return json.loads(output)["frames"]


def test_long_gop_and_variable_intervals(samples):
    frames = _frames(samples["long"], "%+#310")
    keys = [i for i, frame in enumerate(frames) if frame["key_frame"]]
    assert keys == [0, 300]
    info = probe(str(samples["vfr"]))
    assert info.duration_ms == 5967  # 119 号帧的尾端为 179/30 秒
    pts = [frame["pts"] for frame in _frames(samples["vfr"], "%+#12")]
    assert pts[0] == info.first_pts
    deltas = [(b - a) * info.time_base_num * 30 for a, b in zip(pts, pts[1:])]
    assert deltas[:6] == [info.time_base_den, 2 * info.time_base_den] * 3


def test_fractional_end_relative_to_nonzero_origin(media_tmp):
    path = media_tmp / "非零 起点.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-n", "-f", "lavfi",
        "-i", "color=s=160x90:r=30000/1001", "-frames:v", "2",
        "-c:v", "libx264", "-output_ts_offset", "2", str(path),
    ], check=True)
    info = probe(path)
    assert info.first_pts * info.time_base_num == 2 * info.time_base_den
    assert info.fps_num * 1001 == 30000 * info.fps_den
    assert info.duration_ms == 67  # ceil(2 * 1001 / 30) ms


@pytest.mark.parametrize("name,source_id", [
    ("A", 1), ("B", 2), ("long", 3), ("vfr", 4), ("sync", 5),
])
def test_decoded_frame_codes(samples, name, source_id):
    # 在原图条码中心取一行，按显示顺序检查低位在前的来源和帧号。
    row = subprocess.check_output([
        "ffmpeg", "-v", "error", "-nostdin", "-i", str(samples[name]),
        "-vf", "format=gray,crop=iw:1:0:ih/8,scale=20:1:flags=neighbor",
        "-fps_mode", "passthrough", "-frames:v", "10",
        "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1",
    ])
    assert len(row) == 200
    for number in range(10):
        bars = row[number * 20:(number + 1) * 20]
        value = sum((intensity > 128) << i for i, intensity in enumerate(bars))
        assert value & 15 == source_id
        assert value >> 4 == number


def test_reject_missing_damaged_or_audio_only(media_tmp):
    path = media_tmp / "无视频 片段.mp4"
    with pytest.raises(MediaError):
        probe(path)
    path.write_bytes(b"truncated")
    with pytest.raises(MediaError):
        probe(path)
    audio = media_tmp / "纯音轨 片段.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-n", "-f", "lavfi",
        "-i", "sine=duration=1", "-c:a", "aac", str(audio),
    ], check=True)
    with pytest.raises(MediaError):
        probe(audio)
