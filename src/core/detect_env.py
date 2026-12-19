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
import time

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
    out = (r.stdout or b"").decode("utf-8-sig", "replace").strip()
    if r.returncode or not out:
        err = (r.stderr or b"").decode("utf-8-sig", "replace").strip()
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
        a = re.sub(r"^-?project=", "", arg.strip(), flags=re.I).strip('"')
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
    if not os.path.isfile(p):
        p = os.path.join(root, "Build", "Build.version")
    try:
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
        parts = [d.get("MajorVersion"), d.get("MinorVersion"), d.get("PatchVersion")]
        if all(isinstance(x, int) for x in parts):
            return "%d.%d.%d" % tuple(parts)
    except Exception:
        pass
    return ""


def version_label(version):
    match = re.match(r"^(\d+)\.(\d+)(?:\.\d+)?", version or "")
    if not match:
        return "UE4   ·   版本待检测"
    major, minor = map(int, match.groups())
    status = "未适配"
    if major == 4 and minor in (26, 27):
        status = "已配置"
    elif major == 4 and 20 <= minor <= 25:
        status = "实验适配"
    return "UE %s   ·   %s" % (match.group(), status)


def _wanted(name):
    return bool(name) and name.lower() in {n.lower() for n in EDITOR_NAMES}


def _image_path(pid, name):
    """只用 PROCESS_QUERY_LIMITED_INFORMATION 获取正在运行的编辑器程序路径。"""
    if os.name != "nt" or not pid:
        return ""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buffer))
        if kernel.QueryFullProcessImageNameW(wintypes.HANDLE(handle), 0, buffer, ctypes.byref(size)):
            path = os.path.realpath(buffer.value)  # 还原 Windows 8.3 短路径
            if os.path.basename(path).casefold() == name.casefold():
                return path
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))
    return ""


def _matching_log(project, exe, started):
    """只读 UE 日志头，核对引擎目录与本次进程启动时间，拒绝历史日志。"""
    name = os.path.splitext(os.path.basename(project))[0]
    log = os.path.join(os.path.dirname(project), "Saved", "Logs", name + ".log")
    try:
        with open(log, "rb") as fh:
            header = fh.read(256 * 1024).decode("utf-8-sig", "replace")
        opened = re.search(r"Log file open,\s*(\d+/\d+/\d+ \d+:\d+:\d+)", header)
        base = re.search(r"LogInit: Base Directory:\s*([^\r\n]+)", header)
        if not opened or not base or not started:
            return None
        stamp = time.mktime(time.strptime(opened.group(1), "%m/%d/%y %H:%M:%S"))
        if not -3 <= stamp - float(started) <= 120:
            return None
        if not os.path.samefile(base.group(1).strip(), os.path.dirname(exe)):
            return None
        match = re.search(r"LogInit: Engine Version:\s*(\d+\.\d+\.\d+)", header)
        return match.group(1) if match else ""
    except (OSError, ValueError, OverflowError):
        return None


def _active_project(root, exe, name, started):
    """定制引擎的工程可能和引擎并列。只检查相邻一级目录，不递归扫描磁盘。"""
    if not (root and exe and name and started) or re.search(r'[\\/:*?"<>|]', name):
        return "", ""
    found = {}
    for parent in (root, os.path.dirname(root)):
        if os.path.dirname(parent) == parent:
            continue
        folders = [parent]
        try:
            with os.scandir(parent) as entries:
                for entry in entries:
                    if entry.name.startswith(".") or entry.name.casefold() == "ugit":
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        folders.append(entry.path)
        except OSError:
            continue
        for folder in folders:
            candidate = os.path.join(folder, name + ".uproject")
            if not os.path.isfile(candidate):
                continue
            version = _matching_log(candidate, exe, started)
            if version is not None:
                found[os.path.realpath(candidate)] = version
    if len(found) > 1:
        return "", None  # 不允许历史配置替用户决定同名工程
    return next(iter(found.items())) if found else ("", "")


