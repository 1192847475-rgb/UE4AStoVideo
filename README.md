# UE4toVideo（UTV） · v5.2

把 UE 的 **Animation Sequence（AS）** 与 **Anim Montage（AM）** 批量导出成 MP4（带通知层粒子特效，可选混入通知层音效；支持重复次数与每段黑屏补齐到 0.5s 刻度），用于 Reaper 里做音效设计与时间轴对齐。
单文件绿色版：双击 `UE4toVideo.exe` 即用，原生窗口，不弹浏览器。

## 下载使用（不需要懂代码）

**[➜ 下载最新版](https://github.com/1192847475-rgb/UE4AStoVideo/releases/latest)**

取得 v5.2 本地包或已发布版本的 zip 后，解压到任意目录，双击 `UE4toVideo.exe`。
首次启动点右上角 **「自动检测 UE」**——它会读取正在运行的编辑器进程，把引擎、工程、ffmpeg 路径一次填好；
读不到再按提示手动补（见「首次使用」）。发布新版本后，点标题栏的「检查更新」即可升级。

> 下面这些内容只对**改代码的人**有用；只想用工具的话，下载上面那个 zip 就够了。
> 本仓库是**开发库**，不含 exe（11 MB 二进制不进 git），clone 下来只有源码。

| | |
|---|---|
| **开发者** | CYEK |
| **当前版本** | v5.2 |
| **适配引擎** | UE 4.26 / 4.27，4.20–4.25 实验适配（详见下方说明） |
| **输出规格** | 1280×720 或 1920×1080 / 24、30（默认）或 60 FPS / H.264 / yuv420p / CRF 18 / 可选 AAC 48k 立体声音轨（通知层音效）/ 重复 1~5 次 + 每段黑屏补齐到 0.5s 刻度 / 背景默认引擎预览天空盒 / 成片旁附 `.utv.json` CYEK Studio 联动清单 |
| **渲染路线** | SceneCapture2D 逐帧确定性渲染 + FFmpeg 编码（不依赖 MRV/MRQ，不创建关卡资产） |

## 版本日历

| 版本 | 日期 | 主题 |
|---|---|---|
| 骨架 | 2026-12-09 | 初始化工程骨架、环境探测、渲染链路打通 |
| v0.1 | 2026-12-09 | 单条 AS → MP4 跑通，批量任务清单 |
| v0.2 | 2026-12-09 | 原生窗口替代网页壳、方位角/时长/双模型修复、输出目录外置 |
| **V0.3** | **2026-12-10** | **Mesh 选择面板 + 缩略图池、机位演示动画、中断渲染、批量提示音收敛、启动不抢编辑器** |
| **V0.3.1** | **2026-12-10** | **首次使用零配置：自动生成 settings.local.json 并列出待填项；开发库/使用库分离** |
| **V0.3.2** | **2026-12-10** | **双击 `打包发布.bat` 一键打包 + 发布；打包后自动清理中间产物** |
| **V0.4.0** | **2026-12-10** | **更名 UE4AStoVideo、自定义应用图标、标题旁一键检查更新（伊蕾娜动画）、演示里加翻书 GIF、发布到 GitHub Releases（源码库与使用版正式分离）** |
| **V0.4.1** | **2026-12-11** | **应用内自动更新（下载进度 + 自动重启 + 清理旧版）、自动检测 UE、更新公告加封面图、界面底部项目主页链接、修复「读取选中 AS」误报编辑器未打开** |
| **V0.5.0** | **2026-12-17** | **通知层渲染（重大更新）：AS / AM 预览里通知触发的粒子特效与音效随成片一起输出；粒子按动画时间轴校准；Wwise 声音通知解析并混入 AAC 音轨；任务列表新增「重复」列（1~5 次）与每段黑屏补齐到 0.5s 刻度（24/30/60 自适应）** |
| **v5.1** | **2026-12-19** | **双栏渲染工作区、机位俯视图、骨架查询缓存、旧版 Python 和本地桥接适配** |
| **v5.2** | **2026-12-30** | **CYEK Studio 联动清单（.utv.json，CYEK-UTV 1.0）、背景改用引擎预览天空盒（不再是纯黑/灰背板）、AS / AM 通知层粒子与音效复测确认** |

## UE4 版本与连接方式

- 4.26 / 4.27 沿用原有远程执行流程。启用 Python Editor Script Plugin、Editor Scripting Utilities 并重启编辑器，在项目设置中启用 Python Remote Execution。
- 4.20–4.25 为实验适配。不同发行版和定制引擎暴露的接口不同，需具备选中项读取、Slate 逐帧回调、场景捕获和渲染目标导出接口。建议先用一条短动画核对画面、时长、粒子与声音。UE5 暂未适配。
- 如果编辑器没有远程执行功能，可在 UE 的“文件 → 执行 Python 脚本”中选择本工具的 `src/adapters/ue426/local_bridge.py`。看到 `Local bridge ON` 后，回到本工具自动检测 UE，再读取动画。再次运行该文件关闭桥接，退出编辑器后也会失效。只在可信的本地目录中启用，不要同时启动多个同名工程。
- 本地桥接通过工具自身的 `runtime/bridge` 交换任务，只处理读取与渲染两种请求。桥接不能补齐引擎缺失的接口，具体缺项见渲染日志。通知音效仍需工程提供对应的 Wwise 通知和音频素材。

## 主要功能

### 1. 批量导出

- 在 UE 的 Content Browser 里多选 AS 或 AM → 点「读取选中 AS / AM」→ 核对就绪的动画与 Mesh → 「开始渲染」。
- **支持 Anim Montage（AM）**：蒙太奇和 AS 一样读取、预览、试渲染、批量出片；时长按蒙太奇本身读，Mesh 自动匹配或点 Mesh 列手选（名字里没有角色名时按骨架候选列表挑）。
- 边渲边出片：一个任务渲完立刻编码成 mp4，不用等整批结束。
- 进度条与状态行显示 `第 2/6 个 · 导出帧 · 48/120 帧 · 已出片 1 个 · 总进度 37%`。
- 默认可中断、可重跑；输出目录按每条 AS 单独建子目录。

### 2. 通知层：粒子特效与音效（V0.5.0）

- **粒子特效**：AS / AM 播放时触发的粒子通知会随帧一起被拍到——`AnimNotify_PlayParticleEffect`、`REDAnimNotify_PlayParticle`、`AnimNotifyState_TimedParticleEffect` / `REDAnimNotify_TimedParticle_BodyType_C` 等状态粒子都随动画时间轴出现和消失，效果与编辑器预览一致。
- **粒子时间校准**：引擎粒子按墙钟时间推进，而渲染是逐帧步进动画时间；渲染器按实测每帧墙钟耗时给粒子组件设 `custom_time_dilation`，60fps 出片时粒子不再一闪而过，时长与预览一致。
- **音效**：渲染器把动画里的 `REDSoundAnimNotify`（`PlayEvent` / `PlayEvent3P` 等 Wwise 事件名）连同触发时间写进帧目录的 `notify_sfx.json`；出片时解析本机 Wwise 工程的 `Events` 与 `Actor-Mixer Hierarchy` XML，把事件引用到的 `Originals` 原始 WAV 按触发时间叠成与视频等长的音轨，再用 AAC 封进 MP4（`ad-delay` 对齐到毫秒级）。
- 音效走 `config/settings.local.json` 的 `audio` 段配置（见下方「配置」）。没配 `wwise_project_dir` 或目录不存在时自动只出无声视频，**不会让出片失败**；缺失/忽略的事件会在日志里汇总（Voice 动作通知、Stop 类事件、找不到的事件名）。
- 每次出片结束都会清场：通知触发的附着粒子随角色 Actor 销毁，非附着发射器（挂在 WorldSettings 下的 PSC）在清理时保留渲染开始前已经存在的组件。

### 3. 重复次数与黑屏补齐（V0.5.0）

- 任务列表「帧数」和「Mesh」之间新增「重复」列，默认 `1`，点数字后的 `▾` 弹出 `1~5` 次选择。
- `1` 次表示只渲染一遍该动画（画面内容与原来一致，末尾仍按下面的算法补黑屏到 0.5 秒刻度）；`>1` 表示把一模一样的「动画 + 黑屏补齐」依次排 N 遍放进同一个 MP4。
- **黑屏对齐算法**：每段动画的实际时长向上补到最近的 0.5 秒刻度（整数或 x.5），差出来的时间用纯黑帧接在动画后面：
  - `2.33s → 2.5s`（补约 0.17s 黑屏）、`2.8s → 3.0s`（补 0.2s 黑屏）；`2.5s`、`2.0s` 已在刻度上，不补黑屏；
  - 帧数按所选帧率自适应：24 / 30 / 60 fps 下 0.5 秒分别是 12 / 15 / 30 帧，动画帧数、黑屏帧数、成片总帧数全部精确对齐，不会出现半帧拖尾；默认帧率 30；
  - 每个重复段都按「动画 → 黑屏」排列，所以成片总时长 = 重复次数 × 每段刻度时长（如 2.33s 动画重复 3 次 → 每段 2.5s，成片 7.5s）。
- 重复与黑屏在编码阶段完成：动画只渲染一次，重复段复用同一批帧（硬链接，不重复占盘、不增加渲染时间）；通知层音效也会随每段重复，音轨总长对齐成片总时长（黑屏段为静音）。

### 4. 机位与构图

- 8 档机位预设（对齐预览 / 原地表演 / 3/4 侧前 / 纯侧面 / 俯视 / 特写 / 广角 …），一键套用。
- 手动可调：方位角 `az`、仰角 `el`、视野角 `fov`、留白 `margin`、根位移 `raw`、跟随 `follow`、自动拟合开关。
- 俯视图显示水平机位，侧视图沿拍摄方向显示高度。3D 场景中，蓝色为相机，橙色为角色。左键拖动旋转，中键或右键拖动平移，滚轮缩放，双击或按 R 复位。观察操作不会改动导出参数。
- 点击「3D ↗」或标题旁的问号放大观察。参数和预设旁的问号会打开空间与 16:9 镜头对照演示。支持暂停、拖动进度、重播和切换模式。教学模型用来说明机位原理，实际成片会根据资产包围盒和工程朝向自动构图。
- 「操作演示」包含 9 个步骤，可回看上一步或按 Esc 退出。
- 自动检测优先读取编辑器启动参数。参数缺失时，使用引擎路径、窗口标题和本次 UE 日志核实工程。无法确认时可补选缺少的文件，取消会保留原配置。

### 5. Mesh 选择 + 缩略图预渲染

- 每条 AS 可单独指定要渲染的 Mesh（`SK_xxx`），点「选择 Mesh」打开左右分栏面板：左边是候选列表，右边是缩略图，一一对应。
- 「预渲染缩略图」把每个候选 Mesh 渲成 480×270 的图，**缓存在进程内**：
  - 按 Mesh 内容哈希建池，**跨 AS 复用**——同一个人在 A 动画里渲过，B 动画直接命中；
  - 关掉选择面板**不释放**，反复挑不重复渲染；
  - **关闭工具进程才释放**（`runtime/thumb_cache/` 会被清空，不占磁盘）。
- 缩略图与行严格同序（写盘、读图都用候选序号），不会出现「图是这条、名是那条」。

### 6. 渲染过程控制

- **出片不抢前台**：渲出一个 mp4 只在状态行记 `✓ 已出片 2/6 · xxx.mp4`。
- **提示音只在整批结束时响一次**，不会连着响。
- **中断渲染**：确认框里写清「正在渲哪个、已完成几个、已出的 mp4 不受影响、被中断那个的半成品帧会清理」；
  - 只对「已整段渲完」的任务编码，被中断的绝不生成半截 mp4；
  - 半成品帧目录自动删除；
  - 收尾弹出「渲染已中断」清单：`✓ 已完成 N 个 / ✗ 已中断 1 个 / — 未开始 N 个`；
  - 日志里 `✗ 中断: AS_xxx（第 3/6 个）` 标红加粗，可用「导出问题日志」留档排查卡住的动画。

### 7. 更新与首次使用

- **应用内自动更新**：点标题右侧的伊蕾娜检查更新，有新版直接问「现在下载并更新？」。
  - 确认后界面内下载，伊蕾娜引导文字右侧实时显示**上行百分比、下行 `已下载 / 总大小`**（只在下载时出现，其余时候整块收起）；
  - 下完先校验 zip 内的 manifest 版本与发布页是否一致，不一致直接丢弃；
  - 校验通过后把自身复制到 `%TEMP%`，等主进程退出再解压覆盖（跳过 `config/settings.local.json`），**自动拉起新版**；
  - 上一版多出来的文件（旧 exe、旧脚本、临时帧）由**新版启动时按清单差集清掉**，用户自己放的东西不碰；
  - 正在渲染时拒绝更新（会替换程序文件）。
  - 查更新走 GitHub API，匿名被限流时自动退到 `releases/latest` 的网页跳转；连附件列表都拿不到时按 Release 附件直链再试，几条路都失败才如实报错。
- **自动检测 UE**：右上角按钮，读取正在运行的编辑器进程（可执行路径 + 命令行），自动填 `engine_root` / `project_file` / `editor_exe` / `cmd_exe` / ffmpeg。
  不用猜目录层级、不用手动复制路径；多个编辑器同时在跑会列出来让你选。只用本机进程信息，不做跨机器探测。
- **启动更新公告**：每次启动弹一次，标题按「欢迎使用 / 更新说明」区分，左侧配封面图，逐条列出本版改动，底部可勾「以后不再提示」（勾了永久静音，`notes_seen` 只决定标题）。
- **界面最下方常驻项目主页链接**：`github.com/…/UE4AStoVideo`，点击「项目主页」打开浏览器。
- **教程动画**：点标题旁的「操作演示」 走流程演示时，右下角会翻书陪看，演示结束即收掉。
- **启动不自动读 AS**：打开工具不碰编辑器，点「读取选中 AS / AM」才去读。
- 导出前核对：所选 Mesh 与任务清单不一致会拦下并提示，避免「选的和导出的是两个模型」。
- 统一子进程封装（`src/core/procutil.py`），不弹黑窗。
- 双击启动时窗口会主动置顶，不再出现「点了没反应」。

### 8. 背景天空盒（v5.2）

- 成片背景默认使用引擎自带的预览天空球（`/Engine/EngineSky/SM_SkySphere`，蓝天白云），不再是纯黑或旧灰背板。
- 背景模式由 `config/settings.local.json` 的 `camera.backdrop` 控制：`sky` 天空盒（默认）、`persona` Persona 预览天球（`EditorSkySphere + PersonaSky`）、`on` 旧受光灰背板、`off` 纯黑。
- 天空球随相机取景距离自动放大（球心在相机处、球半径覆盖模型），并把球心下沉约 0.35 半径压低地平线，俯视机位下背景也能看到天空与云层；换机位（refit）时自动重摆，不露黑边。
- 可用 `camera.sky_mesh` / `camera.sky_material` 换成工程内或其他天空资产，`camera.sky_drop`（默认 `0.35`）调地平线高低。

### 9. CYEK Studio 联动清单 .utv.json（v5.2）

- 每出一条成片，编码完成后在 MP4 旁原子写入同名 `.utv.json`（协议 `CYEK-UTV 1.0`），供 CYEK Studio（DAW）读取分段与通知标记，不用手动填时间。
- 字段：`protocol` / `protocol_version`（`1.0`）、`app_version`、`animation`（视频主名）、`video`（MP4 文件名）、`video_sha256`（成片 SHA-256）、`fps`、`animation_frames`（单遍动画帧数）、`padding_frames`（每遍补黑帧数）、`repeat`、`total_frames`、`notifications_available`、`events`。
- `events` 只记录单遍源动画的通知（重复段由 DAW 按时长展开）：`time_seconds` 为相对动画第一帧的秒数（`0 ≤ t < animation_frames / fps`），并按需带 `event` / `event3p` / `action` / `bank` / `is_3d`；没有 `event`/`event3p`/`action` 的空通知不写入。
- 没有通知来源（帧目录无 `notify_sfx.json`）时 `notifications_available=false`、`events` 为空，其余字段照常写。
- 清单写入失败（同名文件不是 CYEK-UTV 1.0、或已属于别的视频）不会影响成片：MP4 保留，日志提示「MP4 已保留，CYEK 动画清单未更新」。

## 开发库 / 使用库分离

本仓库是**开发库**（源码 + 测试用例 + 诊断脚本 + 打包脚本 + git 历史）。
给使用者的是**使用库**：一个只含运行必需文件的目录，双击 exe 就能用，
没有 git、没有测试用例、没有诊断脚本，也不会被误改源码。

**双击仓库根目录的 `打包发布.bat`** 即可，它依次做两件事：

1. `scripts/build_exe.py`：挑一个带 tkinter 的解释器打包 exe，成功后自动清掉 `build/`、`dist/`；
2. `scripts/build_release.py`：把运行必需文件抽成使用版，默认输出到 `..\UE4toVideo`。

也可以直接用命令行（等价）：

```bat
python scripts\build_exe.py       :: 1. 打包 exe（必须用带 tkinter 的解释器）
python scripts\build_release.py   :: 2. 生成使用库，默认输出到 ..\UE4toVideo
```

- 使用库内容固定清单（`FILES` 共 22 个文件）：4 个 scripts + 10 个 `src/core` + 3 个 ue426 + 3 个 config + 2 个 assets，另加 `UE4toVideo.exe`、兼容入口 `UE4AStoVideo.exe` 与 `使用说明.md`，
  清单写在 `scripts/build_release.py` 的 `FILES` 里，加新脚本要同步（`updater.py` / `selfclean.py` / `detect_env.py` 都是必须的，缺了更新或清理会失效）。
- 使用库根目录会写 `.release.json` 标记和 `manifest.json` 清单；重建时只清空带标记的目录，`--dst` 打错不会删到别的文件。
- 重建时会先把 `config/settings.local.json` 读进内存、拷完再写回，**升级不用重填路径**。
- 使用库里的 `config/settings.local.json` 由首次启动自动生成，重装不会带个人路径。

## 环境要求

| 需要 | 说明 |
|---|---|
| Windows 10 / 11 | 依赖 `tasklist` / `taskkill` 管理编辑器进程 |
| UE4 编辑器 | 需 Python Editor Script Plugin、Editor Scripting Utilities 和远程执行或本地桥接 |
| FFmpeg + ffprobe | 编码与时长校验，需带 libx264，两者必须同一发行版 |
| Python 3.11（**必须带 tkinter**）+ 无第三方包 | 只在跑源码版或自己打包时需要；全部标准库，没有 requirements.txt |

仓库里**不含** `UE4toVideo.exe`（二进制不入库）。拉下来有两种用法：

- **有 exe**：把 `UE4toVideo.exe` 放到仓库根目录，双击即用（exe 会读同级 `scripts/`、`config/`、`src/`，所以必须和源码放一起，不能单独挪走）。
- **没 exe**：装好带 tkinter 和 Pillow 的 Python，双击 `UE4toVideo.bat` 源码启动。

## 首次使用（2 步）

1. **先启动一次工具**。它会发现没有 `config/settings.local.json`，自动从模板复制一份（路径全空），提示行红字列出还缺哪几项。
2. **点右上角「自动检测 UE」**（编辑器保持打开）：选一个编辑器进程 → 引擎根、工程文件、`UnrealEditor-Cmd.exe`、ffmpeg 一次填好 → 点「写入配置」。
   如果检测不到（编辑器没开、或用的是不常见的安装方式），再手动填这 4 个路径：`ue.engine_root`、`ue.project_file`、`ffmpeg.ffmpeg_exe`、`ffmpeg.ffprobe_exe`。

之后在 UE 里选好 AS 或 AM → 点「读取选中 AS / AM」即可。`settings.local.json` 已在 `.gitignore` 里，填了个人路径也不会被提交。

## 快速开始

1. 打开 UE 编辑器并加载目标工程。
2. 在 Content Browser 里 Ctrl 多选要导出的 AS。
3. 双击 `UE4toVideo.exe`。
4. 点「读取选中 AS / AM」→ 需要换模型的点「选择 Mesh」→ 选机位预设 → 「开始渲染」。
5. mp4 落在输出目录（建议放工程外，界面上可改）。

命令行方式（无 exe 时）：

```bat
UE4toVideo.bat                  :: 启动窗口（Python 入口）
渲染选中AS.bat                    :: 纯控制台批量跑 run_pipeline.py
```

## 目录结构

```
打包发布.bat             双击 = 打包 exe + 生成使用库
发布 Release.bat         双击 = 生成 zip + 建 GitHub Release 并上传（需先登录 GitHub）
UE4toVideo.bat         源码启动窗口（没 exe 时用）
渲染选中AS.bat           纯控制台批量跑
app/desktop_tk.py        主界面（tkinter 原生窗口）
app/camera_demo.py       机位原理演示动画
app/ui/                  早期网页界面（备用入口，gui_server.py 独立启动时才用）
assets/icon.ico          应用图标（16~256 七个尺寸合一）
assets/notice_box*.png   更新公告封面图（208/312/416 三档预缩，按 DPI 挑）
assets/update_elaina.gif 标题旁检查更新的动画（整帧化，避免色彩跳变）
assets/tutorial_flipbook.gif 教程里的翻书动画
scripts/gui_server.py    渲染调度（供界面调用；也能独立起网页服务）
scripts/run_pipeline.py  批量流水线：渲染 → 逐条编码 → 收尾
scripts/ue_render.py     渲染入口，调 UE 内的执行脚本
scripts/ue_remote.py     连 UE 编辑器（远程执行 Python）
scripts/ue_agent.py      旧常驻方案（未进发布清单，主流程不用）
scripts/run_probe.py     诊断：环境探测（读不到 AS 时用）
scripts/run_render_probe.py 诊断：最小渲染验证（画面全黑时用）
scripts/build_exe.py     打包 exe（必须用带 tkinter 的解释器），打完自动清 build/dist
scripts/build_release.py 生成使用库目录（只含运行必需文件）
scripts/publish_release.py 打 zip 并发布到 GitHub Releases
scripts/make_icon.py     从源图生成多尺寸图标
src/core/version.py      版本号唯一真源（界面、打包、zip 名、tag、联动清单都读它）
src/core/cyek_sidecar.py CYEK Studio 联动清单（.utv.json / CYEK-UTV 1.0）生成与原子写入
src/core/update_check.py 检查更新（API → releases/latest 网页兜底）
src/core/updater.py      应用内下载、校验、替换、重启
src/core/detect_env.py   从运行中的进程识别引擎/工程/ffmpeg
src/core/selfclean.py    升级后按清单差集清理旧版残留
src/core/gifmeta.py      GIF 帧延时解析（Tk 拿不到）
src/core/                其余与 UE 无关的通用逻辑（编码、子进程、启动）
src/adapters/ue426/      UE4 编辑器适配器及可选本地桥接
config/                  配置（含个人路径的 settings.local.json 不入库）
docs/                    测试用例与排查手册
runtime/                 临时帧、缩略图池、日志、下载缓存（整目录不入库）
.buildtools/             本机 PyInstaller 副本，打包用，不入库（删了下次打包要联网装）
```

## 发布（源码库 / 使用版分离）

本仓库只放源码，**exe 不进 git**——二进制没法 diff，每次改动都存一份完整副本，
几十个版本后仓库会涨到几百 MB，clone 越来越慢。给别人用的软件走 GitHub Releases 的附件：

```bat
双击 打包发布.bat        :: 1. 打包 exe + 生成使用库 ..\UE4toVideo
双击 发布 Release.bat    :: 2. 压缩成 zip + 打 tag + 建 Release 并上传
```

等价命令行：

| 命令 | 作用 |
|---|---|
| `python scripts/build_exe.py` | 打包 exe |
| `python scripts/build_release.py` | 生成使用版目录 |
| `python scripts/publish_release.py` | 只生成 `dist_release\UE4toVideo_v5.2_win64.zip` |
| `python scripts/publish_release.py --upload` | 打 tag、建 Release、上传附件（同名附件会先删再传） |

- 版本号只有一处真源：`src/core/version.py` 的 `APP_VERSION`，界面、exe、zip 名、tag、公告全部读它。
- 发布说明从同一文件的 `RELEASE_NOTES` 生成，不用手写两遍。
- 凭据从 git 的凭据管理器读，不写在任何文件里；第一次需要先手动 `git push` 登录一次。
- 使用者只下载 zip（约 11 MB），解压即用，不需要 git、不需要 Python。
- 发布后如果只是修文案、换图片，可以对**同一个 tag** 重传附件（脚本会复用已有 Release 并替换同名附件），不必升版本号。

## 配置

| 文件 | 用途 | 入库 |
|---|---|---|
| `config/settings.json` | 模板，路径一律留空 | 是 |
| `config/settings.local.example.json` | 首次使用自动复制的模板（入库，路径留空） | 是 |
| `config/settings.local.json` | 本机实际路径（Python、UE、FFmpeg） | 否 |
| `config/camera_presets.json` | 机位预设，改完重启工具生效 | 是 |

用户自己的输出目录、勾选状态、公告静音这类选择存在 `%LOCALAPPDATA%\ASBatchExporter\`，换机器不冲突。

### 通知层音效（`audio` 段）

在 `config/settings.local.json`（模板见 `settings.local.example.json`）里配置，其余仍走默认：

```json
"audio": {
  "enabled": true,
  "wwise_project_dir": "C:/WwiseProj/Wwise_LetsGo",
  "originals_dir": "",
  "language": "SFX",
  "prefer": "play_event",
  "gain_db": 0
}
```

- `wwise_project_dir`：Wwise 工程根目录（含 `Events` / `Actor-Mixer Hierarchy` / `Originals`）；留空或目录不存在时自动只出无声视频。
- `originals_dir`：可选，默认 `<wwise_project_dir>/Originals`。
- `language`：默认 `SFX`；找不到时回退 `Chinese(PRC)`。
- `prefer`：`play_event`（默认，1P 事件）或 `play_event_3p`（3P 事件）。
- `gain_db`：整体增益（dB），各音频自身在 Wwise 里配置的 `VolumeOffset` 也会一并应用。
- `enabled`：设 `false` 直接关掉音效混入。

### 背景与联动清单（`camera` 段）

```json
"camera": {
  "az_offset_deg": -90,
  "align_preview": true,
  "fov": 90,
  "margin": 1.6,
  "backdrop": "sky",
  "backdrop_mat": "lit",
  "bg_gray": 0.07,
  "backdrop_image": "",
  "sky_mesh": "",
  "sky_material": ""
}
```

- `backdrop`：`sky` 天空盒（默认） / `persona` Persona 预览天球 / `on` 旧灰背板（可用 `backdrop_mat`、`bg_gray`、`backdrop_image` 调） / `off` 纯黑。
- `sky_mesh` / `sky_material`：留空用引擎默认天空球（`/Engine/EngineSky/SM_SkySphere` 自带材质）；可填 `/Game/...` 或 `/Engine/...` 资产路径替换。
- `sky_drop`：可选，天空球相对相机下沉的半径比例，默认 `0.35`；越小地平线越高、天空占比越大，`0` 时球心与相机齐平。
- `.utv.json` 联动清单无需配置，出片即写在 MP4 旁；`audio` 关闭时清单仍会写，`notifications_available` 取帧目录 `notify_sfx.json` 是否存在。

## 红线（不可协商）

1. 不修改目标 UE 工程的任何文件，不产生任何未跟踪文件
2. 不在目标工程执行 `git commit` / `git push`，不改其 Git 配置
3. 不修改原始 AS / Mesh 资源
4. 所有本机路径来自配置或运行时检测，代码中不硬编码

## 已知限制

- UE 编辑器必须处于前台才能跑满帧率（后台 tick 会掉到 1/13），渲染时别把编辑器最小化。
- 个别角色的 Mesh 材质槽为空，渲出来必然是灰模（资产侧问题，非工具问题）。
- UE 导出的 PNG 是 RGBA8 且 alpha 全 0，编码前必须拍平成 rgb24，否则贴图空白。
- 4.20–4.25 尚未逐版实机验证，支持范围受插件和引擎接口限制。
- 需要工程开启 **Python Editor Script Plugin** 与 **Editor Scripting Utilities**。
- 「自动检测 UE」只认本机上正在运行的编辑器；远程机、编辑器没开、便携版安装方式识别不到时，仍需手动填路径。
- 自动更新要求当前版本 ≥ V0.4.1（更早的版本只会打开下载页）。
- 通知层音效依赖本机 Wwise 工程与 `Originals` 里的原始 WAV；没配或路径不对会自动退回无声视频（日志会说明原因）。`REDSoundAnimNotify_Voice` 只有语音动作名（如 `Climb` / `Land`）没有 Wwise 事件名，暂不发声；Stop 类事件忽略。
- 通知层粒子由引擎通知触发，依赖资产本身配置的粒子资源；引擎的原始 notify 状态（`REDSoundAnimNotifyState` 这类空状态）没有可播放数据，不处理。
- `.utv.json` 联动清单只记录通知事件元数据，不含音频；要求整数帧率（24 / 30 / 60），单份清单上限 8 MiB、每遍最多 10000 条通知；成片旁已有同名但非 CYEK-UTV 1.0 的文件时保留原文件不覆盖。
- 天空盒背景使用引擎内置天空球，若工程或引擎裁剪了 `/Engine/EngineSky/SM_SkySphere` 等资源，会回退到旧灰背板并在日志打印 `sky mesh missing`。

## 排查

- 读不到 AS：`python scripts/run_probe.py` 看环境探测输出；界面上的红字会区分「编辑器没开 / 插件没开 / 路径层数不对」。
- 出片全黑 / 时长不对：`python scripts/run_render_probe.py` 做最小渲染验证并抓屏。
- 打包出来的 exe 一闪就退：多半是打包解释器缺 tkinter，用 `python scripts/build_exe.py` 重新打包（脚本会自动挑带 tkinter 的解释器并校验）。
- 更新失败：看 `runtime/logs/update.log`（记录等待旧进程、覆盖了多少文件、失败原因），也能在弹窗里直接读到失败阶段。
- 更多用例见 `docs/测试用例_20261210.md`。

## 维护约定

调试期间产生的临时脚本、抓图、探针一律放 `runtime/`（已被忽略）或 `scripts/probe_*.py`（已加入忽略规则），**功能验证完即删**，不留在仓库里。

## v5.2 回归测试

用带 tkinter 的 Python 3.11 执行 `python -m unittest tests.test_desktop tests.test_editor tests.test_update_compat tests.test_utv tests.test_sidecar`（33 项全部通过）。`tests/test_sidecar.py` 覆盖 `.utv.json` 的字段、事件过滤、帧率/帧数校验与原子写入；实机渲染验证见 `runtime/` 日志与成片旁的 `.utv.json`。编辑器附带的 Python 2.7 或 3.7 可单独执行 `python tests/test_editor.py`，通过模拟接口验证资产解析、世界清理与桥接，不会改动 UE 工程。实机测试仍需按引擎逐版验证。
