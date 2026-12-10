# -*- coding: utf-8 -*-
"""
渲染 Agent 外部客户端（Python 3.11 运行）

用法：
    python scripts/ue_agent.py start                    # 启动编辑器（若未启动）并等待就绪
    python scripts/ue_agent.py status                   # 查看状态
    python scripts/ue_agent.py render --as <AS路径> --frames 5
    python scripts/ue_agent.py render --as <AS路径> --full --out <目录>
    python scripts/ue_agent.py stop                     # 结束编辑器

设计要点：编辑器【常驻】，一次启动后可反复渲染，不再重复加载项目与编译着色器。
"""

import argparse
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

sys.path.insert(0, os.path.join(ROOT, "src", "core"))
import procutil  # noqa: E402
SETTINGS_LOCAL = os.path.join(ROOT, "config", "settings.local.json")
AGENT = os.path.join(ROOT, "src", "adapters", "ue426", "agent.py")
IPC = os.path.join(ROOT, "runtime", "ipc")
STATUS = os.path.join(IPC, "status.json")
LOG = os.path.join(ROOT, "runtime", "logs", "ue_agent_editor.log")
EMPTY_MAP = "/Engine/Maps/Entry.Entry"
READY_TIMEOUT = 300
JOB_TIMEOUT = 900


def cfg():
    with open(SETTINGS_LOCAL, "r", encoding="utf-8") as fh:
        return json.load(fh)


