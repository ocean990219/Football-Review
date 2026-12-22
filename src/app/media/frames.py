"""工作线程使用的局部显示帧索引与精确静帧解码。"""

from bisect import bisect_left
from functools import lru_cache
from pathlib import Path

from app.core.models import Asset, DecodedFrame, MediaError
from app.core.timebase import compare_pts_ms, ms_to_seconds, pts_to_ms
from .probe import read_frames, run_tool


def _absolute_ms(asset: Asset, pts: int) -> int:
    info = asset.info
    return pts * info.time_base_num * 1000 // info.time_base_den


@lru_cache(maxsize=4)
def _index(asset: Asset, start_ms: int, end_ms: int) -> tuple[int, ...]:
    # ffprobe 从前一关键帧开始解码。绝对结束时间不随关键帧落点偏移。
    info = asset.info
    origin_ms = _absolute_ms(asset, info.first_pts)
    start = ms_to_seconds(origin_ms + start_ms) if start_ms else ""
    end = "" if end_ms == info.duration_ms else ms_to_seconds(origin_ms + end_ms)
    frames = read_frames(asset.path, f"{start}%{end}")
    pts = tuple(f["pts"] for f in frames if f["pts"] >= info.first_pts)
    if any(a >= b for a, b in zip(pts, pts[1:])):
        raise MediaError("视频显示时间戳重复或倒退，无法逐帧定位，请检查素材。")
    return pts


def _select(asset: Asset, target_ms: int, direction: int) -> int:
    info = asset.info
    origin = info.first_pts
    num, den = info.time_base_num, info.time_base_den

    def compare(pts: int) -> int:
        # 显示毫秒向下取整，回寻 33 ms 时应保留 33⅓ ms 的同一帧。
        return compare_pts_ms(pts, origin, num, den, target_ms + 1)

    # 整秒分组以便连续步进共享索引。稀疏 VFR 的间距可以大于窗口。
    group_ms = target_ms // 1000 * 1000
    margin_ms = 1000
    while True:
        start_ms = max(0, group_ms - margin_ms)
        end_ms = min(info.duration_ms, group_ms + 1000 + margin_ms)
        pts = _index(asset, start_ms, end_ms)
        current = bisect_left(pts, 0, key=compare) - 1
        chosen = current + direction
        # 留出后续显示帧，避免在有 B 帧重排的截断窗口末端选错邻居。
        left_ok = chosen >= 0 or start_ms == 0
        right_ok = (
            max(current, chosen) + 1 < len(pts) or end_ms == info.duration_ms
        )
        if current >= 0 and left_ok and right_ok:
            return pts[max(0, min(chosen, len(pts) - 1))]
        if start_ms == 0 and end_ms == info.duration_ms:
            raise MediaError("无法找到目标显示帧，请重新探测素材。")
        margin_ms *= 2


def _decode(asset: Asset, pts: int, codec: str) -> bytes:
    # -ss 仅加速回退到关键帧。保留原始时基，以一个 tick 的半开区间
    # 验证真正解码出的帧，找不到时不能拿下一帧冒充。
    seek_ms = _absolute_ms(asset, pts)
    args = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-copyts"]
    if seek_ms > 0 and pts != asset.info.first_pts:
        args += ["-seek_timestamp", "1", "-ss", ms_to_seconds(seek_ms),
                 "-noaccurate_seek"]
    args += [
        "-i", str(Path(asset.path).absolute()), "-map", "0:V:0", "-an",
        "-vf", f"trim=start_pts={pts}:end_pts={pts + 1},setpts=PTS-STARTPTS",
        "-frames:v", "1", "-fps_mode", "passthrough", "-c:v", codec,
        "-f", "image2pipe", "pipe:1",
    ]
    data = run_tool(args, f"解码 {asset.path} 的 PTS {pts}")
    if not data:
        raise MediaError(f"未解码出 PTS {pts} 对应画面，请重新探测素材。")
    return data


class FFmpegFrameStepper:
    """按真实显示 PTS 定位，独立于播放后端和流的平均帧率。"""

    def _locate(
        self, asset: Asset, target_ms: int, direction: int,
    ) -> tuple[int, int]:
        if type(target_ms) is not int:
            raise ValueError("定位时间须为整数毫秒")
        if type(direction) is not int or direction not in (-1, 0, 1):
            raise ValueError("定位方向只能为 -1、0 或 1")
        info = asset.info
        target_ms = max(0, min(target_ms, info.duration_ms - 1))
        pts = _select(asset, target_ms, direction)
        position_ms = pts_to_ms(
            pts, info.first_pts, info.time_base_num, info.time_base_den
        )
        if position_ms >= info.duration_ms:
            raise MediaError("帧位置超出已探测时长，请重新探测素材。")
        return pts, position_ms

    def locate(
        self, asset: Asset, target_ms: int, direction: int = 0,
    ) -> DecodedFrame:
        """保持 FrameStepper 的 PNG 契约。非法参数抛 ValueError，失败抛 MediaError。"""
        pts, position_ms = self._locate(asset, target_ms, direction)
        return DecodedFrame(pts, position_ms, _decode(asset, pts, "png"))

    def locate_bmp(
        self, asset: Asset, target_ms: int, direction: int,
    ) -> tuple[int, bytes]:
        """供播放器精调，返回显示毫秒和无压缩 BMP。异常与 locate 相同。"""
        pts, position_ms = self._locate(asset, target_ms, direction)
        return position_ms, _decode(asset, pts, "bmp")
