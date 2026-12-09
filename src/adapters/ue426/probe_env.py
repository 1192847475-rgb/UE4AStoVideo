# -*- coding: utf-8 -*-
"""
Phase 0 · UE4.26.2 API 能力探针（严格只读）

设计原则
--------
1. 不创建任何 UE 资产，不修改关卡，不保存任何东西。
2. 每一项独立 try/except，单个失败不影响整体。
3. **每完成一个阶段立刻落盘**：UE 是 C++ 程序，Python 的 try/except 拦不住
   access violation。2026-12-09 实测：命令线模式调 spawn_actor_from_class 直接
   空指针崩溃，导致全部结果丢失。所以必须增量写盘。

运行方式（二选一，由外部 launcher 决定）
----------------------------------------
A. 命令线模式（无 Viewport，只能做 API / 资产层探测）:
   UE4Editor-Cmd.exe RED.uproject -run=pythonscript -script=G:/.../probe_env.py
B. 编辑器模式（有 Viewport，可做场景级探测）:
   UE4Editor.exe RED.uproject -ExecCmds="py G:/.../probe_env.py"

注意：路径必须用正斜杠。UE 命令行解析会把 adapters\\ue426 里的 \\ue 当转义吃掉。

输出
----
JSON 报告写到环境变量 ASBX_PROBE_OUT 指定的路径；
同时在 Output Log 打印以 [ASBX] 开头的可 grep 摘要。
"""

import json
import os
import sys
import time
import traceback

try:
    import unreal
except ImportError:  # 不在 UE 内
    sys.stderr.write("[ASBX] FATAL: 此脚本必须在 UE 的 Python 环境内运行\n")
    raise

DEFAULT_OUT = "G:/ASBatchExporter/runtime/logs/phase0_probe.json"
OUT_PATH = os.environ.get("ASBX_PROBE_OUT", DEFAULT_OUT)
TARGET_ASSET = "AS_Teapot_Relax_Run"

report = {
    "probe_version": "1.1",
    "target_asset": TARGET_ASSET,
    "mode": None,
    "is_commandlet": None,
    "stages_done": [],
    "checks": {},
    "class_attrs": {},
    "asset_registry": {},
    "errors": [],
    "skipped": [],
}


def log(msg):
    unreal.log("[ASBX] " + str(msg))


def dump():
    """把当前结果立刻写盘。随时崩溃都不丢已采集的数据。"""
    try:
        out_dir = os.path.dirname(OUT_PATH)
        if out_dir and not os.path.isdir(out_dir):
            os.makedirs(out_dir)
        tmp = OUT_PATH + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(report, fh, indent=2, ensure_ascii=False, default=str)
        if os.path.isfile(OUT_PATH):
            os.remove(OUT_PATH)
        os.rename(tmp, OUT_PATH)
        return True
    except Exception as exc:
        log("写盘失败: %s" % exc)
        return False


def check(name, fn):
    """执行一个检测项，记录 ok/失败原因，绝不抛出。"""
    try:
        report["checks"][name] = {"ok": True, "value": fn()}
    except Exception as exc:
        report["checks"][name] = {
            "ok": False,
            "error": "%s: %s" % (type(exc).__name__, exc),
        }
    return report["checks"][name]


def skip(name, reason):
    report["skipped"].append({"check": name, "reason": reason})
    log("  SKIP %-26s %s" % (name, reason))


def dump_attrs(class_name, keywords=None, cap=80):
    """把某个 unreal 类的可用方法/属性名导出来，用于判断接口是否存在。"""
    try:
        cls = getattr(unreal, class_name, None)
        if cls is None:
            report["class_attrs"][class_name] = None
            return None
        names = [n for n in dir(cls) if not n.startswith("_")]
        if keywords:
            kws = [k.lower() for k in keywords]
            names = [n for n in names if any(k in n.lower() for k in kws)]
        names = sorted(names)[:cap]
        report["class_attrs"][class_name] = names
        return names
    except Exception as exc:
        report["class_attrs"][class_name] = {"error": str(exc)}
        return None


# --------------------------------------------------------------------------
# Stage 1 · 环境与项目信息
# --------------------------------------------------------------------------
def stage_env():
    cmdline = unreal.SystemLibrary.get_command_line()
    report["is_commandlet"] = "-run=" in cmdline
    report["command_line"] = cmdline
    # 注意：UE4Editor-Cmd 下 unreal.is_editor() 仍返回 True，不能用它判断模式
    report["mode"] = "commandlet" if report["is_commandlet"] else "editor"

    check("engine_version", lambda: unreal.SystemLibrary.get_engine_version())
    check("project_dir", lambda: unreal.Paths.project_dir())
    check("project_content_dir", lambda: unreal.Paths.project_content_dir())
    check("project_saved_dir", lambda: unreal.Paths.project_saved_dir())
    check("python_version", lambda: "%s" % sys.version.replace("\n", " "))
    report["stages_done"].append("env")
    dump()
    log("阶段 1/5 完成：环境信息，模式 = %s" % report["mode"])


