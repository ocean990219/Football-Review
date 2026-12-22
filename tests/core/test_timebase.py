"""只验证领域约定，不加载任何媒体后端。"""

import subprocess
import sys

import pytest

from app.core.models import Asset, ClipSegment, MediaProbeInfo, ReviewPlan
from app.core.timebase import (
    allocate_frames,
    compare_pts_ms,
    end_pts_to_ms,
    format_time,
    frame_count,
    ms_to_seconds,
    pts_to_ms,
    seconds_to_ms,
    validate_interval,
)


def test_imports_are_independent_of_native_layers():
    # 使用新解释器，避免 pytest 插件和其他测试预先导入的模块干扰。
    subprocess.run(
        [sys.executable, "-S", "-c", """
import sys
sys.path.insert(0, 'src')
from app.core import models, ports, timebase
for name in ('PySide6', 'mpv', 'sqlite3', 'subprocess', 'app.media'):
    assert name not in sys.modules, name
"""],
        check=True,
    )


@pytest.mark.parametrize("first", [-90_000, 0, 180_000, 2**60])
def test_exact_relative_clock(first):
    # 30000/1001 fps，片尾要进位，画面位置则向下取整。
    for index in (0, 1, 2, 3, 161_838, 10**9):
        stamp = first + index * 3003
        args = stamp, first, 1, 90_000
        expected, remainder = divmod(index * 1001, 30)
        start, end = pts_to_ms(*args), end_pts_to_ms(*args)
        assert type(start) is type(end) is int
        assert (start, end) == (expected, expected + bool(remainder))
        assert compare_pts_ms(*args, start) == int(bool(remainder))
        assert compare_pts_ms(*args, start + 1) == -1
    assert pts_to_ms(first + 162_000, first, 1, 30) == 5_400_000
    assert pts_to_ms(first + 3, first, 1001, 30000) == 100


@pytest.mark.parametrize("args", [
    (-1, 0, 1, 30), (3, 0, 0, 30), (1, 0, 1, -1),
    (1, 0, 1, 0), (1.5, 0, 1, 30), (False, 0, 1, 30),
])
def test_invalid_clock(args):
    for convert in (pts_to_ms, end_pts_to_ms):
        with pytest.raises(ValueError):
            convert(*args)


@pytest.mark.parametrize("start,end", [
    (-1, 1), (30, 30), (2, 1), (0, 5_400_001), (False, 1), (0, 1.0),
])
def test_reject_invalid_interval(start, end):
    with pytest.raises(ValueError):
        validate_interval(start, end, 5_400_000)


def test_half_open_and_plan():
    info = MediaProbeInfo(5_400_000, 320, 180, 30, 1, 1, 30, 120,
                          True, 1024, "a" * 64)
    asset = Asset(1, "比赛 A.mp4", info)
    head = ClipSegment(1, asset, 0, 10000)
    tail = ClipSegment(2, asset, 5_386_000, 5_400_000)
    plan = ReviewPlan((tail, head))
    assert plan.segments[0] is tail
    assert plan.duration_ms == 24000
    with pytest.raises(ValueError):
        ClipSegment(3, asset, 5_400_000, 5_400_001)


def test_round_once_over_whole_plan():
    assert frame_count(17_000) == 510
    assert frame_count(5_400_000) == 162_000
    assert frame_count(50) == 2
    assert allocate_frames((17, 17, 17)) == (1, 0, 1)
    assert sum(allocate_frames((41,) * 1000)) == 1230


@pytest.mark.parametrize("ms,seconds", [
    (0, "0.000"), (1, "0.001"), (33, "0.033"), (999, "0.999"),
    (161_000, "161.000"), (5_399_999, "5399.999"),
    (10**24 + 123, "1000000000000000000000.123"),
])
def test_decimal_interface(ms, seconds):
    assert ms_to_seconds(ms) == seconds
    assert seconds_to_ms(seconds) == ms
    assert type(seconds_to_ms(seconds)) is int
    assert seconds_to_ms("0.033999999999999999") == 33
    assert seconds_to_ms("1e-3") == 1
    assert format_time(5_399_999) == "01:29:59.999"


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-0.001", "", 0.1])
def test_reject_non_timestamp(bad):
    with pytest.raises(ValueError):
        seconds_to_ms(bad)
