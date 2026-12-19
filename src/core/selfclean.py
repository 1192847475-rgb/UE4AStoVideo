# -*- coding: utf-8 -*-
"""更新后清理旧版本残留（像 MAA 那样）。

用户覆盖安装新版时，上一版有、这一版没有的文件会留在目录里越堆越多。
这里用两份清单做差集：

    manifest.json   本次发行应有的文件（随包发布）
    .release.json   上次运行时记录的清单

只删除「上次清单里列过、本次清单里没有」的文件，用户自己放进去的
东西（比如自己录的 mp4、加的自定义配置）一律不碰。另外顺手清掉
渲染临时帧、__pycache__ 和早期版本留下的旧 exe。

调用时机：程序启动早期，界面还没建。任何一步失败都只是少清理一点，
不影响启动。
"""
import hashlib
import json
import subprocess
import tempfile
import threading
import time
import zipfile
import os
import shutil
import sys

MANIFEST = "manifest.json"
STATE = ".release.json"

# 早期版本用过的程序名：现在只保留 UE4toVideo.exe
KNOWN_OLD_EXES = ("AS渲染工具.exe", "ASBatchExporter.exe", "ASBatchExporter_old.exe")

# 无论如何都不删的东西（配置、用户数据）
KEEP = {
    "config/settings.local.json",
    "config/camera_presets.json",
}


def _read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _inside(root, path):
    root = os.path.normpath(root)
    path = os.path.normpath(path)
    return path == root or path.startswith(root + os.sep)


LEGACY = "UE4AStoVideo.exe"
CURRENT = "UE4toVideo.exe"


def _digest(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _cached_launcher(root, expected):
    # 旧更新器把 ZIP 留在 runtime/update。只读取清单指定的启动器，绝不解压整个缓存。
    folder = os.path.join(root, "runtime", "update")
    if not os.path.isdir(folder):
        return None
    for name in os.listdir(folder):
        if not name.lower().startswith(("ue4astovideo_", "ue4tovideo_")) or not name.lower().endswith(".zip"):
            continue
        try:
            with zipfile.ZipFile(os.path.join(folder, name)) as archive:
                info = archive.getinfo("UE4toVideo/" + LEGACY)
                if info.file_size > 1024 * 1024:
                    continue
                data = archive.read(info)
                if hashlib.sha256(data).hexdigest() == expected:
                    return data
        except (OSError, KeyError, RuntimeError, zipfile.BadZipFile):
            continue
    return None


def _replace_launcher(root, data):
    from updater import _log
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=root, prefix="utv-", suffix=".tmp", delete=False) as fh:
            tmp = fh.name
            fh.write(data)
        # 旧 GUI 退出后，PyInstaller 的父进程和其他实例可能仍握着文件。
        for attempt in range(121):
            try:
                os.replace(tmp, os.path.join(root, LEGACY))
                tmp = None
                _log(root, "repair: 已替换旧程序 UE4AStoVideo.exe，旧快捷方式将启动新版")
                return
            except PermissionError:
                if attempt == 120:
                    raise
                time.sleep(0.25)
    except OSError as exc:
        _log(root, "repair: 旧程序仍被占用，下次启动重试 %s" % exc)
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass


def _recover_upgrade(root, manifest):
    """旧更新器即使覆盖失败也会重开旧 exe。先转到已校验的新版，再修补旧入口。"""
    hashes = manifest.get("exe_sha256") or {}
    if not hashes.get(CURRENT) or not hashes.get(LEGACY) or not getattr(sys, "frozen", False):
        return
    running = os.path.normcase(os.path.abspath(sys.executable))
    current = os.path.join(root, CURRENT)
    legacy = os.path.join(root, LEGACY)
    from updater import _log
    try:
        if running == os.path.normcase(legacy):
            if _digest(current) != hashes[CURRENT]:
                _log(root, "repair: 新主程序校验失败，未切换")
                return
            subprocess.Popen([current], cwd=root, close_fds=True,
                             env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))
            _log(root, "repair: 旧入口仍在运行，已转到 UE4toVideo.exe")
            raise SystemExit(0)
        if running != os.path.normcase(current):
            return
        try:
            if os.path.isfile(legacy) and _digest(legacy) == hashes[LEGACY]:
                return
        except PermissionError:
            pass  # 另一个实例持有独占锁，仍需排队补换
        data = _cached_launcher(root, hashes[LEGACY])
        if data is None:
            _log(root, "repair: 未找到校验一致的旧版启动器，请重新解压完整安装包")
            return
        threading.Thread(target=_replace_launcher, args=(root, data), daemon=True).start()
    except (OSError, RuntimeError) as exc:
        _log(root, "repair: 旧版入口修复失败 %s" % exc)


def clean(root):
    """返回被删掉的相对路径列表（没有删东西就是空列表）"""
    removed = []
    root = os.path.abspath(root)

    manifest = _read(os.path.join(root, MANIFEST))
    _recover_upgrade(root, manifest)
    state = _read(os.path.join(root, STATE))
    pending = []
    cur = [p for p in (manifest.get("files") or []) if isinstance(p, str)]
    prev = [p for p in (state.get("files") or []) if isinstance(p, str)]

    if cur and prev:
        cur_set = {p.replace("\\", "/").lower() for p in cur}
        for rel in prev:
            norm = rel.replace("\\", "/")
            if norm.lower() in cur_set or norm.lower() in KEEP:
                continue
            target = os.path.join(root, norm.replace("/", os.sep))
            if not _inside(root, target) or not os.path.isfile(target):
                continue
            try:
                os.remove(target)
                removed.append(norm)
            except OSError:
                pending.append(norm)  # 临时被占用的旧文件保留在清单里，下次启动再清

    # 早期版本留下的另一种 exe
    me = os.path.basename(sys.executable).lower()
    for name in KNOWN_OLD_EXES:
        if name.lower() == me:
            continue
        target = os.path.join(root, name)
        if os.path.isfile(target):
            try:
                os.remove(target)
                removed.append(name)
            except OSError:
                pass

    # 渲染临时帧：每次渲完就该是空的，留着很占地方
    temp = os.path.join(root, "runtime", "temp")
    if os.path.isdir(temp):
        shutil.rmtree(temp, ignore_errors=True)
        removed.append("runtime/temp")

    # __pycache__（源码模式跑过才会出现）
    for dirpath, dirnames, _files in os.walk(root):
        for d in list(dirnames):
            if d == "__pycache__":
                shutil.rmtree(os.path.join(dirpath, d), ignore_errors=True)
                dirnames.remove(d)

    if cur:
        state["files"] = cur + pending
        state["version"] = manifest.get("version") or state.get("version")
        state["cleaned_at"] = _now()
        try:
            with open(os.path.join(root, STATE), "w", encoding="utf-8") as fh:
                json.dump(state, fh, ensure_ascii=False, indent=2)
        except Exception:
            pass
    return removed


def _now():
    import time
    return time.strftime("%Y-%m-%d %H:%M:%S")