# --------------------------------------------------------------------------
# Stage 2 · 关键类是否存在
# --------------------------------------------------------------------------
PLUGIN_CLASSES = [
    "EditorUtilityLibrary",
    "EditorAssetLibrary",
    "AssetRegistryHelpers",
    "AssetRegistryDependencyOptions",
    "AssetData",
    "EditorLevelLibrary",
    "LevelEditorSubsystem",          # UE5 才有，用于确认版本差异
    "EditorActorSubsystem",          # UE5 才有
    "LevelSequence",
    "LevelSequenceFactoryNew",
    "MovieSceneBindingProxy",
    "MovieSceneTrackIdentifier",
    "SequencerScriptingRange",
    "MovieSceneSequencePlayer",
    "LevelSequenceEditorBlueprintLibrary",
    "MoviePipelineQueueSubsystem",
    "MoviePipelineQueue",
    "MoviePipelineExecutorJob",
    "MoviePipelineMasterConfig",
    "MoviePipelineOutputSetting",
    "MoviePipelineImageSequenceOutput_PNG",
    "MoviePipelineAntiAliasingSetting",
    "MovieSceneCapture",
    "AutomatedLevelSequenceCapture",
    "SceneCapture2D",
    "SceneCaptureComponent2D",
    "TextureRenderTarget2D",
    "TextureRenderTarget2DFactory",
    "RenderingLibrary",
    "KismetRenderingLibrary",
    "ImageUtils",
    "AutomationLibrary",
    "SkeletalMeshActor",
    "SkeletalMeshComponent",
    "AnimationModeType",
    "AnimationAsset",
    "AnimSequence",
    "AnimSequenceFactory",
    "AnimationSequence",
    "SkeletalMesh",
]


def stage_classes():
    present, missing = [], []
    for name in PLUGIN_CLASSES:
        (present if hasattr(unreal, name) else missing).append(name)
    report["plugins_present"] = present
    report["plugins_missing"] = missing
    report["stages_done"].append("classes")
    dump()
    log("阶段 2/5 完成：类存在 %d，缺失 %d" % (len(present), len(missing)))


