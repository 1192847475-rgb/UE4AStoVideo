# -*- coding: utf-8 -*-
"""一键流程：Content Browser 选中 AS -> 确认 -> 渲染 PNG -> 编码 MP4

用法（双击 渲染选中AS.bat 等价于不带参数运行）：
    python run_pipeline.py                  # 用当前 Content Browser 选中项
    python run_pipeline.py --job xxx.json   # 用指定任务清单（测试用）
    python run_pipeline.py --yes            # 跳过确认
    python run_pipeline.py --count 3        # 只做前 3 个
    python run_pipeline.py --width 1280 --height 720

只依赖标准库；ffmpeg / UE 路径全部来自 config/settings.local.json。
"""
import argparse
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
IPC = os.path.join(ROOT, "runtime", "ipc")
JOBS = os.path.join(ROOT, "runtime", "jobs")
TEMP = os.path.join(ROOT, "runtime", "temp")

sys.path.insert(0, os.path.join(ROOT, "src", "core"))
import mp4_encoder  # noqa: E402


def load_cfg():
    p = os.path.join(ROOT, "config", "settings.local.json")
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def collect_selection():
    """通过远程执行，让运行中的编辑器把 Content Browser 选中项写成任务清单"""
    remote = os.path.join(HERE, "ue_remote.py")
    entry = os.path.join(ROOT, "src", "adapters", "ue426", "cbx.py")
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    print("读取 Content Browser 选中项...")
    r = subprocess.run([sys.executable, remote, "--file", entry.replace("\\", "/")],
                       capture_output=True, env=env, timeout=180)
    out = (r.stdout or b"").decode("utf-8", "replace")
    if "成功: True" not in out:
        print("!! 读取失败。请确认 UE 编辑器已打开且工程已加载。")
        print(out[-1200:])
        return None
    return read_json(os.path.join(JOBS, "latest.json"))


def print_tasks(tasks):
    print("\n%-4s %-40s %8s %6s  %-10s %s" %
          ("#", "AS 名称", "时长", "帧数", "状态", "Mesh"))
    print("-" * 110)
    for t in tasks:
        mesh = os.path.basename((t.get("mesh") or "").split(".")[-1]) if t.get("mesh") else "-"
        print("%-4d %-40s %7.3fs %6s  %-10s %s" % (
            t.get("index", 0), (t.get("as_name") or "")[:40],
            t.get("duration_sec") or 0.0, t.get("frames_at_60") or "-",
            t.get("status"), mesh))
        for n in t.get("notes") or []:
            print("      · %s" % n)


