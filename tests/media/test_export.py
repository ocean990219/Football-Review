"""Independent bitstream, image and PCM checks against generated sources."""

import hashlib
import json
import struct
import subprocess
from array import array
from pathlib import Path

import pytest

from app.core.models import (
    Asset,
    ClipSegment,
    ExportCancelled,
    ExportOptions,
    MediaError,
    ReviewPlan,
)
from app.media.export import FFmpegExporter
from app.media.probe import probe

pytestmark = pytest.mark.media


def _plan(path: Path, start_ms: int, end_ms: int) -> ReviewPlan:
    asset = Asset(1, str(path), probe(path))
    return ReviewPlan((ClipSegment(1, asset, start_ms, end_ms),))


def _digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _streams(path: Path) -> list[dict]:
    return json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-count_frames", "-show_streams",
        "-of", "json", str(path),
    ]))["streams"]


def _atoms(path: Path) -> list[bytes]:
    """Follow atom lengths. A matching byte sequence inside a payload is irrelevant."""
    size = path.stat().st_size
    names = []
    with path.open("rb") as stream:
        while (start := stream.tell()) < size:
            length, name = struct.unpack(">I4s", stream.read(8))
            if length == 1:
                length, = struct.unpack(">Q", stream.read(8))
            elif length == 0:
                length = size - start
            assert stream.tell() <= start + length <= size
            names.append(name)
            stream.seek(start + length)
    return names


def _decode(path: Path, *args: str) -> bytes:
    return subprocess.check_output([
        "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-copyts",
        "-i", str(path), *args, "pipe:1",
    ])


