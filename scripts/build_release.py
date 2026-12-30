# -*- coding: utf-8 -*-
"""把「开发库」里的运行必需文件抽出来，生成一个干净的使用版目录。

开发库（本仓库）留着源码、测试用例、诊断脚本、打包脚本和 git 历史；
使用版只留 exe + 运行必需的 .py + 配置模板 + 使用说明，双击就能用，
既不会被误改源码，也不会把内部实现暴露给使用的人。

用法：
    python scripts/build_release.py                    # 输出到 ../UE4toVideo
    python scripts/build_release.py --dst H:/Tools/UE4toVideo
    python scripts/build_release.py --no-exe           # 只铺文件，exe 另外拷

安全约定：输出目录里写一个 .release.json 当「这是生成目录」的标记。
重建时只有带这个标记（或空目录）才会被清空，`--dst` 打错不会删到别的东西。
"""
import argparse
import json
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def read_version():
    """版本号只有一处真源：src/core/version.py（界面也读它）。

    以前这里写死 "V0.4.0"，界面上却是另一处写的，两边一旦漏改就会出现
    「exe 里显示 V0.3.9、zip 叫 V0.4.0」这种对不上的事。
    """
    path = os.path.join(ROOT, "src", "core", "version.py")
    try:
        text = open(path, encoding="utf-8").read()
        m = re.search(r'APP_VERSION\s*=\s*["\']([^"\']+)', text)
        if m:
            return m.group(1)
    except Exception:
        pass
    return "V0.0.0"


VERSION = read_version()
MARKER = ".release.json"
MANIFEST = "manifest.json"      # 随包清单，新版启动时用它做差集清理
EXE = "UE4toVideo.exe"
LEGACY_EXE = "UE4AStoVideo.exe"
GUIDE = "使用说明.md"

# 运行期真正会用到的文件：多一个不铺，少一个就跑不起来
FILES = (
    "scripts/gui_server.py",          # 渲染调度
    "scripts/run_pipeline.py",        # 批量流水线
    "scripts/ue_render.py",           # 渲染入口
    "scripts/ue_remote.py",           # 连 UE 编辑器
    "src/core/launcher.py",           # 子进程命令行
    "src/core/detect_env.py",         # 自动识别 UE 引擎与工程
    "src/core/selfclean.py",          # 覆盖安装后清理旧版本残留
    "src/core/updater.py",            # 应用内下载 + 替换 + 重启
    "src/core/mp4_encoder.py",        # ffmpeg 编码
    "src/core/notify_audio.py",       # 通知层音效：Wwise 解析 + 混音轨
    "src/core/clip_layout.py",        # 重复次数 + 每段末尾黑屏补到 0.5s 刻度
    "src/core/cyek_sidecar.py",       # CYEK Studio 联动清单（.utv.json）
    "src/core/version.py",            # 版本号（联动清单 app_version / 更新检查）
    "src/core/procutil.py",           # 隐藏子进程黑窗
    "src/adapters/ue426/render_jobs.py",  # 编辑器内逐帧渲染
    "src/adapters/ue426/local_bridge.py",  # 旧引擎手动桥接
    "src/adapters/ue426/cbx.py",      # 编辑器内读取选中 AS
    "config/settings.json",           # 默认值模板
    "config/settings.local.example.json",  # 首次使用自动复制的模板
    "config/camera_presets.json",     # 机位预设（用户可改）
    "assets/utv.jpeg",                # UTV 标题栏原图
    "assets/icon.ico",                # 窗口图标（exe 内也有一份，这里是方便替换）
)

