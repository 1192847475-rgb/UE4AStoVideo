# -*- coding: utf-8 -*-
"""Content Browser 选中 AS -> 任务清单（不渲染、不改任何资产）

在 UE4 编辑器内运行（由工具自动调用，一般不用手跑）：
    py <工具目录>/src/adapters/ue426/cbx.py

产出（工具目录可换，根据本脚本位置定位）：
    <工具目录>/runtime/jobs/selection_<时间戳>.json
    <工具目录>/runtime/jobs/latest.json

设计原则
--------
1. 只读：不创建资产、不修改关卡、不保存任何东西。
2. 打印全部用 ASCII，避免 UE 日志把中文吃成 ????（实测过）。
3. 每一步 try/except，单个资产解析失败不影响整体。
"""
from __future__ import division, unicode_literals
from io import open
import json
import os
import re
import time

import unreal

def jobs_dir():
    """优先使用本轮脚本的路径，避免沿用另一个安装目录的任务。"""
    here = globals().get("__file__") or ""
    if here and os.path.isfile(here):
        root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(here)))))
        return os.path.join(root, "runtime", "jobs")
    raise RuntimeError("Cannot locate cbx.py. Run this script as a file.")


JOBS_DIR = jobs_dir()

FPS = 60.0


def log(msg):
    unreal.log("[ASBX] %s" % msg)


def warn(msg):
    unreal.log_warning("[ASBX] %s" % msg)


def safe(fn, default=None):
    try:
        return fn()
    except Exception as exc:
        warn("failed: %s" % str(exc)[:200])
        return default


def class_name_of(obj):
    return safe(lambda: obj.get_class().get_name(), "") or ""


def asset_data_of(asset):
    """尽量拿到 AssetData（含 package_name / object_path / asset_class）"""
    path = safe(lambda: asset.get_path_name(), "") or ""
    try:
        ad = unreal.EditorAssetLibrary.find_asset_data(path)
        if ad and ad.is_valid():
            return ad
    except Exception:
        pass
    return None


def normalize_path(p):
    """'/Game/A/B.B' -> '/Game/A/B'"""
    if not p:
        return ""
    return str(p).split(".")[0] if "." in str(p) else str(p)


def resolve_skeleton(asset):
    """AnimSequence / AnimMontage -> Skeleton（4.26 两种资产都直接暴露该属性）"""
    sk = safe(lambda: asset.get_editor_property("skeleton"))
    if sk is None:
        return None, ""
    return sk, safe(lambda: sk.get_path_name(), "") or ""


def preview_mesh_of(skeleton):
    """Skeleton 自带的预览 Mesh。4.26 没把该属性暴露给 Python，
    这里只在存在时取用，取不到就静默回退到资产注册表。"""
    if skeleton is None:
        return "", None
    try:
        val = skeleton.get_editor_property("preview_mesh")
    except Exception:
        return "", None
    if val is None:
        return "", None
    # 可能是 SoftObjectPath / 字符串
    raw = safe(lambda: val.get_editor_property("asset_path_name"), None)
    if not raw:
        raw = safe(lambda: str(val), None)
    if not raw:
        return "", None
    raw = str(raw)
    if not raw or raw == "None" or not raw.startswith("/Game"):
        return "", None
    return normalize_path(raw), raw


_MESH_CACHE = {}


def meshes_for_skeleton(skeleton_path):
    # 一批 AS / AM 常共用骨架，只遍历一次引用关系。
    if skeleton_path not in _MESH_CACHE:
        _MESH_CACHE[skeleton_path] = _query_meshes(skeleton_path)
    return _MESH_CACHE[skeleton_path]


def _query_meshes(skeleton_path):
    """骨架 -> 同骨架的 SkeletalMesh 候选（走资产注册表，不逐个加载）
    4.26 的 get_referencers 必须带 AssetRegistryDependencyOptions，否则直接报参数缺失。"""
    if not skeleton_path:
        return []
    ar = unreal.AssetRegistryHelpers.get_asset_registry()
    pkg = normalize_path(skeleton_path)
    opts = safe(lambda: unreal.AssetRegistryDependencyOptions(), None)
    refs = None
    if opts is not None:
        refs = safe(lambda: ar.get_referencers(pkg, opts), None)
    if refs is None:
        refs = safe(lambda: ar.get_referencers(pkg), [])
    refs = refs or []
    out = []
    for ref in refs:
        assets = safe(lambda: ar.get_assets_by_package_name(ref), []) or []
        for ad in assets:
            if str(ad.asset_class) == "SkeletalMesh":
                out.append({"path": str(ad.object_path), "package": str(ad.package_name)})
    # 去重 + 排序，保证每次结果一致
    seen, uniq = set(), []
    for m in sorted(out, key=lambda x: x["path"]):
        if m["path"] not in seen:
            seen.add(m["path"])
            uniq.append(m)
    return uniq


DEFAULT_ROLE = "Ann"      # 项目约定：狼人模式 MVP 结算动画默认挂 Ann


def mesh_short(path):
    """'/Game/X/SK_Ann.SK_Ann' -> 'SK_Ann'"""
    return str(path or "").split(".")[-1].split("/")[-1]


