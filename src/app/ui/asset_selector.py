"""项目素材清单，按导入顺序显示，每份原片使用自己的时间轴。"""

from collections import Counter
from pathlib import Path

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QComboBox, QSizePolicy

from app.core.models import Project


def asset_labels(project: Project) -> dict[int, str]:
    """同名（含大小写别名）时显示完整路径。"""
    names = Counter(Path(a.path).name.casefold() for a in project.assets)
    labels = {}
    for asset in project.assets:
        name = Path(asset.path).name
        labels[asset.asset_id] = asset.path if names[name.casefold()] > 1 else name
    return labels


class AssetSelector(QComboBox):
    """currentIndexChanged 仅在用户切换素材时交由控制器处理。"""

    def __init__(self) -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setPlaceholderText("选择比赛录像")
        self.setMinimumWidth(100)

    def populate(self, project: Project) -> None:
        """更新所有条目，不发出换片请求。"""
        with QSignalBlocker(self):
            self.clear()
            for key, label in asset_labels(project).items():
                self.addItem(label, key)

    def display(self, asset_id: int | None) -> None:
        """标出自动切换后的当前素材。"""
        with QSignalBlocker(self):
            self.setCurrentIndex(self.findData(asset_id))
            self.setToolTip(self.currentText())