GUIDE_TEXT = """# UE4toVideo {version}

UE4 Animation Sequence / Montage → MP4 批量导出　开发者：CYEK　适配引擎：UE 4.26 / 4.27，4.20–4.25 实验适配

这是**使用版**目录，只包含运行所需的文件。双击 `{exe}` 即可启动。

## 首次使用（3 步）

1. **先打开 UE 编辑器并加载工程**（引擎和工程路径从它的进程里读，不用手填）。
2. 双击 `{exe}` 启动，点渲染队列右上角的「**自动检测 UE**」。
   检测到多个编辑器时请选择当前工程。启动参数缺失时会核对本次 UE 日志，仍无法确定时可按提示补选文件。路径只保存在本机。
3. 在 UE 里 Ctrl 多选 Animation Sequence 或 Anim Montage → 点「读取选中 AS / AM」。

> 如果检测不到（编辑器是以管理员权限启动、或进程信息被安全软件挡住），
> 也可以手动填 `config/settings.local.json` 里的 4 个路径：
> `ue.engine_root`（含 `Engine/Binaries` 的那一层）、`ue.project_file`、
> `ffmpeg.ffmpeg_exe`、`ffmpeg.ffprobe_exe`。

## UE4 版本与连接方式

- 4.26 / 4.27 沿用原有远程执行流程。启用 Python Editor Script Plugin、Editor Scripting Utilities 并重启编辑器，在项目设置中启用 Python Remote Execution。
- 4.20–4.25 为实验适配。不同发行版和定制引擎暴露的接口不同，需具备选中项读取、Slate 逐帧回调、场景捕获和渲染目标导出接口。建议先用一条短动画核对画面、时长、粒子与声音。UE5 暂未适配。
- 如果编辑器没有远程执行功能，可在 UE 的“文件 → 执行 Python 脚本”中选择本工具的 `src/adapters/ue426/local_bridge.py`。看到 `Local bridge ON` 后，回到本工具自动检测 UE，再读取动画。再次运行该文件关闭桥接，退出编辑器后也会失效。只在可信的本地目录中启用，不要同时启动多个同名工程。
- 本地桥接通过工具自身的 `runtime/bridge` 交换任务，只处理读取与渲染两种请求。桥接不能补齐引擎缺失的接口，具体缺项见渲染日志。通知音效仍需工程提供对应的 Wwise 通知和音频素材。

## 日常使用

1. 打开 UE 编辑器并加载工程（渲染期间**不要最小化**编辑器，后台会掉帧）。
2. 在 Content Browser 里 Ctrl 多选 Animation Sequence（AS）或 Anim Montage（AM）。
3. 启动本工具 → 「读取选中 AS / AM」→ 需要换模型的点 Mesh 列「选择」→ 选机位预设。
4. 选输出目录 → 「开始渲染」。边渲边出片，中断按钮随时可停。

### 通知层特效与音效

- 动画里通知触发的**粒子特效**会随渲染一起拍进视频（与编辑器预览一致）。
- 声音通知（Wwise 事件）会在出片时按触发时间混进 MP4 音轨。需在
  `config/settings.local.json` 的 `audio` 段填 `wwise_project_dir`
  （指向 Wwise 工程根目录，含 Events / Actor-Mixer Hierarchy / Originals）；
  **不填或目录不存在时自动只出无声视频**，不影响出片。
- `audio.enabled` 可整体开关音效，`audio.gain_db` 调整体音量，`audio.prefer`
  可选 `play_event`（1P，默认）或 `play_event_3p`。

### 背景（天空盒）

- 成片背景默认使用引擎预览天空盒（天空球），不再是纯黑或灰背板，可在
  `config/settings.local.json` 的 `camera.backdrop` 切换：`sky` 天空盒（默认）、
  `persona` Persona 预览天球、`on` 旧灰背板、`off` 纯黑。
- `camera.sky_mesh` / `camera.sky_material` 留空用引擎内置天空球，可填 `/Game/...`
  或 `/Engine/...` 资产路径替换；`camera.sky_drop`（默认 0.35）控制天空球下沉量。

### CYEK Studio 联动清单（.utv.json）

- 每出一条成片，就在 MP4 旁原子写入同名 `.utv.json`（协议 `CYEK-UTV 1.0`）：
  视频文件名与 SHA-256、帧率、动画帧数、补黑帧数、重复次数、每遍的通知事件
  （`event` / `event3p` / `action` / `bank` / `is_3d` 与相对动画第一帧的 `time_seconds`）。
- 清单只含通知元数据不含音频；帧率需为 24 / 30 / 60 整数帧率。没有通知时
  `notifications_available=false`、`events` 为空；清单写入失败不影响成片。

### 重复次数与黑屏补齐

- 任务列表「帧数」和「Mesh」之间新增「重复」列，默认 `1`，点数字后的 `▾` 可选 `1~5` 次：
  1 次只播一遍，大于 1 时把同一段动画依次重复多遍放进同一个 MP4。
- 每段动画末尾自动补纯黑帧，把该段时长补到 0.5 秒刻度（整数或 x.5）：
  如 `2.33s → 2.5s`、`2.8s → 3.0s`；`2.5s`、`2.0s` 已在刻度上不补。
- 按所选帧率（24 / 30 / 60，默认 30）自动对齐帧数，成片总时长 = 重复次数 × 每段刻度时长；
  通知层音效也会随每段重复，黑屏段为静音。

## 检查更新

点击标题栏「检查更新」可查询新版本。确认更新后，程序会下载、校验并重启，保留本机配置。渲染期间请等本批任务结束后再更新。

## 目录说明

```
{exe}            主程序
UE4AStoVideo.exe        旧版更新和快捷方式兼容入口，自动打开主程序
使用说明.md       本文件
config/          配置（settings.local.json 是你要填的本机路径）
assets/          图标（想换图标就替换 icon.ico，重启生效）
scripts/         渲染流程（exe 会在子进程里调用，不要删）
src/             与 UE 通信的实现（同上，不要删）
runtime/         临时帧与日志，自动生成，可以随时删
```

## 常见问题

- **读不到 AS**：确认编辑器已打开、工程已加载；先点「自动检测 UE」重填一次路径；
  工程需要开启 Python Editor Script Plugin 与 Editor Scripting Utilities。
  红字里若出现「找不到插件 Python 目录」，说明 `ue.engine_root` 指错了层，
  以「自动检测 UE」填进去的值为准。
- **画面全黑**：多为 ffmpeg 路径错或编辑器被最小化。
- **渲出来是灰模**：该角色 Mesh 的材质槽本身是空的（资产问题）。
- **成片没有声音**：检查 `config/settings.local.json` 的 `audio.wwise_project_dir`
  是否指向 Wwise 工程目录，且动画本身带声音通知（REDSoundAnimNotify 等）。
- **背景想换样式**：改 `camera.backdrop`：`sky` 天空盒（默认）、`persona` Persona 天球、`on` 旧灰背板、`off` 纯黑。
- **看不到 .utv.json**：检查渲染日志是否有「CYEK 动画清单未更新」；成片与同名但非本协议的 .utv.json 并存时会保留原文件不覆盖。
- **想换机位预设**：改 `config/camera_presets.json`，重启工具生效。

版本 {version} · 生成时间 {date}
"""


