# -*- coding: utf-8 -*-
"""自动识别本机 UE 环境：从「正在运行的编辑器进程」里读出引擎根与工程路径。

只做只读查询，不注入进程、不读进程内存、不改任何 git 配置：
    · 进程列表与启动参数用 Win32_Process（WMI）查询，等同任务管理器的「命令行」列
    · 引擎安装位置兜底查注册表 HKLM\\SOFTWARE\\EpicGames\\Unreal Engine

对外三个函数：
    list_editors()      正在跑的 UE 编辑器（带引擎根 / 工程 / 版本）
    list_engines()      注册表里登记的引擎（编辑器没开时兜底用，只有引擎根）
    detect_ffmpeg()     PATH 与常见目录里的 ffmpeg / ffprobe
"""
import base64
import json
import os
import re
import shutil
import sys

import procutil

# 4.26 的编辑器、命令行版，以及 5.x 改名后的对应程序
EDITOR_NAMES = (
    "UE4Editor.exe", "UE4Editor-Win64-DebugGame.exe",
    "UE4Editor-Cmd.exe",
    "UnrealEditor.exe", "UnrealEditor-Win64-DebugGame.exe",
    "UnrealEditor-Cmd.exe",
)

_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]", re.IGNORECASE)


def _tool_root():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _powershell():
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                       "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    if os.path.isfile(exe):
        return exe
    return shutil.which("powershell") or "powershell"


