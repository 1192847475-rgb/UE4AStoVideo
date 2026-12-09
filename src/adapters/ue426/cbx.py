# -*- coding: utf-8 -*-
"""Content Browser 选中 AS -> 任务清单（不渲染、不改任何资产）

在 UE4.26 编辑器内运行：
    py G:/ASBatchExporter/src/adapters/ue426/cbx.py

产出：
    G:/ASBatchExporter/runtime/jobs/selection_<时间戳>.json
    G:/ASBatchExporter/runtime/jobs/latest.json

设计原则
--------
1. 只读：不创建资产、不修改关卡、不保存任何东西。
2. 打印全部用 ASCII，避免 UE 日志把中文吃成 ????（实测过）。
3. 每一步 try/except，单个资产解析失败不影响整体。
"""
import json
import os
import time

import unreal

ROOT = "G:/ASBatchExporter"
JOBS_DIR = os.path.join(ROOT, "runtime", "jobs")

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
    """AnimSequence -> Skeleton"""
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


def meshes_for_skeleton(skeleton_path):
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
        item["status"] = "need_mesh"
        item["notes"].append("%d mesh candidates, pick one" % len(candidates))
    else:
        item["status"] = "no_mesh"
        item["notes"].append("no skeletal mesh found for skeleton")

    return item


def main():
    if not hasattr(unreal, "EditorUtilityLibrary"):
        warn("EditorUtilityLibrary missing -> cannot read Content Browser selection")
        return {"ok": False, "error": "EditorUtilityLibrary missing"}

    selected = safe(lambda: unreal.EditorUtilityLibrary.get_selected_assets(), []) or []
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
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    with open(os.path.join(JOBS_DIR, "latest.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)

    for t in tasks:
        log("%02d | %-45s | %-12s | %.3fs | mesh=%s"
            % (t.get("index", 0), t.get("as_name", "")[:45], t.get("status", ""),
               t.get("duration_sec") or 0.0,
               (t.get("mesh") or "-")[:80]))
    log("written: %s" % out)
    return payload


main()
