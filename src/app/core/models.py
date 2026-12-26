"""传递给探测、回看和导出服务的不可变快照。"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from math import isfinite
from typing import Literal

from .timebase import validate_interval


class MediaError(RuntimeError):
    """媒体操作失败，消息包含操作、原因与恢复建议。"""


class ExportCancelled(MediaError):
    """用户取消，未发布成片。"""


@dataclass(frozen=True, slots=True)
class MediaProbeInfo:
    duration_ms: int
    width: int
    height: int
    fps_num: int
    fps_den: int
    time_base_num: int
    time_base_den: int
    first_pts: int
    has_audio: bool
    size_bytes: int
    sha256: str
    sar_num: int = 1
    sar_den: int = 1
    rotation: int = 0

    def __post_init__(self) -> None:
        validate_interval(0, self.duration_ms, self.duration_ms)
        if min(self.width, self.height, self.time_base_num,
               self.time_base_den, self.size_bytes, self.fps_den,
               self.sar_num, self.sar_den) <= 0:
            raise ValueError("媒体尺寸、时基、帧率分母和文件大小必须为正")


@dataclass(frozen=True, slots=True)
class Asset:
    asset_id: int
    path: str
    info: MediaProbeInfo


@dataclass(frozen=True, slots=True)
class FreezeFrame:
    """时刻锚定原片，变更片段边界不移动锚点。非法参数抛 ValueError。"""

    freeze_id: int
    clip_id: int
    at_ms: int
    duration_ms: int
    enabled: bool
    created_at_ms: int

    def __post_init__(self) -> None:
        if (any(type(n) is not int for n in
                (self.freeze_id, self.clip_id, self.at_ms, self.duration_ms))
                or self.at_ms < 0 or type(self.enabled) is not bool
                or not 500 <= self.duration_ms <= 30000 or self.duration_ms % 100):
            raise ValueError("定格需有效的原片时刻和 500–30000 毫秒时长，步进 100 毫秒")
        _check_created(self.created_at_ms)

    def is_effective(self, clip: "Clip | ClipSegment") -> bool:
        """仅在所属片段内启用。"""
        return (self.clip_id == clip.clip_id and self.enabled
                and clip.start_ms <= self.at_ms < clip.end_ms)


class _FrozenDict(dict):
    """保持 JSON 对象的序列化语义，同时禁止嵌套数据穿透快照。"""

    def _readonly(self, *args, **kwargs) -> None:
        raise TypeError("标注快照不可变，请通过更新用例修改")

    __setitem__ = __delitem__ = clear = pop = popitem = _readonly
    update = setdefault = __ior__ = _readonly


def _freeze_json(value: object) -> object:
    if isinstance(value, dict) and all(isinstance(k, str) for k in value):
        return _FrozenDict((k, _freeze_json(v)) for k, v in value.items())
    if isinstance(value, (tuple, list)):
        return tuple(_freeze_json(v) for v in value)
    if value is None or type(value) in (str, bool, int):
        return value
    if isinstance(value, float) and isfinite(value):
        return value
    raise ValueError("标注必须使用有效的 JSON 数据")


@dataclass(frozen=True, slots=True)
class Annotation:
    """定格归属与播放区间互斥。非法参数抛 ValueError。"""

    annotation_id: int
    clip_id: int
    freeze_id: int | None
    show_start_ms: int | None
    show_end_ms: int | None
    shape_type: str
    z_index: int
    visible: bool
    locked: bool
    geometry: dict
    style: dict
    created_at_ms: int

    def __post_init__(self) -> None:
        if (self.shape_type not in ("path", "ellipse", "rect", "polygon", "magnifier", "text")
                or any(type(n) is not int for n in
                       (self.annotation_id, self.clip_id, self.z_index))
                or type(self.visible) is not bool or type(self.locked) is not bool):
            raise ValueError("标注类型、编号或图层状态无效")
        start, end = self.show_start_ms, self.show_end_ms
        if self.freeze_id is None:
            if type(start) is not int or type(end) is not int or not 0 <= start < end:
                raise ValueError("原片叠加需要有效的显示区间")
        elif type(self.freeze_id) is not int or start is not None or end is not None:
            raise ValueError("定格标注不能同时指定原片区间")
        _check_created(self.created_at_ms)
        for key in ("geometry", "style"):
            value = getattr(self, key)
            if not isinstance(value, dict):
                raise ValueError("标注几何与样式必须是 JSON 对象")
            object.__setattr__(self, key, _freeze_json(value))
        coords = [self.geometry[k] for k in (
            "x", "y", "w", "h", "cx", "cy", "rx", "ry", "r", "x1", "x2", "y1", "y2",
        ) if k in self.geometry]
        points = self.geometry.get("points", ())
        if not isinstance(points, tuple):
            raise ValueError("标注控制点必须为坐标序列")
        if "control" in self.geometry:
            points = (*points, self.geometry["control"])
        for p in points:
            if not isinstance(p, tuple) or len(p) != 2:
                raise ValueError("标注控制点需要两个坐标")
            coords.extend(p)
        if any(type(n) is not int or not 0 <= n <= 10000 for n in coords):
            raise ValueError("标注坐标必须是 0–10000 的整数")

    def intersects(self, clip: "Clip | ClipSegment") -> bool:
        """可见播放标注与原片区间有交集。"""
        return (self.clip_id == clip.clip_id and self.visible and self.freeze_id is None
                and self.show_start_ms < clip.end_ms and self.show_end_ms > clip.start_ms)


@dataclass(frozen=True, slots=True)
class ClipSegment:
    """构造时校验素材边界，无效区间抛出 ValueError。"""

    clip_id: int
    asset: Asset
    start_ms: int
    end_ms: int
    freeze_frames: tuple[FreezeFrame, ...] = ()
    annotations: tuple[Annotation, ...] = ()

    def __post_init__(self) -> None:
        validate_interval(self.start_ms, self.end_ms, self.asset.info.duration_ms)
        freezes = sorted((f for f in self.freeze_frames if f.is_effective(self)),
                         key=lambda f: f.at_ms)
        ids = {f.freeze_id for f in freezes}
        layers = (a for a in self.annotations if a.intersects(self) or
                  (a.clip_id == self.clip_id and a.visible and a.freeze_id in ids))
        object.__setattr__(self, "freeze_frames", tuple(freezes))
        object.__setattr__(self, "annotations", tuple(sorted(
            layers, key=lambda a: (a.z_index, a.annotation_id))))

    @property
    def source_duration_ms(self) -> int:
        return self.end_ms - self.start_ms

    @property
    def duration_ms(self) -> int:
        return self.source_duration_ms + sum(f.duration_ms for f in self.freeze_frames)


@dataclass(frozen=True, slots=True)
class ReviewPlan:
    segments: tuple[ClipSegment, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "segments", tuple(self.segments))

    @property
    def duration_ms(self) -> int:
        return sum(segment.duration_ms for segment in self.segments)


@dataclass(frozen=True, slots=True)
class ExportOptions:
    """protected_paths 包含未入选原片、项目与偏好库。覆盖须显式授权。"""

    target: str
    protected_paths: tuple[str, ...]
    overwrite: bool = False
    confirmed_identity: tuple[int, ...] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "protected_paths", tuple(self.protected_paths))


@dataclass(frozen=True, slots=True)
class ExportResult:
    path: str
    frame_count: int
    duration_ms: int


@dataclass(frozen=True, slots=True)
class DecodedFrame:
    pts: int
    position_ms: int
    png: bytes


@dataclass(frozen=True, slots=True)
class BackendInfo:
    name: str
    reason: str = ""
    dll_path: str = ""


EventKind = Literal[
    "loading", "ready", "playing", "paused", "seeking", "seeked",
    "position", "ended", "error",
]


@dataclass(frozen=True, slots=True)
class PlayerEvent:
    load_id: int
    asset_id: int
    request_id: int
    kind: EventKind
    position_ms: int
    duration_ms: int
    detail: str = ""


@dataclass(frozen=True, slots=True)
class AssetRecord:
    """仅保留项目契约中的身份信息。重开时重新探测时基与首帧。"""

    asset_id: int
    path: str
    size_bytes: int
    sha256: str
    duration_ms: int
    width: int
    height: int
    has_audio: bool
    created_at_ms: int

    @classmethod
    def from_asset(cls, asset: Asset, created_at_ms: int) -> "AssetRecord":
        """从已探测的原片提取可持久化字段。"""
        info = asset.info
        return cls(
            asset.asset_id, asset.path, info.size_bytes, info.sha256,
            info.duration_ms, info.width, info.height, info.has_audio, created_at_ms,
        )

    def verified(self, info: MediaProbeInfo) -> Asset:
        """身份或媒体属性不一致时抛出 ValueError，禁止使用替代片。"""
        asset = Asset(self.asset_id, self.path, info)
        if self.from_asset(asset, self.created_at_ms) != self:
            raise ValueError("原片内容或媒体属性已变化，请恢复原文件后再打开项目")
        return asset


@dataclass(frozen=True, slots=True)
class Event:
    event_id: int
    asset_id: int
    at_ms: int
    event_type: int
    team: str
    tags: tuple[str, ...]
    note: str
    created_at_ms: int

    def validate(self, duration_ms: int) -> None:
        """时刻不在当前时轴、类别或资料非法时抛出 ValueError。"""
        if (type(self.at_ms) is not int or type(duration_ms) is not int
                or not 0 <= self.at_ms < duration_ms):
            raise ValueError("打标时刻须为片尾之前的非负整数毫秒")
        if type(self.event_type) is not int or self.event_type not in range(10):
            raise ValueError("事件类别必须是 0 至 9 的整数")
        if not isinstance(self.tags, tuple) or not all(
            isinstance(value, str) for value in (self.note, self.team, *self.tags)
        ):
            raise ValueError("球队、备注与每项标签必须是文本")
        _check_created(self.created_at_ms)


@dataclass(frozen=True, slots=True)
class EventPlayer:
    player_id: int
    event_id: int
    shirt_no: int | None
    name: str


@dataclass(frozen=True, slots=True)
class Clip:
    clip_id: int
    asset_id: int
    event_id: int | None
    start_ms: int
    end_ms: int
    created_at_ms: int

    def validate(self, duration_ms: int) -> None:
        """非法区间或创建时间抛出 ValueError。"""
        validate_interval(self.start_ms, self.end_ms, duration_ms)
        _check_created(self.created_at_ms)

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms


@dataclass(frozen=True, slots=True)
class PlaylistItem:
    position: int
    clip_id: int


def _check_created(value: int) -> None:
    if type(value) is not int or value < 0:
        raise ValueError("创建时间必须是非负整数毫秒")


def _check_ids(ids: tuple[int, ...]) -> None:
    if len(set(ids)) != len(ids) or any(type(key) is not int for key in ids):
        raise ValueError("项目记录编号须为不重复的整数")


@dataclass(frozen=True, slots=True)
class Project:
    """项目编辑版本。与播放状态、当前选择和文件路径分开保存。"""

    assets: tuple[AssetRecord, ...] = ()
    events: tuple[Event, ...] = ()
    event_players: tuple[EventPlayer, ...] = ()
    clips: tuple[Clip, ...] = ()
    playlist_items: tuple[PlaylistItem, ...] = ()
    freeze_frames: tuple[FreezeFrame, ...] = ()
    annotations: tuple[Annotation, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "freeze_frames", tuple(self.freeze_frames))
        object.__setattr__(self, "annotations", tuple(self.annotations))

    def register_assets(
        self, sources: Iterable[tuple[str, MediaProbeInfo]], created_at_ms: int,
    ) -> tuple["Project", tuple[Asset, ...]]:
        """按导入顺序建档并返回新增素材。相同摘要沿用原档，路径冲突抛 ValueError。"""
        _check_created(created_at_ms)
        by_path = {a.path: a.sha256 for a in self.assets}
        known = set(by_path.values())
        next_id = max((a.asset_id for a in self.assets), default=0) + 1
        added = []
        for path, info in sources:
            if path in by_path and by_path[path] != info.sha256:
                raise ValueError(f"同路径原片内容已变化，请恢复原文件后再导入：{path}")
            if info.sha256 in known:
                continue
            added.append(Asset(next_id, path, info))
            next_id += 1
            known.add(info.sha256)
            by_path[path] = info.sha256
        if not added:
            return self, ()
        records = tuple(AssetRecord.from_asset(a, created_at_ms) for a in added)
        return replace(self, assets=self.assets + records), tuple(added)

    def relink(self, candidate: Asset) -> "Project":
        """仅接收已探测的候选。身份不符或路径冲突时抛 ValueError。"""
        record = self.asset(candidate.asset_id)
        record.verified(candidate.info)
        if any(a is not record and a.path.casefold() == candidate.path.casefold()
               for a in self.assets):
            raise ValueError("该路径已关联其他素材，请检查原片")
        updated = replace(record, path=candidate.path)
        return replace(self, assets=tuple(
            updated if a is record else a for a in self.assets
        ))

    def asset(self, asset_id: int) -> AssetRecord:
        """查找指定时轴，编号非法或不存在时抛出 ValueError。"""
        for record in self.assets:
            if type(asset_id) is int and record.asset_id == asset_id:
                return record
        raise ValueError("找不到对应的项目素材")

    def event(self, event_id: int) -> Event:
        """返回已有事件，编号非法或不存在时抛出 ValueError。"""
        for event in self.events:
            if type(event_id) is int and event.event_id == event_id:
                return event
        raise ValueError("请选择已有事件")

    def clip(self, clip_id: int) -> Clip:
        """返回已有片段，编号非法或不存在时抛出 ValueError。"""
        for clip in self.clips:
            if type(clip_id) is int and clip.clip_id == clip_id:
                return clip
        raise ValueError("请选择已有片段")

    def validate(self) -> None:
        """读写前校验项目快照，越界或引用不一致时抛出 ValueError。"""
        _check_ids(tuple(a.asset_id for a in self.assets))
        _check_ids(tuple(e.event_id for e in self.events))
        _check_ids(tuple(p.player_id for p in self.event_players))
        _check_ids(tuple(c.clip_id for c in self.clips))
        _check_ids(tuple(item.clip_id for item in self.playlist_items))
        _check_ids(tuple(c.event_id for c in self.clips if c.event_id is not None))
        if len({a.sha256 for a in self.assets}) != len(self.assets):
            raise ValueError("项目中存在内容相同的素材")
        for asset in self.assets:
            _check_created(asset.created_at_ms)
            validate_interval(0, asset.duration_ms, asset.duration_ms)
            if type(asset.has_audio) is not bool:
                raise ValueError("音轨标记须为布尔值")
        events = {e.event_id: e.asset_id for e in self.events}
        for event in self.events:
            event.validate(self.asset(event.asset_id).duration_ms)
        for player in self.event_players:
            if type(player.event_id) is not int or player.event_id not in events:
                raise ValueError("球员关联的事件不存在")
            if not isinstance(player.name, str) or player.name.strip() != player.name:
                raise ValueError("球员姓名必须为去除首尾空白的文本")
            number = player.shirt_no
            if number is None:
                if not player.name.strip():
                    raise ValueError("球员号码和姓名不能都为空")
            elif type(number) is not int or not 0 <= number <= 999:
                raise ValueError("球员号码无效")
        for clip in self.clips:
            clip.validate(self.asset(clip.asset_id).duration_ms)
            if clip.event_id is not None and (
                type(clip.event_id) is not int
                or events.get(clip.event_id) != clip.asset_id
            ):
                raise ValueError("片段与事件须引用同一素材")
        _check_ids(tuple(f.freeze_id for f in self.freeze_frames))
        _check_ids(tuple(a.annotation_id for a in self.annotations))
        clips = {c.clip_id for c in self.clips}
        owners = {}
        anchors = set()
        for f in self.freeze_frames:
            if f.clip_id not in clips or (f.clip_id, f.at_ms) in anchors:
                raise ValueError("定格片段不存在或该时刻已有定格")
            owners[f.freeze_id] = f.clip_id
            anchors.add((f.clip_id, f.at_ms))
        for a in self.annotations:
            if a.clip_id not in clips or (a.freeze_id is not None
                                         and owners.get(a.freeze_id) != a.clip_id):
                raise ValueError("标注须引用同一片段的定格或原片")
        for position, item in enumerate(self.playlist_items):
            if (type(item.position) is not int or item.position != position
                    or type(item.clip_id) is not int or item.clip_id not in clips):
                raise ValueError("入选顺序或片段引用无效")
