# -*- coding: utf-8 -*-
"""外部驱动：让运行中的编辑器渲染 AS 任务

用法：
    python ue_render.py --job <job.json> --out <dir> [--width 1920 --height 1080]
                        [--frames 0] [--auto-fit]

流程：
    1. 可选：先用低分辨率试拍 1 帧，用 ffmpeg cropdetect 检测内容是否出框，
       自动放大相机距离（最多 4 轮），得到安全的 margin
    2. 正式逐帧渲染，进度来自 runtime/ipc/status.json

只写 runtime/ipc 与 runtime/temp，不碰公司工程文件、不保存关卡。
"""
import argparse
import json
import os
import re
import struct
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IPC = os.path.join(ROOT, "runtime", "ipc")
CMD_FILE = os.path.join(IPC, "command.json")
STATUS_FILE = os.path.join(IPC, "status.json")
DONE_FILE = os.path.join(IPC, "done.json")
STOP_FILE = os.path.join(IPC, "stop.flag")
ENTRY = os.path.join(ROOT, "src", "adapters", "ue426", "render_jobs.py")
REMOTE = os.path.join(ROOT, "scripts", "ue_remote.py")

sys.path.insert(0, os.path.join(ROOT, "src", "core"))
import procutil  # noqa: E402
from launcher import script_cmd  # noqa: E402


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def ffmpeg_exe():
    cfg = read_json(os.path.join(ROOT, "config", "settings.local.json")) or {}
    exe = (cfg.get("ffmpeg") or {}).get("ffmpeg_exe") or ""
    if exe and os.path.isfile(exe):
        return exe
    return "ffmpeg"


def detect_bbox(png, ff):
    """用 cropdetect 找非黑内容框，返回 (w,h,x,y) 或 None"""
    cmd = [ff, "-hide_banner", "-v", "info", "-i", png,
           "-vf", "cropdetect=limit=12:round=2:skip=0",
           "-f", "null", "-"]
    try:
        r = procutil.run(cmd, capture_output=True)
        txt = (r.stderr or b"").decode("utf-8", "replace")
        hits = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", txt)
        if hits:
            return tuple(int(x) for x in hits[-1])
    except Exception:
        pass
    return None


def trim_png(path):
    """UE 导出的 PNG 在 IEND 之后会多写一段垃圾数据（实测约 17 KB），
    ffmpeg 会因此报 Invalid PNG signature。这里按 chunk 精确截断。"""
    try:
        data = open(path, "rb").read()
        i, end = 8, None
        while i + 8 <= len(data):
            ln = struct.unpack(">I", data[i:i + 4])[0]
            if data[i + 4:i + 8] == b"IEND":
                end = i + 12 + ln
                break
            i += 12 + ln
        if end and end < len(data):
            with open(path, "wb") as fh:
                fh.write(data[:end])
            return len(data) - end
    except Exception:
        pass
    return 0


def frame_psnr(a, b, ff):
    """两帧 PSNR。>45dB 基本可视为同一张图（无运动）"""
    cmd = [ff, "-hide_banner", "-v", "info", "-i", a, "-i", b,
           "-lavfi", "psnr", "-f", "null", "-"]
    try:
        r = procutil.run(cmd, capture_output=True)
        txt = (r.stderr or b"").decode("utf-8", "replace")
        m = re.findall(r"average:(inf|[\d.]+)", txt)
        if m:
            v = m[-1]
            return 99.0 if v == "inf" else float(v)
    except Exception:
        pass
    return None


