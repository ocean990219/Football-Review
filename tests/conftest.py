"""媒体测试才创建临时目录，核心测试无需安装或初始化播放器。"""

from collections.abc import Iterator
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4

import pytest


@pytest.fixture(scope="session")
def media_workspace() -> Iterator[Path]:
    # Windows 3.13 的 0700 私有 ACL 会阻止受限进程访问刚创建的目录。
    # 使用系统临时目录继承的权限，在独占的随机目录下隔离每次测试。
    parent = Path(tempfile.gettempdir()).resolve()
    root = parent / f"足球 M1 {uuid4().hex}"
    if root.is_relative_to(Path(__file__).resolve().parents[1]):
        pytest.fail("请将系统临时目录设在仓库外")
    root.mkdir()
    try:
        yield root
    finally:
        if root.resolve() != root or root.parent != parent:
            pytest.fail("临时目录路径发生变化，拒绝清理")
        shutil.rmtree(root)


@pytest.fixture
def media_tmp(media_workspace: Path) -> Path:
    path = media_workspace / uuid4().hex
    path.mkdir()
    return path


@pytest.fixture(scope="session")
def samples(media_workspace: Path) -> dict[str, Path]:
    from scripts.make_fixtures import make_fixtures

    return make_fixtures(media_workspace / "合成 素材")
