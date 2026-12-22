# V0.1 系统架构

Windows 离线单进程桌面应用。Python ≥3.11，PySide6 Widgets，SQLite 文件项目，播放和导出相互独立。[规格](01_SPEC_V0.1.md)定义行为，[SQL](03_SCHEMA.sql)定义存储。

## 1. 组件与依赖

箭头表示导入或调用方向。虚线表示实现核心层协议，实例由入口注入。

```mermaid
flowchart TB
    Main["app.__main__ 组装入口"] --> UI["ui 窗口与控制器"]
    Main --> Store["storage 项目与偏好仓库"]
    Main --> Media["media 探测、播放与导出"]
    UI --> Core["core 用例、领域模型与协议"]
    Store -.-> Core
    Media -.-> Core
    Store --> DB[("SQLite 项目库与用户偏好库")]
    Media --> Player{"PlayerBackend"}
    Player -->|DLL 可用| MPV["python-mpv / libmpv"]
    Player -->|自动降级| Qt["QtMultimedia / FFmpeg"]
    Media --> Probe["ffprobe 素材探测与验片"]
    Media --> Worker["ffmpeg 子进程"]
    Worker --> Temp["同目录临时 MP4"]
    Temp -->|校验通过并原子替换| Out["成片"]
```

| 位置 | 负责 | 允许依赖及禁止事项 |
| --- | --- | --- |
| `src/app/core/` | 实体、命令、截断、筛选、排序、重叠、导出计划，定义 `Protocol` | 仅 Python 标准库的纯逻辑，不导入 PySide6、mpv、SQLite、子进程、其它应用层或访问文件 |
| `src/app/storage/` | SQLite 连接、版本、事务、实体映射、全局偏好 | 依赖 core 与标准库，不操作 UI、播放器或编码 |
| `src/app/media/` | 文件识别、探测、帧定位、后端适配、导出和校验 | 依赖 core 和媒体工具。Qt 限于播放适配与视频输出桥接，不读取项目库、不引用窗口 |
| `src/app/ui/` | Widgets、焦点、快捷键、控制器、预览调度与进度 | 依赖 core、PySide6。通过注入的协议调用服务，禁写 SQL 或拼 FFmpeg 命令 |
| `src/app/__main__.py` | 找到资源、初始化环境、选择实现、组装依赖、关闭资源 | 唯一跨层组装点。包 `__init__.py` 不触发 Qt 或 DLL 加载 |

主线程仅处理界面和有线程归属的 Qt 播放对象。文件摘要、探测、逐帧辅助解码、保存及导出放工作线程或子进程。SQLite 连接在使用线程内创建和关闭。后台通知带任务号、素材标识和请求序号，经排队信号回主线程，忽略已取消、已换片或已关闭任务的迟到回调。

## 2. 同一套时间与数据契约

- `Asset` 持有本地路径、内容标识和媒体信息。`Event` 锚定 `(asset_id, at_ms)`，通过 `event_players` 关联零到多个球员。`Clip` 独立保存同素材的 `[start_ms, end_ms)`，手选时 `event_id` 为空。`PlaylistItem` 仅引用片段并给出顺序。
- 打标时一次读取已呈现的位置和对应素材，核心层按设置截断并同时生成事件与片段。显示位置来自播放器，数据库与导出以已确认的整数边界为准。筛选产生视图，重排修改引用，修改片段不改事件时刻。
- `ReviewPlan` 是按位置排好的不可变快照。逐项含片段 ID、素材 ID、路径、身份、音轨信息、入出点。单段计划只含一项。预览和导出共用构造器，导出启动后冻结本次快照，后续修改不能渗入正在运行的任务。总时长是每段长度之和，重叠照计。
- 所有时间与时长使用 `int` 毫秒，区间左闭右开。`ffprobe` 读取视频显示时间戳（PTS）及有理数时基 `n/d`，以首个视频显示 PTS 为原点。对非负相对时戳 `p`，显示位置取 `(p*n*1000)//d`，片尾按最后一帧结束向上取整。缺时长时探测末端，无法可靠判定则拒绝。起止比较使用整数交叉相乘，选帧不得累加近似帧长。
- 仅在媒体接口边界换单位。libmpv 的秒值立即按十进制文本转整数毫秒，向外请求由商和余数格式化为精确三位小数文本，或按目标 API 最后一步转换。禁止浮点秒参与内部运算或落库。UTC 创建时间取 `time_ns() // 1_000_000`。

