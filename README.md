# Football Review（足球复盘软件 V0.1）

面向足球教练与视频分析人员的 Windows 离线桌面工具。观看比赛录像时可按数字键一键标记关键回合，赛后按球队、球员与事件类别筛选并微调片段边界，将上下半场的回合编排为一条集锦，支持跨文件连播与一键导出高兼容 MP4。

- 详细操作教程见 [使用说明书](docs/USER_MANUAL_V0.1.md)
- 功能定义与快捷键规范见 [功能规格](docs/01_SPEC_V0.1.md)
- 系统分层与音视频管线见 [系统架构](docs/02_ARCHITECTURE.md) 与 [数据库结构](docs/03_SCHEMA.sql)

## 界面预览

![足球复盘软件 V0.1 主界面](docs/assets/screenshot_main.jpg)

## 核心特性

- **原片只读与多素材支持**：支持单场比赛导入多份录像（如上下半场），各自独立计时，绝不修改或覆盖原片。
- **低延迟流畅播放**：优先使用 `libmpv`（检测到 `libmpv-2.dll` / `mpv-2.dll` 时自动启用），无 DLL 时自动降级为 `PySide6.QtMultimedia`（FFmpeg 后端）；进度条支持点击直达与实时跟手拖动，暂停时支持按真实时间戳逐帧精调。
- **高效事件打标与球员联想**：内置 10 类常用足球事件（`1`–`9`、`0` 快捷键）与可自定义前后时间窗，支持多球员关联、本场跨半场号码/姓名联想及防误触焦点保护。
- **所见即所得剪辑与导出**：片段库与集锦分离，支持 `I`/`O` 入出点微调、手动选段、拖动排序与跨素材 `1×` 连播；统一重编码导出 `1920×1080`、`30 fps`、`H.264（yuv420p）`、`faststart` MP4，兼容手机、微信与各类桌面播放器，支持有声/无声片段混合自动补静音。
- **可靠项目存储与原片重连**：单文件 `.fproj`（SQLite WAL 模式）持久化项目数据；原片移动或改名后可通过 SHA-256 与媒体元数据严格核验重新关联。

## Windows 离线运行

将构建产物 `dist\FootballReview\` 整个目录复制到目标电脑（支持含空格和中文路径，保留同级 `_internal` 目录），直接双击 **`FootballReview.exe`** 即可运行，无需安装 Python、mpv 或配置环境变量。

- **自定义事件时间窗**：在菜单 `设置 → 事件时间窗…` 调整各类事件前/后取秒数，配置保存在 `%LOCALAPPDATA%\FootballReview\settings.sqlite`，跨项目仅影响后续新标记。
- **原片移动重连**：原片移动或改名后仍可打开项目查看与编辑资料，通过菜单 `项目 → 重新关联素材…` 指定新路径并校验恢复。

## 从源码运行

环境要求：Windows 64 位、Python ≥ 3.11、PATH 中包含 `ffmpeg.exe` 与 `ffprobe.exe`（支持 `libx264`、`aac`、`anullsrc`）。

```powershell
# 1. 创建并激活虚拟环境
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. 安装依赖
pip install -e .

# 3. 启动应用
python -m app
```

如需自行构建 Windows 离线目录包，安装打包依赖后执行构建脚本：

```powershell
pip install -e ".[bundle]"
& .\scripts\build_windows.ps1
```

## 仓库结构

| 路径 | 说明 |
| --- | --- |
| [使用说明书](docs/USER_MANUAL_V0.1.md) | 教练 7 步实战指南、全量快捷键速查与常见问题 |
| [功能规格](docs/01_SPEC_V0.1.md) · [系统架构](docs/02_ARCHITECTURE.md) · [数据库结构](docs/03_SCHEMA.sql) | 模块边界、播放/导出管线与 SQLite 表契约 |
| `src/app/{core,storage,media,ui}/` | 领域核心逻辑、SQLite 存储、音视频播放与导出、PySide6 界面 |
| `scripts/` | Windows 离线打包脚本、PyInstaller 配置与第三方许可声明 |
| `tests/` | 单元测试、媒体集成测试与界面端到端测试 |
