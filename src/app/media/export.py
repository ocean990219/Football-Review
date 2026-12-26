"""单段与整集导出。调用方应在工作线程运行，并传入所有受保护路径的快照。"""

from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from queue import Empty, SimpleQueue
import subprocess
from uuid import uuid4

from app.core.models import (
    Asset,
    ExportCancelled,
    ExportOptions,
    ExportResult,
    MediaError,
    ReviewPlan,
)
from app.media.concat import (
    Renderer, build_command, check_picture, has_audio, normalize_command,
    output_counts, prepare_segments,
)
from app.media.probe import ffprobe_json, probe, run_tool
from app.media.publish import Publication, identity, inspect_target
from app.rendering import GROUND_SHAPES


def _preflight(
    plan: ReviewPlan, cancelled: Callable[[], bool],
) -> dict[Asset, tuple[int, ...]]:
    encoders = run_tool(
        ["ffmpeg", "-nostdin", "-v", "error", "-encoders"], "检查编码器",
    ).splitlines()
    available = {line.split()[1] for line in encoders if len(line.split()) > 1}
    needed = {b"libx264", b"aac"} if has_audio(plan) else {b"libx264"}
    if any(clip.freeze_frames for clip in plan.segments):
        needed.update((b"ffv1", b"png"))
        if has_audio(plan):
            needed.add(b"pcm_f32le")
    elif any(a.shape_type in GROUND_SHAPES for c in plan.segments for a in c.annotations):
        needed.add(b"png")
    if not needed <= available:
        missing = ", ".join(codec.decode() for codec in sorted(needed - available))
        raise MediaError(f"FFmpeg 缺少编码器 {missing}，请检查安装版本")
    identities = {}
    for number, clip in enumerate(plan.segments, 1):
        _check_cancelled(cancelled)
        asset = clip.asset
        try:
            if asset not in identities:
                identities[asset] = identity(Path(asset.path))
                if probe(asset.path) != asset.info:
                    raise MediaError("素材已变化，请核对原片并重新关联")
            check_picture(clip)
        except (OSError, MediaError) as exc:
            raise MediaError(
                f"预检第 {number} 项失败，请检查原片 {asset.path}。{exc}"
            ) from exc
    return identities


def _check_cancelled(cancelled: Callable[[], bool]) -> None:
    if cancelled():
        raise ExportCancelled("已取消导出")


