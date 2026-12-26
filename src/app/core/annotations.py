"""战术标注编辑。所有写操作返回新项目，引用或参数非法时抛 ValueError。"""

from dataclasses import replace

from .geometry import ContentRect, box_corners, dragged_box, px_to_norm, resized_lens
from .models import Annotation, Clip, FreezeFrame, Project


def _checked(project: Project, **changes: tuple) -> Project:
    updated = replace(project, **changes)
    updated.validate()
    return updated


def add_freeze_frame(
    project: Project, clip_id: int, at_ms: int, duration_ms: int = 3000,
    created_at_ms: int = 0, *, enabled: bool = True,
) -> Project:
    """同片段同一时刻只能插入一次。"""
    clip = project.clip(clip_id)
    new = FreezeFrame(max((f.freeze_id for f in project.freeze_frames), default=0) + 1,
                      clip_id, at_ms, duration_ms, enabled, created_at_ms)
    if not clip.start_ms <= at_ms < clip.end_ms:
        raise ValueError("请定位到所选片段内再插入定格")
    return _checked(project, freeze_frames=(*project.freeze_frames, new))


def update_freeze_frame(project: Project, freeze_id: int, **changes: object) -> Project:
    """调整时长、时刻或启用状态，保留所有图层。"""
    if changes.keys() - {"duration_ms", "at_ms", "enabled"}:
        raise ValueError("定格属性无效")
    if not any(f.freeze_id == freeze_id for f in project.freeze_frames):
        raise ValueError("请选择定格")
    return _checked(project, freeze_frames=tuple(
        replace(f, **changes) if f.freeze_id == freeze_id else f
        for f in project.freeze_frames))


def delete_freeze_frame(project: Project, freeze_id: int) -> Project:
    """显式删除定格时一并移除其专属标注。"""
    kept = tuple(f for f in project.freeze_frames if f.freeze_id != freeze_id)
    if len(kept) == len(project.freeze_frames):
        raise ValueError("请选择定格")
    return replace(project, freeze_frames=kept, annotations=tuple(
        a for a in project.annotations if a.freeze_id != freeze_id))


def add_annotation(
    project: Project, clip_id: int, shape_type: str, geometry: dict, style: dict,
    created_at_ms: int, *, freeze_id: int | None = None,
    show_start_ms: int | None = None, show_end_ms: int | None = None,
    z_index: int | None = None, visible: bool = True, locked: bool = False,
) -> Project:
    """在原片区间或指定定格上增加图层，默认置顶。"""
    if z_index is None:
        z_index = max((a.z_index for a in project.annotations
                       if a.clip_id == clip_id), default=-1) + 1
    new = Annotation(
        max((a.annotation_id for a in project.annotations), default=0) + 1,
        clip_id, freeze_id, show_start_ms, show_end_ms, shape_type, z_index,
        visible, locked, geometry, style, created_at_ms,
    )
    return _checked(project, annotations=(*project.annotations, new))


def update_annotation(project: Project, annotation_id: int, **changes: object) -> Project:
    """保留标注编号和片段归属。"""
    if changes.keys() - {"show_start_ms", "show_end_ms", "freeze_id", "shape_type",
                         "visible", "locked", "z_index", "geometry", "style"}:
        raise ValueError("标注属性无效")
    if not any(a.annotation_id == annotation_id for a in project.annotations):
        raise ValueError("请选择标注")
    return _checked(project, annotations=tuple(
        replace(a, **changes) if a.annotation_id == annotation_id else a
        for a in project.annotations))


def delete_annotation(project: Project, annotation_id: int) -> Project:
    """仅移除此图层。"""
    kept = tuple(a for a in project.annotations if a.annotation_id != annotation_id)
    if len(kept) == len(project.annotations):
        raise ValueError("请选择标注")
    return replace(project, annotations=kept)


