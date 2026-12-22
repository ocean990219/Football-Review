"""只做整数运算。非整数、非法时基与负的相对时间均抛出 ValueError。"""

from decimal import Decimal, InvalidOperation


def _integers(*values: int) -> None:
    if any(type(value) is not int for value in values):
        raise ValueError("时间与时基必须使用整数")


def _relative(pts: int, first_pts: int, num: int, den: int) -> int:
    _integers(pts, first_pts, num, den)
    if num <= 0 or den <= 0 or pts < first_pts:
        raise ValueError("时基须为正，时间戳不得早于首帧")
    return (pts - first_pts) * num * 1000


def pts_to_ms(pts: int, first_pts: int, num: int, den: int) -> int:
    """相对首帧的显示位置，向下取整。"""
    return _relative(pts, first_pts, num, den) // den


def end_pts_to_ms(pts: int, first_pts: int, num: int, den: int) -> int:
    """以最后一帧的排他结束 PTS 计算片尾，向上取整。"""
    return -(-_relative(pts, first_pts, num, den) // den)


def compare_pts_ms(
    pts: int, first_pts: int, num: int, den: int, target_ms: int,
) -> int:
    """原始有理数位置与毫秒界限比较，返回 -1、0 或 1。"""
    _integers(target_ms)
    delta = _relative(pts, first_pts, num, den) - target_ms * den
    return (delta > 0) - (delta < 0)


def validate_interval(start_ms: int, end_ms: int, duration_ms: int) -> None:
    """拒绝空、反向、非整数或越界的左闭右开区间。"""
    _integers(start_ms, end_ms, duration_ms)
    if not 0 <= start_ms < end_ms <= duration_ms:
        raise ValueError(f"无效片段 [{start_ms}, {end_ms})，时长 {duration_ms} ms")


def frame_count(duration_ms: int) -> int:
    """30 fps 累计输出帧数，半帧进位。"""
    _integers(duration_ms)
    if duration_ms < 0:
        raise ValueError("时长不得为负")
    return (duration_ms * 30 + 500) // 1000


def allocate_frames(durations_ms: tuple[int, ...]) -> tuple[int, ...]:
    """累计取整后作差。保留零帧项供导出器报告。"""
    elapsed_ms = previous = 0
    counts = []
    for duration_ms in durations_ms:
        validate_interval(0, duration_ms, duration_ms)
        elapsed_ms += duration_ms
        total = frame_count(elapsed_ms)
        counts.append(total - previous)
        previous = total
    return tuple(counts)


def ms_to_seconds(ms: int) -> str:
    """为外部命令生成三位小数秒，允许绝对时间轴为负。"""
    _integers(ms)
    seconds, remainder = divmod(abs(ms), 1000)
    return f"{'-' if ms < 0 else ''}{seconds}.{remainder:03d}"


def seconds_to_ms(seconds: str) -> int:
    """将播放器的非负十进制秒文本向下取整，拒绝浮点输入。"""
    if not isinstance(seconds, str):
        raise ValueError("需要十进制秒文本")
    try:
        value = Decimal(seconds)
    except InvalidOperation as exc:
        raise ValueError("秒数格式无效") from exc
    if not value.is_finite() or value < 0:
        raise ValueError("需要非负有限秒数")
    numerator, denominator = value.as_integer_ratio()
    return numerator * 1000 // denominator


def format_time(ms: int) -> str:
    """格式化 HH:MM:SS.mmm，小时数不回绕。"""
    _integers(ms)
    if ms < 0:
        raise ValueError("显示位置不得为负")
    minutes, remainder = divmod(ms, 60000)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{ms_to_seconds(remainder):0>6}"
