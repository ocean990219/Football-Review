"""同一会话调度单段、循环及集锦。时间推进仅来自已确认的播放位置。"""

from collections.abc import Callable

from app.core.models import ClipSegment, ReviewPlan
from app.core.plan import MissingAsset


class Preview:
    """每个会话冻结一份计划。缺片时只播放故障前缀，停在故障项。"""

    def __init__(
        self, prepare: Callable[[ClipSegment, int], None],
        stop: Callable[[], None], failed: Callable[[int, str], None],
    ) -> None:
        self._prepare = prepare
        self._stop = stop
        self._failed = failed
        self._plan: ReviewPlan | None = None
        self._missing: MissingAsset | None = None
        self.index = 0
        self.collection = False
        self.loop = False
        self._at_entry = False

    @property
    def active(self) -> bool:
        return self._plan is not None

    @property
    def label(self) -> str:
        if not self.active:
            return ""
        if self.collection:
            return f"集锦第 {self.index + 1} 项 · "
        return "单段循环 · " if self.loop else "单段预览 · "

    def start(
        self, plan: ReviewPlan, collection: bool, missing: MissingAsset | None,
    ) -> None:
        """从首项开始。空且无故障的计划或错误的单段计划抛 ValueError。"""
        if not plan.segments and not missing:
            raise ValueError("请先加入片段再预览")
        if not collection and len(plan.segments) != 1:
            raise ValueError("请选择一个片段")
        self._plan = plan
        self.collection = collection
        self._missing = missing
        self.index = 0
        self._next()

    def _next(self) -> None:
        self._at_entry = False
        if self.index < len(self._plan.segments):
            self._prepare(self._plan.segments[self.index], self.index)
        elif self._missing:
            self.fail(str(self._missing))
        else:
            self.stop()

    def entered(self) -> None:
        """仅在入点定位完成后启用出点检查。"""
        self._at_entry = True

    def position(self, position_ms: int) -> None:
        """显示位置到达排他终点时循环、推进或结束。"""
        if not self.active or not self._at_entry:
            return
        if position_ms >= self._plan.segments[self.index].end_ms:
            if self.collection or not self.loop:
                self.index += 1
            self._next()

    def stop(self) -> None:
        """取消后续调度，保留原片的单段循环偏好。"""
        if self.active:
            self._plan = self._missing = None
            self.collection = self._at_entry = False
            self._stop()

    def fail(self, reason: str) -> None:
        """保持故障项索引，停止播放，通知界面，不尝试下一项。"""
        index = self.index if self.collection else -1
        self.stop()
        self._failed(index, reason)
