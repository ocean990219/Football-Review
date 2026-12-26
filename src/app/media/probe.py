"""在工作线程中探测本地素材。首帧和片尾都取自视频显示时间轴。"""

from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from app.core.models import MediaError, MediaProbeInfo
from app.core.timebase import end_pts_to_ms, ms_to_seconds


def media_tool(name: str) -> str:
    """离线包仅使用自带工具。工具缺失抛 MediaError，源码模式使用开发 PATH。"""
    if not getattr(sys, "frozen", False):
        return name
    directory = Path(sys.executable).parent
    for root in (directory, Path(getattr(sys, "_MEIPASS", directory))):
        executable = root / f"{name}.exe"
        if executable.is_file():
            return str(executable)
    raise MediaError(f"找不到 {name}.exe，请重新解压完整离线包")


def run_tool(args: list[str], operation: str) -> bytes:
    """运行短时只读媒体命令，超时、缺工具或解码报错均抛出 MediaError。"""
    try:
        result = subprocess.run(
            [media_tool(args[0]), *args[1:]], stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MediaError(
            f"{operation}失败，检查 {args[0]} 和文件是否可用后重试。{exc}"
        ) from exc
    # ffprobe 在遇到局部损坏时仍可能返回 0。调用方统一指定 -v error。
    if result.returncode or result.stderr.strip():
        reason = result.stderr.decode("utf-8", "replace").strip()[-1200:]
        raise MediaError(
            f"{operation}失败，请检查素材与解码器。"
            f"{args[0]} 退出码 {result.returncode}。{reason}"
        )
    return result.stdout


def ffprobe_json(path: str | Path, *options: str) -> dict:
    """以独立参数传递本地路径和选项，工具或 JSON 异常抛出 MediaError。"""
    output = run_tool(
        ["ffprobe", "-v", "error", *options, "-of", "json",
         str(Path(path).absolute())],
        f"探测 {path}",
    )
    try:
        return json.loads(output)
    except ValueError as exc:
        raise MediaError(f"探测 {path} 返回无效数据，请检查 ffprobe。") from exc


def read_frames(path: str | Path, interval: str) -> list[dict]:
    """按绝对时间区间读取首条非封面视频的显示帧，缺失 PTS 抛出 MediaError。"""
    # Windows ffprobe 9.0.2 的无终点区间偶发返回空数组且退出码为 0。
    # 显式给出 64 位微秒时间轴可表达的最大整秒，让解码自然到达 EOF。
    if interval.endswith("%"):
        interval += str((2**63 - 1) // 1_000_000)
    frames = ffprobe_json(
        path, "-select_streams", "V:0", "-read_intervals", interval,
        "-show_entries", "frame=pts,duration,pkt_duration",
    ).get("frames", [])
    if any(type(frame.get("pts")) is not int for frame in frames):
        raise MediaError(f"{path} 缺少显示时间戳，请更换可定位的视频。")
    return frames


def _video_span(
    path: Path, video: dict, container: dict, base: Fraction
) -> tuple[int, int]:
    head = read_frames(path, "%+#32")
    if not head:
        raise ValueError("无法解码视频首帧")
    first = head[0]["pts"]
    # 流/容器时长仅用于快速接近片尾。容器可能有更长的音轨。
    stream_end = video.get("start_pts", first) + video.get("duration_ts", 0)
    if video.get("duration_ts", 0) > 0:
        hint = stream_end * base
    else:
        hint = first * base + Fraction(container.get("duration", "0"))
    first_ms = first * 1000 * base.numerator // base.denominator
    seek_ms = max(first_ms, int(hint * 1000) - 1000)
    tail = read_frames(path, f"{ms_to_seconds(seek_ms)}%")
    if not tail:
        raise ValueError("无法定位或解码视频末帧")
    last = tail[-1]
    ticks = last.get("duration") or last.get("pkt_duration")
    if ticks and ticks > 0:
        end = last["pts"] + ticks
    elif video.get("duration_ts") and stream_end > last["pts"]:
        end = stream_end
    else:
        raise ValueError("无法确定视频末帧结束时刻")
    if last["pts"] < first:
        raise ValueError("视频时间戳倒退")
    return first, end_pts_to_ms(end, first, base.numerator, base.denominator)


def probe(path: str | Path) -> MediaProbeInfo:
    """读取首条视频的时基、平均帧率、音轨与整文件身份，失败抛出 MediaError。"""
    source = Path(path)
    try:
        source = source.resolve(strict=True)
        before = source.stat()
        if not source.is_file() or not before.st_size:
            raise ValueError("需要非空本地文件")
        data = ffprobe_json(
            source, "-show_entries",
            "stream=codec_type,width,height,time_base,start_pts,duration_ts,"
            "avg_frame_rate,r_frame_rate,sample_aspect_ratio:"
            "stream_side_data=rotation:stream_tags=rotate:"
            "stream_disposition=attached_pic,timed_thumbnails:"
            "format=duration",
        )
        streams = data["streams"]
        video = next((
            entry for entry in streams if entry["codec_type"] == "video"
            and not any(entry.get("disposition", {}).values())
        ), None)
        if not video or min(video["width"], video["height"]) <= 0:
            raise ValueError("没有有效视频流")
        base = Fraction(video["time_base"])
        rate = video.get("avg_frame_rate", "0/0")
        fps = Fraction(video["r_frame_rate"] if rate == "0/0" else rate)
        if min(base, fps) <= 0:
            raise ValueError("视频时基或帧率无效")
        first, duration_ms = _video_span(
            source, video, data.get("format", {}), base
        )
        with source.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        after = source.stat()
        if (
            not os.path.samestat(before, after)
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
        ):
            raise ValueError("文件在探测期间发生变化")
        ratio = video.get("sample_aspect_ratio", "1:1")
        sar = Fraction(ratio.replace(":", "/")) if ratio not in ("N/A", "0:1", "0:0") else Fraction(1)
        rotation = next((item["rotation"] for item in video.get("side_data_list", ())
                         if "rotation" in item), video.get("tags", {}).get("rotate", 0))
        if int(rotation) % 90:
            raise ValueError("当前仅支持直角旋转的视频")
        return MediaProbeInfo(
            sar_num=sar.numerator, sar_den=sar.denominator, rotation=int(rotation) % 360,
            duration_ms=duration_ms,
            width=video["width"], height=video["height"],
            fps_num=fps.numerator, fps_den=fps.denominator,
            time_base_num=base.numerator, time_base_den=base.denominator,
            first_pts=first,
            has_audio=any(s["codec_type"] == "audio" for s in streams),
            size_bytes=before.st_size, sha256=digest,
        )
    except (OSError, KeyError, ValueError, ZeroDivisionError) as exc:
        raise MediaError(f"探测 {source} 失败，请检查文件或更换素材。{exc}") from exc


class FFmpegProber:
    """MediaProber 适配器，供播放器与导入任务注入。"""

    probe = staticmethod(probe)