def mesh_base(short):
    """'SK_Ann_V03_Main' -> 'Ann_V03_Main'"""
    s = str(short or "")
    return s[3:] if s.lower().startswith("sk_") else s


def role_of(path):
    """从路径取角色目录名：/Hero/Ann/... 或 /Hero/Ann_V03/... -> 'ann'"""
    parts = [p for p in str(path or "").replace("\\", "/").split("/") if p]
    if "Hero" in parts:
        i = parts.index("Hero")
        if i + 1 < len(parts):
            return parts[i + 1].split("_")[0].lower()
    return ""


_MAT_CACHE = {}


def material_count(path):
    """这个 Mesh 有几个材质槽真的挂了材质。

    这是判断「有没有皮」最硬的指标：项目里 SK_Ann / SK_Azhao 的材质槽是 None，
    直接渲染就是灰模（看起来像"只有骨骼"）；真正带皮的是 *_Retarget 那几份，
    6 个槽分别挂 Head/Body/Hair/Outfit，颜色才对。
    返回 -1 表示加载失败。
    """
    if path in _MAT_CACHE:
        return _MAT_CACHE[path]
    n = -1
    try:
        m = unreal.load_asset(path)
        if m is not None:
            mats = m.get_editor_property("materials")
            n = 0
            for entry in (mats or []):
                try:
                    if entry.get_editor_property("material_interface") is not None:
                        n += 1
                except Exception:
                    pass
    except Exception as exc:
        warn("material_count failed %s: %s" % (path, str(exc)[:80]))
    _MAT_CACHE[path] = n
    return n


def role_key(path):
    """'/Hero/Ann_V03/Ann_V03_Base/...' -> 'ann'；取不到就用 Mesh 名"""
    parts = [p for p in str(path or "").replace("\\", "/").split("/") if p]
    name = ""
    if "Hero" in parts:
        i = parts.index("Hero")
        if i + 1 < len(parts):
            name = parts[i + 1]
    if not name:
        name = mesh_base(mesh_short(path))
    # 目录名是 Ann_V03（大写 V），先转小写再掐版本号，否则匹配不到
    return re.sub(r"_v\d+$", "", name.lower())


def guess_mesh(as_name, candidates, as_path=""):
    """按 AS 名字找角色，再在「属于这个角色」的 Mesh 里挑材质最全的一个。

    为什么要按材质挑：同角色的几份 Mesh 长得一样但完整度差很多 ——
      SK_Ann                2 槽全空   -> 灰模
      SK_Ann_V03_Main       2 槽全空   -> 灰模
      SK_Ann_V03_Retarget   6 槽全满   -> 正常角色
    名字最像的那个反而是空壳，所以材质槽数量才是主排序键。

    返回 (mesh_path, 说明)；找不到角色就返回 ("", "")，交给上层标 need_mesh。
    """
    if not candidates:
        return "", ""

    toks = [t.lower() for t in str(as_name or "").split("_")
            if len(t) >= 2 and t.lower() not in ("as", "am")]
    vers = [t for t in toks if re.match(r"^v\d+$", t)]
    roles = [t for t in toks if not re.match(r"^v\d+$", t)]

    # AS 自己放在哪个角色目录下，比名字更可信：
    # .../Hero/Ann_V03/Ann_V03_Base/Animation/AS_Ann_Wolf_Mvp
    if as_path and "/Hero/" in as_path.replace("\\", "/"):
        r = role_key(as_path)
        # 路径可能是 .../Hero/Animation/Social/AM_xxx：中间那层是分类目录不是角色名，
        # 把它当成角色会让所有 Mesh 都对不上，直接忽略这类通用目录名
        if r and r not in roles and r not in ("animation", "animations", "anim",
                                              "animset", "common", "social", "shared"):
            roles.insert(0, r)

    def base(path):
        return mesh_base(mesh_short(path)).lower()

    group = []
    for c in candidates:
        path = c.get("path") or c.get("package") or ""
        if not path:
            continue
        if role_key(path) in roles:
            group.append(path)
            continue
        b = base(path)
        if any(b == r or b.startswith(r + "_") for r in roles):
            group.append(path)

    if not group:
        # 名字里没角色名：按项目习惯默认 Ann；没有 Ann 就不猜，让人工选
        for c in candidates:
            path = c.get("path") or ""
            if role_key(path) == DEFAULT_ROLE.lower() or base(path) == DEFAULT_ROLE.lower():
                group.append(path)

    if not group:
        return "", ""

    def rank(path):
        mc = material_count(path)
        b = base(path)
        exact = 0
        for r in roles:
            if b == r:
                exact = 3
                break
            if b.startswith(r + "_"):
                exact = max(exact, 2)
        ver = 1 if vers and any(v in b for v in vers) else 0
        # 材质多的优先 -> 名字精确的优先 -> 版本对得上的优先 -> 路径短的优先
        return (-(mc if mc >= 0 else -1), -exact, -ver, len(path))

    best = min(group, key=rank)
    return best, "%d of %d candidates, %d materials" % (
        len(group), len(candidates), material_count(best))


