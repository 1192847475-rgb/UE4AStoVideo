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
import json
import os
import shutil
import sys

MANIFEST = "manifest.json"
STATE = ".release.json"

# 早期版本用过的程序名：现在只保留 UE4AStoVideo.exe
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


def clean(root):
    """返回被删掉的相对路径列表（没有删东西就是空列表）"""
    removed = []
    root = os.path.abspath(root)

    manifest = _read(os.path.join(root, MANIFEST))
    state = _read(os.path.join(root, STATE))
    cur = [p for p in (manifest.get("files") or []) if isinstance(p, str)]
    prev = [p for p in (state.get("files") or []) if isinstance(p, str)]

    if cur and prev:
        cur_set = {p.replace("\\", "/") for p in cur}
        for rel in prev:
            norm = rel.replace("\\", "/")
            if norm in cur_set or norm in KEEP:
                continue
            target = os.path.join(root, norm.replace("/", os.sep))
            if not _inside(root, target) or not os.path.isfile(target):
                continue
            try:
                os.remove(target)
                removed.append(norm)
            except OSError:
                pass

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
        state["files"] = cur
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
