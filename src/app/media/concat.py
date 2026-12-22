"""把有序快照转换成一次重编码的 FFmpeg 输入与滤镜图。"""

from pathlib import Path

from app.core.models import ClipSegment, MediaError, ReviewPlan
from app.core.timebase import allocate_frames, ms_to_seconds
from .probe import media_tool, read_frames


def output_counts(plan: ReviewPlan) -> tuple[int, ...]:
    """累计舍入，空计划或有任一零帧项时抛出 MediaError。"""
    if not plan.segments:
        raise MediaError("请先选择要导出的片段")
    counts = allocate_frames(tuple(c.duration_ms for c in plan.segments))
    for number, count in enumerate(counts, 1):
        if not count:
            raise MediaError(f"第 {number} 项不足一个输出帧，请延长片段")
    return counts


def has_audio(plan: ReviewPlan) -> bool:
    """任一原片有音轨就为所有段提供音频输入。"""
    return any(c.asset.info.has_audio for c in plan.segments)


def _tick(clip: ClipSegment, ms: int) -> int:
    # 两端均取首个 >= 边界的 tick，trim 的 end_pts 排他。
    info = clip.asset.info
    return info.first_pts - (-ms * info.time_base_den // (1000 * info.time_base_num))


def _origin_ms(clip: ClipSegment) -> int:
    info = clip.asset.info
    return info.first_pts * info.time_base_num * 1000 // info.time_base_den


def check_picture(clip: ClipSegment) -> None:
    """确认段内有可解码画面，否则抛出 MediaError，防止 concat 跳过空输入。"""
    if clip.start_ms == 0:
        return  # 预检 probe 已在 0 处解出首帧。
    start, end = _tick(clip, clip.start_ms), _tick(clip, clip.end_ms)
    origin = _origin_ms(clip)
    seek = ms_to_seconds(origin + clip.start_ms)
    # 对稀疏 VFR 扩大窗口。尾端多读一秒，避免 B 帧重排导致误判。
    window_ms = 1000
    while True:
        stop_ms = min(clip.start_ms + window_ms, clip.end_ms)
        stop = ms_to_seconds(origin + stop_ms + 1000)
        frames = read_frames(clip.asset.path, f"{seek}%{stop}")
        if any(start <= frame["pts"] < end for frame in frames):
            return
        if stop_ms == clip.end_ms:
            raise MediaError("区间内没有可用画面，请调整入出点")
        window_ms *= 2


def _video(i: int, clip: ClipSegment, count: int) -> str:
    info = clip.asset.info
    start, end = _tick(clip, clip.start_ms), _tick(clip, clip.end_ms)
    # 在原时基上精裁，帧率转换和余帧分配只复用段内画面。
    return (
        f"[{i}:V:0]settb={info.time_base_num}/{info.time_base_den},"
        f"trim=start_pts={start}:end_pts={end},"
        f"setpts=PTS-({start}),fps=30:start_time=0:eof_action=pass,"
        f"tpad=stop_mode=clone:stop={count},trim=end_frame={count},"
        "scale=1920:1080:force_original_aspect_ratio=decrease:"
        "force_divisible_by=2:reset_sar=1,pad=1920:1080:(ow-iw)/2:(oh-ih)/2:black,"
        f"format=yuv420p[v{i}]"
    )


def _audio(i: int, clip: ClipSegment) -> str:
    info = clip.asset.info
    samples = clip.duration_ms * 48
    if info.has_audio:
        # 以视频入点为共同原点，保留首轨延迟，按精确样本数补足首尾。
        first = -(-info.first_pts * info.time_base_num * 48000 // info.time_base_den)
        start = first + clip.start_ms * 48
        source = (
            f"[{i}:a:0]aresample=48000,atrim=start_pts={start}:"
            f"end_pts={start + samples},asetpts=PTS-({start}),"
            f"aresample=48000:async=1:first_pts=0,apad=whole_len={samples}"
        )
    else:
        source = "anullsrc=r=48000:cl=stereo"
    return (
        f"{source},atrim=end_sample={samples},asetpts=N/SR/TB,"
        f"aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]"
    )


def build_command(
    plan: ReviewPlan, counts: tuple[int, ...], output: Path,
) -> tuple[list[str], str]:
    """返回参数列表和经标准输入传入的滤镜图，帧数项数不匹配抛 ValueError。"""
    args = [
        media_tool("ffmpeg"), "-nostdin", "-hide_banner", "-v", "error", "-xerror",
        "-abort_on", "empty_output_stream", "-progress", "pipe:1",
        "-nostats", "-stats_period", "0.1", "-copyts",
    ]
    filters = []
    sound = has_audio(plan)
    for i, (clip, count) in enumerate(zip(plan.segments, counts, strict=True)):
        # 仅用于粗定位。禁用隐式精剪，避免非零首帧 PTS 被重复偏移。
        seek_ms = _origin_ms(clip) + clip.start_ms - 1000
        if seek_ms > 0:
            args += ["-noaccurate_seek", "-seek_timestamp", "1",
                     "-ss", ms_to_seconds(seek_ms)]
        args += ["-threads:v", "2", "-i", str(Path(clip.asset.path).resolve())]
        filters.append(_video(i, clip, count))
        if sound:
            filters.append(_audio(i, clip))

    # 分路拼接，避免较长的流迫使每项重复补齐。最后按帧号和样本号重建时间轴。
    n = len(counts)
    video = "".join(f"[v{i}]" for i in range(n))
    filters.append(f"{video}concat=n={n}:v=1:a=0,settb=1/30,setpts=N[v]")
    # 从管道读滤镜图，避免 Windows 命令行长度随滤镜个数迅速增长。
    args += [
        "-/filter_complex", "pipe:0", "-map", "[v]",
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-maxrate:v", "12M", "-bufsize:v", "24M",
    ]
    if sound:
        audio = "".join(f"[a{i}]" for i in range(n))
        filters.append(f"{audio}concat=n={n}:v=0:a=1,asetpts=N/SR/TB[a]")
        args += ["-map", "[a]", "-c:a", "aac", "-ar", "48000",
                 "-ac", "2", "-b:a", "192k"]
    else:
        args += ["-an"]
    return args + ["-movflags", "+faststart", "-y", str(output)], ";".join(filters)
