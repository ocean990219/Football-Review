"""按解码后的帧号、来源条码和 PCM 脉冲验收真实集锦。"""

from array import array
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess

import pytest

from app.core.models import (
    Asset, ClipSegment, ExportCancelled, ExportOptions, MediaError, ReviewPlan,
)
from app.media.export import FFmpegExporter
from app.media.probe import probe

pytestmark = pytest.mark.media


@pytest.fixture(scope="module")
def assets(samples):
    return {
        key: Asset(i, str(samples[key]), probe(samples[key]))
        for i, key in enumerate(("A", "B", "sync"), 1)
    }


def _plan(assets, *items) -> ReviewPlan:
    return ReviewPlan(tuple(
        ClipSegment(i, assets[key], start, end)
        for i, (key, start, end) in enumerate(items, 1)
    ))


def _decode(path: Path, *args: str) -> bytes:
    return subprocess.check_output([
        "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path),
        *args, "pipe:1",
    ])


def _video(path: Path, *widths: int) -> list[tuple[int, int]]:
    # 宽度由期望的来源决定，左右黑边和来源位都必须在切点处准确变化。
    raw = _decode(
        path, "-an", "-vf", "crop=1920:2:0:134", "-pix_fmt", "gray",
        "-fps_mode", "passthrough", "-f", "rawvideo",
    )
    assert len(raw) == 3840 * len(widths)
    codes = []
    for i, width in enumerate(widths):
        start = 3840 * i
        left = start + (1920 - width) // 2
        if width < 1920:
            assert raw[start + 100] < 16 and raw[start + 1820] < 16
        code = sum(
            (raw[left + (2 * bit + 1) * width // 40] > 128) << bit
            for bit in range(20)
        )
        codes.append((code & 15, code >> 4))
    return codes


def _pcm(path: Path) -> array:
    return array("h", _decode(path, "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le"))


def _check_sync(pcm: array, flashes: list[int]) -> None:
    pulses = []
    last = -4801
    for i, sample in enumerate(pcm):
        if abs(sample) > 1000:
            if i - last > 4800:
                pulses.append(i)
            last = i
    assert len(pulses) == len(flashes) > 0
    deltas = [abs(1600 * frame - sample) for frame, sample in zip(flashes, pulses)]
    errors_us = [(d * 1000 + 24) // 48 for d in deltas]
    print(f"frames={flashes} samples={pulses} {errors_us=}")
    assert max(deltas) <= 50 * 48


def _export(plan: ReviewPlan, path: Path, frames: int, sound: bool) -> dict:
    progress = []
    options = ExportOptions(str(path), ())
    result = FFmpegExporter().export(plan, options, progress.append)
    assert result.duration_ms == plan.duration_ms and result.frame_count == frames
    assert progress == sorted(progress) and progress[0] == 0 and progress[-1] == 100
    if frames >= 500:
        assert any(32 < p < 99 for p in progress)
    data = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-count_frames", "-show_streams",
        "-show_format", "-of", "json", str(path),
    ]))
    video, *rest = data["streams"]
    assert video["codec_name"] == "h264" and video["pix_fmt"] == "yuv420p"
    assert (video["width"], video["height"]) == (1920, 1080)
    assert video["avg_frame_rate"] == video["r_frame_rate"] == "30/1"
    assert video["sample_aspect_ratio"] == "1:1"
    assert int(video["nb_read_frames"]) == frames
    assert len(rest) == int(sound)
    if sound:
        audio, = rest
        assert video["start_pts"] == audio["start_pts"] == 0
        assert audio["codec_name"] == "aac" and audio["sample_rate"] == "48000"
        assert audio["channels"] == 2 and audio["channel_layout"] == "stereo"
    with path.open("rb") as handle:
        atoms = []
        while (start := handle.tell()) < path.stat().st_size:
            size, name = struct.unpack(">I4s", handle.read(8))
            if size == 1:
                size, = struct.unpack(">Q", handle.read(8))
            assert size >= 8
            atoms.append(name)
            handle.seek(start + size)
    assert atoms.index(b"moov") < atoms.index(b"mdat")
    print(f"{path.name} frames={frames} audio_streams={len(rest)} "
          f"duration={data['format']['duration']}")
    return data


def test_mixed_b_then_a(assets, media_tmp):
    path = media_tmp / "下半场 B 再上半场 A.mp4"
    plan = _plan(assets, ("B", 1000, 9000), ("A", 149000, 166000))
    data = _export(plan, path, 750, True)
    assert data["format"]["duration"] == "25.000000"
    assert data["streams"][0]["duration"] == "25.000000"
    frames = _video(path, *([1440] * 240 + [1920] * 510))
    assert frames[0] == (2, 25) and frames[239] == (2, 224)
    assert all(source == 2 for source, _ in frames[:240])
    assert all(0 <= b[1] - a[1] <= 1 for a, b in zip(frames, frames[1:240]))
    assert frames[240:] == [(1, n) for n in range(4470, 4980)]
    pcm = _pcm(path)
    peak = max(map(abs, pcm[4800:7900 * 48]))
    print(f"B silent peak={peak} edges={[frames[i] for i in (0, 239, 240, -1)]}")
    assert peak == 0
    # A 的画面条码标注源帧号，脉冲位于相对源时轴 1 + 3k 秒。
    pulses = [i for i, (source, n) in enumerate(frames) if source == 1 and n % 90 == 30]
    assert pulses == [300, 390, 480, 570, 660]
    _check_sync(pcm, pulses)