def remove_clip_layers(project: Project, clip_ids: set[int]) -> Project:
    """仅在删除片段时调用，筛选、微调和移出集锦均保留图层。"""
    return replace(project,
                   freeze_frames=tuple(f for f in project.freeze_frames
                                       if f.clip_id not in clip_ids),
                   annotations=tuple(a for a in project.annotations
                                     if a.clip_id not in clip_ids))


def effective_freezes(project: Project, clip: Clip) -> tuple[FreezeFrame, ...]:
    """按原片时刻返回生效的定格。"""
    return tuple(sorted((f for f in project.freeze_frames if f.is_effective(clip)),
                        key=lambda f: f.at_ms))


def effective_playback_annotations(project: Project, clip: Clip) -> tuple[Annotation, ...]:
    """按绘制顺序返回与片段相交的可见原片图层，不改写原始边界。"""
    return tuple(sorted((a for a in project.annotations if a.intersects(clip)),
                        key=lambda a: (a.z_index, a.annotation_id)))


def clip_composed_duration_ms(project: Project, clip: Clip) -> int:
    """原片加上所有有效定格的时长。"""
    return clip.duration_ms + sum(f.duration_ms for f in effective_freezes(project, clip))


def translated_geometry(annotation: Annotation, dx: int, dy: int) -> dict:
    """平移整幅标注，任一控制点抵达内容区边界时停止。"""
    g = dict(annotation.geometry)
    if annotation.shape_type == "text":
        g["x"] = max(0, min(10000, g["x"] + dx))
        g["y"] = max(0, min(10000, g["y"] + dy))
        return g
    points = g.get("points") or box_corners(g)
    if "control" in g:
        points = (*points, g["control"])
    xs, ys = zip(*points)
    dx = max(-min(xs), min(10000 - max(xs), dx))
    dy = max(-min(ys), min(10000 - max(ys), dy))
    if "control" in g:
        x, y = g["control"]
        g["control"] = (x + dx, y + dy)
    if g.get("points"):
        g["points"] = tuple((x + dx, y + dy) for x, y in g["points"])
    elif "x1" in g:
        for i in (1, 2):
            g[f"x{i}"] += dx
            g[f"y{i}"] += dy
    elif "cx" in g:
        g["cx"] += dx
        g["cy"] += dy
    else:
        g["x"] += dx
        g["y"] += dy
    return g


def handle_geometry(
    annotation: Annotation, index: int, x: float, y: float, rect: ContentRect,
    *, square: bool = False,
) -> dict:
    """拖动角点、镜片圆周、顶点或路线的首尾及弧顶。无效句柄抛 ValueError。"""
    g = dict(annotation.geometry)
    kind = annotation.shape_type
    point = px_to_norm(x, y, rect)
    if kind in ("ellipse", "rect", "magnifier") and 0 <= index < 4:
        if kind == "magnifier":
            box = resized_lens(g, annotation.style, rect, x, y)
        else:
            (left, top), (right, bottom) = box_corners(g)
            anchor = (left if index % 2 else right, top if index >= 2 else bottom)
            box = dragged_box(anchor, point, rect, square=square)
        if not box["w"] or not box["h"]:
            return g
        for key in ("cx", "cy", "r", "rx", "ry", "x1", "x2", "y1", "y2", "width", "height"):
            g.pop(key, None)
        return {**g, **box}
    points = list(g.get("points", ()))
    if kind == "polygon" and 0 <= index < len(points):
        points[index] = point
    elif kind == "path" and index in (0, 1):
        if not points:
            g[f"x{index + 1}"], g[f"y{index + 1}"] = point
            return g
        points[0 if index == 0 else -1] = point
    elif kind == "path" and index == 2 and ("control" in g or len(points) == 3):
        if "control" in g:
            g["control"] = point
            return g
        points[1] = point
    else:
        raise ValueError("请选择有效的图形调节柄")
    g["points"] = tuple(points)
    return g