def _run_ps(script, timeout=20):
    """跑一段 PowerShell，返回标准输出文本。

    用 -EncodedCommand（UTF-16LE base64）：脚本里带引号、中文都不怕被命令行拆分，
    也免掉 Windows 参数转义那一堆坑。
    """
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    r = procutil.run(
        [_powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-EncodedCommand", enc],
        capture_output=True, timeout=timeout)
    out = (r.stdout or b"").decode("utf-8", "replace").strip()
    if not out:
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        raise RuntimeError(err[:300] or "PowerShell 没有返回内容")
    return out


def _json_list(text):
    """ConvertTo-Json 单条时输出对象、多条时输出数组，这里统一成列表"""
    data = json.loads(text)
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    return []


def engine_root_from_exe(exe):
    """由 UE4Editor.exe 全路径往上找「含 Engine/Binaries/Win64 的那一层」"""
    if not exe:
        return ""
    d = os.path.dirname(os.path.abspath(exe))
    for _ in range(7):
        if os.path.isdir(os.path.join(d, "Engine", "Binaries", "Win64")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return ""


def _split_args(cmdline):
    """按 Windows 规则拆启动参数：双引号内的空格不算分隔（路径带空格很常见）"""
    args, buf, in_quote = [], [], False
    for ch in cmdline:
        if ch == '"':
            in_quote = not in_quote
        elif ch == " " and not in_quote:
            if buf:
                args.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        args.append("".join(buf))
    return args


def project_from_cmdline(cmdline):
    """参数里以 .uproject 结尾的那一个，就是该进程加载的工程。

    不能拿正则在整个命令行里找「盘符开头到 .uproject」：编辑器自身路径也在
    命令行里，正则会把 exe 路径一起吞进去（路径中间有空格的参数必须靠引号切分）。
    """
    if not cmdline:
        return ""
    for arg in reversed(_split_args(cmdline)):
        a = arg.strip().strip('"')
        if a.lower().endswith(".uproject") and _DRIVE_RE.match(a):
            # 启动参数里常见双反斜杠（C:\Proj\\Game\\X.uproject），normpath 归一
            return os.path.normpath(a).replace("/", "\\")
    return ""


def _cmd_exe(root, name_hint):
    """命令行版（UE4Editor-Cmd.exe）：同一目录里有就用，找不到留空"""
    if not root:
        return ""
    win64 = os.path.join(root, "Engine", "Binaries", "Win64")
    for name in ("UE4Editor-Cmd.exe", "UnrealEditor-Cmd.exe"):
        p = os.path.join(win64, name)
        if os.path.isfile(p):
            return p
    return ""


def engine_version(root):
    """Engine/Build/Build.version 里的 4.26.2 这种三段号；读不到留空"""
    if not root:
        return ""
    p = os.path.join(root, "Engine", "Build", "Build.version")
    try:
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
        parts = [d.get("MajorVersion"), d.get("MinorVersion"), d.get("PatchVersion")]
        if all(isinstance(x, int) for x in parts):
            return "%d.%d.%d" % tuple(parts)
    except Exception:
        pass
    return ""


def _wanted(name):
    return bool(name) and name.lower() in {n.lower() for n in EDITOR_NAMES}


def list_editors():
    """正在运行的 UE 编辑器列表，按进程号升序。

    每条：pid / name / engine_root / editor_exe / cmd_exe / project / project_name / version
    查不到返回空列表（没开编辑器是正常情况，不抛异常）。
    """
    filt = " OR ".join("Name='%s'" % n for n in EDITOR_NAMES)
    script = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8\r\n"
        "$ErrorActionPreference='SilentlyContinue'\r\n"
        "$p=@(Get-CimInstance Win32_Process -Filter \"%s\" | "
        "Select-Object ProcessId,Name,ExecutablePath,CommandLine)\r\n"
        "if ($p.Count -eq 0) { Write-Output '[]' }\r\n"
        "else { ConvertTo-Json -InputObject $p -Compress -Depth 4 }\r\n" % filt
    )
    try:
        rows = _json_list(_run_ps(script))
    except Exception:
        return []

    out = []
    for row in rows:
        name = (row.get("Name") or "").strip()
        if not _wanted(name):
            continue
        exe = (row.get("ExecutablePath") or "").strip()
        if not exe and not (row.get("CommandLine") or ""):
            continue                      # 权限不足、拿不到任何信息的进程直接跳过
        root = engine_root_from_exe(exe)
        proj = project_from_cmdline(row.get("CommandLine") or "")
        out.append({
            "pid": row.get("ProcessId"),
            "name": name,
            "editor_exe": exe,
            "engine_root": root,
            "cmd_exe": _cmd_exe(root, name),
            "project": proj,
            "project_name": os.path.splitext(os.path.basename(proj))[0] if proj else "",
            "version": engine_version(root),
        })
    # 有工程路径的排前面（那是真正加载了工程的编辑器，比纯启动器进程有用）
    out.sort(key=lambda x: (not x["project"], x["pid"] or 0))
    return out


def list_engines():
    """注册表登记的引擎（Epic Launcher 装的才有；公司定制引擎通常查不到）"""
    roots = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\EpicGames\Unreal Engine") as key:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(key, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(key, sub) as sk:
                        val = winreg.QueryValueEx(sk, "InstalledDirectory")[0]
                    if val and os.path.isdir(os.path.join(val, "Engine", "Binaries", "Win64")):
                        roots.append({"key": sub, "engine_root": val.replace("/", "\\")})
                except OSError:
                    continue
    except Exception:
        pass
    return roots


def detect_ffmpeg():
    """找 ffmpeg/ffprobe：PATH → 常见目录 → 工具自带的 tools/ffmpeg/bin"""
    dirs = []
    found = shutil.which("ffmpeg")
    if found:
        d = os.path.dirname(found)
        if os.path.isfile(os.path.join(d, "ffprobe.exe")):
            return {"ffmpeg_exe": os.path.join(d, "ffmpeg.exe"),
                    "ffprobe_exe": os.path.join(d, "ffprobe.exe"),
                    "source": "PATH"}
    for env in ("FFMPEG_HOME", "FFMPEG_DIR"):
        v = os.environ.get(env)
        if v:
            dirs.append(os.path.join(v, "bin"))
            dirs.append(v)
    dirs += [r"G:\Tools\ffmpeg\bin", r"C:\ffmpeg\bin", r"C:\Program Files\ffmpeg\bin",
             os.path.join(_tool_root(), "tools", "ffmpeg", "bin")]
    for d in dirs:
        f = os.path.join(d, "ffmpeg.exe")
        p = os.path.join(d, "ffprobe.exe")
        if os.path.isfile(f) and os.path.isfile(p):
            return {"ffmpeg_exe": f, "ffprobe_exe": p, "source": d}
    return {}


def to_patch(info):
    """把一条编辑器信息转成配置补丁（键名与 settings.local.json 对齐）"""
    ue = {}
    for key, src in (("engine_root", "engine_root"), ("editor_exe", "editor_exe"),
                     ("cmd_exe", "cmd_exe"), ("project_file", "project"),
                     ("engine_version", "version")):
        val = (info.get(src) or "").strip()
        if val:
            ue[key] = val.replace("/", "\\")
    patch = {"ue": ue} if ue else {}
    ff = detect_ffmpeg()
    if ff:
        patch["ffmpeg"] = {"ffmpeg_exe": ff["ffmpeg_exe"].replace("/", "\\"),
                           "ffprobe_exe": ff["ffprobe_exe"].replace("/", "\\")}
    return patch


if __name__ == "__main__":
    for e in list_editors():
        print(json.dumps(e, ensure_ascii=False, indent=2))
    print("注册表引擎:", list_engines())
    print("ffmpeg:", detect_ffmpeg())