def test_a_then_b(assets, media_tmp):
    path = media_tmp / "反向混拼.mp4"
    _export(_plan(assets, ("A", 0, 2000), ("B", 0, 1000)), path, 90, True)
    codes = _video(path, *([1920] * 60 + [1440] * 30))
    assert codes[:60] == [(1, n) for n in range(60)]
    assert codes[60] == (2, 0) and codes[-1] == (2, 24)
    pcm = _pcm(path)
    assert max(map(abs, pcm[2100 * 48:2900 * 48])) == 0
    _check_sync(pcm, [codes.index((1, 30))])


def test_all_with_audio_and_nonzero_origin(assets, media_tmp):
    path = media_tmp / "全有声.mp4"
    assert assets["sync"].info.first_pts != 0
    plan = _plan(assets, ("sync", 500, 1500), ("sync", 3500, 4500))
    _export(plan, path, 60, True)
    pixels = _decode(
        path, "-an", "-vf", "crop=4:4:960:600", "-pix_fmt", "gray",
        "-fps_mode", "passthrough", "-f", "rawvideo",
    )[::16]
    flashes = [i for i, p in enumerate(pixels) if p > 230 and pixels[i - 1] <= 230]
    assert flashes == [15, 45]
    _check_sync(_pcm(path), flashes)


def test_no_audio_overlapping_segments_kept(assets, media_tmp):
    path = media_tmp / "全无轨且重叠.mp4"
    _export(_plan(assets, ("B", 1000, 3000), ("B", 2000, 4000)), path, 120, False)
    codes = _video(path, *([1440] * 120))
    assert [codes[i] for i in (0, 59, 60, -1)] == [(2, 25), (2, 74), (2, 50), (2, 99)]


def test_cumulative_rounding(assets, media_tmp):
    # 各段独立四舍五入会输出 32 帧，累计只应输出 28 帧。
    path = media_tmp / "非整帧.mp4"
    plan = _plan(assets, *(("A", n * 1000, n * 1000 + 117) for n in range(8)))
    _export(plan, path, 28, True)
    codes = _video(path, *([1920] * 28))
    assert [n // 30 for _, n in codes] == [
        i for i, count in enumerate((4, 3, 4, 3, 4, 3, 4, 3)) for _ in range(count)
    ]
    assert abs(len(codes) * 1000 - 30 * plan.duration_ms) <= 1000


@pytest.mark.parametrize("start,end", [(0, 1), (1, 25)])
def test_empty_middle_segment_reports_item(assets, media_tmp, start, end):
    path = media_tmp / "旧成片.mp4"
    path.write_bytes(b"old")
    plan = _plan(assets, ("A", 0, 1000), ("B", start, end), ("A", 1000, 2000))
    with pytest.raises(MediaError, match="第 2 项"):
        FFmpegExporter().export(plan, ExportOptions(str(path), (), overwrite=True))
    assert path.read_bytes() == b"old" and list(media_tmp.iterdir()) == [path]


def test_missing_or_replaced_second_source(assets, media_tmp):
    missing = media_tmp / "上半场.mp4"
    output = media_tmp / "禁止少段.mp4"
    second = Asset(4, str(missing), assets["A"].info)
    plan = _plan({**assets, "A": second}, ("B", 0, 1000), ("A", 0, 1000))
    exporter = FFmpegExporter()
    for replaced in (False, True):
        if replaced:
            shutil.copyfile(assets["B"].path, missing)
        with pytest.raises(MediaError, match="第 2 项"):
            exporter.export(plan, ExportOptions(str(output), ()))
        assert list(media_tmp.iterdir()) == ([missing] if replaced else [])


def test_protect_all_sources_and_cancel(assets, media_tmp):
    path = media_tmp / "旧成片.mp4"
    path.write_bytes(b"old")
    plan = _plan(assets, ("B", 0, 8000), ("A", 149000, 166000))
    exporter = FFmpegExporter()
    for asset in assets.values():
        with pytest.raises(MediaError, match="禁止覆盖"):
            protected = (assets["sync"].path,)
            exporter.export(plan, ExportOptions(asset.path, protected, True))
    progress = []
    with pytest.raises(ExportCancelled):
        exporter.export(
            plan, ExportOptions(str(path), (), overwrite=True), progress.append,
            lambda: any(p > 0 for p in progress),
        )
    assert 0 < progress[-1] < 99
    assert path.read_bytes() == b"old" and list(media_tmp.iterdir()) == [path]
    for asset in assets.values():
        with Path(asset.path).open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
            assert digest == asset.info.sha256
