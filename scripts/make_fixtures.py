"""在仓库外生成 M1 的五份 H.264 样本，拒绝覆盖现有文件。

画面上方四分之一排布 20 个等宽黑白栏，白色为 1，低位在左。
前 4 位是来源 ID，后 16 位是从 0 开始的显示帧号，VFR 丢帧后才编号。
sync 首帧 PTS 为 2 秒，按视频相对时轴在 1、4、7 秒各闪光、蜂鸣 100 ms。
"""

import argparse
from pathlib import Path
import subprocess


# 来源 ID、画幅、输入帧率、时长（秒）。长片只降分辨率和帧率。
SAMPLES = {
    "A": (1, "320x180", 30, 170),
    "B": (2, "240x180", 25, 10),
    "long": (3, "160x90", 10, 5400),
    "vfr": (4, "320x180", 30, 6),
    "sync": (5, "320x180", 30, 8),
}


def _barcode(source_id: int) -> list[str]:
    filters = ["drawbox=0:0:iw:ih/4:black:t=fill"]
    for i in range(20):
        if i < 4 and not source_id & (1 << i):
            continue
        bar = f"drawbox=iw*{i}/20:0:iw/20:ih/4:white:t=fill"
        if i >= 4:
            bar += f":enable='bitand(n,{1 << (i - 4)})'"
        filters.append(bar)
    return filters


def _generate(name: str, path: Path) -> None:
    source_id, size, fps, seconds = SAMPLES[name]
    pattern = "color=black:" if name in ("long", "sync") else "testsrc2="
    video = f"{pattern}s={size}:r={fps}:d={seconds}"
    filters = []
    if name == "vfr":
        filters.append("select='lt(mod(n,3),2)'")
    if name == "sync":
        filters.append(
            "drawbox=0:0:iw:ih:white:t=fill:enable='lt(mod(n+60,90),3)'"
        )
    filters.extend(_barcode(source_id))

    command = [
        "ffmpeg", "-v", "error", "-nostdin", "-n",
        "-f", "lavfi", "-i", video,
    ]
    if name in ("A", "sync"):
        # 与闪光同源的整数周期，48000 Hz 下每 144000 样本发声 4800 个样本。
        audio = (
            "aevalsrc='0.75*sin(2*PI*1000*n/48000)"
            "*lt(mod(n+96000,144000),4800)'"
            f":s=48000:d={seconds}"
        )
        command.extend(["-f", "lavfi", "-i", audio, "-c:a", "aac"])
    else:
        command.append("-an")
    command.extend([
        "-vf", ",".join(filters), "-fps_mode", "passthrough",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-threads:v", "2", "-crf", "18", "-sc_threshold", "0",
        "-g", "300" if name == "long" else str(fps * 2),
    ])
    if name == "sync":
        command.extend(["-output_ts_offset", "2"])
    subprocess.run([*command, str(path)], check=True)


def make_fixtures(directory: Path) -> dict[str, Path]:
    """生成并返回五个样本路径，路径冲突或 FFmpeg 失败时抛出异常。"""
    directory = directory.resolve()
    if directory.is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("请指定仓库外的临时目录，避免将视频写入仓库")
    directory.mkdir(parents=True, exist_ok=True)
    paths = {name: directory / f"{name} 样本.mp4" for name in SAMPLES}
    for path in paths.values():
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"拒绝覆盖已有样本，请选择新目录：{path}")
    for name, path in paths.items():
        _generate(name, path)
    return paths


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="仓库外的临时目录")
    args = parser.parse_args()
    try:
        for key, file in make_fixtures(args.directory).items():
            print(f"{key}  {file}")
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.error(f"样本生成失败，请检查 FFmpeg 及目录后重试。{error}")