def motion_check(frames, ff):
    """抽样比对帧间差异，判断视频是否真的有动作"""
    paths = [f["path"] for f in frames if os.path.isfile(f.get("path", ""))]
    if len(paths) < 3:
        return None
    idx = sorted(set([0, len(paths) // 4, len(paths) // 2,
                      3 * len(paths) // 4, len(paths) - 1]))
    vals = []
    for i in idx[1:]:
        v = frame_psnr(paths[idx[0]], paths[i], ff)
        if v is not None:
            vals.append((i, v))
    if not vals:
        return None
    worst = max(v for _, v in vals)
    return {"samples": len(vals), "worst_psnr": round(worst, 2),
            "moving": worst < 45.0}


def run_pass(cmd, timeout, label):
    # 清掉上一轮可能残留的停止标记
    if os.path.isfile(STOP_FILE):
        try:
            os.remove(STOP_FILE)
        except Exception:
            pass
    for p in (DONE_FILE, STATUS_FILE):
        if os.path.isfile(p):
            os.remove(p)
    write_json(CMD_FILE, cmd)

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    r = procutil.run(script_cmd(REMOTE, ["--file", ENTRY.replace("\\", "/")]),
                       capture_output=True, env=env)
    out = (r.stdout or b"").decode("utf-8", "replace")
    if r.returncode or "成功: True" not in out:
        print("!! 注入失败：")
        print(out[-1200:])
        print((r.stderr or b"").decode("utf-8", "replace")[-500:])
        return None
    if label:
        print("  [%s] 已注入，渲染中..." % label)

    t0 = time.time()
    last = None
    while True:
        if os.path.isfile(DONE_FILE):
            break
        st = read_json(STATUS_FILE) or {}
        key = (st.get("phase"), st.get("task_index"), st.get("frame"))
        if st and key != last and label:
            last = key
            print("    %5.1fs %-8s 任务 %s/%s %s 帧 %s/%s"
                  % (time.time() - t0, st.get("phase", "?"),
                     (st.get("task_index") or 0) + 1, st.get("task_count", 0),
                     (st.get("task_name") or "")[:24],
                     st.get("frame", 0), st.get("frame_count", 0)))
        if st.get("error"):
            break
        if time.time() - t0 > timeout:
            print("  !! 超时 %.0fs" % timeout)
            return None
        time.sleep(0.8)
    done = read_json(DONE_FILE) or {}
    for f in (done.get("frames") or []):
        p = f.get("path")
        if p and os.path.isfile(p):
            n = trim_png(p)
            if n and f.get("bytes"):
                f["bytes"] = os.path.getsize(p)
    return done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", default=os.path.join(ROOT, "runtime", "jobs", "latest.json"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--fps", type=float, default=60.0)
    ap.add_argument("--frames", type=int, default=0, help="每任务最多帧数，0=全部")
    ap.add_argument("--task-limit", type=int, default=0)
    ap.add_argument("--material", default="asset", choices=["asset", "default"])
    ap.add_argument("--warmup", type=int, default=60)
    ap.add_argument("--scan-samples", dest="scan_samples", type=int, default=16,
                    help="包围盒采样点数：整段渲染 16，单帧预览 2")
    ap.add_argument("--start-sec", dest="start_sec", type=float, default=0.0,
                    help="起始时间偏移（秒）：单帧预览取中段姿势，避开 T-pose 过渡帧")
    ap.add_argument("--fov", type=float, default=90.0,
                    help="视野角（度）。90 = 编辑器视口/Persona 预览的默认广角")
    ap.add_argument("--az", type=float, default=0.0,
                    help="方位角（度），相对模型正面：0=正对正面（默认），90=侧面，180=背面")
    ap.add_argument("--az-offset", dest="az_offset", type=float, default=-90.0,
                    help="模型正面相对 -X 的水平偏移（度）。当前资产正面朝 +Y，取 -90")
    ap.add_argument("--el", type=float, default=8.0, help="仰角（度）")
    ap.add_argument("--margin", type=float, default=1.6,
                    help="构图留白倍率，越大画面越远")
    ap.add_argument("--follow-camera", dest="follow_camera", action="store_true",
                    default=False, help="逐帧跟随角色（默认固定机位）")
    ap.add_argument("--raw-motion", dest="lock_actor", action="store_false", default=False,
                    help="保留根位移（默认已开启，与 Persona 预览一致）")
    ap.add_argument("--inplace", dest="lock_actor", action="store_true",
                    help="把角色锁在原地表演（根位移被抵消）")
    ap.add_argument("--light-scale", type=float, default=1.0,
                    help="灯光强度倍率，画面过曝时调小")
    ap.add_argument("--light-key", type=float, default=7.0, help="主光强度")
    ap.add_argument("--light-fill", type=float, default=2.5, help="补光强度")
    ap.add_argument("--light-sky", type=float, default=1.0, help="天光强度")
    ap.add_argument("--light-key-pitch", type=float, default=-35.0, help="主光俯仰角")
    ap.add_argument("--light-key-yaw", type=float, default=-25.0, help="主光水平角")
    ap.add_argument("--light-fill-pitch", type=float, default=35.0, help="补光俯仰角")
    ap.add_argument("--light-fill-yaw", type=float, default=160.0, help="补光水平角")
    ap.add_argument("--bg-gray", type=float, default=0.07,
                    help="背景灰度（直接写 8bit，0.29 ≈ #4a4a4a，接近 Persona 预览底色）")
    ap.add_argument("--aa", default="taa", choices=["taa", "none"],
                    help="抗锯齿：taa 与 Persona 预览一致，none 关闭")
    ap.add_argument("--backdrop", default="sky", choices=["sky", "persona", "on", "off"],
                    help="背景：sky 天空盒（默认，引擎预览天空球），persona Persona 预览天空球，on 旧灰背板，off 纯黑")
    ap.add_argument("--sky-mesh", dest="sky_mesh", default="",
                    help="天空球 StaticMesh 资产路径（留空用引擎默认 /Engine/EngineSky/SM_SkySphere）")
    ap.add_argument("--sky-material", dest="sky_material", default="",
                    help="天空球材质路径（留空用网格自带材质；persona 模式默认 PersonaSky）")
    ap.add_argument("--sky-drop", dest="sky_drop", type=float, default=0.35,
                    help="天空球球心相对相机的下沉量（按球半径比例，把地平线压到画面下部）")
    ap.add_argument("--backdrop-mat", dest="backdrop_mat", default="lit",
                    choices=["lit", "emissive"],
                    help="背板材质：lit 受光（默认，曝光与角色一致），emissive 自发光")
    ap.add_argument("--backdrop-image", dest="backdrop_image", default="",
                    help="背景贴图：引擎里的 Texture2D 资产路径（/Game/... 或 /Engine/...）")
    ap.add_argument("--exposure-mode", dest="exposure_mode", default="manual",
                    choices=["manual", "auto"],
                    help="曝光：manual 固定曝光（默认，背景变亮时角色才不会被压黑）")
    ap.add_argument("--exposure-ev", dest="exposure_ev", type=float, default=0.0,
                    help="曝光 EV 补偿，越大越亮")
    ap.add_argument("--exposure-lock", dest="exposure_lock", type=float, default=1.0,
                    help="锁定曝光的亮度目标（上下限设成同一值），越大越亮")
    ap.add_argument("--auto-fit", dest="auto_fit", action="store_true", default=False)
    ap.add_argument("--no-auto-fit", dest="auto_fit", action="store_false")
    ap.add_argument("--timeout", type=float, default=1800.0)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    if not os.path.isfile(a.job):
        print("!! 任务文件不存在: %s" % a.job)
        return 2
    payload = read_json(a.job) or {}
    tasks = [t for t in payload.get("tasks", []) if t.get("status") == "ready" and t.get("mesh")]
    if not tasks:
        print("!! 任务清单里没有可渲染的任务（需要 status=ready 且有 mesh）")
        return 2
    limit = a.task_limit if a.task_limit > 0 else len(tasks)
    tasks = tasks[:limit]

    print("=== 本次渲染 ===")
    for i, t in enumerate(tasks, 1):
        print("  %02d  %-42s  %.3fs  mesh=%s"
              % (i, t["as_name"], t.get("duration_sec") or 0.0, t["mesh"].split(".")[-1]))
    print("  分辨率 %dx%d @ %g fps  材质=%s  预热=%d tick"
          % (a.width, a.height, a.fps, a.material, a.warmup))

    out_dir = a.out.replace("\\", "/")
    base = {
        "job_file": a.job.replace("\\", "/"),
        "out_dir": out_dir,
        "width": a.width,
        "height": a.height,
        "fps": a.fps,
        "max_frames": a.frames,
        "task_limit": a.task_limit,
        "material_mode": a.material,
        "warmup_ticks": a.warmup,
        "scan_samples": a.scan_samples,
        "start_sec": a.start_sec,
        "fov": a.fov,
        "azimuth_deg": a.az,
        "az_offset_deg": a.az_offset,
        "elevation_deg": a.el,
        "margin": a.margin,
        "auto_frame": a.follow_camera,
        "lock_actor": a.lock_actor,
        "light_scale": a.light_scale,
        "light_key": a.light_key,
        "light_fill": a.light_fill,
        "light_sky": a.light_sky,
        "light_key_pitch": a.light_key_pitch,
        "light_key_yaw": a.light_key_yaw,
        "light_fill_pitch": a.light_fill_pitch,
        "light_fill_yaw": a.light_fill_yaw,
        "bg_gray": a.bg_gray,
        "aa_method": a.aa,
        "exposure_mode": a.exposure_mode,
        "exposure_ev": a.exposure_ev,
        "exposure_lock": a.exposure_lock,
        "backdrop": a.backdrop,
        "backdrop_image": a.backdrop_image,
        "backdrop_mat": a.backdrop_mat,
        "sky_mesh": a.sky_mesh,
        "sky_material": a.sky_material,
        "sky_drop": a.sky_drop,
    }
    if a.dry_run:
        print("\n[dry-run] command.json:")
        print(json.dumps(base, ensure_ascii=False, indent=2))
        return 0

    margin = a.margin
    if a.auto_fit:
        ff = ffmpeg_exe()
        pw, ph = min(a.width, 480), min(a.height, 270)
        target = 0.85
        for i in range(3):
            probe = dict(base)
            # 必须整段采样：只看第 0 帧会被"角色最小的那一拍"骗到，
            # margin 被压小之后，中等幅度的姿势就贴边裁切了。
            probe.update({"out_dir": os.path.join(out_dir, "_autofit").replace("\\", "/"),
                          "width": pw, "height": ph, "max_frames": 0,
                          "task_limit": 1, "margin": margin,
                          "warmup_ticks": min(a.warmup, 25)})
            done = run_pass(probe, min(a.timeout, 600), None)
            if (done or {}).get("phase") == "cancelled":
                print("!! 已按用户要求中断")
                return 130
            frames = (done or {}).get("frames") or []
            if not frames:
                print("  !! 自动构图失败，用当前 margin=%.2f 继续" % margin)
                break
            step = max(1, len(frames) // 8)
            sample = frames[::step][:8]
            ratios, cut = [], False
            for f in sample:
                bbox = detect_bbox(f["path"], ff)
                if not bbox:
                    continue
                cw, ch = bbox[0], bbox[1]
                if cw >= pw - 2 or ch >= ph - 2:
                    cut = True
                ratios.append(max(cw / float(pw), ch / float(ph)))
            if not ratios:
                print("  · 无法检测内容框，用 margin=%.2f" % margin)
                break
            r = max(ratios)
            print("  · 构图 %d/3: 抽样 %d 帧，最大占比 %.2f（目标 %.2f）margin=%.2f%s"
                  % (i + 1, len(sample), r, target, margin, "  出框" if cut else ""))
            if not cut and abs(r - target) < 0.06:
                break
            margin = max(1.1, min(8.0, margin * r / target))
        print("  -> 最终 margin=%.2f" % margin)

    base["margin"] = margin
    done = run_pass(base, a.timeout, "render") or {}
    frames = done.get("frames") or []
    if done.get("phase") == "cancelled":
        # 用户点了「中断渲染」：当前任务没渲完，帧不能拿去编码，
        # 交给 run_pipeline 只出已完成的片，并用独立退出码区分"中断"与"出错"
        print("\n=== 已中断 ===")
        print("  已渲帧数: %d（属于被中断的那个任务，不参与编码）" % len(frames))
        return 130
    print("\n=== 结束 ===")
    print("  阶段: %s   耗时: %ss   帧数: %d"
          % (done.get("phase"), done.get("elapsed"), len(frames)))
    if done.get("error"):
        print("  错误: %s" % done["error"][:500])
    missing = [f for f in frames if not os.path.isfile(f.get("path", ""))]
    print("  缺失帧: %d   总大小: %.1f MB"
          % (len(missing), sum(f.get("bytes") or 0 for f in frames) / 1024.0 / 1024.0))
    if frames:
        print("  首帧: %s" % frames[0]["path"])
        print("  末帧: %s" % frames[-1]["path"])
        chk = motion_check(frames, ffmpeg_exe())
        if chk:
            if chk["moving"]:
                print("  动作检测: 通过（帧间 PSNR 最大 %.1f dB，画面在变化）"
                      % chk["worst_psnr"])
            else:
                print("  动作检测: 失败！抽样帧间 PSNR 最高 %.1f dB，画面几乎静止"
                      % chk["worst_psnr"])
                print("            检查编辑器日志里 pause_anims / update_animation_in_editor")
    return 0 if (frames and not done.get("error") and not missing) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        # 外部 Ctrl-C / 关界面时通知编辑器内的渲染器收尾
        try:
            os.makedirs(IPC, exist_ok=True)
            with open(STOP_FILE, "w", encoding="utf-8") as fh:
                fh.write("stop")
        except Exception:
            pass
        sys.exit(130)