# --------------------------------------------------------------------------
# Stage 3 · 资产注册表
# --------------------------------------------------------------------------
def stage_assets():
    ar = unreal.AssetRegistryHelpers.get_asset_registry()
    reg = report["asset_registry"]

    # 3.1 一次性遍历 /Game，同时拿到目标 AS 与资产量级
    t0 = time.time()
    all_assets = ar.get_assets_by_path("/Game", recursive=True)
    reg["total_assets"] = len(all_assets)
    reg["scan_seconds_full"] = round(time.time() - t0, 2)
    log("资产总数 = %d（扫描 %.1f 秒）" % (len(all_assets), reg["scan_seconds_full"]))
    dump()

    targets = []
    stats = {}
    for ad in all_assets:
        try:
            cls = str(ad.asset_class)
            stats[cls] = stats.get(cls, 0) + 1
            if str(ad.asset_name) == TARGET_ASSET:
                targets.append({
                    "asset_name": str(ad.asset_name),
                    "package_name": str(ad.package_name),
                    "object_path": str(ad.object_path),
                    "asset_class": cls,
                })
        except Exception:
            continue

    reg["target_candidates"] = targets
    reg["class_stats"] = {
        "distinct_classes": len(stats),
        # 注意：资产类名的真实字符串是 AnimSequence，不是 AnimationSequence
        "AnimSequence": stats.get("AnimSequence", 0),
        "SkeletalMesh": stats.get("SkeletalMesh", 0),
        "AnimMontage": stats.get("AnimMontage", 0),
        "Skeleton": stats.get("Skeleton", 0),
        "top15": sorted(stats.items(), key=lambda kv: -kv[1])[:15],
    }
    dump()
    log("目标 AS 命中 %d 个" % len(targets))

    # 3.2 目标 AS -> Skeleton / 时长 / 帧率
    def resolve_skeleton():
        if not targets:
            return "目标 AS 未找到"
        path = targets[0]["object_path"]
        asset = unreal.load_asset(path)
        if asset is None:
            return "load_asset 返回 None"
        sk = asset.get_editor_property("skeleton")
        out = {
            "as_path": path,
            "as_class": asset.get_class().get_name(),
            "skeleton": sk.get_path_name() if sk else None,
        }
        # 动画时长（秒）——决定视频时长，必须拿到
        for prop in ("sequence_length", "rate_scale", "number_of_frames",
                     "number_of_keys", "sampling_frame_rate"):
            try:
                val = asset.get_editor_property(prop)
                out[prop] = val
            except Exception as exc:
                out[prop + "_error"] = str(exc)[:120]
        # 4.26 的 FrameRate 是 FFrameRate 结构，单独试
        for prop in ("display_rate", "target_frame_rate"):
            try:
                fd = asset.get_editor_property(prop)
                out[prop] = {"numerator": fd.numerator, "denominator": fd.denominator}
            except Exception:
                pass
        return out

    reg["target_detail"] = check("as.resolve_skeleton", resolve_skeleton).get("value")
    dump()

    # 3.3 反查同骨架 SkeletalMesh
    #     优先 get_referencers（4.26 需要传 reference_options），失败则退回目录扫描
    def find_meshes():
        detail = reg["target_detail"]
        if not isinstance(detail, dict) or not detail.get("skeleton"):
            return "无 skeleton，跳过"
        sk_obj = detail["skeleton"]
        sk_pkg = sk_obj.split(".")[0]
        out = {"skeleton": sk_obj, "method": None, "mesh_count": 0, "mesh_paths": []}

        # 路线 1：资产注册表反查引用者
        try:
            opts = unreal.AssetRegistryDependencyOptions()
            refs = ar.get_referencers(sk_pkg, opts)
            meshes = []
            for ref in refs:
                for ad in ar.get_assets_by_package_name(ref):
                    if str(ad.asset_class) == "SkeletalMesh":
                        meshes.append(str(ad.object_path))
            out["method"] = "get_referencers"
            out["referencer_count"] = len(refs)
            out["mesh_count"] = len(meshes)
            out["mesh_paths"] = meshes[:20]
            if meshes:
                return out
        except Exception as exc:
            out["referencers_error"] = "%s: %s" % (type(exc).__name__, exc)

        # 路线 2：同目录扫描（骨架资源所在文件夹里找 SkeletalMesh）
        try:
            folder = sk_pkg.rsplit("/", 1)[0]
            meshes = []
            for ad in ar.get_assets_by_path(folder, recursive=True):
                if str(ad.asset_class) == "SkeletalMesh":
                    meshes.append(str(ad.object_path))
            out["method"] = (out.get("method") or "") + "+folder_scan" if out.get("method") \
                else "folder_scan"
            out["scan_folder"] = folder
            out["mesh_count"] = len(meshes)
            out["mesh_paths"] = meshes[:20]
        except Exception as exc:
            out["folder_scan_error"] = "%s: %s" % (type(exc).__name__, exc)
        return out

    t1 = time.time()
    reg["meshes_for_skeleton"] = check("as.find_meshes", find_meshes).get("value")
    reg["mesh_lookup_seconds"] = round(time.time() - t1, 2)
    dump()

    # 3.4 Content Browser 选中项
    def selected_assets():
        if not hasattr(unreal, "EditorUtilityLibrary"):
            return "EditorUtilityLibrary 不存在"
        return [a.get_path_name() for a in unreal.EditorUtilityLibrary.get_selected_assets()]

    reg["content_browser_selection"] = check("cb.selected", selected_assets).get("value")
    report["stages_done"].append("assets")
    dump()
    log("阶段 3/5 完成：资产层探测")


# --------------------------------------------------------------------------
# Stage 4 · 场景级能力（命令线模式下跳过有崩溃风险的项）
# --------------------------------------------------------------------------
def stage_world():
    is_cmd = report.get("is_commandlet")

    def get_world():
        w = unreal.EditorLevelLibrary.get_editor_world()
        return w.get_path_name() if w else None

    check("world.get_editor_world", get_world)

    # 仅创建 UObject（不涉及场景），命令线模式也安全
    def transient_rt():
        rt = unreal.new_object(unreal.TextureRenderTarget2D)
        rt.set_editor_property("size_x", 320)
        rt.set_editor_property("size_y", 180)
        info = {
            "class": rt.get_class().get_name(),
            "size_x": rt.get_editor_property("size_x"),
            "size_y": rt.get_editor_property("size_y"),
            "has_export_to_disk": hasattr(rt, "export_to_disk"),
        }
        # 注意：UE4 Python 里 UObject 没有 conditional_begin_destroy。
        # transient 对象随进程结束回收，无需手动销毁（也不要 rename 到包，会产生资产）。
        return info

    check("rt.create_transient", transient_rt)
    dump()

    def export_fn():
        for cls_name in ("RenderingLibrary", "KismetRenderingLibrary"):
            cls = getattr(unreal, cls_name, None)
            if cls and hasattr(cls, "export_render_target"):
                return cls_name + ".export_render_target 可用"
        return "两种 RenderingLibrary 都没有 export_render_target"

    check("rt.export_render_target", export_fn)

    # 危险区：命令线模式下调用会 C++ 崩溃（Python 无法拦截）
    if is_cmd:
        skip("world.spawn_actor",
             "需 Viewport；命令线模式调 spawn_actor_from_class 会空指针崩溃（2026-12-09 实测）")
        skip("world.new_level", "命令线模式无 Viewport")
    else:
        def spawn_actor():
            world = unreal.EditorLevelLibrary.get_editor_world()
            if world is None:
                return "无 World"
            actor = unreal.EditorLevelLibrary.spawn_actor_from_class(
                unreal.SceneCapture2D, unreal.Vector(0, 0, 0))
            name = actor.get_name() if actor else None
            if actor:
                actor.destroy_actor()
            return {"spawned_and_destroyed": name}

        check("world.spawn_actor", spawn_actor)

    report["stages_done"].append("world")
    dump()
    log("阶段 4/5 完成：场景能力")