def describe(asset, index):
    cls = class_name_of(asset)
    path = safe(lambda: asset.get_path_name(), "") or ""
    name = safe(lambda: asset.get_name(), "") or ""
    item = {
        "index": index,
        "as_name": name,
        "as_path": path,
        "asset_class": cls,
        "skeleton": "",
        "mesh": "",
        "mesh_source": "",
        "mesh_candidates": [],
        "duration_sec": None,
        "frames_at_60": None,
        "status": "ready",
        "notes": [],
    }

    if cls not in ("AnimSequence", "AnimMontage"):
        item["status"] = "skipped"
        item["notes"].append("not an animation asset (%s)" % cls)
        return item

    # 时长
    length = safe(lambda: float(asset.get_editor_property("sequence_length")), None)
    if length is None:
        length = safe(lambda: float(asset.get_editor_property("play_length")), None)
    if length is None:
        # AnimMontage 的时长接口（C++ GetPlayLength），老属性名取不到时兜底
        length = safe(lambda: float(asset.get_play_length()), None)
    if length is None:
        for lib in ("AnimationLibrary", "AnimationBlueprintLibrary"):
            getter = getattr(getattr(unreal, lib, None), "get_sequence_length", None)
            if callable(getter):
                length = safe(lambda: float(getter(asset)))
                if length is not None:
                    break
    if length is not None:
        item["duration_sec"] = round(length, 4)
        item["frames_at_60"] = max(1, int(round(length * FPS)))

    # 骨架
    sk_obj, sk_path = resolve_skeleton(asset)
    item["skeleton"] = sk_path
    if not sk_path:
        item["status"] = "no_skeleton"
        item["notes"].append("skeleton not resolved")
        return item

    # Mesh：优先骨架预览 Mesh，其次唯一同骨架 Mesh
    pm_path, _ = preview_mesh_of(sk_obj)
    candidates = meshes_for_skeleton(sk_path)
    item["mesh_candidates"] = [c["path"] for c in candidates]

    if pm_path:
        item["mesh"] = pm_path
        item["mesh_source"] = "skeleton.preview_mesh"
    elif len(candidates) == 1:
        item["mesh"] = candidates[0]["path"]
        item["mesh_source"] = "only_skeletalmesh_of_skeleton"
    elif len(candidates) > 1:
        # 候选各自有几个有效材质槽：界面挑 Mesh 时要靠它分辨「带皮」和「空壳」
        item["mesh_candidate_materials"] = dict(
            (c["path"], material_count(c["path"])) for c in candidates)
        # 共用骨架 + 多角色 Mesh：按 AS 名字猜，猜中直接可用，界面里可改
        pick, why = guess_mesh(item["as_name"], candidates, item["as_path"])
        if pick:
            item["mesh"] = pick
            item["mesh_source"] = "guessed"
            print("[ASBX] guess %s -> %s (%s)"
                  % (item["as_name"], mesh_short(pick), why))
        else:
            item["status"] = "need_mesh"
            item["notes"].append("%d mesh candidates, pick one" % len(candidates))
    else:
        item["status"] = "no_mesh"
        item["notes"].append("no skeletal mesh found for skeleton")

    # 材质槽有效数：0 = 空壳（渲染出来是灰模），界面据此标红
    if item.get("mesh"):
        item["mesh_materials"] = material_count(item["mesh"])
    else:
        item["mesh_materials"] = 0

    return item


def selected_assets():
    lib = getattr(unreal, "EditorUtilityLibrary", None)
    getter = getattr(lib, "get_selected_assets", None)
    if callable(getter):
        return getter() or []
    data = getattr(lib, "get_selected_asset_data", None)
    if callable(data):
        return [item.get_asset() for item in (data() or [])]
    raise RuntimeError("EditorUtilityLibrary missing: enable Editor Scripting Utilities")


def main():
    _MESH_CACHE.clear()
    _MAT_CACHE.clear()
    selected = selected_assets()
    log("selection count = %d" % len(selected))

    tasks = []
    for i, asset in enumerate(selected, 1):
        try:
            tasks.append(describe(asset, i))
        except Exception as exc:
            tasks.append({"index": i, "as_name": "?", "as_path": "?", "status": "error",
                          "notes": [str(exc)[:200]]})

    project = safe(lambda: unreal.Paths.get_project_file_path(), "") or ""
    payload = {
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "project": project,
        "fps": FPS,
        "task_count": len(tasks),
        "tasks": tasks,
    }

    if not os.path.isdir(JOBS_DIR):
        os.makedirs(JOBS_DIR)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out = os.path.join(JOBS_DIR, "selection_%s.json" % stamp)
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    for path in (out, os.path.join(JOBS_DIR, "latest.json")):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(data if isinstance(data, type("")) else data.decode("utf-8"))

    for t in tasks:
        log("%02d | %-45s | %-12s | %.3fs | mesh=%s"
            % (t.get("index", 0), t.get("as_name", "")[:45], t.get("status", ""),
               t.get("duration_sec") or 0.0,
               (t.get("mesh") or "-")[:80]))
    log("written: %s" % out)
    return payload


main()
