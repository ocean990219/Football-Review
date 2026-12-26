"""只用真实合成、探测和解码检验会话派生文件。"""

from dataclasses import replace
from pathlib import Path
import tempfile
from time import monotonic, sleep

import pytest

from app.core.models import (
    Annotation, Asset, ClipSegment, ExportCancelled, FreezeFrame, MediaError, ReviewPlan,
)
from app.media.preview_cache import PreviewCache, fingerprint
from app.media.probe import ffprobe_json, probe
from app.rendering import renderer
from test_concat import _decode

pytestmark = pytest.mark.media


@pytest.fixture
def segment(samples):
    asset = Asset(1, str(samples["A"]), probe(samples["A"]))
    freeze = FreezeFrame(1, 1, 1200, 500, True, 0)
    red = Annotation(
        1, 1, None, 1000, 1400, "rect", 1, True, False,
        {"x": 0, "y": 0, "w": 2500, "h": 2500}, {"fill": "#ff0000"}, 0,
    )
    green = replace(red, annotation_id=2, freeze_id=1, show_start_ms=None,
                    show_end_ms=None, style={"fill": "#00ff00"})
    return ClipSegment(1, asset, 1000, 1400, (freeze,), (red, green))


def test_effective_fingerprint(segment):
    freeze, = segment.freeze_frames
    red, green = segment.annotations

    def key(clip=segment, version=1):
        return fingerprint(ReviewPlan((clip,)), version)

    baseline = key()
    assert baseline == key(replace(
        segment, freeze_frames=(freeze, replace(freeze, freeze_id=2, at_ms=1400)),
        annotations=(green, red, replace(red, visible=False), replace(red, show_end_ms=1800,
                                                                     show_start_ms=1400)),
    ))
    assert key(version=2) != baseline
    for changes in (
        {"asset": replace(segment.asset, info=replace(segment.asset.info, sha256="f" * 64))},
        {"start_ms": 900}, {"end_ms": 1500},
        {"freeze_frames": (replace(freeze, duration_ms=600),)},
        {"freeze_frames": (replace(freeze, enabled=False),)},
        {"annotations": (red, replace(green, geometry={**green.geometry, "x": 30}))},
        {"annotations": (replace(red, style={"fill": "#123456"}), green)},
        {"annotations": (replace(red, show_start_ms=1030), green)},
    ):
        assert key(replace(segment, **changes)) != baseline


def test_real_cache_hit_invalidation_and_cleanup(segment, media_tmp):
    source = media_tmp / "比赛 录像.mp4"
    source.write_bytes(Path(segment.asset.path).read_bytes())
    segment = replace(segment, asset=replace(segment.asset, path=str(source)))
    cache = PreviewCache(renderer)

    def render(clip=segment, version=1):
        return cache.request(ReviewPlan((clip,)), version).result(timeout=30)

    try:
        first = render()
        path = Path(first.path)
        directory = path.parent
        assert directory.parent == Path(tempfile.gettempdir()).resolve()
        assert not path.is_relative_to(media_tmp)
        video, audio = ffprobe_json(path, "-count_frames", "-show_streams")["streams"]
        assert (video["width"], video["height"], video["avg_frame_rate"]) == (1280, 720, "30/1")
        assert video["codec_name"] == "h264" and video["nb_read_frames"] == "27"
        assert audio["codec_name"] == "aac" and audio["sample_rate"] == "48000"
        pixels = _decode(path, "-an", "-vf", "crop=4:4:64:64", "-pix_fmt", "rgb24",
                         "-fps_mode", "passthrough", "-f", "rawvideo")
        colors = [pixels[i:i+3] for i in range(0, len(pixels), 48)]
        assert len(colors) == 27
        for i, (r, g, b) in enumerate(colors):
            if 6 <= i < 21:
                assert g > 220 and max(r, b) < 35
            else:
                assert r > 220 and max(g, b) < 35
        assert render() is first
        path.unlink()
        rebuilt = render()
        assert rebuilt is not first and path.is_file()
        freeze, = segment.freeze_frames
        changed = replace(segment, freeze_frames=(replace(freeze, duration_ms=800),))
        extended = render(changed)
        assert extended.path != first.path and extended.info.duration_ms == 1200
        assert not path.exists() and set(directory.iterdir()) == {Path(extended.path)}
        assert render(changed, version=2).path != extended.path
        cache.clear()
        after_switch = render()
        assert not directory.exists() and Path(after_switch.path).parent != directory
        assert set(media_tmp.iterdir()) == {source}
        assert probe(source) == segment.asset.info
    finally:
        cache.shutdown()
        cache.wait_for_shutdown()
    assert not Path(after_switch.path).parent.exists()


def test_cancel_running_encode_then_recover(segment):
    cache = PreviewCache(renderer)
    try:
        job = cache.request(ReviewPlan((replace(segment, end_ms=31000),)), 1)
        limit = monotonic() + 10
        while not (cache._directory and list(cache._directory.glob("*/*.nut"))):
            assert not job.done() and monotonic() < limit
            sleep(0.01)
        cache.cancel()
        with pytest.raises(ExportCancelled):
            job.result(timeout=10)
        directory = cache._directory
        assert not list(directory.iterdir())
        red, green = segment.annotations
        invalid = replace(segment, annotations=(red, replace(green, geometry={})))
        with pytest.raises(MediaError, match="标注"):
            cache.request(ReviewPlan((invalid,)), 2).result(timeout=15)
        assert not list(directory.iterdir())
        result = cache.request(ReviewPlan((segment,)), 3).result(timeout=15)
        assert set(directory.iterdir()) == {Path(result.path)}
    finally:
        cache.wait_for_shutdown()
    assert not directory.exists()
