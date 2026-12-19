# -*- coding: utf-8 -*-
"""应用内更新：下载 → 校验 → 用临时副本替换 → 自动重启。

为什么不能"直接覆盖"：正在运行的 exe 自己不能被写。
所以流程拆成三步：

  1. 主程序下载 Release 附件（zip），边下边把字节数报给界面；
  2. 主程序把自己复制到 %TEMP%，用 --apply-update 启动这份副本；
  3. 主程序退出 → 副本等它彻底退出 → 解压覆盖安装目录 → 拉起新版。

旧版本多出来的文件不在这里删：新版启动时 selfclean 会拿 .release.json（上一版
清单）和 manifest.json（新版清单）做差集，把上一版有、这一版没有的文件清掉。
"""
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

CHUNK = 32 * 1024          # 32K 一块：回调更密，进度不会一次跳 20%
PROGRESS_GAP = 0.05        # 每秒最多刷新 20 次，Tk 也不会被回调压住
SYNCHRONIZE = 0x00100000

# 包里这两个文件属于「发布者本机状态」，永远不许覆盖用户自己的
SKIP_RELS = ("config/settings.local.json", ".release.json")
EXE_NAME = "UE4toVideo.exe"


def human(n):
    """字节 → 4.4 MB / 820 KB"""
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        n = 0.0
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024.0 or unit == "GB":
            if unit == "B":
                return "%d B" % int(n)
            return ("%.1f %s" % (n, unit)) if n < 100 else ("%.0f %s" % (n, unit))
        n /= 1024.0
    return "%.1f GB" % n


def download(url, dst, on_progress=None, timeout=30.0, ua="UE4toVideo-updater"):
    """流式下载到 dst（先写 .part，成功后再改名，断点残留不会当成完整包）。

    on_progress(done, total)：total 拿不到时为 0。
    """
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".part"
    req = urllib.request.Request(url)
    req.add_header("User-Agent", ua)
    done = 0
    total = 0
    last = 0.0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as fh:
            try:
                total = int(resp.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                total = 0
            if on_progress:
                on_progress(done, total)
            while True:
                buf = resp.read(CHUNK)
                if not buf:
                    break
                fh.write(buf)
                done += len(buf)
                now = time.time()
                if on_progress and now - last >= PROGRESS_GAP:
                    last = now
                    on_progress(done, total)
        if total and done != total:
            raise IOError("下载不完整，收到 %d / %d 字节" % (done, total))
        if on_progress:
            on_progress(done, total or done)
        os.replace(tmp, dst)
    finally:
        if os.path.isfile(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    return dst, done, total


def zip_version(path):
    """读包内 manifest.json 里的 version；读不到返回空串。"""
    try:
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if name.endswith("manifest.json") and name.count("/") <= 1:
                    data = json.loads(zf.read(name).decode("utf-8"))
                    return str(data.get("version") or "")
    except Exception:
        pass
    return ""


def wait_pid(pid, timeout=180.0):
    """等主进程退出。返回 True = 已退出（或进程本来就不在）。"""
    try:
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(SYNCHRONIZE, False, int(pid))
        if not h:
            return True
        try:
            rc = k32.WaitForSingleObject(h, int(timeout * 1000))
            return rc == 0
        finally:
            k32.CloseHandle(h)
    except Exception:
        return True


def _log(root, line):
    try:
        log_dir = os.path.join(root, "runtime", "logs")
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, "update.log"), "a", encoding="utf-8") as fh:
            fh.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), line))
    except Exception:
        pass


def _launch(root):
    exe = os.path.join(root, EXE_NAME)
    if os.path.isfile(exe):
        subprocess.Popen([exe], cwd=root, close_fds=True,
                         env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))
        return True
    # 开发模式（python app/desktop_tk.py）：用同一个解释器把界面拉起来
    script = os.path.join(root, "app", "desktop_tk.py")
    if os.path.isfile(script):
        subprocess.Popen([sys.executable, script], cwd=root, close_fds=True)
        return True
    return False


def apply_update(zip_path, root, pid, timeout=180.0):
    """等旧进程退出 → 解压覆盖 → 拉起新版。返回退出码（0 成功）。"""
    root = os.path.abspath(root)
    if not wait_pid(pid, timeout):
        _log(root, "apply: 旧进程 %s 还没退出，放弃替换" % pid)
        return 3
    tmp = tempfile.mkdtemp(prefix="asbx_upd_")
    try:
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(tmp)
        base = tmp
        tops = [n for n in os.listdir(tmp) if not n.startswith(".")]
        if len(tops) == 1 and os.path.isdir(os.path.join(tmp, tops[0])):
            base = os.path.join(tmp, tops[0])      # 包里带了一层 UE4toVideo/
        copied = 0
        failed = []
        for dirpath, _dirs, files in os.walk(base):
            for name in files:
                src = os.path.join(dirpath, name)
                rel = os.path.relpath(src, base).replace("\\", "/")
                if rel.lower() in SKIP_RELS:
                    continue
                dst = os.path.join(root, rel.replace("/", os.sep))
                try:
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    # 刚退出的 exe 可能还被系统握着一小会儿，重试几次
                    for i in range(20):
                        try:
                            shutil.copy2(src, dst)
                            break
                        except PermissionError:
                            if i == 19:
                                raise
                            time.sleep(0.25)
                    copied += 1
                except Exception as exc:                   # noqa: BLE001
                    failed.append("%s (%s)" % (rel, exc))
        _log(root, "apply: 覆盖 %d 个文件，失败 %d 个 %s"
             % (copied, len(failed), "; ".join(failed[:3])))
    except Exception as exc:                               # noqa: BLE001
        _log(root, "apply: 解压失败 %r" % (exc,))
        _launch(root)                                      # 别把用户丢在没界面的状态
        return 2
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if failed:
        _log(root, "apply: 部分文件替换失败，请退出所有实例后重新安装")
        if os.name == "nt":
            msg = "部分文件未能更新，请关闭所有实例后重新解压安装包。\n" + "\n".join(failed[:3])
            ctypes.windll.user32.MessageBoxW(0, msg, "UE4toVideo 更新失败", 0x10)
        return 5
    if not _launch(root):
        _log(root, "apply: 新版启动了但找不到入口，请手动双击 %s" % EXE_NAME)
        return 4
    _log(root, "apply: 已拉起新版")
    return 0


def spawn_apply(zip_path, root, log_cb=None):
    """把自己复制到 %TEMP% 再执行 --apply-update（免得覆盖运行中的自己）。"""
    pid = os.getpid()
    root = os.path.abspath(root)
    if getattr(sys, "frozen", False):
        tmpdir = os.path.join(tempfile.gettempdir(), "UE4toVideo_update")
        os.makedirs(tmpdir, exist_ok=True)
        exe = os.path.join(tmpdir, "UE4toVideo_updater.exe")
        shutil.copyfile(sys.executable, exe)
        cmd = [exe, "--apply-update", zip_path, root, str(pid)]
    else:
        script = os.path.join(root, "app", "desktop_tk.py")
        cmd = [sys.executable, script, "--apply-update", zip_path, root, str(pid)]
    # DETACHED_PROCESS：主程序退出后它还能继续跑
    p = subprocess.Popen(cmd, cwd=root, close_fds=True, creationflags=0x00000008,
                         env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))
    if log_cb:
        log_cb("updater pid=%s" % p.pid)
    return p


def apply_cli(argv):
    """--apply-update <zip> <root> <pid>"""
    if len(argv) < 3:
        _log(os.getcwd(), "apply_cli: 参数不足 %r" % (argv,))
        return 2
    return apply_update(argv[0], argv[1], argv[2])
