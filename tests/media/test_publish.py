"""真实目录、真实编码和受控系统故障。"""

from dataclasses import replace
import hashlib
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from app.core.models import (
    Asset, ClipSegment, ExportCancelled, ExportOptions, MediaError, ReviewPlan,
)
from app.media import export, publish
from app.media.export import FFmpegExporter
from app.media.probe import probe

pytestmark = pytest.mark.media


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


@pytest.fixture
def job(samples, media_tmp):
    source = media_tmp / "A.mp4"
    shutil.copyfile(samples["A"], source)
    other = media_tmp / "B.mp4"
    shutil.copyfile(samples["B"], other)
    old = media_tmp / "原成片.mp4"
    old.write_bytes(b"previous release")
    asset = Asset(1, str(source), probe(source))
    plan = ReviewPlan((ClipSegment(1, asset, 0, 500),))
    options = ExportOptions(str(old), (str(source), str(other)))
    return plan, options


def test_protect_unselected_and_every_database_alias(job, media_tmp):
    plan, options = job
    exporter = FFmpegExporter()
    files = [media_tmp / name for name in ("项目.fproj", "偏好.sqlite")]
    protected = options.protected_paths + tuple(map(str, files))
    other = Path(protected[1])
    alias = media_tmp / "硬链接.mp4"
    (media_tmp / "空目录").mkdir()
    for db in files:
        for suffix in ("", "-wal", "-shm", "-journal"):
            path = Path(str(db) + suffix)
            path.write_bytes(b"project data")
            alias.hardlink_to(path)
            with pytest.raises(MediaError, match="禁止覆盖"):
                exporter.inspect_target(ExportOptions(str(alias), protected))
            assert path.read_bytes() == b"project data"
            alias.unlink()
    alias.hardlink_to(other)
    before = digest(other)
    for target in (other, alias, media_tmp / "b.MP4", media_tmp / "空目录/../B.mp4"):
        with pytest.raises(MediaError, match="禁止覆盖"):
            exporter.export(plan, ExportOptions(str(target), protected, True))
    assert digest(other) == before
    assert not list(media_tmp.glob(".football-*"))


def test_changed_after_confirmation(job):
    plan, options = job
    exporter = FFmpegExporter()
    with pytest.raises(MediaError, match="确认"):
        exporter.export(plan, options)
    identity = exporter.inspect_target(options)
    old = Path(options.target)
    old.rename(old.with_suffix(".bak"))
    old.write_bytes(b"previous release")
    with pytest.raises(MediaError, match="变化"):
        exporter.export(plan, replace(options, overwrite=True, confirmed_identity=identity))
    assert old.read_bytes() == b"previous release"


@pytest.mark.parametrize("fault", ["space", "process", "verify", "cancel", "locked"])
def test_fault_preserves_all_files(job, media_tmp, monkeypatch, fault):
    plan, options = job
    exporter = FFmpegExporter()
    identity = exporter.inspect_target(options)
    options = replace(options, overwrite=True, confirmed_identity=identity)
    before = {p: digest(p) for p in media_tmp.iterdir()}
    progress = []
    if fault == "space":
        empty = shutil.disk_usage(media_tmp)._replace(free=0)
        monkeypatch.setattr(publish.shutil, "disk_usage", lambda _: empty)
    elif fault == "process":
        build = export.build_command

        def broken(*args):
            command, graph = build(*args)
            return [command[0], "-invalid_m4_option", *command[1:]], graph

        monkeypatch.setattr(export, "build_command", broken)
    elif fault == "verify":
        monkeypatch.setattr(export, "ffprobe_json", lambda *_: {"streams": []})
    elif fault == "locked" and os.name != "nt":
        def locked(*_):
            raise PermissionError("locked")

        monkeypatch.setattr(publish.os, "replace", locked)
    error = ExportCancelled if fault == "cancel" else MediaError
    with Path(options.target).open("rb"), pytest.raises(error) as caught:
        exporter.export(plan, options, progress.append,
                        lambda: fault == "cancel" and 99 in progress)
    if fault == "space":
        assert "空间" in str(caught.value)
    elif fault == "process":
        assert "编码" in str(caught.value)
    else:
        assert 99 in progress
    assert 100 not in progress
    assert {p: digest(p) for p in media_tmp.iterdir()} == before


def test_confirmed_replace_is_real_mp4(job, media_tmp):
    plan, options = job
    exporter = FFmpegExporter()
    identity = exporter.inspect_target(options)
    result = exporter.export(
        plan, replace(options, overwrite=True, confirmed_identity=identity),
    )
    count = subprocess.check_output([
        "ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
        "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", result.path,
    ])
    assert int(count) == result.frame_count == 15
    assert not list(media_tmp.glob(".football-*"))
