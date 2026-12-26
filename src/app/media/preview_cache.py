"""精确预览的单线程派生缓存。只有工作线程访问目录和缓存索引。"""

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Event
from time import sleep
from uuid import uuid4

from app.core.models import Asset, ExportCancelled, MediaError, ReviewPlan
from .concat import (
    Renderer, build_command, has_audio, normalize_command, output_counts, prepare_segments,
)
from .export import _encode
from .probe import probe
from .publish import Identity, identity


RENDER_VERSION = 2


def fingerprint(plan: ReviewPlan, version: int) -> str:
    """对单段计划的生效快照作稳定序列化。空计划或多段计划抛 ValueError。"""
    clip, = plan.segments
    data = (
        version, RENDER_VERSION, clip.asset.info.sha256, clip.clip_id, clip.start_ms, clip.end_ms,
        [asdict(f) for f in clip.freeze_frames], [asdict(a) for a in clip.annotations],
    )
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class _Entry:
    key: str
    asset: Asset
    source: Identity
    movie: Identity

    def matches(self, key: str, source: Identity) -> bool:
        if key != self.key or source != self.source:
            return False
        try:
            return identity(Path(self.asset.path)) == self.movie
        except FileNotFoundError:
            return False


def _check(stop: Event) -> None:
    if stop.is_set():
        raise ExportCancelled("已取消精确预览")


class PreviewCache:
    """调用方串行发起请求。新请求替代旧请求，每个片段保留最近一次成功结果。"""

    def __init__(self, renderer: Renderer) -> None:
        self._renderer = renderer
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="preview")
        self._stop = Event()
        self._closed = False
        self._directory: Path | None = None
        self._entries: dict[int, _Entry] = {}
        self._verified: dict[Identity, str] = {}
        self._cleanups: list[Future] = []

    def request(self, plan: ReviewPlan, version: int) -> Future[Asset]:
        """返回可直接加载的临时素材。失败、取消由 Future 抛 MediaError。"""
        if self._closed:
            raise RuntimeError("精确预览已关闭")
        self.cancel()
        self._stop = Event()
        return self._worker.submit(self._render, plan, version, self._stop)

    def cancel(self) -> None:
        """通知编码器终止，调用线程不等待子进程。"""
        self._stop.set()

    def _render(self, plan: ReviewPlan, version: int, stop: Event) -> Asset:
        try:
            _check(stop)
            key = fingerprint(plan, version)
            clip, = plan.segments
            source = Path(clip.asset.path)
            original = identity(source)
            previous = self._entries.get(clip.clip_id)
            if previous and previous.matches(key, original):
                return previous.asset

            frames, = output_counts(plan)
            if self._verified.get(original) != clip.asset.info.sha256:
                # 同场比赛的多个片段共享校验结果，长录像可中途取消。
                digest = hashlib.sha256()
                with source.open("rb") as stream:
                    while block := stream.read(1024 * 1024):
                        _check(stop)
                        digest.update(block)
                if digest.hexdigest() != clip.asset.info.sha256 or identity(source) != original:
                    raise MediaError("原片已变化，请核对并重新关联素材")
                self._verified[original] = clip.asset.info.sha256
            _check(stop)
            if self._directory is None or not self._directory.exists():
                # 继承系统临时目录 ACL，避免 Windows 受限进程无法读回 0700 目录。
                parent = Path(tempfile.gettempdir()).resolve()
                directory = parent / f"football-preview-{uuid4().hex}"
                directory.mkdir()
                self._directory = directory
            work = self._directory / uuid4().hex
            work.mkdir()
            try:
                movie = work / "preview.mp4"
                segments = prepare_segments(plan, work)
                if segments[0].captures:
                    args, graph = normalize_command(clip, segments[0], has_audio(plan))
                    _encode(args, graph, clip.source_duration_ms, lambda _: None, stop.is_set)
                _check(stop)
                args, graph = build_command(
                    plan, segments, movie, work, self._renderer, preview=True,
                )
                _check(stop)
                _encode(args, graph, plan.duration_ms, lambda _: None, stop.is_set)
                _check(stop)
                info = probe(movie)
                _check(stop)
                if ((info.width, info.height) != (1280, 720)
                        or info.fps_num != 30 * info.fps_den
                        or info.duration_ms != (frames * 1000 + 29) // 30
                        or info.has_audio != has_audio(plan)):
                    raise MediaError("预览规格或时长异常，请检查素材后重试")
                if identity(source) != original:
                    raise MediaError("生成预览时原片已变化，请重新关联素材")
                if previous:
                    Path(previous.asset.path).unlink(missing_ok=True)
                path = movie.rename(self._directory / f"{key}.mp4")
                asset = Asset(0, str(path), info)
                self._entries[clip.clip_id] = _Entry(key, asset, original, identity(path))
                return asset
            finally:
                shutil.rmtree(work)
        except MediaError:
            raise
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
            raise MediaError(f"生成精确预览失败，请检查原片、标注和临时目录。{exc}") from exc

    def _cleanup(self) -> None:
        directory, self._directory = self._directory, None
        self._entries.clear()
        self._verified.clear()
        if directory is None:
            return
        # 刚退出逐帧复核时，系统可能仍在释放最后一个解码句柄。
        for attempt in range(21):
            try:
                shutil.rmtree(directory)
                return
            except FileNotFoundError:
                return
            except PermissionError:
                if attempt == 20:
                    raise
                sleep(0.1)

    def clear(self) -> None:
        """切换项目时排队回收本会话目录。新项目请求在清理之后执行。"""
        if not self._closed:
            self.cancel()
            self._cleanups = [job for job in self._cleanups if not job.done() or job.exception()]
            self._cleanups.append(self._worker.submit(self._cleanup))

    def shutdown(self) -> None:
        """停止接收请求，异步取消任务并清理缓存，可重复调用。"""
        if not self._closed:
            self.clear()
            self._closed = True
            self._worker.shutdown(wait=False)

    def wait_for_shutdown(self) -> None:
        """仅在事件循环结束后回收线程。目录清理失败抛 OSError。"""
        self.shutdown()
        self._worker.shutdown(wait=True)
        for job in self._cleanups:
            job.result()
