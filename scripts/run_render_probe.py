# -*- coding: utf-8 -*-
"""
Phase 0 · 渲染探针启动器

做四件事：
1. 清理上次的产物与标记
2. 起一个【真实编辑器实例】（引擎自带空地图 Entry，不碰工程启动地图）
3. 等脚本写 DONE 标记，然后【强制结束】进程（避免"是否保存"弹窗、避免落盘）
4. 校验 PNG：是否存在、体积、平均亮度（黑屏判定）

用法:
    python scripts/run_render_probe.py              # 完整执行
    python scripts/run_render_probe.py --check       # 只做前置检查
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

sys.path.insert(0, os.path.join(ROOT, "src", "core"))
import procutil  # noqa: E402
SETTINGS_LOCAL = os.path.join(ROOT, "config", "settings.local.json")
PROBE = os.path.join(ROOT, "src", "adapters", "ue426", "probe_render.py")
OUT_DIR = os.path.join(ROOT, "runtime", "temp", "render_probe")
LOG_DIR = os.path.join(ROOT, "runtime", "logs")
RESULT_JSON = os.path.join(LOG_DIR, "render_probe_result.json")
DONE_MARK = os.path.join(LOG_DIR, "render_probe.DONE")
STDOUT_LOG = os.path.join(LOG_DIR, "render_probe_stdout.log")

# 引擎自带空地图：24KB，无光照、无 Actor，最适合做隔离渲染舞台
EMPTY_MAP = "/Engine/Maps/Entry.Entry"
MAX_WAIT = 420          # 最长等 7 分钟（项目加载约 100-150 秒）
BLACK_THRESHOLD = 8.0   # YAVG 低于此值视为接近全黑（16-235 为有效范围）


def load_cfg():
    with open(SETTINGS_LOCAL, "r", encoding="utf-8") as fh:
        return json.load(fh)


def clean_previous():
    for p in (RESULT_JSON, DONE_MARK, STDOUT_LOG):
        if os.path.isfile(p):
            os.remove(p)
    if os.path.isdir(OUT_DIR):
        shutil.rmtree(OUT_DIR, ignore_errors=True)
    os.makedirs(OUT_DIR, exist_ok=True)


def preflight(cfg):
    ue = cfg["ue"]
    checks = [
        ("editor_exe", ue.get("editor_exe")),
        ("project_file", ue.get("project_file")),
        ("probe script", PROBE),
        ("ffmpeg_exe", cfg["ffmpeg"].get("ffmpeg_exe")),
    ]
    ok = True
    for name, path in checks:
        exists = bool(path) and os.path.isfile(path)
        print("  %-14s %s  [%s]" % (name, path, "OK" if exists else "缺失"))
        ok = ok and exists
    return ok


def grab_screen(cfg, tag):
    """用 ffmpeg gdigrab 抓一张桌面截图，用于诊断是否被弹窗挡住。"""
    out = os.path.join(OUT_DIR, "_screen_%s.png" % tag)
    ff = cfg["ffmpeg"]["ffmpeg_exe"]
    cmd = [ff, "-y", "-v", "error", "-f", "gdigrab", "-i", "desktop",
           "-frames:v", "1", out]
    try:
        procutil.run(cmd, capture_output=True, timeout=30)
        if os.path.isfile(out):
            print("  已抓屏: %s" % out)
            return out
    except Exception as exc:
        print("  抓屏失败: %s" % exc)
    return None


def launch(cfg):
    ue = cfg["ue"]
    script_fwd = PROBE.replace("\\", "/")
    # 备注：-SaveDir 在 UE4.26 不生效（实测被完全忽略，日志仍写回项目 Saved/）。
    # 两个编辑器实例共用 Saved/ 会争抢 Saved/Search/FileInfo.db，第二个实例会卡死。
    # 因此本步骤要求【先关闭其他编辑器实例】再运行。
    args = [
        ue["editor_exe"],
        ue["project_file"],
        EMPTY_MAP,
        "-ExecCmds=py %s" % script_fwd,
        "-windowed",
        "-ResX=960",
        "-ResY=540",
        "-nosplash",
        "-NoSound",
        "-NoVSync",
    ]
    print("\n启动编辑器实例：")
    print("  " + " ".join(args))
    print("\n注意：会弹出一个 960x540 的 UE 编辑器窗口，跑完会自动被结束。\n")

    fh = open(STDOUT_LOG, "w", encoding="utf-8", errors="replace")
    proc = procutil.popen(args, stdout=fh, stderr=subprocess.STDOUT)
    print("  PID = %s" % proc.pid)

    t0 = time.time()
    last_report = 0
    shots = []
    while True:
        if os.path.isfile(DONE_MARK):
            print("  收到 DONE 标记，用时 %.0f 秒" % (time.time() - t0))
            break
        if proc.poll() is not None:
            print("  !! 编辑器进程提前退出，退出码 %s，用时 %.0f 秒"
                  % (proc.returncode, time.time() - t0))
            break
        elapsed = time.time() - t0
        if elapsed > MAX_WAIT:
            print("  !! 超过 %d 秒未完成，强制结束" % MAX_WAIT)
            break
        # 关键诊断：卡住时抓屏，判断是不是弹窗挡住了
        if elapsed > 90 and len(shots) == 0:
            shots.append(grab_screen(cfg, "t90"))
        if elapsed > 200 and len(shots) == 1:
            shots.append(grab_screen(cfg, "t200"))
        if elapsed - last_report > 30:
            last_report = elapsed
            print("  ...等待中 %.0f 秒（项目加载通常需要 100-150 秒）" % elapsed)
        time.sleep(2)

    # 强制结束：不给它任何保存机会
    if proc.poll() is None:
        procutil.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       capture_output=True)
        print("  已强制结束进程树")
    fh.close()
    time.sleep(1)
    return 0


def frame_luma(cfg, png_path):
    """用 ffmpeg 把图转成灰度原始字节，算平均亮度（0-255），客观判断黑屏。"""
    ff = cfg["ffmpeg"]["ffmpeg_exe"]
    cmd = [ff, "-v", "error", "-i", png_path, "-vf", "format=gray", "-f", "rawvideo", "-"]
    try:
        r = procutil.run(cmd, capture_output=True, timeout=60)
        data = r.stdout
        if data:
            return sum(data) / float(len(data))
    except Exception:
        pass
    return None


def verify(cfg):
    print("\n===== 产物校验 =====")
    if not os.path.isfile(RESULT_JSON):
        print("!! 没有结果 JSON，说明脚本没跑起来。看日志：%s" % STDOUT_LOG)
        return 1
    with open(RESULT_JSON, "r", encoding="utf-8") as fh:
        res = json.load(fh)

    print("状态机 phase : %s" % res.get("phase"))
    print("动画时长     : %s 秒" % res.get("anim_length"))
    print("包围盒       : %s" % res.get("bounds"))
    print("相机         : %s" % res.get("camera"))
    if res.get("error"):
        print("!! 脚本异常:\n%s" % res["error"])

    caps = res.get("captures", [])
    print("\n帧清单（%d 帧）:" % len(caps))
    missing = 0
    black = 0
    for c in caps:
        p = c.get("path")
        exists = p and os.path.isfile(p)
        size = os.path.getsize(p) if exists else 0
        luma = frame_luma(cfg, p) if exists else None
        flag = ""
        if not exists:
            flag = "缺失"
            missing += 1
        elif luma is not None and luma < BLACK_THRESHOLD:
            flag = "疑似黑屏"
            black += 1
        print("  f%02d  t=%s  %-6s %9d 字节  亮度=%-7s %s"
              % (c.get("frame"), c.get("time"), "存在" if exists else "缺失",
                 size, ("%.1f" % luma) if luma is not None else "?", flag))

    # 骨骼客观校验：姿势必须逐帧变化
    bones = res.get("bones", [])
    if bones:
        print("\n骨骼位置（证明姿势在变，与渲染无关）:")
        for b in bones:
            print("  f%02d t=%s  %-14s (%.2f, %.2f, %.2f)"
                  % (b["frame"], b["time"], b["bone"], b["x"], b["y"], b["z"]))
        uniq = {(b["x"], b["y"], b["z"]) for b in bones}
        print("  唯一姿势数 = %d / %d" % (len(uniq), len(bones)))

    print("\n结论：", end="")
    if not caps:
        print("没有任何帧记录")
        return 1
    if missing:
        print("%d/%d 帧文件缺失" % (missing, len(caps)))
        return 1
    if black == len(caps):
        print("全部接近全黑 → 相机或光照有问题")
        return 1
    if black:
        print("部分帧偏黑（%d/%d），需要调光" % (black, len(caps)))
        return 0
    print("5 帧全部有画面内容，渲染链路成立")
    return 0


def main():
    if "--check" in sys.argv:
        cfg = load_cfg()
        return 0 if preflight(cfg) else 2
    cfg = load_cfg()
    if not preflight(cfg):
        print("\n前置检查未通过")
        return 2
    clean_previous()
    launch(cfg)
    return verify(cfg)


if __name__ == "__main__":
    sys.exit(main())