def _edges(path: Path, count: int, source: int, width: int) -> list[int]:
    # Two rows from the barcode region. Account for the black bars in B.
    data = _decode(
        path, "-vf", f"select='eq(n,0)+eq(n,{count - 1})',crop=1920:2:0:134",
        "-an", "-fps_mode", "passthrough", "-pix_fmt", "gray", "-f", "rawvideo",
    )
    assert len(data) == 2 * 2 * 1920
    frames = []
    for base in (0, 3840):
        left = base + (1920 - width) // 2
        if width < 1920:
            assert data[base + 100] < 16 and data[base + 1820] < 16
        bits = [data[left + (2 * i + 1) * width // 40] > 128 for i in range(20)]
        code = sum(bit << index for index, bit in enumerate(bits))
        assert code & 15 == source
        frames.append(code >> 4)
    return frames


def test_goal_cut(samples, media_tmp):
    source = samples["A"]
    before = _digest(source)
    output = media_tmp / "进球 第 6 段.mp4"
    progress = []
    result = FFmpegExporter().export(
        _plan(source, 149_000, 166_000),
        ExportOptions(str(output), (str(source),)),
        progress.append,
    )
    assert result.frame_count == 510 and result.duration_ms == 17_000
    assert progress == sorted(progress) and progress[-1] == 100
    assert any(0 < p < 99 for p in progress)
    streams = _streams(output)
    assert len(streams) == 2
    video, audio = streams
    count = int(video["nb_read_frames"])
    assert count == 510
    assert video["codec_name"] == "h264" and video["pix_fmt"] == "yuv420p"
    assert (video["width"], video["height"]) == (1920, 1080)
    assert video["avg_frame_rate"] == video["r_frame_rate"] == "30/1"
    assert video["sample_aspect_ratio"] == "1:1"
    assert audio["codec_name"] == "aac" and audio["sample_rate"] == "48000"
    assert audio["channels"] == 2 and audio["channel_layout"] == "stereo"
    atoms = _atoms(output)
    assert atoms.index(b"moov") < atoms.index(b"mdat")
    first, last = _edges(output, count, 1, 1920)
    errors = (abs(first - 4470), abs(last - 4979))
    print(f"A frames={count} first={first} last={last} errors={errors} {atoms=}")
    assert max(errors) <= 1
    assert _digest(source) == before


def test_no_audio_letterbox(samples, media_tmp):
    source = samples["B"]
    before = _digest(source)
    output = media_tmp / "无声.mp4"
    output.write_bytes(b"old")
    FFmpegExporter().export(
        _plan(source, 1000, 2000), ExportOptions(str(output), (), overwrite=True),
    )
    video, = _streams(output)
    assert video["codec_type"] == "video"
    assert int(video["nb_read_frames"]) == 30
    frames = _edges(output, 30, 2, 1440)
    print(f"B audio_streams=0 first/last={frames}")
    assert frames == [25, 49]
    assert _digest(source) == before


def _onsets(values, threshold: int, gap: int) -> list[int]:
    events = []
    previous = -gap - 1
    for index, value in enumerate(values):
        if abs(value) > threshold:
            if index - previous > gap:
                events.append(index)
            previous = index
    return events


def test_sync_at_head_middle_tail(samples, media_tmp):
    source = samples["sync"]
    before = _digest(source)
    output = media_tmp / "音画同步.mp4"
    plan = _plan(source, 500, 7500)
    assert plan.segments[0].asset.info.first_pts != 0
    FFmpegExporter().export(plan, ExportOptions(str(output), ()))
    video, audio = _streams(output)
    assert video["start_pts"] == audio["start_pts"] == 0
    assert video["avg_frame_rate"] == "30/1" and audio["sample_rate"] == "48000"
    pixels = _decode(
        output, "-an", "-vf", "crop=4:4:960:600", "-pix_fmt", "gray",
        "-fps_mode", "passthrough", "-f", "rawvideo",
    )
    pcm = _decode(output, "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le")
    flashes = _onsets(pixels[::16], 230, 3)
    beeps = _onsets(array("h", pcm), 1000, 4800)
    assert flashes == [15, 105, 195] and len(beeps) == 3
    deltas = [abs(1600 * frame - sample) for frame, sample in zip(flashes, beeps)]
    errors_us = [(d * 1000 + 24) // 48 for d in deltas]
    print(f"sync flash_frames={flashes} beep_samples={beeps} errors_us={errors_us}")
    assert max(deltas) <= 50 * 48
    assert _digest(source) == before


def test_protected_paths_and_confirmation(samples, media_tmp):
    source = samples["A"]
    before = _digest(source)
    plan = _plan(source, 0, 1000)
    other = media_tmp / "未选入.mp4"
    other.write_bytes(b"protected")
    alias = media_tmp / "hardlink.mp4"
    alias.hardlink_to(other)
    exporter = FFmpegExporter()
    for target in (source, alias, other):
        with pytest.raises(MediaError):
            exporter.export(plan, ExportOptions(str(target), (str(other),), True))
    with pytest.raises(MediaError):
        exporter.export(plan, ExportOptions(str(other), ()))
    assert _digest(source) == before and other.read_bytes() == b"protected"
    assert set(media_tmp.iterdir()) == {alias, other}


def test_cancel_during_encode(samples, media_tmp):
    source = samples["A"]
    before = _digest(source)
    output = media_tmp / "保留旧成片.mp4"
    output.write_bytes(b"previous")
    progress = []
    with pytest.raises(ExportCancelled):
        FFmpegExporter().export(
            _plan(source, 149_000, 166_000),
            ExportOptions(str(output), (), overwrite=True),
            progress.append,
            lambda: any(p > 0 for p in progress),
        )
    assert 0 < max(progress) < 99 and _digest(source) == before
    assert output.read_bytes() == b"previous"
    assert list(media_tmp.iterdir()) == [output]


@pytest.mark.parametrize("existing", [False, True])
def test_target_changed_during_export(samples, media_tmp, existing):
    output = media_tmp / "并发写入.mp4"
    if existing:
        output.write_bytes(b"previous")

    def write_other_file(percent: int) -> None:
        if percent:
            output.write_bytes(b"another application")

    with pytest.raises(MediaError, match="目标"):
        FFmpegExporter().export(
            _plan(samples["B"], 0, 1000),
            ExportOptions(str(output), (), overwrite=existing),
            write_other_file,
        )
    assert output.read_bytes() == b"another application"
    assert list(media_tmp.iterdir()) == [output]


@pytest.mark.parametrize("start_ms,end_ms", [(0, 1), (1, 25)])
def test_empty_selection_cannot_publish(samples, media_tmp, start_ms, end_ms):
    # B has pictures at 0 and 40 ms. [1,25) gets a slot but contains no PTS.
    output = media_tmp / "已存在.mp4"
    output.write_bytes(b"previous")
    with pytest.raises(MediaError):
        FFmpegExporter().export(
            _plan(samples["B"], start_ms, end_ms),
            ExportOptions(str(output), (), overwrite=True),
        )
    assert output.read_bytes() == b"previous"
    assert list(media_tmp.iterdir()) == [output]