# --------------------------------------------------------------------------
# Stage 5 · 关键类方法清单 + 结论
# --------------------------------------------------------------------------
ATTR_TARGETS = [
    ("SkeletalMeshComponent", ["anim", "play", "position", "pose", "preview", "tick"]),
    ("SceneCaptureComponent2D", ["capture", "texture", "fov", "projection"]),
    ("TextureRenderTarget2D", ["size", "format", "export", "render"]),
    ("LevelSequence", ["track", "binding", "possessable", "spawnable", "playback"]),
    ("MoviePipelineQueueSubsystem", ["queue", "execute", "render", "pipeline"]),
    ("MoviePipelineQueue", ["job", "add", "delete", "all_jobs"]),
    ("EditorLevelLibrary", ["level", "world", "actor", "save", "load"]),
    ("LevelSequenceEditorBlueprintLibrary", ["sequence", "time", "open", "close"]),
    ("AnimationSequence", ["length", "skeleton", "frame", "rate"]),
]


def derive_verdict():
    p = set(report.get("plugins_present", []))
    c = report["checks"]

    sequencer_ok = {"LevelSequence", "MovieSceneBindingProxy"}.issubset(p)
    mrq_ok = "MoviePipelineQueueSubsystem" in p
    capture_ok = {"SceneCapture2D", "TextureRenderTarget2D"}.issubset(p)
    export_ok = "可用" in str(c.get("rt.export_render_target", {}).get("value", ""))

    routes = {
        "A_sequencer_mrq": {
            "available": bool(sequencer_ok and mrq_ok),
            "sequencer_classes_ok": sequencer_ok,
            "mrq_ok": mrq_ok,
        },
        "B_scenecapture_manual": {
            "available": bool(capture_ok and export_ok),
            "capture_ok": capture_ok,
            "export_ok": export_ok,
            "caveat": "命令线 NullRHI 下的 RT 结果不代表真实渲染可用性，需编辑器模式复验",
        },
    }
    verdict = {"routes": routes, "recommended": None, "reason": ""}
    if routes["B_scenecapture_manual"]["available"]:
        verdict["recommended"] = "B_scenecapture_manual"
        verdict["reason"] = "SceneCapture 链路接口齐全"
    elif routes["A_sequencer_mrq"]["available"]:
        verdict["recommended"] = "A_sequencer_mrq"
        verdict["reason"] = "SceneCapture 不完整，但 Sequencer+MRQ 可用"
    else:
        verdict["reason"] = "两条路线都不完整，需要人工介入"
    report["verdict"] = verdict


def stage_attrs():
    for cls_name, kws in ATTR_TARGETS:
        dump_attrs(cls_name, kws)
    derive_verdict()
    report["stages_done"].append("attrs")
    dump()
    log("阶段 5/5 完成：接口清单与结论")


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def main():
    log("探针开始 v1.1")
    dump()

    for fn in (stage_env, stage_classes, stage_assets, stage_world, stage_attrs):
        try:
            fn()
        except Exception:
            err = traceback.format_exc()
            report["errors"].append({"stage": fn.__name__, "traceback": err})
            log("阶段 %s 抛异常（已捕获，继续）:\n%s" % (fn.__name__, err))
            dump()

    dump()
    c = report["checks"]
    log("探针结束，报告 = %s" % OUT_PATH)
    log("推荐路线 = %s (%s)" % (report["verdict"]["recommended"], report["verdict"]["reason"]))
    for key in ("engine_version", "project_dir", "as.resolve_skeleton",
                "as.find_meshes", "cb.selected", "world.get_editor_world",
                "rt.create_transient", "rt.export_render_target", "world.spawn_actor"):
        item = c.get(key)
        if item is None:
            continue
        if item["ok"]:
            log("  OK   %-24s %s" % (key, str(item["value"])[:240]))
        else:
            log("  FAIL %-24s %s" % (key, item["error"]))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        err = traceback.format_exc()
        report["errors"].append({"stage": "__main__", "traceback": err})
        unreal.log_error("[ASBX] 探针整体失败:\n" + err)
        dump()
