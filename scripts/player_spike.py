"""M1 验证窗口。可传入单个本地文件，也可在窗口内选择。"""

import argparse
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
import sys

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from app.core.models import Asset, MediaError, PlayerEvent
from app.core.timebase import format_time
from app.media.player_factory import create_player
from app.media.probe import probe

RATES = ((1, 2), (1, 1), (3, 2), (2, 1))


def _read_asset(number: int, path: Path) -> Asset:
    source = path.resolve(strict=True)
    return Asset(number, str(source), probe(source))


class PlayerSpike(QWidget):
    """只读打开素材。探测、文件摘要和静帧解码都在工作线程执行。"""

    _probed = Signal(int, object)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("足球复盘 · M1 播放验证")
        self.resize(960, 680)
        self.player = create_player(self._on_event)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="probe")
        self._probed.connect(self._accept_probe, Qt.ConnectionType.QueuedConnection)
        self._job: Future | None = None
        self._serial = 0
        self._closed = False
        self._playing = False
        self._duration_ms = 0

        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        layout.addLayout(header)
        choose = QPushButton("选择本地视频…")
        choose.clicked.connect(self._choose)
        header.addWidget(choose)
        info = self.player.info
        backend = QLabel(f"播放后端　{info.name}")
        backend.setToolTip(info.reason or info.dll_path)
        header.addWidget(backend)
        self.filename = QLabel()
        self.filename.setTextFormat(Qt.TextFormat.PlainText)
        header.addWidget(self.filename, 1)
        layout.addWidget(self.player.widget, 1)
        self.clock = QLabel()
        self.clock.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.clock.setStyleSheet("font-size: 16px; font-weight: 600")
        layout.addWidget(self.clock)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setEnabled(False)
        self.slider.setTracking(False)
        self.slider.sliderMoved.connect(
            lambda value: self.status.setText(f"松开定位到 {format_time(value)}")
        )
        self.slider.valueChanged.connect(self._seek)
        layout.addWidget(self.slider)

        self.controls = QWidget()
        row = QHBoxLayout(self.controls)
        row.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.controls)
        self.toggle = QPushButton("播放")
        self.toggle.clicked.connect(self._toggle)
        row.addWidget(self.toggle)
        for label, delta in (("后退 5 秒", -5000), ("前进 5 秒", 5000)):
            button = QPushButton(label)
            button.clicked.connect(
                lambda checked=False, offset=delta:
                self._seek(self.player.position_ms() + offset)
            )
            row.addWidget(button)
        self.frame_buttons = []
        for label, direction in (("上一帧", -1), ("下一帧", 1)):
            button = QPushButton(label)
            button.clicked.connect(
                lambda checked=False, step=direction: self.player.step_frame(step)
            )
            row.addWidget(button)
            self.frame_buttons.append(button)
        self.rate = QComboBox()
        self.rate.addItems(["0.5×", "1×", "1.5×", "2×"])
        self.rate.setCurrentIndex(1)
        self.rate.currentIndexChanged.connect(self._rate)
        row.addWidget(self.rate)
        row.addStretch()
        self.target = QSpinBox()
        self.target.setSuffix(" ms")
        row.addWidget(self.target)
        jump = QPushButton("跳转")
        jump.clicked.connect(lambda: self._seek(self.target.value()))
        row.addWidget(jump)
        self.controls.setEnabled(False)
        self.status = QLabel(info.reason or info.dll_path)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self._clock(0)

    def _choose(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "打开比赛录像", "", "视频 (*.mp4 *.mkv *.mov *.avi);;所有文件 (*)"
        )
        if path:
            self.open_path(Path(path))

    def open_path(self, path: Path) -> None:
        """替换未完成的请求，读取失败时在状态栏显示恢复建议。"""
        if self.controls.isEnabled():
            self.player.pause()
        self._serial += 1
        number = self._serial
        if self._job is not None:
            self._job.cancel()
        self.slider.setEnabled(False)
        self.controls.setEnabled(False)
        self.filename.setText(path.name)
        self.filename.setToolTip(str(path))
        self.status.setText("正在探测视频和计算整文件 SHA-256…")
        self._job = self._pool.submit(_read_asset, number, path)
        self._job.add_done_callback(
            lambda future: self._probed.emit(number, future)
        )

    @Slot(int, object)
    def _accept_probe(self, number: int, job: Future) -> None:
        if self._closed or number != self._serial:
            return
        self._job = None
        try:
            self.player.load(job.result())
        except (OSError, MediaError) as exc:
            self.status.setText(f"打开失败，请检查文件后重新选择。{exc}")

    def _rate(self, index: int) -> None:
        self.player.set_rate(*RATES[index])

    def _toggle(self) -> None:
        if self._playing:
            self.player.pause()
        else:
            self.player.play()

    def _seek(self, target_ms: int) -> None:
        self.player.seek_ms(target_ms)

    def _clock(self, ms: int) -> None:
        self.clock.setText(
            f"{format_time(ms)}  /  {format_time(self._duration_ms)}"
            f"　　 PTS {ms} ms"
        )
        if not self.slider.isSliderDown():
            self.slider.blockSignals(True)
            self.slider.setValue(ms)
            self.slider.blockSignals(False)

    def _on_event(self, event: PlayerEvent) -> None:
        if self._closed or event.asset_id != self._serial:
            return
        kind = event.kind
        if kind == "ready":
            self._duration_ms = event.duration_ms
            self.target.setRange(0, event.duration_ms)
            self.slider.setRange(0, event.duration_ms)
            self._rate(self.rate.currentIndex())
        if kind in {"ready", "loading", "error"}:
            self.controls.setEnabled(kind == "ready")
            self.slider.setEnabled(kind == "ready")
        if kind in {"playing", "paused", "ended", "loading", "error"}:
            self._playing = kind == "playing"
            self.toggle.setText("暂停" if self._playing else "播放")
        if kind in {"ready", "seeking", "seeked"}:
            for button in self.frame_buttons:
                button.setEnabled(kind != "seeking")
        if kind != "position":
            self.status.setText({
                "loading": "正在加载视频…", "ready": "已就绪，当前暂停",
                "seeking": "正在按显示时间戳定位…", "seeked": "静帧已校准",
                "playing": "正在播放", "paused": "已暂停", "ended": "已到片尾",
                "error": event.detail,
            }[kind])
        self._clock(event.position_ms)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)
        self.player.close()
        super().closeEvent(event)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", nargs="?", type=Path)
    args = parser.parse_args()
    app = QApplication([sys.argv[0]])
    try:
        window = PlayerSpike()
    except MediaError as exc:
        QMessageBox.critical(None, "无法初始化播放器", str(exc))
        return 1
    window.show()
    if args.video is not None:
        window.open_path(args.video)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