def _encode(
    args: list[str],
    graph: str,
    duration_ms: int,
    progress: Callable[[int], None],
    cancelled: Callable[[], bool],
) -> None:
    # 两条管道分别持续读取，编码器暂时不发进度时仍可取消。
    updates: SimpleQueue[int] = SimpleQueue()
    with subprocess.Popen(
        args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process, ThreadPoolExecutor(max_workers=2) as readers:
        assert process.stdin and process.stdout and process.stderr

        def read_progress() -> None:
            for line in process.stdout:
                key, _, value = line.strip().partition("=")
                if key == "out_time_us" and value.isdecimal():
                    updates.put(int(value) // 1000)

        output = readers.submit(read_progress)
        errors = readers.submit(deque, process.stderr, 10)
        previous = 0
        try:
            with process.stdin:
                process.stdin.write(graph)
            while True:
                _check_cancelled(cancelled)
                try:
                    elapsed_ms = updates.get(timeout=0.1)
                except Empty:
                    if output.done() and updates.empty() and process.poll() is not None:
                        break
                    continue
                percent = min(98, elapsed_ms * 100 // duration_ms)
                if percent > previous:
                    progress(percent)
                    previous = percent
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        output.result()
        details = "".join(errors.result()).strip()
        if process.returncode or details:
            raise MediaError(
                f"编码失败 ({process.returncode})，请检查素材、"
                f"区间内是否有画面及磁盘空间后重试。{details}"
            )


def _verify(path: Path, count: int, plan: ReviewPlan) -> None:
    if not path.stat().st_size:
        raise MediaError("验片失败，成片为空，请检查编码器后重试")
    streams = ffprobe_json(path, "-count_frames", "-show_streams")["streams"]
    video, *rest = streams
    n, d = map(int, video["time_base"].split("/"))
    if not (
        video["codec_name"] == "h264" and video["pix_fmt"] == "yuv420p"
        and (video["width"], video["height"]) == (1920, 1080)
        and video["avg_frame_rate"] == "30/1" and int(video["nb_frames"]) == count
        and int(video["nb_read_frames"]) == count
        and int(video["duration_ts"]) * n * 30 == count * d
    ):
        raise MediaError("验片失败，画面规格或时长异常，请检查片段区间后重试")
    if len(rest) != int(has_audio(plan)):
        raise MediaError("验片失败，音轨数不符，请检查原声后重试")
    if rest:
        audio = rest[0]
        n, d = map(int, audio["time_base"].split("/"))
        if not (
            audio["codec_name"] == "aac" and audio["sample_rate"] == "48000"
            and audio["channels"] == 2
            and abs(int(audio["duration_ts"]) * n * 30000 - count * 1000 * d)
            <= 22 * 30 * d  # AAC 尾包最多多出一个 1024 样本帧。
        ):
            raise MediaError("验片失败，音频规格或时长异常，请检查原声后重试")


class FFmpegExporter:
    """同步执行计划导出，进度 0 至 100，发布成功才报告 100。"""

    def __init__(self, renderer: Renderer | None = None) -> None:
        if renderer is None:
            from app.rendering import renderer
        self._renderer = renderer

    def inspect_target(self, options: ExportOptions) -> tuple[int, ...] | None:
        """拒绝受保护或非法目标，抛出 MediaError。已有普通文件返回待确认身份。"""
        return inspect_target(options)

    def export(
        self,
        plan: ReviewPlan,
        options: ExportOptions,
        progress: Callable[[int], None] = lambda value: None,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> ExportResult:
        """取消抛 ExportCancelled，预检、编码、验片、发布失败抛 MediaError。"""
        counts = output_counts(plan)
        _check_cancelled(cancelled)
        progress(0)
        protected = options.protected_paths + tuple(c.asset.path for c in plan.segments)
        try:
            publication = Publication.prepare(
                replace(options, protected_paths=protected), plan.duration_ms,
            )
            identities = _preflight(plan, cancelled)
            _check_cancelled(cancelled)
            with publication.encoding(cancelled) as path:
                # 继承目标目录 ACL。Windows 受限进程不能读回 0700 临时目录。
                work = path.parent / f".football-{uuid4().hex}"
                work.mkdir()
                try:
                    segments = prepare_segments(plan, work)
                    total = sum(c.source_duration_ms for c, item in
                                zip(plan.segments, segments) if item.captures)
                    done = 0
                    for clip, item in zip(plan.segments, segments):
                        if item.captures:
                            _check_cancelled(cancelled)
                            args, graph = normalize_command(clip, item, has_audio(plan))
                            duration = clip.source_duration_ms

                            def advance(value: int) -> None:
                                progress((done * 100 + duration * value) // (3 * total))

                            _encode(args, graph, duration, advance, cancelled)
                            done += duration
                    _check_cancelled(cancelled)
                    args, graph = build_command(plan, segments, path, work, self._renderer)
                    report = (lambda n: progress(33 + n * 2 // 3)) if total else progress
                    _encode(args, graph, plan.duration_ms, report, cancelled)
                finally:
                    for temp in work.iterdir():
                        temp.unlink()
                    work.rmdir()
                progress(99)
                _check_cancelled(cancelled)
                encoded = identity(path)
                try:
                    _verify(path, sum(counts), plan)
                except (ValueError, KeyError, TypeError, IndexError, MediaError) as exc:
                    raise MediaError(f"验片失败，请检查编码器与成片规格。{exc}") from exc
                if identity(path) != encoded:
                    raise MediaError("验片期间临时文件已变化，请重试")
                for asset, original in identities.items():
                    if identity(Path(asset.path)) != original:
                        raise MediaError(f"导出期间原片已变化，请核对 {asset.path} 后重试")
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
            raise MediaError(
                f"导出失败，请检查工具、媒体及路径权限后重试。{exc}"
            ) from exc
        progress(100)
        return ExportResult(str(publication.target), sum(counts), plan.duration_ms)
