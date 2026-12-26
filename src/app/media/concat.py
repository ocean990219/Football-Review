"""把有序快照转换成一次重编码的 FFmpeg 输入与滤镜图。"""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.core.composition import CompositionPlan, compose_segment
from app.core.geometry import ContentRect, compute_content_rect, lens_rects
from app.core.models import Annotation, ClipSegment, MediaError, ReviewPlan
from app.core.timebase import allocate_frames, ms_to_seconds
from app.rendering import GROUND_SHAPES
from .probe import media_tool, read_frames


def output_counts(plan: ReviewPlan) -> tuple[int, ...]:
    """累计舍入，空计划或有任一零帧项时抛出 MediaError。"""
    if not plan.segments:
        raise MediaError("请先选择要导出的片段")
    counts = allocate_frames(tuple(c.source_duration_ms for c in plan.segments))
    for number, count in enumerate(counts, 1):
        if not count:
            raise MediaError(f"第 {number} 项不足一个输出帧，请延长片段")
    return tuple(count + sum(f.duration_ms * 30 // 1000 for f in c.freeze_frames)
                 for count, c in zip(counts, plan.segments))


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


def _rect(clip: ClipSegment) -> ContentRect:
    info = clip.asset.info
    return compute_content_rect(info.width, info.height, 1920, 1080,
                                info.sar_num, info.sar_den, info.rotation)


def _video(i: int, clip: ClipSegment, count: int, sample: int | None = None) -> str:
    info = clip.asset.info
    start, end = _tick(clip, clip.start_ms), _tick(clip, clip.end_ms)
    rect = _rect(clip)
    frames = f"end_frame={count}"
    if sample is not None:
        frames = f"start_frame={sample}:end_frame={sample+1}"
    # 在原时基上精裁，帧率转换和余帧分配只复用段内画面。
    return (
        f"[{i}:V:0]settb={info.time_base_num}/{info.time_base_den},"
        f"trim=start_pts={start}:end_pts={end},"
        f"setpts=PTS-({start}),fps=30:start_time=0:eof_action=pass,"
        f"tpad=stop_mode=clone:stop={count},trim={frames},"
        f"scale={rect.width}:{rect.height},setsar=1,"
        f"pad=1920:1080:{rect.x}:{rect.y}:black,"
        f"format=yuv420p[v{i}]"
    )


def _audio(i: int, clip: ClipSegment, count: int) -> str:
    info = clip.asset.info
    samples = count * 1600
    if info.has_audio:
        # 以视频入点为共同原点，保留首轨延迟，按精确样本数补足首尾。
        first = -(-info.first_pts * info.time_base_num * 48000 // info.time_base_den)
        start = first + clip.start_ms * 48
        source = (
            f"[{i}:a:0]aresample=48000,atrim=start_pts={start}:"
            f"end_pts={start + clip.source_duration_ms * 48},asetpts=PTS-({start}),"
            f"aresample=48000:async=1:first_pts=0,apad=whole_len={samples}"
        )
    else:
        source = "anullsrc=r=48000:cl=stereo"
    return (
        f"{source},atrim=end_sample={samples},asetpts=N/SR/TB,"
        f"aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]"
    )


class Renderer(Protocol):
    def detect_grass_png(self, data: bytes, rect: ContentRect) -> tuple[int, int, int] | None: ...

    def render_overlay_png(
        self, width: int, height: int, content_rect: ContentRect,
        annotations: tuple[Annotation, ...],
    ) -> bytes: ...

    def freeze_png(
        self, data: bytes, rect: ContentRect, annotations: tuple[Annotation, ...],
    ) -> bytes: ...


@dataclass(frozen=True)
class PreparedSegment:
    plan: CompositionPlan
    normalized: Path | None
    captures: dict[int, Path]
    representative: int | None


def prepare_segments(plan: ReviewPlan, directory: Path) -> tuple[PreparedSegment, ...]:
    """以贴地层首个生效帧为代表帧，与定格锚点按原片帧号去重。"""
    elapsed_ms = 0
    result = []
    for i, clip in enumerate(plan.segments):
        composition = compose_segment(clip, elapsed_ms)
        elapsed_ms += clip.source_duration_ms
        representative = next((
            start for start, _, layers in composition.overlays
            if any(a.shape_type in GROUND_SHAPES for a in layers)
        ), None)
        anchors = {f.anchor_frame for f in composition.freezes}
        if representative is not None:
            anchors.add(representative)
        frames = {n: directory / f"{i}-raw-{k}.png" for k, n in enumerate(sorted(anchors), 1)}
        result.append(PreparedSegment(
            composition, directory / f"{i}.nut" if composition.freezes else None,
            frames, representative,
        ))
    return tuple(result)


def _args() -> list[str]:
    return [
        media_tool("ffmpeg"), "-nostdin", "-hide_banner", "-v", "error", "-xerror",
        "-abort_on", "empty_output_stream", "-progress", "pipe:1",
        "-nostats", "-stats_period", "0.1", "-copyts",
    ]


def _input(clip: ClipSegment) -> list[str]:
    seek_ms = _origin_ms(clip) + clip.start_ms - 1000
    args = []
    if seek_ms > 0:
        args = ["-noaccurate_seek", "-seek_timestamp", "1", "-ss", ms_to_seconds(seek_ms)]
    return args + ["-threads:v", "2", "-i", str(Path(clip.asset.path).resolve())]


def normalize_command(
    clip: ClipSegment, prepared: PreparedSegment, sound: bool,
) -> tuple[list[str], str]:
    """有定格时从同一路规范化画面分出所有原帧，否则只抽代表帧，不写整段 NUT。"""
    count = prepared.plan.base_frames
    args = _args() + _input(clip) + ["-/filter_complex", "pipe:0"]
    if prepared.normalized is None:
        n = prepared.representative
        if n is None:
            raise ValueError("片段没有需要抽取的原帧")
        args += ["-map", "[v0]", "-frames:v", "1", "-fps_mode", "passthrough",
                 "-c:v", "png", "-threads:v", "1", "-update", "1",
                 "-n", str(prepared.captures[n])]
        return args, _video(0, clip, count, sample=n)
    select = "+".join(f"eq(n,{n})" for n in prepared.captures)
    filters = [_video(0, clip, count), "[v0]split[base][capture]",
               f"[capture]select='{select}'[stills]"]
    args += ["-map", "[base]", "-c:v", "ffv1", "-level", "3", "-threads:v", "4"]
    if sound:
        filters.append(_audio(0, clip, count))
        args += ["-map", "[a0]", "-c:a", "pcm_f32le"]
    path = prepared.normalized
    pattern = str(path.with_suffix("")).replace("%", "%%") + "-raw-%d.png"
    args += ["-n", str(path), "-map", "[stills]", "-fps_mode", "passthrough",
             "-c:v", "png", "-threads:v", "1", pattern]
    return args, ";".join(filters)


class _Graph:
    def __init__(self, count: int, directory: Path, renderer: Renderer) -> None:
        self.next_input = count
        self.directory = directory
        self.renderer = renderer
        self.args = _args()
        self.filters: list[str] = []

    def png(self, data: bytes) -> str:
        index = self.next_input
        self.next_input += 1
        path = self.directory / f"image-{index}.png"
        with path.open("xb") as stream:
            stream.write(data)
        self.args += ["-f", "image2", "-framerate", "30",
                      "-pattern_type", "none", "-i", str(path)]
        return f"[{index}:v]"

    def _foreground(self, i: int, grass: tuple[int, int, int], count: int) -> None:
        # 同一段只抠一次。低饱和度草皮的色键半径可能包含白色、浅蓝或肤色，
        # 再按 U、V 反算 G-B 和 G-R，用色度查表保护这些非绿色像素。
        gb = "(2.409*(128-x)+0.813*(128-y))"
        gr = "(0.392*(128-x)+2.409*(128-y))"
        protect = f"clip(255-min(({gb}-10)*24,({gr}+10)*14),0,255)"
        outputs = "".join(f"[front{i}_{j}]" for j in range(count))
        split = f",split={count}" if count > 1 else ""
        self.filters.extend([
            f"[field{i}]format=yuva420p,chromakey=color=0x{bytes(grass).hex()}:"
            f"similarity=0.14:blend=0.06,split[keyed{i}][mask{i}]",
            f"[mask{i}]extractplanes=u+v+a[u{i}][vchroma{i}][alpha{i}]",
            f"[u{i}][vchroma{i}]lut2=c0='{protect}',scale=1920:1080[protect{i}]",
            f"[alpha{i}][protect{i}]blend=all_mode=lighten[opacity{i}]",
            f"[keyed{i}][opacity{i}]alphamerge{split}{outputs}",
        ])

    def overlay(self, i: int, item: PreparedSegment, rect: ContentRect) -> str:
        # 前景和镜片均从未叠图的原片分路，人物随原视频移动。
        plan = item.plan
        grass = None
        if item.representative is not None:
            data = item.captures[item.representative].read_bytes()
            grass = self.renderer.detect_grass_png(data, rect)
        current = f"[v{i}]"
        lenses = sum(a.shape_type == "magnifier"
                     for interval in plan.overlays for a in interval.annotations)
        if lenses or grass:
            taps = "".join(f"[raw{i}_{j}]" for j in range(lenses))
            if grass:
                taps += f"[field{i}]"
            branches = 1 + lenses + int(grass is not None)
            self.filters.append(f"{current}split={branches}[clean{i}]{taps}")
            current = f"[clean{i}]"
        if grass:
            count = sum(any(a.shape_type in GROUND_SHAPES for a in layers)
                        for _, _, layers in plan.overlays)
            self._foreground(i, grass, count)
        foreground = 0
        lens = 0
        for start, end, layers in plan.overlays:
            gate = f"enable='between(n,{start},{end-1})'"
            if grass:
                ground = tuple(a for a in layers if a.shape_type in GROUND_SHAPES)
                if ground:
                    current = self.paint(current, rect, ground, gate)
                    tag = f"{i}_{foreground}"
                    self.filters.append(f"{current}[front{tag}]overlay={gate}[fieldpaint{tag}]")
                    current = f"[fieldpaint{tag}]"
                    foreground += 1
                    layers = tuple(a for a in layers if a.shape_type not in GROUND_SHAPES)
            pending = []
            for a in layers:
                if a.shape_type == "magnifier":
                    if pending:
                        current = self.paint(current, rect, tuple(pending), gate)
                        pending.clear()
                    (x, y, w, h), (sx, sy, sw, sh) = lens_rects(a.geometry, a.style, rect)
                    tag = f"{i}_{lens}"
                    self.filters.append(
                        f"[raw{tag}]crop={sw}:{sh}:{sx}:{sy},scale={w}:{h},setsar=1,"
                        "format=yuva420p,geq=lum='lum(X,Y)':cb='cb(X,Y)':cr='cr(X,Y)':"
                        "a='if(lte(hypot(X-W/2,Y-H/2),W/2),255,0)'"
                        f"[zoom{tag}]"
                    )
                    self.filters.append(
                        f"{current}[zoom{tag}]overlay=x={x}:y={y}:{gate}[lens{tag}]")
                    current = f"[lens{tag}]"
                    lens += 1
                pending.append(a)
            if pending:
                current = self.paint(current, rect, tuple(pending), gate)
        return current

    def paint(
        self, current: str, rect: ContentRect, layers: tuple[Annotation, ...], gate: str,
    ) -> str:
        out = f"[paint{self.next_input}]"
        png = self.png(self.renderer.render_overlay_png(1920, 1080, rect, layers))
        self.filters.append(f"{current}{png}overlay={gate}{out}")
        return out

    def insert(
        self, i: int, item: PreparedSegment, rect: ContentRect, sound: bool,
        video: list[str], audio: list[str],
    ) -> None:
        plan = item.plan
        current = self.overlay(i, item, rect)
        if not plan.freezes:
            video.append(current)
            if sound:
                audio.append(f"[a{i}]")
            return

        edges = sorted({0, plan.base_frames, *(f.anchor_frame for f in plan.freezes)})
        parts = len(edges) - 1
        names = [f"{i}_{j}" for j in range(parts)]
        self.filters.append(f"{current}split={parts}" + "".join(f"[b{n}]" for n in names))
        if sound:
            self.filters.append(f"[a{i}]asplit={parts}" + "".join(f"[s{n}]" for n in names))
        for tag, start, end in zip(names, edges, edges[1:]):
            for k, freeze in enumerate(plan.freezes):
                if freeze.anchor_frame != start:
                    continue
                label = f"{i}_{k}"
                count = freeze.freeze_frames_count
                data = item.captures[freeze.anchor_frame].read_bytes()
                png = self.png(self.renderer.freeze_png(data, rect, freeze.annotations))
                self.filters.append(
                    f"{png}format=yuv420p,setsar=1,tpad=stop_mode=clone:stop={count-1},"
                    f"trim=end_frame={count},settb=1/30,setpts=N[hold{label}]")
                video.append(f"[hold{label}]")
                if sound:
                    self.filters.append(
                        "anullsrc=r=48000:cl=stereo,"
                        f"atrim=end_sample={count*1600},asetpts=N/SR/TB,"
                        f"aformat=sample_fmts=fltp[quiet{label}]")
                    audio.append(f"[quiet{label}]")
            self.filters.append(
                f"[b{tag}]trim=start_frame={start}:end_frame={end},"
                f"settb=1/30,setpts=N[part{tag}]")
            video.append(f"[part{tag}]")
            if sound:
                self.filters.append(
                    f"[s{tag}]atrim=start_sample={start*1600}:end_sample={end*1600},"
                    f"asetpts=N/SR/TB[sound{tag}]")
                audio.append(f"[sound{tag}]")


def build_command(
    plan: ReviewPlan, segments: tuple[PreparedSegment, ...], output: Path,
    directory: Path, renderer: Renderer, *, preview: bool = False,
) -> tuple[list[str], str]:
    """构建整集编码图。渲染错误或段数不匹配抛 ValueError，文件错误抛 OSError。"""
    sound = has_audio(plan)
    graph = _Graph(len(segments), directory, renderer)
    args, filters = graph.args, graph.filters
    for i, (clip, item) in enumerate(zip(plan.segments, segments, strict=True)):
        if item.normalized:
            args += ["-threads:v", "3", "-i", str(item.normalized)]
            filters.append(f"[{i}:v]settb=1/30,setpts=N[v{i}]")
            if sound:
                filters.append(f"[{i}:a]aformat=sample_fmts=fltp:channel_layouts=stereo,"
                               f"asetpts=N/SR/TB[a{i}]")
        else:
            args += _input(clip)
            filters.append(_video(i, clip, item.plan.base_frames))
            if sound:
                filters.append(_audio(i, clip, item.plan.base_frames))
    video, audio = [], []
    for i, item in enumerate(segments):
        graph.insert(i, item, _rect(plan.segments[i]), sound, video, audio)
    # 定格、镜片和叠层共用正式合成的坐标系，仅在预览编码前缩小整幅画面。
    scale = ",scale=1280:720" if preview else ""
    filters.append("".join(video) + f"concat=n={len(video)}:v=1:a=0,settb=1/30,setpts=N{scale}[v]")
    args += [
        "-/filter_complex", "pipe:0", "-map", "[v]",
        "-c:v", "libx264", "-preset", "ultrafast" if preview else "veryfast",
        "-pix_fmt", "yuv420p",
        "-maxrate:v", "12M", "-bufsize:v", "24M",
    ]
    if sound:
        filters.append("".join(audio) + f"concat=n={len(audio)}:v=0:a=1,asetpts=N/SR/TB[a]")
        args += ["-map", "[a]", "-c:a", "aac", "-ar", "48000",
                 "-ac", "2", "-b:a", "192k"]
    else:
        args += ["-an"]
    return args + ["-movflags", "+faststart", "-y", str(output)], ";".join(filters)