## 3. 双播放后端

`core/ports.py` 定义 `PlayerBackend`。两个实现共用以下语义，均支持解绑和释放视频输出。

| 接口 | 契约 |
| --- | --- |
| `load(asset)`、`close()` | 异步加载，报告 ready、duration_ms、失败原因。关闭可重复调用 |
| `play()`、`pause()`、`set_rate(num, den)` | 统一播放状态和有理数倍速 |
| `seek_ms(target_ms)`、`step_frame(direction)` | 定位完成回报实际帧位置，逐帧先暂停，方向为 ±1 |
| `position_ms()` 和通知 | 返回当前已确认位置，通知位置、状态、结束与错误，均关联本次加载序号 |

1. 启动时在首次加载 Qt Multimedia 前设置 `QT_MEDIA_BACKEND=ffmpeg`。检测应用受信目录与 PATH 中的 `libmpv-2.dll`、`mpv-2.dll`。独立于系统环境，只调整当前进程的查找路径。
2. 有可加载 DLL 时延迟导入 `mpv`，初始化 `MpvBackend`。无 DLL、架构不符、绑定缺失或初始化失败时释放半成品，记录原因，自动改用 `PySide6.QtMultimedia` 的 `QMediaPlayer`、`QAudioOutput` 与视频输出。界面显示实际后端。两者都失败时提示修复并保留项目编辑能力。参考 [Qt 后端选择](https://doc.qt.io/qt-6/qtmultimedia-index.html#changing-backends) 与 [播放器时间接口](https://doc.qt.io/qtforpython-6/PySide6/QtMultimedia/QMediaPlayer.html)。
3. 普通拖动合并过期定位请求。暂停精调按实际相邻显示 PTS，从前一关键帧向后解码。后端不能准确步进时，使用 `ffprobe` 局部索引和 `ffmpeg` 解码静帧校准，恢复播放前同步位置。变帧率不能固定加减 33 ms。
4. 连播按计划切换，异源先加载，等 ready 后定位，在入点确认后播放，到排他出点停止该项并推进。最后一项结束后清空预览状态。出错停在故障项。原片倍速、暂停时间和循环状态均不写进计划。

## 4. 项目与恢复

- `docs/03_SCHEMA.sql` 是唯一建库脚本。源码从仓库定位，离线包带同一相对资源，启动不依赖当前工作目录。每项目一个本地 `.fproj`。`%LOCALAPPDATA%\FootballReview\settings.sqlite` 复用此脚本，但只使用 `app_settings` 作为本机时间窗覆盖。项目库的该表留空且不读取。无覆盖时使用规格表，恢复默认即删除对应行。
- 打开或创建项目时按规范路径及文件身份排除偏好库。每连接在事务外开启并检查 `foreign_keys=ON`，文件库检查 `journal_mode=WAL`，写连接设 `synchronous=FULL`。新空库一次执行脚本，失败立即回滚。已存在的库先读 `user_version`，未知库或高版本不写，旧版先用 SQLite Backup API 备份，逐级事务迁移并校验后升版。参考 [SQLite PRAGMA](https://www.sqlite.org/pragma.html) 与 [WAL 文件管理](https://www.sqlite.org/wal.html)。
- 手动保存时校验内存快照，用 `BEGIN IMMEDIATE` 单事务更新，按外键顺序写入。重排时清空并重插 `playlist_items` 的连续序号，读时 `ORDER BY position`。禁用会触发级联删除的 `INSERT OR REPLACE` 更新父行。提交成功才清除对应编辑版本的未保存状态。失败显式回滚，禁止删除或单独复制活跃库的 WAL 文件。
- 首次保存到新路径用同目录临时库，提交、检查、完成 WAL 检查点并关闭全部连接后才发布，禁止覆盖既有项目。重开先验证结构与外键，再切换工作区。原片失联不删条目。后台探测、比对文件大小、SHA-256 和媒体元数据，Relink 仅改通过验证的路径，沿用原 ID。

## 5. FFmpeg 导出管线

**准备 → 规范化 → 拼接与编码 → 验片 → 发布**。导出器接收计划、目标路径、受保护路径快照与进度/取消通道。快照独立于入选清单，包含项目内所有原片、项目库和偏好库。任务期间禁止变更素材关联与项目路径。任一播放后端均走同一管线。

1. **预检**。验证计划非空、边界有效、所需素材身份未变、编码器和剩余空间可用。按素材分组检查重叠并取得用户决定。规范化目标及所有原片和项目路径，解析大小写、符号链接和目录别名，对已有文件用 `samefile` 检查硬链接。命中受保护文件立即拒绝。已有普通目标需确认，记录其当时身份。
2. **解码与裁切**。将参数列表交给 `subprocess.Popen`，`shell=False`，路径独立传参。按需从前一关键帧解码，以原始视频时间轴的整数界限执行 `trim` / `atrim`，保留时间原点与 seek 偏移。每段用 `setpts` / `asetpts` 归零并保留音画相对位置。不能只按关键帧切割或用 `-c copy`。
3. **统一画面**。按显示宽高比缩放、补黑边到 1920×1080，方形像素，30 fps、`yuv420p`。以累计时长 `T_ms` 的 `(T_ms*30+500)//1000` 之差分配每段输出帧数，避免逐段舍入漂移。只在段内按显示时间采样。无可用画面或不足一个输出帧时提示调整该段。
4. **统一音频**。全无轨时只拼视频并传 `-an`。其余计划每段都供给 48 kHz 双声道音频。有轨取首轨，按视频起点保留延时，重采样、裁切并补足首尾，实际解码错误仍失败。无轨用 `anullsrc=r=48000:cl=stereo` 生成，按 `48 × 段长毫秒` 限定样本数后归零，绝不拼无限静音。
5. **拼接与编码**。按清单分别以 `concat` 拼规范化视频和音频，避免每段因较长的流而反复填充。单段可省拼接。映射输出流后一次编码，固定 `-c:v libx264 -pix_fmt yuv420p -movflags +faststart`，有音频加 `-c:a aac -ar 48000 -ac 2`。使用独占临时目录或文件防止同名竞争，输出为目标同目录随机临时 `.mp4`。参考 [FFmpeg 滤镜](https://ffmpeg.org/ffmpeg-filters.html#concat) 与 [MP4 封装](https://ffmpeg.org/ffmpeg-formats.html#mov_002c-mp4_002c-ismv)。
6. **进度与退出**。`-nostdin -progress pipe:1`，以 `out_time_us // 1000` 对比总毫秒，持续读 stderr 并保留错误摘要。取消先终止、超时再强制结束并等待回收。进度在发布后才达 100%。
7. **发布**。仅当退出码为 0、文件非空、`ffprobe` 核验流和时长通过、仍未取消时才可发布。关闭句柄，再核对原片保护和目标身份。目标新增或变化则中止，已确认替换用 `os.replace`，Windows 新目标用同卷不覆盖式原子重命名。失败保留原片及旧成片，仅清理本任务临时物并提示原因。

## 6. 演进边界

V0.2 在计划项之间增加定格项及绘图图层，单独计算合成时间，保留原事件时间。V0.3 增加关键帧、插值和多轨渲染，沿用素材 ID、整数毫秒和计划快照。新结构通过版本迁移引入。V0.1 不建空业务表，不引入跟踪模型或渲染框架。