def read_status():
    if not os.path.isfile(STATUS):
        return None
    try:
        with open(STATUS, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def pid_alive(pid):
    if not pid:
        return False
    try:
        out = procutil.run(["tasklist", "/FI", "PID eq %d" % pid],
                             capture_output=True, timeout=20).stdout
        return str(pid) in out.decode("mbcs", "replace")
    except Exception:
        return False


def ensure_started(wait=True, allow_launch=False):
    """检查 Agent 是否已在编辑器里运行。

    默认【不自动启动编辑器】：由用户自己打开编辑器（着色器已热、加载快），
    然后在 Output Log 里执行一次 `py <agent.py>` 注入 Agent。
    """
    st = read_status()
    if st and pid_alive(st.get("pid")):
        print("编辑器 Agent 已在运行 (PID %s, ready=%s)" % (st.get("pid"), st.get("ready")))
        return st
    if not allow_launch:
        if not wait:
            return None
        print("未检测到 Agent。请在 UE 编辑器里执行一次注入：")
        print("")
        print("   1) File > New Level > Empty Level   （建议，避免在正在编辑的关卡里生成临时 Actor）")
        print("   2) Output Log 输入并回车：")
        print("        py %s" % AGENT.replace("\\", "/"))
        print("")
        print("等待 Agent 就绪（最多 %d 秒）..." % READY_TIMEOUT)
        t0 = time.time()
        last = 0
        while time.time() - t0 < READY_TIMEOUT:
            st = read_status()
            if st and st.get("ready"):
                print("Agent 就绪，用时 %.0f 秒" % (time.time() - t0))
                return st
            if time.time() - t0 - last > 10:
                last = time.time() - t0
                print("  ...等待 %d 秒" % last)
            time.sleep(2)
        print("!! 等待超时，未检测到 Agent")
        return None

    c = cfg()["ue"]
    args = [
        c["editor_exe"], c["project_file"], EMPTY_MAP,
        "-ExecCmds=py %s" % AGENT.replace("\\", "/"),
        "-windowed", "-ResX=960", "-ResY=540",
        "-nosplash", "-NoSound", "-NoVSync",
    ]
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    os.makedirs(IPC, exist_ok=True)
    fh = open(LOG, "w", encoding="utf-8", errors="replace")
    proc = procutil.popen(args, stdout=fh, stderr=subprocess.STDOUT)
    print("启动编辑器 PID=%d，等待 Agent 就绪（项目大，约 1-2 分钟）..." % proc.pid)
    if not wait:
        return None
    t0 = time.time()
    last = 0
    while time.time() - t0 < READY_TIMEOUT:
        st = read_status()
        if st and st.get("ready"):
            print("Agent 就绪，用时 %.0f 秒" % (time.time() - t0))
            return st
        if proc.poll() is not None:
            print("!! 编辑器提前退出，退出码 %s" % proc.returncode)
            return None
        if time.time() - t0 - last > 20:
            last = time.time() - t0
            print("  ...等待 %0.f 秒" % last)
        time.sleep(2)
    print("!! 等待超时")
    return None


def send_job(as_path, mesh_path=None, out_dir=None, frames=5, full=False,
             res=(1920, 1080), fps=60, hide_mesh=False, margin=2.0):
    st = ensure_started()
    if not st:
        print("Agent 未就绪，放弃")
        return None
    job_id = "j%d" % int(time.time() * 1000)
    cmd = {
        "job_id": job_id,
        "as_path": as_path,
        "mesh_path": mesh_path or "",
        "out_dir": out_dir or os.path.join(ROOT, "runtime", "temp", "ue_out").replace("\\", "/"),
        "res_x": res[0], "res_y": res[1],
        "frames": frames, "fps": fps,
        "mode": "full" if full else "sample",
        "hide_mesh": bool(hide_mesh),
        "margin": margin,
    }
    os.makedirs(IPC, exist_ok=True)
    cpath = os.path.join(IPC, "cmd_%s.json" % job_id)
    with open(cpath, "w", encoding="utf-8") as fh:
        json.dump(cmd, fh, indent=2, ensure_ascii=False)
    print("已下发任务 %s，等待结果..." % job_id)

    rpath = os.path.join(IPC, "res_%s.json" % job_id)
    t0 = time.time()
    while time.time() - t0 < JOB_TIMEOUT:
        if os.path.isfile(rpath):
            with open(rpath, "r", encoding="utf-8") as fh:
                return json.load(fh)
        time.sleep(1)
    print("!! 任务超时")
    return None


def print_result(res):
    if not res:
        print("无结果")
        return 1
    print("\n===== 渲染结果 =====")
    print("任务   : %s" % res.get("job_id"))
    print("成功   : %s" % res.get("ok"))
    if res.get("error"):
        print("错误   :\n%s" % res["error"][:1500])
    meta = res.get("meta") or {}
    print("AS     : %s" % meta.get("as_path"))
    print("Mesh   : %s" % meta.get("mesh_path"))
    print("时长   : %.4f 秒" % (meta.get("length") or 0))
    print("输出   : %s" % meta.get("out_dir"))
    print("相机   : %s" % meta.get("camera"))
    caps = res.get("captures") or []
    print("帧数   : %d（成功 %d）" % (len(caps), sum(1 for c in caps if c.get("ok"))))
    for c in caps[:8]:
        print("   f%03d t=%.4f %s %d 字节" % (c["i"], c["time"], "OK" if c.get("ok") else "失败",
                                              c.get("bytes") or 0))
    if len(caps) > 8:
        print("   ...")
    return 0 if res.get("ok") else 1


def stop():
    st = read_status()
    if st and pid_alive(st.get("pid")):
        procutil.run(["taskkill", "/F", "/T", "/PID", str(st["pid"])], capture_output=True)
        print("已结束编辑器 PID %s" % st["pid"])
    else:
        print("没有运行中的 Agent")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["start", "status", "render", "stop"])
    ap.add_argument("--as", dest="as_path")
    ap.add_argument("--mesh")
    ap.add_argument("--out")
    ap.add_argument("--frames", type=int, default=5)
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--hide-mesh", action="store_true")
    ap.add_argument("--margin", type=float, default=2.0)
    a = ap.parse_args()

    if a.action == "start":
        st = ensure_started()
        print(json.dumps(st or {}, indent=2, ensure_ascii=False))
        return 0
    if a.action == "status":
        print(json.dumps(read_status() or {}, indent=2, ensure_ascii=False))
        return 0
    if a.action == "stop":
        stop()
        return 0
    if not a.as_path:
        print("render 需要 --as")
        return 2
    res = send_job(a.as_path, a.mesh, a.out, a.frames, a.full,
                   hide_mesh=a.hide_mesh, margin=a.margin)
    return print_result(res)


if __name__ == "__main__":
    sys.exit(main())
