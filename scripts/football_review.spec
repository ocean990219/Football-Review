# -*- mode: python ; coding: utf-8 -*-
"""Windows onedir. Use build_windows.ps1 to resolve the Gyan tools and label font."""

from importlib.metadata import distribution
import os
from pathlib import Path
import sys

import PySide6


scripts = Path(SPECPATH)
root = scripts.parent
qt = Path(PySide6.__file__).parent
ffmpeg = Path(os.environ["FR_FFMPEG"])
ffprobe = Path(os.environ["FR_FFPROBE"])
font = Path(os.environ["FR_FONT"])


def license_file(package, filename):
    dist = distribution(package)
    return str(next(dist.locate_file(f) for f in dist.files
                    if f.name == filename and "licenses" in f.parts))


python_license = next(
    p for p in (Path(sys.base_prefix) / "LICENSE_PYTHON.txt",
                Path(sys.base_prefix) / "LICENSE.txt") if p.is_file()
)
data = [
    (str(root / "docs/03_SCHEMA.sql"), "docs"),
    (str(scripts / "THIRD_PARTY_NOTICES.txt"), "."),
    (str(scripts / "LGPL-3.0.txt"), "licenses"),
    (str(font), "fonts"),
    (str(scripts / "OFL-1.1.txt"), "licenses/fonts"),
    (str(python_license), "licenses/python"),
    (license_file("pyinstaller", "COPYING.txt"), "licenses/pyinstaller"),
    (license_file("python-mpv", "LICENSE.GPL"), "licenses/python-mpv"),
    (license_file("python-mpv", "LICENSE.LGPL"), "licenses/python-mpv"),
    (str(ffmpeg.parent.parent / "LICENSE"), "licenses/ffmpeg"),
    (str(ffmpeg.parent.parent / "README.txt"), "licenses/ffmpeg"),
    (str(ffmpeg), "."),
    (str(ffprobe), "."),
]
plugin = "plugins/multimedia/ffmpegmediaplugin.dll"
binaries = [(str(qt / plugin), "PySide6/plugins/multimedia")]
for library in ("avcodec", "avformat", "avutil", "swresample", "swscale"):
    binaries.extend((str(path), "PySide6") for path in qt.glob(library + "-*.dll"))

analysis = Analysis(
    [str(root / "src/app/__main__.py")],
    pathex=[str(root / "src")],
    binaries=binaries,
    datas=data,
    hiddenimports=["PySide6.QtMultimedia", "mpv"],
    excludes=["PySide6.QtTest", "pytest"],
)
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz, analysis.scripts, [], exclude_binaries=True, name="FootballReview",
    debug=False, strip=False, upx=False, console=False,
)
bundle = COLLECT(
    exe, analysis.binaries, analysis.datas,
    strip=False, upx=False, name="FootballReview",
)
