"""单段与集锦的预览和导出共用同一冻结计划。"""

from collections.abc import Mapping

from .models import Asset, AssetRecord, Clip, ClipSegment, Project, ReviewPlan


class MissingAsset(ValueError):
    """失联项阻止导出。仅预览可先播放 prefix，随后停在 index 对应故障项。"""

    def __init__(self, prefix: ReviewPlan, clip: Clip, path: str) -> None:
        self.prefix = prefix
        self.index = len(prefix.segments)
        super().__init__(
            f"集锦第 {self.index + 1} 项（片段 {clip.clip_id}）原片缺失或已变化。"
            f"请恢复原文件后重试。\n{path}"
        )


def _segment(clip: Clip, asset: Asset, project: Project) -> ClipSegment:
    if clip.asset_id != asset.asset_id:
        raise ValueError("片段不属于当前素材，请检查原片")
    return ClipSegment(clip.clip_id, asset, clip.start_ms, clip.end_ms,
                       project.freeze_frames, project.annotations)


def single_plan(clip: Clip, asset: Asset, project: Project = Project()) -> ReviewPlan:
    """素材不匹配、片段越界或区间无效时抛 ValueError。"""
    return ReviewPlan((_segment(clip, asset, project),))


def playlist_plan(project: Project, assets: Mapping[int, Asset]) -> ReviewPlan:
    """按入选顺序冻结全部区间。空集锦或非法快照抛 ValueError，失联抛 MissingAsset。"""
    if not project.playlist_items:
        raise ValueError("请先将片段加入集锦")
    project.validate()
    records = {a.asset_id: a for a in project.assets}
    clips = {c.clip_id: c for c in project.clips}
    segments = []
    for item in project.playlist_items:
        clip = clips[item.clip_id]
        record = records[clip.asset_id]
        asset = assets.get(clip.asset_id)
        if (asset is None
                or AssetRecord.from_asset(asset, record.created_at_ms) != record):
            raise MissingAsset(ReviewPlan(tuple(segments)), clip, record.path)
        segments.append(_segment(clip, asset, project))
    return ReviewPlan(tuple(segments))
