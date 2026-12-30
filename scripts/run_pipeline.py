# -*- coding: utf-8 -*-
"""一键流程：Content Browser 选中 AS / AM -> 确认 -> 渲染 PNG -> 编码 MP4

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
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
IPC = os.path.join(ROOT, "runtime", "ipc")
STATUS_FILE = os.path.join(IPC, "status.json")
STOP_FILE = os.path.join(IPC, "stop.flag")
JOBS = os.path.join(ROOT, "runtime", "jobs")
TEMP = os.path.join(ROOT, "runtime", "temp")
# ue_render 用这个退出码告诉这里"是用户中断，不是出错"
CANCELLED_CODE = 130

sys.path.insert(0, os.path.join(ROOT, "src", "core"))
import procutil  # noqa: E402
import mp4_encoder  # noqa: E402
import notify_audio  # noqa: E402
import clip_layout  # noqa: E402
import cyek_sidecar  # noqa: E402
from launcher import script_cmd  # noqa: E402
try:
    from version import APP_VERSION  # noqa: E402
except Exception:
    # 使用版目录里没有 version.py 时退回 manifest.json 的版本号
    try:
        with open(os.path.join(ROOT, "manifest.json"), encoding="utf-8") as _mf:
            APP_VERSION = str(json.load(_mf).get("version") or "")
    except Exception:
        APP_VERSION = ""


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
    r = procutil.run(script_cmd(remote, ["--file", entry.replace("\\", "/")]),
                       capture_output=True, env=env, timeout=180)
    out = (r.stdout or b"").decode("utf-8", "replace")
    if "成功: True" not in out:
        print("!! 读取失败。请确认 UE 编辑器已打开且工程已加载。")
        print(out[-1200:])
        return None
    return read_json(os.path.join(JOBS, "latest.json"))


def print_tasks(tasks):
    print("\n%-4s %-40s %8s %6s %4s  %-10s %s" %
          ("#", "AS / AM 名称", "时长", "帧数", "重复", "状态", "Mesh"))
    print("-" * 116)
    for t in tasks:
        mesh = os.path.basename((t.get("mesh") or "").split(".")[-1]) if t.get("mesh") else "-"
        print("%-4d %-40s %7.3fs %6s %4s  %-10s %s" % (
            t.get("index", 0), (t.get("as_name") or "")[:40],
            t.get("duration_sec") or 0.0, t.get("frames_at_60") or "-",
            clip_layout.repeat_of(t), t.get("status"), mesh))
        for n in t.get("notes") or []:
            print("      · %s" % n)


def encode_task(t, frames_root, out_dir, cfg_raw, fps=None):
    """单个任务出片，返回 (name, info, err)。

    必须用本次渲染的 fps，不能用配置里的默认值：
    30fps 抓的帧按 60fps 编码会让成片正好快一倍
    """
    ff = cfg_raw["ffmpeg"]["ffmpeg_exe"]
    fp = cfg_raw["ffmpeg"]["ffprobe_exe"]
    fps = float(fps or cfg_raw["render"]["fps"])
    crf = int(cfg_raw["render"]["crf"])
    name = t["as_name"]
    frames = os.path.join(frames_root, name)
    if not os.path.isdir(frames):
        return name, None, "没有帧目录"
    # 同名直接覆盖，不生成 _2 / _3 这类增量副本：
    # 增量文件会让资产目录里堆一堆版本难以辨认，覆盖才是常规软件的语义。
    # 覆盖确认在界面层做（渲染前弹窗），这里只提示一句。
    target = os.path.join(out_dir, name + ".mp4")
    if os.path.isfile(target):
        print("  覆盖: %s" % target)

    # 成片排布：重复 N 次 + 每段动画末尾补黑屏到 0.5s 刻度（按当前 fps 自适应）
    plan = clip_layout.clip_plan(t.get("duration_sec") or 0.0, fps,
                                 clip_layout.repeat_of(t))
    enc_dir = frames
    asm_dir = ""
    if plan["repeat"] > 1 or plan["pad_frames"] > 0:
        src_files = clip_layout.list_frames(frames)
        if not src_files:
            return name, None, "帧目录里没有 PNG"
        asm_dir = os.path.join(frames_root, "_asm_%s" % name)
        try:
            if os.path.isdir(asm_dir):
                shutil.rmtree(asm_dir, ignore_errors=True)
            clip_layout.assemble_frames(src_files, asm_dir, plan)
        except Exception as exc:
            if os.path.isdir(asm_dir):
                shutil.rmtree(asm_dir, ignore_errors=True)
            return name, None, "拼帧失败: %s" % str(exc)[:120]
        enc_dir = asm_dir
        print("  ↻ 重复 %d 次 · 每段 %.3fs 动画 + %.3fs 黑屏 = %.3fs，成片 %.3fs / %d 帧"
              % (plan["repeat"], plan["anim_frames"] / fps, plan["pad_frames"] / fps,
                 plan["seg_sec"], plan["total_sec"], plan["total_frames"]))

    # 通知层音效：按帧目录里的 notify_sfx.json 从 Wwise 工程找音频、混成音轨；
    # 重复渲染时通知清单跟着复制到每段，音轨总长对齐成片总时长（黑屏段自然静音）
    source_plan = notify_audio.load_plan(frames)
    sfx_plan = clip_layout.expand_sfx_plan(source_plan, plan)
    mix_wav, ainfo = None, {}
    try:
        mix_wav, ainfo = notify_audio.build_audio_mix(frames, cfg_raw, ff, plan=sfx_plan)
    except Exception as exc:
        print("  ! 通知音效处理异常（按无声视频继续）: %s" % str(exc)[:160])
    if ainfo.get("events"):
        print("  ♪ 音效: %s" % notify_audio.describe(ainfo))
    try:
        ok, err, _ = mp4_encoder.encode(enc_dir, target, ff, fps=fps, crf=crf, audio=mix_wav)
    finally:
        if asm_dir and os.path.isdir(asm_dir):
            shutil.rmtree(asm_dir, ignore_errors=True)
    if not ok:
        return name, None, err or "编码失败"
    if mix_wav and os.path.isfile(mix_wav):
        try:
            os.remove(mix_wav)  # 已封进 mp4，中间文件不留在帧目录里
        except Exception:
            pass
    info = mp4_encoder.probe(target, fp)
    # CYEK Studio 联动：成片旁原子写入同名 .utv.json（CYEK-UTV 1.0）
    try:
        sidecar = cyek_sidecar.publish(target, info, plan, source_plan, APP_VERSION)
        print("  ✎ 联动清单: %s" % os.path.basename(sidecar))
    except Exception as exc:
        print("  ! MP4 已保留，CYEK 动画清单未更新: %s" % str(exc)[:180])
    return name, info, ""


def report(name, info, err, want):
    """打印单个任务的结果，返回失败数（0 或 1）"""
    if not info:
        print("  ✗ %-40s %s" % (name, (err or "")[:120]))
        return 1
    got = info.get("duration") or 0.0
    note = ""
    if want and abs(got - want) > max(0.05, want * 0.03):
        note = "   ⚠ 时长与任务清单不一致（期望 %.3fs）" % want
    print("  ✓ %-40s %s %dx%d %s %s 帧  %.3fs  %.2f MB%s%s"
          % (name, info.get("codec"), info.get("width") or 0, info.get("height") or 0,
             info.get("pix_fmt"), info.get("frames"),
             got, (info.get("size") or 0) / 1024.0 / 1024.0,
             ("  ♪%s" % info.get("audio_codec")) if info.get("has_audio") else "",
             note))
    return 0


def render_stream(cmd, ready, frames_root, out_dir, cfg_raw, fps):
    """跑渲染进程，边渲边出片：一个任务渲完立刻编码成 mp4。

    不攒到最后统一编码——那样界面上要等到全部渲完才看到第一个文件。
    完成与否看 status.json 的 task_index 是否已经走到下一个任务
    （渲染器是 cleanup 之后才 task_i += 1，此时上一任务的帧一定写完了）。
    被用户中断（退出码 130）时，只出已经整段渲完的任务，被中断那个的
    半成品帧当场清掉，绝不生成半截 mp4。
    """
    started = time.time()
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    print("\n=== 出片（渲完一个编一个）===")
    proc = procutil.popen(cmd, env=env)
    dur = {}
    for t in ready:
        _p = clip_layout.clip_plan(t.get("duration_sec") or 0.0, fps,
                                   clip_layout.repeat_of(t))
        dur[t["as_name"]] = _p["total_sec"]
    results, bad, pending = [], 0, 0

    def flush_to(n):
        nonlocal bad, pending
        while pending < n and pending < len(ready):
            t = ready[pending]
            name, info, err = encode_task(t, frames_root, out_dir, cfg_raw, fps)
            bad += report(name, info, err, dur.get(name))
            results.append((name, info, err))
            pending += 1

    last_st = None
    try:
        while True:
            # status.json 由 ue_render 启动时删掉重建，比本次启动还早的残留不认
            fresh = False
            try:
                fresh = os.path.getmtime(STATUS_FILE) >= started - 2
            except OSError:
                fresh = False
            st = read_json(STATUS_FILE) if fresh else None
            if st:
                last_st = st
                flush_to(max(0, min(int(st.get("task_index") or 0), len(ready))))
            if proc.poll() is not None:
                break
            time.sleep(0.5)
    finally:
        code = proc.wait()

    if code == CANCELLED_CODE:
        cut = 0
        cut_name = ""
        if last_st:
            try:
                cut = int(last_st.get("task_index"))
            except (TypeError, ValueError):
                cut = -1
            cut_name = last_st.get("task_name") or ""
        cut = max(0, min(cut, len(ready)))
        # 只出"已经整段渲完"的那些：被中断的那个还没走到下一个任务，不能算
        flush_to(cut)
        if not cut_name and last_st is not None and cut < len(ready):
            cut_name = ready[cut]["as_name"]
        if cut_name:
            # 这行会标红，用于事后定位"是哪个动画被中断的"
            print("✗ 中断: %s（第 %d/%d 个）半成品帧已清理，不生成 mp4"
                  % (cut_name, min(cut + 1, len(ready)), len(ready)))
            drop_frames(os.path.join(frames_root, cut_name))
        # 自动构图试渲的临时帧也一起收掉，别留在 temp 里
        drop_frames(os.path.join(frames_root, "_autofit"))
        prune_frames_root(frames_root)
        return code, results, bad

    flush_to(len(ready))   # 收尾：中途出错/被停时也把已有帧的任务出片
    return code, results, bad


def drop_frames(path):
    """删掉某个任务的半成品帧目录（只在中断时用）"""
    try:
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
            print("  已清理半成品帧: %s" % path)
    except Exception as exc:
        print("  !! 清理半成品帧失败: %s" % str(exc)[:120])


def prune_frames_root(frames_root):
    """帧根目录空了就一并收掉，别在 runtime/temp 里留空壳"""
    try:
        if os.path.isdir(frames_root) and not os.listdir(frames_root):
            os.rmdir(frames_root)
    except Exception:
        pass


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
                    help="保留根位移（默认已开启，保留该开关仅为兼容旧用法）")
    ap.add_argument("--inplace", action="store_true",
                    help="把角色锁在原地表演（抵消根位移），不跟随 Persona 预览")
    ap.add_argument("--follow-camera", action="store_true",
                    help="逐帧跟随角色（默认固定机位）")
    ap.add_argument("--az", type=float, default=None,
                    help="方位角：0=正对角色，负值转向角色右侧，正值转左侧")
    ap.add_argument("--el", type=float, default=None,
                    help="仰角：正值相机抬高俯视，0=平视，负值仰视")
    ap.add_argument("--fov", type=float, default=None,
                    help="视野角：90 = 编辑器视口/Persona 预览的默认广角")
    ap.add_argument("--margin", type=float, default=None,
                    help="留白倍率：1.0 恰好贴边，1.25 四周留 25%% 余量")
    a = ap.parse_args()

    cfg_raw = load_cfg()
    width = a.width or int(cfg_raw["render"]["width"])
    height = a.height or int(cfg_raw["render"]["height"])
    fps = a.fps or float(cfg_raw["render"]["fps"])
    # 输出目录必须显式给出：默认落在仓库里会污染 git，所以这里不留兜底路径
    out_dir = (a.out or cfg_raw.get("output_dir") or "").strip()
    if not out_dir:
        print("\n必须用 --out 指定输出目录（不能默认写进工具目录，会污染 git 提交）。")
        return 2

    if a.job:
        payload = read_json(a.job) or {}
        print("使用任务清单: %s" % a.job)
    else:
        payload = collect_selection() or {}

    tasks = payload.get("tasks") or []
    if not tasks:
        print("\n没有任务。请在 UE 的 Content Browser 里 Ctrl 多选 AS / AM 动画后重试。")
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
    # 任务清单统一用绝对路径：编辑器内渲染器的工作目录和这里不同，相对路径会找不到文件
    job_path = os.path.abspath(a.job) if a.job else os.path.join(JOBS, "latest.json")
    cmd = script_cmd(os.path.join(HERE, "ue_render.py"), [
        "--job", job_path,
        "--out", frames_root.replace("\\", "/"),
        "--width", str(width), "--height", str(height), "--fps", "%g" % fps,
        "--frames", str(a.frames), "--task-limit", str(len(ready)),
    ])
    if a.inplace:
        cmd.append("--inplace")
    if a.follow_camera:
        cmd.append("--follow-camera")
    for flag, val in (("--az", a.az), ("--el", a.el),
                      ("--fov", a.fov), ("--margin", a.margin)):
        if val is not None:
            cmd.extend([flag, "%g" % val])
    # 模型朝向偏移：0 = 正对模型正面。默认取配置，不当成"用户参数"暴露在界面上
    az_off = (cfg_raw.get("camera") or {}).get("az_offset_deg", -90.0)
    cmd.extend(["--az-offset", "%g" % float(az_off)])
    # 背景：Persona 预览是灰底，所以默认开一块"受光灰板"，不走自发光（会压曝光）
    cam = cfg_raw.get("camera") or {}
    cmd.extend([
        "--backdrop", str(cam.get("backdrop") or "sky"),
        "--backdrop-mat", str(cam.get("backdrop_mat") or "lit"),
        "--bg-gray", "%g" % float(cam.get("bg_gray", 0.07)),
    ])
    if cam.get("backdrop_image"):
        cmd.extend(["--backdrop-image", str(cam["backdrop_image"])])
    if cam.get("sky_mesh"):
        cmd.extend(["--sky-mesh", str(cam["sky_mesh"])])
    if cam.get("sky_material"):
        cmd.extend(["--sky-material", str(cam["sky_material"])])
    if cam.get("sky_drop") is not None:
        cmd.extend(["--sky-drop", "%g" % float(cam["sky_drop"])])
    # 灯光参数在 settings.local.json 的 light 段：对齐 Persona 预览时按需微调
    lt = cfg_raw.get("light") or {}
    if lt:
        cmd.extend([
            "--light-key", "%g" % float(lt.get("key", 7.0)),
            "--light-fill", "%g" % float(lt.get("fill", 2.5)),
            "--light-sky", "%g" % float(lt.get("sky", 1.0)),
            "--light-key-pitch", "%g" % float(lt.get("key_pitch", -35.0)),
            "--light-key-yaw", "%g" % float(lt.get("key_yaw", -25.0)),
            "--light-fill-pitch", "%g" % float(lt.get("fill_pitch", 35.0)),
            "--light-fill-yaw", "%g" % float(lt.get("fill_yaw", 160.0)),
        ])
    print("\n开始渲染（编辑器窗口不要关闭）...")
    # 上一轮「中断」留下的标记不能带进这一轮，否则一开渲就被判为中断
    try:
        if os.path.isfile(STOP_FILE):
            os.remove(STOP_FILE)
    except Exception:
        pass
    if a.no_encode:
        # 只留帧、不出片（排查用）
        r = procutil.run(cmd, env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        print("\n已跳过编码。帧目录: %s  退出码 %d" % (frames_root, r.returncode))
        return 0 if r.returncode == 0 else 3
    code, results, bad = render_stream(cmd, ready, frames_root, out_dir, cfg_raw, fps)
    if code == CANCELLED_CODE:
        print("\n=== 已中断 ===")
        print("  中断前已完成 %d 个（这些 mp4 保留）" % len(results))
        print("  输出目录: %s" % out_dir)
        if os.path.isdir(frames_root):
            print("  已完成任务的帧还留着（可删）: %s" % frames_root)
        print("  被中断的那个动画的帧已清理，日志里那一行标红，可导出留档。")
        return CANCELLED_CODE
    if code != 0:
        print("!! 渲染未完整成功，退出码 %d。帧保留在 %s" % (code, frames_root))

    print("\n=== 汇总 ===")
    print("  成功 %d / %d" % (len(results) - bad, len(results)))
    print("  输出目录: %s" % out_dir)
    print("  帧目录（可删）: %s" % frames_root)
    if bad:
        print("  失败任务已保留帧，便于排查。")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