def die(msg):
    sys.stderr.write(msg + "\n")
    return 2


KEEP_LOCAL = ("config/settings.local.json",)   # 用户自己填的本机路径，重建时要捡回来


def prepare_dst(dst):
    """只在「空目录」或「上次生成的目录」上动手，其余一律拒绝

    重建会清空目录，但 settings.local.json 是用户填的路径/输出目录，
    被清掉就得重新配一遍 —— 所以先读进内存，拷完文件再写回去。
    """
    kept = {}
    for rel in KEEP_LOCAL:
        p = os.path.join(dst, rel.replace("/", os.sep))
        if os.path.isfile(p):
            with open(p, "rb") as fh:
                kept[rel] = fh.read()
    if not os.path.isdir(dst):
        os.makedirs(dst)
        return kept
    entries = [n for n in os.listdir(dst)]
    if not entries:
        return kept
    if not os.path.isfile(os.path.join(dst, MARKER)):
        raise SystemExit(
            "拒绝清空 %s：它不是本脚本生成的目录（缺 %s）。\n"
            "换一个空目录，或手工删掉后重跑。" % (dst, MARKER))
    for name in entries:
        p = os.path.join(dst, name)
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p)
        else:
            os.remove(p)
    return kept


def build_legacy_launcher(dst):
    # 系统 .NET Framework 自带编译器，产物仅负责转启动同目录的新版。
    compiler = os.path.join(os.environ["SystemRoot"], "Microsoft.NET",
                            "Framework64", "v4.0.30319", "csc.exe")
    if not os.path.isfile(compiler):
        raise SystemExit("缺少 .NET Framework 4.x 编译器，无法生成旧版更新入口")
    subprocess.run([compiler, "/nologo", "/target:winexe", "/optimize+",
                    "/win32icon:" + os.path.join(ROOT, "assets", "icon.ico"),
                    "/out:" + os.path.join(dst, LEGACY_EXE),
                    os.path.join(HERE, "LegacyLauncher.cs")], check=True)


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dst", default=os.path.join(os.path.dirname(ROOT), "UE4toVideo"))
    ap.add_argument("--no-exe", action="store_true", help="不拷 exe（只铺运行文件）")
    a = ap.parse_args(argv)

    dst = os.path.abspath(a.dst)
    if dst.rstrip("\\/").lower() == ROOT.rstrip("\\/").lower():
        return die("输出目录不能是开发库本身")

    src_exe = os.path.join(ROOT, EXE)
    if not a.no_exe and not os.path.isfile(src_exe):
        return die("找不到 %s，先跑 python scripts/build_exe.py 打包" % src_exe)

    kept = prepare_dst(dst)
    copied, total = [], 0
    for rel in FILES:
        src = os.path.join(ROOT, rel.replace("/", os.sep))
        if not os.path.isfile(src):
            return die("缺少运行文件: %s" % rel)
        out = os.path.join(dst, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(out), exist_ok=True)
        shutil.copyfile(src, out)
        copied.append(rel)
        total += os.path.getsize(out)

    if not a.no_exe:
        out = os.path.join(dst, EXE)
        shutil.copyfile(src_exe, out)
        copied.append(EXE)
        total += os.path.getsize(out)
        build_legacy_launcher(dst)
        copied.append(LEGACY_EXE)
        total += os.path.getsize(os.path.join(dst, LEGACY_EXE))

    # 上一版的 settings.local.json 还原回来（重建不该让用户重填路径）
    for rel, blob in kept.items():
        out = os.path.join(dst, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "wb") as fh:
            fh.write(blob)

    today = time.strftime("%Y-%m-%d")
    guide = os.path.join(dst, GUIDE)
    with open(guide, "w", encoding="utf-8") as fh:
        fh.write(GUIDE_TEXT.format(version=VERSION, exe=EXE, date=today))
    copied.append(GUIDE)

    manifest = {"version": VERSION, "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "from": ROOT, "files": copied}
    if not a.no_exe:
        manifest["exe_sha256"] = {}
        for name in (EXE, LEGACY_EXE):
            with open(os.path.join(dst, name), "rb") as fh:
                manifest["exe_sha256"][name] = hashlib.sha256(fh.read()).hexdigest()
    with open(os.path.join(dst, MARKER), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
    # 随包发布的清单：新版启动时靠它和上次清单做差集，清掉上一版多出来的文件
    with open(os.path.join(dst, MANIFEST), "w", encoding="utf-8") as fh:
        json.dump({k: v for k, v in manifest.items() if k != "from"}, fh, ensure_ascii=False, indent=2)

    print("使用版已生成: %s" % dst)
    print("  版本 %s，%d 个文件，%.1f MB" % (VERSION, len(copied), total / 1048576.0))
    print("  不含 git 历史、测试用例、诊断脚本、打包脚本；config/settings.local.json 由首次启动自动生成")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
