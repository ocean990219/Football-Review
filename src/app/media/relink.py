"""重开和重连使用同一套身份验证。调用方负责在工作线程执行。"""

from dataclasses import replace
from pathlib import Path

from app.core.models import Asset, AssetRecord, MediaError
from .probe import probe


def verify_asset(record: AssetRecord, candidate: str | None = None) -> Asset:
    """核验原片或指定候选，返回原编号和已解析的路径。失败抛 MediaError。"""
    requested = record.path if candidate is None else candidate
    try:
        path = Path(requested).resolve(strict=True)
        # probe 实际解码视频首尾、检查时基和音轨，并在文件稳定期间读完整摘要。
        info = probe(path)
        asset = record.verified(info)
        return asset if candidate is None else replace(asset, path=str(path))
    except (OSError, ValueError, MediaError) as exc:
        raise MediaError(
            f"无法核验 {requested}。{exc}\n请选择未经修改的原片或其完整副本。"
        ) from exc
