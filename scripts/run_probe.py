# -*- coding: utf-8 -*-
"""
Phase 0 · 探针启动器（外部 Python 3.11 运行，不进 UE 进程内）

职责很单一：拉起一个独立的 UE4Editor-Cmd 子进程跑探针，收集输出，判定结果。
不修改公司工程任何文件，不执行 git 操作。

用法（在 G:\\ASBatchExporter 下）:
    python scripts/run_probe.py            # 启动器模式：命令线探针
    python scripts/run_probe.py --check     # 只做前置检查，不启动 UE
"""

import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

sys.path.insert(0, os.path.join(ROOT, "src", "core"))
import procutil  # noqa: E402
SETTINGS_LOCAL = os.path.join(ROOT, "config", "settings.local.json")
SETTINGS = os.path.join(ROOT, "config", "settings.json")
PROBE = os.path.join(ROOT, "src", "adapters", "ue426", "probe_env.py")
LOG_DIR = os.path.join(ROOT, "runtime", "logs")
RESULT = os.path.join(LOG_DIR, "phase0_probe.json")
STDOUT_LOG = os.path.join(LOG_DIR, "phase0_probe_stdout.log")


def load_settings():
    """本地私有配置优先，其次模板。"""
    for path in (SETTINGS_LOCAL, SETTINGS):
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh), path
    raise SystemExit("找不到配置文件：%s" % SETTINGS_LOCAL)


def preflight():
    """启动 UE 前把能查的都查清，避免跑到一半才发现缺东西。"""
    cfg, src = load_settings()
    print("配置文件: %s" % src)

    problems = []

    cmd_exe = cfg.get("ue", {}).get("cmd_exe") or cfg.get("cmd_exe")
    project = cfg.get("ue", {}).get("project_file") or cfg.get("project_file")

    if not cmd_exe or not os.path.isfile(cmd_exe):
        problems.append("UE4Editor-Cmd.exe 路径无效: %r" % cmd_exe)
    if not project or not os.path.isfile(project):
        problems.append("uproject 路径无效: %r" % project)
    if not os.path.isfile(PROBE):
        problems.append("探针脚本不存在: %s" % PROBE)

    print("  Cmd     : %s  [%s]" % (cmd_exe, "OK" if cmd_exe and os.path.isfile(cmd_exe) else "缺失"))
    print("  项目    : %s  [%s]" % (project, "OK" if project and os.path.isfile(project) else "缺失"))
    print("  探针脚本: %s  [%s]" % (PROBE, "OK" if os.path.isfile(PROBE) else "缺失"))

    # 已有编辑器在跑时提醒（不阻止，只提示）
    try:
        out = procutil.run(
            ["tasklist", "/FI", "IMAGENAME eq UE4Editor.exe"],
            capture_output=True, timeout=20,
        ).stdout.decode("mbcs", "replace")
        running = out.count("UE4Editor.exe")
        if running:
            print("  提示    : 当前已有 %d 个 UE4Editor 进程在运行（不会干扰本探测）" % running)
    except Exception:
        pass

    if problems:
        print("\n前置检查未通过：")
        for p in problems:
            print("  - " + p)
        return None
    print("\n前置检查通过。")
    return cfg


def dump_diagnostics():
    """探针没跑起来时，把日志里真正有用的几行捞出来，不用人肉翻 2400 行。"""
    if not os.path.isfile(STDOUT_LOG):
        print("   (没有 stdout 日志)")
        return
    keys = ("LogWindows: Error", "Critical error", "LogPython: Error",
            "Could not load", "Traceback", "Exception")
    print("\n----- 日志中的关键行 -----")
    shown = 0
    with open(STDOUT_LOG, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if any(k in line for k in keys):
                print("   " + line.rstrip()[:300])
                shown += 1
                if shown >= 15:
                    break
    if not shown:
        print("   (未找到明显错误行，请人工查看日志)")


def run_probe(cfg):
    os.makedirs(LOG_DIR, exist_ok=True)
    if os.path.isfile(RESULT):
        os.remove(RESULT)

    cmd_exe = cfg["ue"]["cmd_exe"] if "ue" in cfg else cfg["cmd_exe"]
    project = cfg["ue"]["project_file"] if "ue" in cfg else cfg["project_file"]

    args = [
        cmd_exe,
        project,
        "-run=pythonscript",
        # 注意：必须用正斜杠。UE 命令行解析会把 \u、\n 之类当成转义序列，
        # 例如 adapters\ue426 会被吃成 adapters?（2026-12-09 实测踩坑）。
        "-script=%s" % PROBE.replace("\\", "/"),
        "-unattended",
        "-nopause",
        "-nosplash",
        "-stdout",
        "-NoSound",
        "-NullRHI",
    ]

    env = dict(os.environ)
    env["ASBX_PROBE_OUT"] = RESULT.replace("\\", "/")

    print("\n启动命令线探针（预计 1-3 分钟）...")
    print("  " + " ".join(args))
    t0 = time.time()

    with open(STDOUT_LOG, "w", encoding="utf-8", errors="replace") as fh:
        proc = procutil.popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env=env)
        for raw in proc.stdout:
            line = raw.decode("mbcs", "replace")
            fh.write(line)
            if "[ASBX]" in line:
                print("  " + line.rstrip())
        proc.wait()

    elapsed = round(time.time() - t0, 1)
    print("\n进程结束，退出码 = %s，耗时 %s 秒" % (proc.returncode, elapsed))
    print("完整输出: %s" % STDOUT_LOG)

    if not os.path.isfile(RESULT):
        print("!! 未生成探针报告，说明脚本在 UE 内未跑起来。请看 stdout 日志。")
        dump_diagnostics()
        return 1

    with open(RESULT, "r", encoding="utf-8") as fh:
        rep = json.load(fh)

    print("\n===== 探针结果摘要 =====")
    print("模式        : %s" % rep.get("mode"))
    print("类存在      : %d 个" % len(rep.get("plugins_present", [])))
    print("类缺失      : %s" % ", ".join(rep.get("plugins_missing", [])) or "(无)")
    print("推荐路线    : %s" % rep.get("verdict", {}).get("recommended"))
    print("理由        : %s" % rep.get("verdict", {}).get("reason"))
    print("报告 JSON   : %s" % RESULT)
    return 0


def main():
    if "--check" in sys.argv:
        ok = preflight()
        return 0 if ok else 2
    cfg = preflight()
    if not cfg:
        return 2
    return run_probe(cfg)


if __name__ == "__main__":
    sys.exit(main())
