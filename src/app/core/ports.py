"""外部适配器契约。同步媒体任务由调用方在工作线程执行。"""

from collections.abc import Callable, Mapping
from typing import Protocol, runtime_checkable

from .events import EventType
from .models import (
    Asset, AssetRecord, BackendInfo, DecodedFrame, ExportOptions, ExportResult,
    MediaProbeInfo, PlayerEvent, Project, ReviewPlan,
)

PlayerListener = Callable[[PlayerEvent], None]
AssetVerifier = Callable[[AssetRecord, str | None], Asset]


class SettingsRepository(Protocol):
    """本机事件时间窗。值为前后整数秒，非法值抛 ValueError，读写失败抛 RuntimeError。"""

    def load(self) -> dict[int, EventType]: ...

    def save(self, changes: Mapping[int, tuple[int, int]]) -> None: ...


class ProjectRepository(Protocol):
    """按完整项目快照读写，保留所有素材与入选顺序。

    在工作线程中同步执行。保存为单事务，失败抛出 RuntimeError 并保留原项目。
    """

    def open(self, path: str) -> Project: ...

    def save_new(self, path: str, project: Project) -> None: ...

    def save(self, path: str, project: Project) -> None: ...


class MediaProber(Protocol):
    def probe(self, path: str) -> MediaProbeInfo:
        """返回已验证的本地视频信息，无法读取或定位时抛出 MediaError。"""
        ...


class FrameStepper(Protocol):
    def locate(
        self, asset: Asset, target_ms: int, direction: int = 0,
    ) -> DecodedFrame:
        """0 定位，±1 取相邻显示帧。解码失败抛出 MediaError。"""
        ...


@runtime_checkable
class PlayerBackend(Protocol):
    """在界面线程调用。加载与定位异步通知，错误由 error 事件报告。

    load 返回递增加载序号，seek_ms 和 step_frame 返回本次请求号。
    在 ready 或 seeked 前不使用未确认位置。非法参数抛出 ValueError，
    已关闭、尚未就绪时操作抛出 MediaError。视频部件由具体适配器绑定。
    """

    @property
    def info(self) -> BackendInfo: ...

    def load(self, asset: Asset) -> int: ...

    def play(self) -> None: ...

    def pause(self) -> None: ...

    def set_rate(self, num: int, den: int) -> None: ...

    def seek_ms(self, target_ms: int) -> int: ...

    def step_frame(self, direction: int) -> int: ...

    def position_ms(self) -> int: ...

    def close(self) -> None:
        """释放输出并停止通知，可重复调用。"""
        ...


class ClipExporter(Protocol):
    """单段与集锦统一按给定计划依次导出，不跳段、不合并。"""

    def inspect_target(self, options: ExportOptions) -> tuple[int, ...] | None:
        """拒绝受保护路径，返回待确认的已有目标身份。非法路径抛 MediaError。"""
        ...

    def export(
        self, plan: ReviewPlan, options: ExportOptions,
        progress: Callable[[int], None] = ...,
        cancelled: Callable[[], bool] = ...,
    ) -> ExportResult:
        """发布后才报告 100%。取消抛 ExportCancelled，失败抛 MediaError。"""
        ...