def encode_tasks(tasks, frames_root, out_dir, cfg_raw):
    ff = cfg_raw["ffmpeg"]["ffmpeg_exe"]
    fp = cfg_raw["ffmpeg"]["ffprobe_exe"]
    fps = float(cfg_raw["render"]["fps"])
    crf = int(cfg_raw["render"]["crf"])
    results = []
    for t in tasks:
        name = t["as_name"]
        frames = os.path.join(frames_root, name)
        if not os.path.isdir(frames):
            results.append((name, None, "没有帧目录"))
            continue
        target = mp4_encoder.unique_path(os.path.join(out_dir, name + ".mp4"))
        ok, err, _ = mp4_encoder.encode(frames, target, ff, fps=fps, crf=crf)
        if not ok:
            results.append((name, None, err or "编码失败"))
            continue
        results.append((name, mp4_encoder.probe(target, fp), ""))
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", default="")
    ap.add_argument("--count", type=int, default=0)
    ap.add_argument("--width", type=int, default=0)
    ap.add_argument("--height", type=int, default=0)
    ap.add_argument("--fps", type=float, default=0.0)
    ap.add_argument("--frames", type=int, default=0, help="每任务最多帧数，0=全部")
    ap.add_argument("--out", default="")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--no-encode", action="store_true")
    ap.add_argument("--raw-motion", action="store_true",
                    help="保留根位移：角色在固定画面里真实跑动")
    ap.add_argument("--follow-camera", action="store_true",
                    help="逐帧跟随角色（默认固定机位）")
    ap.add_argument("--az", type=float, default=None,
                    help="方位角：0=正对角色，负值转向角色右侧，正值转左侧")
    ap.add_argument("--el", type=float, default=None,
                    help="仰角：正值相机抬高俯视，0=平视，负值仰视")
    ap.add_argument("--fov", type=float, default=None,
                    help="视野角：越大越广角（角色更小、透视更强）")
    ap.add_argument("--margin", type=float, default=None,
                    help="留白倍率：1.0 恰好贴边，1.4 四周留 40%% 余量")
    a = ap.parse_args()

    cfg_raw = load_cfg()
    width = a.width or int(cfg_raw["render"]["width"])
    height = a.height or int(cfg_raw["render"]["height"])
    fps = a.fps or float(cfg_raw["render"]["fps"])
    out_dir = a.out or cfg_raw.get("output_dir") or os.path.join(ROOT, "runtime", "output")

    if a.job:
        payload = read_json(a.job) or {}
        print("使用任务清单: %s" % a.job)
    else:
        payload = collect_selection() or {}

    tasks = payload.get("tasks") or []
    if not tasks:
        print("\n没有任务。请在 UE 的 Content Browser 里 Ctrl 多选 AS 动画后重试。")
        return 2

    ready = [t for t in tasks if t.get("status") == "ready" and t.get("mesh")]
    if a.count > 0:
        ready = ready[:a.count]

    print("\n=== 选中 %d 个，可渲染 %d 个 ===" % (len(tasks), len(ready)))
    print_tasks(tasks)
    if not ready:
        print("\n没有可渲染的任务：请检查上面每个资源的 Mesh 状态。")
        return 2

    print("\n输出: %s  分辨率 %dx%d @ %g fps" % (out_dir, width, height, fps))
    if not a.yes:
        ans = input("确认开始渲染? [y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            print("已取消。")
            return 0

    stamp = time.strftime("%Y%m%d_%H%M%S")
    frames_root = os.path.join(TEMP, "render_%s" % stamp)
    cmd = [
        sys.executable, os.path.join(HERE, "ue_render.py"),
        "--job", a.job or os.path.join(JOBS, "latest.json"),
        "--out", frames_root.replace("\\", "/"),
        "--width", str(width), "--height", str(height), "--fps", "%g" % fps,
        "--frames", str(a.frames), "--task-limit", str(len(ready)),
    ]
    if a.raw_motion:
        cmd.append("--raw-motion")
    if a.follow_camera:
        cmd.append("--follow-camera")
    for flag, val in (("--az", a.az), ("--el", a.el),
                      ("--fov", a.fov), ("--margin", a.margin)):
        if val is not None:
            cmd.extend([flag, "%g" % val])
    print("\n开始渲染（编辑器窗口不要关闭）...")
    r = subprocess.run(cmd, env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    if r.returncode != 0:
        print("!! 渲染未完整成功，退出码 %d。帧保留在 %s" % (r.returncode, frames_root))
        if a.no_encode:
            return 3

    print("\n=== 编码 MP4 ===")
    results = encode_tasks(ready, frames_root, out_dir, cfg_raw)
    bad = 0
    for name, info, err in results:
        if not info:
            bad += 1
            print("  ✗ %-40s %s" % (name, err[:120]))
            continue
        print("  ✓ %-40s %s %dx%d %s %s 帧  %.3fs  %.2f MB"
              % (name, info.get("codec"), info.get("width") or 0, info.get("height") or 0,
                 info.get("pix_fmt"), info.get("frames"),
                 info.get("duration") or 0.0, (info.get("size") or 0) / 1024.0 / 1024.0))

    print("\n=== 汇总 ===")
    print("  成功 %d / %d" % (len(results) - bad, len(results)))
    print("  输出目录: %s" % out_dir)
    print("  帧目录（可删）: %s" % frames_root)
    if bad:
        print("  失败任务已保留帧，便于排查。")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
