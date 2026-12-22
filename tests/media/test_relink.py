"""重连必须同时匹配内容和全部冻结属性。"""

from dataclasses import replace
import shutil
import subprocess

import pytest

from app.core.models import Asset, AssetRecord, MediaError
from app.media.probe import probe
from app.media.relink import verify_asset

pytestmark = pytest.mark.media


def test_missing_moved_changed_reencoded_and_unreadable(samples, media_tmp):
    source = media_tmp / "原片.mp4"
    shutil.copyfile(samples["B"], source)
    asset = Asset(9, str(source), probe(source))
    record = AssetRecord.from_asset(asset, 123)
    moved = source.rename(media_tmp / "下半场 已改名.mp4")
    with pytest.raises(MediaError):
        verify_asset(record)
    assert verify_asset(record, str(moved)) == replace(asset, path=str(moved))
    shutil.copyfile(samples["A"], source)
    with pytest.raises(MediaError):
        verify_asset(record)
    source.unlink()
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-i", str(moved),
        "-c:v", "libx264", "-crf", "32", str(source),
    ], check=True, timeout=60)
    assert probe(source).duration_ms == record.duration_ms
    with pytest.raises(MediaError):
        verify_asset(record, str(source))
    source.write_bytes(b"x" * record.size_bytes)
    with pytest.raises(MediaError):
        verify_asset(record, str(source))
    assert record.path == str(source)
    assert probe(moved) == asset.info


def test_no_identity_field_can_be_ignored(samples):
    file = samples["A"]
    info = probe(file)
    record = AssetRecord.from_asset(Asset(1, str(file), info), 1)
    for field, wrong in (
        ("size_bytes", info.size_bytes + 1), ("sha256", "0" * 64),
        ("duration_ms", info.duration_ms - 1), ("width", info.width + 1),
        ("height", info.height + 1), ("has_audio", not info.has_audio),
    ):
        with pytest.raises(MediaError):
            verify_asset(replace(record, **{field: wrong}), str(file))
