"""仅从目录包和系统目录取程序，在独立中文工作目录运行。"""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess

import pytest


@pytest.mark.packaged
@pytest.mark.gui
@pytest.mark.media
def test_offline_qt_goal(media_tmp):
    bundle = Path(__file__).resolve().parents[2] / "dist/FootballReview"
    executable = bundle / "FootballReview.exe"
    internal = bundle / "_internal"
    assert executable.is_file()
    assert (internal / "docs/03_SCHEMA.sql").is_file()
    assert (internal / "THIRD_PARTY_NOTICES.txt").stat().st_size > 100
    font = internal / "fonts/NotoSansSC-VF.ttf"
    assert font.is_file() and font.stat().st_size > 0
    license_file = internal / "licenses/fonts/OFL-1.1.txt"
    assert "SIL OPEN FONT LICENSE Version 1.1" in license_file.read_text(encoding="utf-8")
    assert list(internal.rglob("ffmpegmediaplugin.dll"))
    assert not list(bundle.rglob("*mpv-2.dll"))
    root = Path(os.environ["SystemRoot"])
    env = {key: os.environ[key] for key in (
        "SystemRoot", "WINDIR", "TEMP", "TMP", "COMSPEC",
    ) if key in os.environ}
    env.update(PATH=os.pathsep.join(map(str, (root / "System32", root))),
               LOCALAPPDATA=str(media_tmp / "本机 用户"), USERPROFILE=str(media_tmp))
    source = media_tmp / "上半场 测试.mp4"
    out = media_tmp / "冒烟 结果"
    subprocess.run([
        internal / "ffmpeg.exe", "-nostdin", "-v", "error", "-f", "lavfi",
        "-i", "testsrc2=size=160x90:rate=30:duration=170,"
        "drawbox=0:8:160:74:0x34842a:t=fill,drawbox=76:30:8:28:blue:t=fill", "-f", "lavfi",
        "-i", "sine=frequency=880:duration=170", "-c:v", "libx264",
        "-preset", "ultrafast", "-c:a", "aac", source,
    ], cwd=media_tmp, env=env, timeout=90, check=True)
    result = subprocess.run([executable, "--smoke", source, out], env=env,
                            cwd=media_tmp, capture_output=True, timeout=180)
    report = out / "result.json"
    assert report.is_file(), (result.returncode, result.stderr)
    info = json.loads(report.read_text(encoding="utf-8"))
    assert result.returncode == 0, info
    assert info["backend"] == "Qt FFmpeg" and "未发现 DLL" in info["reason"]
    assert info["position_ms"] == 161000
    assert info["font_family"] == "Noto Sans SC" and info["chinese_glyphs"]
    assert Path(info["font_path"]).samefile(font)
    with closing(sqlite3.connect((out / "goal.fproj").as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert db.execute("SELECT at_ms,event_type FROM events").fetchall() == [(161000, 6)]
        assert db.execute("SELECT start_ms,end_ms FROM clips").fetchall() == [(149000, 166000)]
        assert db.execute(
            "SELECT at_ms,duration_ms,enabled FROM freeze_frames"
        ).fetchall() == [(157000, 3000, 1)]
        rows = db.execute(
            "SELECT shape_type,geometry_json,freeze_id,visible FROM annotations ORDER BY z_index"
        ).fetchall()
        freeze_id, = db.execute("SELECT id FROM freeze_frames").fetchone()
        assert [(kind, key, visible) for kind, _, key, visible in rows] == [
            ("text", freeze_id, 1), ("ellipse", freeze_id, 1),
        ]
        assert json.loads(rows[0][1])["text"] == "前插接应"
    data = json.loads(subprocess.check_output([
        internal / "ffprobe.exe", "-v", "error", "-count_frames",
        "-show_streams", "-show_format", "-of", "json", out / "goal.mp4",
    ], env=env, cwd=media_tmp, timeout=60))
    video, audio = data["streams"]
    assert int(video["nb_read_frames"]) == 600
    assert data["format"]["duration"] == video["duration"] == "20.000000"
    assert (video["width"], video["height"], video["pix_fmt"]) == (1920, 1080, "yuv420p")
    assert (video["codec_name"], video["avg_frame_rate"]) == ("h264", "30/1")
    assert (audio["codec_name"], audio["sample_rate"], audio["channels"]) == ("aac", "48000", 2)
    # 成片第 9 秒位于 [8, 11) 定格内。实际解码确认文字和圆环已经烧录，蓝色球衣未被覆盖。
    pixels = subprocess.check_output([
        internal / "ffmpeg.exe", "-nostdin", "-v", "error", "-ss", "9",
        "-i", out / "goal.mp4", "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo",
        "pipe:1",
    ], env=env, cwd=media_tmp, timeout=60)

    def yellow(x, y):
        offset = (1920 * y + x) * 3
        r, g, b = pixels[offset:offset + 3]
        return r > 180 and g > 150 and b < 120

    assert sum(yellow(x, y) for y in range(162, 240) for x in range(192, 350)) > 100
    assert yellow(960, 778) and pixels[(1920 * 648 + 960) * 3 + 2] > 180
    assert not list(out.glob(".football-*"))
    print(info, "schema=2 WAL", video["duration"], video["nb_read_frames"], audio["codec_name"])