def _process_rows():
    # 即便 CIM 隐藏了管理员进程的路径，Get-Process 通常仍能读取窗口标题。
    names = ",".join("'%s'" % os.path.splitext(n)[0] for n in EDITOR_NAMES)
    filt = " OR ".join("Name='%s'" % n for n in EDITOR_NAMES)
    script = """
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8
$ErrorActionPreference='Stop'
$rows=@{}
try {
    Get-CimInstance Win32_Process -Filter "%s" | ForEach-Object {
        $rows[[int]$_.ProcessId]=@{ProcessId=$_.ProcessId;Name=$_.Name;ExecutablePath=$_.ExecutablePath;CommandLine=$_.CommandLine}
    }
} catch { }
Get-Process -Name %s -ErrorAction SilentlyContinue | ForEach-Object {
    $idNumber=$_.Id
    if (!$rows.ContainsKey($idNumber)) {
        $rows[$idNumber]=@{ProcessId=$idNumber;Name=$_.ProcessName+'.exe'}
    }
    try { $rows[$idNumber].Title=$_.MainWindowTitle } catch { }
    try { $rows[$idNumber].Started=([DateTimeOffset]$_.StartTime).ToUnixTimeSeconds() } catch { }
    try { if (!$rows[$idNumber].ExecutablePath) { $rows[$idNumber].ExecutablePath=$_.Path } } catch { }
}
ConvertTo-Json -InputObject @($rows.Values) -Compress -Depth 4
""" % (filt, names)
    return _json_list(_run_ps(script))


def list_editors():
    """只返回实时进程。路径缺失与没有进程是两种不同状态。"""
    rows = _process_rows()
    out = []
    for row in rows:
        name = (row.get("Name") or "").strip()
        if not _wanted(name):
            continue
        exe = (row.get("ExecutablePath") or "").strip()
        if not exe:
            exe = _image_path(row.get("ProcessId"), name)
        root = engine_root_from_exe(exe)
        proj = project_from_cmdline(row.get("CommandLine") or "")
        title = (row.get("Title") or "").strip()
        match = re.match(r"^(.+?)\s+[-–—]\s+(?:虚幻编辑器|Unreal Editor|Unreal Engine|UE4)", title, re.I)
        project_name = os.path.splitext(os.path.basename(proj))[0] if proj else ""
        if not project_name and match:
            project_name = match.group(1).strip(" *")
        version = engine_version(root)
        ambiguous = False
        if not proj and project_name:
            proj, log_version = _active_project(root, exe, project_name, row.get("Started"))
            ambiguous = log_version is None
            version = version or log_version or ""
        out.append({
            "pid": row.get("ProcessId"),
            "name": name,
            "editor_exe": exe,
            "engine_root": root,
            "cmd_exe": _cmd_exe(root, name),
            "project": proj,
            "project_name": project_name,
            "ambiguous": ambiguous,
            "version": version,
        })
    # 有工程路径的排前面（那是真正加载了工程的编辑器，比纯启动器进程有用）
    out.sort(key=lambda x: (not x["project"], x["pid"] or 0))
    return out


def resolve_editor(info, saved):
    """仅在工程名吻合、路径仍存在时沿用配置。绝不根据历史配置虚构进程。"""
    item = dict(info)
    name = item.get("project_name") or ""
    known = saved.get("project_file") or ""
    same = name and name.casefold() == os.path.splitext(os.path.basename(known))[0].casefold()
    if item.get("project"):
        same = os.path.normcase(item["project"]) == os.path.normcase(known)
    if not item.get("project") and item.get("engine_root") and saved.get("engine_root"):
        same = same and os.path.normcase(os.path.realpath(item["engine_root"])) == os.path.normcase(
            os.path.realpath(saved["engine_root"]))
    if item.get("ambiguous"):
        same = False
    reused = []
    if same and not item.get("project") and os.path.isfile(known):
        item["project"] = known
        reused.append("工程")
    root = saved.get("engine_root") or ""
    if same and not item.get("engine_root") and os.path.isdir(root):
        exe = saved.get("editor_exe") or os.path.join(root, "Engine", "Binaries", "Win64", item["name"])
        if os.path.isfile(exe) and os.path.basename(exe).casefold() == item["name"].casefold():
            item.update(engine_root=root, editor_exe=exe, cmd_exe=_cmd_exe(root, item["name"]),
                        version=engine_version(root) or saved.get("engine_version", "").split("-")[0])
            reused.append("引擎")
    item["reused"] = reused
    return item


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
