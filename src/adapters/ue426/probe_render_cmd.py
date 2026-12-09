# -*- coding: utf-8 -*-
"""
Phase 0 · 渲染探针（命令线 + 真实 RHI 版本）

背景
----
编辑器实例方案失败：第二个编辑器实例会卡在 `Saved/Search/FileInfo.db`
（被先启动的编辑器独占锁），主线程永不 tick，导致 -ExecCmds 里的 py 不执行。
命令线模式（-run=pythonscript）没有这个冲突 —— 已连续成功跑 3 次。

难点
----
命令线模式没有 Viewport：
- `EditorLevelLibrary.spawn_actor_from_class` 会崩（FActorPositioning 读鼠标位置）
- 所以改用 `EditorActorSubsystem.spawn_actor_from_class`（UE5 接口，此引擎竟有）
- 若该接口不可用，本脚本【绝不】回退到会崩溃的旧接口，而是记录后退出

运行
----
UE4Editor-Cmd.exe RED.uproject -run=pythonscript -script=<本文件> -unattended
注意：**不要加 -NullRHI**，否则没有图形上下文，截出来是空的。
"""

import json
import math
import os
import traceback

import unreal

OUT_DIR = "G:/ASBatchExporter/runtime/temp/render_probe_cmd"
RESULT_JSON = "G:/ASBatchExporter/runtime/logs/render_probe_cmd_result.json"
DONE_MARK = "G:/ASBatchExporter/runtime/logs/render_probe_cmd.DONE"

AS_PATH = "/Game/Feature/RED/Assets/Character/Monster/Teapot/Animation/AS_Teapot_Relax_Run.AS_Teapot_Relax_Run"
MESH_PATH = "/Game/Feature/RED/Assets/Character/Monster/Teapot/Mesh/SK_Teapot.SK_Teapot"

RES_X, RES_Y = 1920, 1080
NUM_FRAMES = 5

state = {"log": [], "captures": [], "error": None, "spawn_api": None,
         "anim_length": None, "bounds": None, "camera": None}


def note(msg):
    state["log"].append(str(msg))
    unreal.log("[ASBX-C] " + str(msg))


def write_result():
    try:
        d = os.path.dirname(RESULT_JSON)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with open(RESULT_JSON, "w") as fh:
            json.dump(state, fh, indent=2, ensure_ascii=False, default=str)
    except Exception as exc:
        unreal.log_error("[ASBX-C] 写结果失败: %s" % exc)


def spawn(cls, loc, rot=None):
    """优先 EditorActorSubsystem；绝不回退到会崩溃的 EditorLevelLibrary。"""
    world = unreal.EditorLevelLibrary.get_editor_world()
    sub = None
    if hasattr(unreal, "get_editor_subsystem") and hasattr(unreal, "EditorActorSubsystem"):
        try:
            sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        except Exception as exc:
            note("get_editor_subsystem 失败: %s" % exc)
    if sub is None:
        raise RuntimeError("EditorActorSubsystem 不可用；命令线模式无 Viewport，"
                           "不能用 EditorLevelLibrary.spawn_actor_from_class（会崩溃）")
    rot = rot or unreal.Rotator(0, 0, 0)
    # 两种签名都试：UE5 风格 / 带 world 上下文
    attempts = [
        lambda: sub.spawn_actor_from_class(cls, loc, rot),
        lambda: sub.spawn_actor_from_class(world, cls, loc, rot),
    ]
    last = None
    for i, fn in enumerate(attempts):
        try:
            actor = fn()
            if actor is not None:
                state["spawn_api"] = "EditorActorSubsystem.spawn_actor_from_class#%d" % (i + 1)
                return actor
        except Exception as exc:
            last = exc
    raise RuntimeError("spawn 失败: %s" % last)


def run():
    world = unreal.EditorLevelLibrary.get_editor_world()
    note("world = %s" % (world.get_path_name() if world else None))
    if world is None:
        raise RuntimeError("没有 editor world")

    mesh = unreal.load_asset(MESH_PATH)
    anim = unreal.load_asset(AS_PATH)
    if mesh is None or anim is None:
        raise RuntimeError("资产加载失败 mesh=%s anim=%s" % (mesh, anim))
    note("资产就绪: %s | %s" % (mesh.get_path_name(), anim.get_path_name()))

    try:
        state["anim_length"] = float(anim.get_editor_property("sequence_length"))
    except Exception:
        state["anim_length"] = 1.0
    note("动画时长 = %s 秒" % state["anim_length"])

    # 1) 模型
    actor = spawn(unreal.SkeletalMeshActor, unreal.Vector(0, 0, 0))
    note("spawned SkeletalMeshActor = %s via %s" % (actor.get_name(), state["spawn_api"]))
    comp = actor.get_editor_property("skeletal_mesh_component")
    if comp is None:
        comp = actor.get_component_by_class(unreal.SkeletalMeshComponent)
    comp.set_skeletal_mesh(mesh)
    try:
        comp.set_animation_mode(unreal.AnimationMode.ANIMATION_SINGLE_NODE)
    except Exception as exc:
        note("set_animation_mode 失败: %s" % exc)
    comp.set_animation(anim)
    try:
        comp.set_update_animation_in_editor(True)
    except Exception:
        pass
    try:
        comp.set_play_rate(0.0)
    except Exception:
        pass
    note("动画已挂载")

    # 2) 灯光
    try:
        sun = spawn(unreal.DirectionalLight, unreal.Vector(0, 0, 500), unreal.Rotator(-45, 0, 0))
        lc = sun.get_editor_property("light_component")
        try:
            lc.set_mobility(unreal.ComponentMobility.MOVABLE)
            lc.set_intensity(3.0)
        except Exception:
            pass
        note("directional light ok")
    except Exception as exc:
        note("灯光失败（可能全黑）: %s" % exc)

    try:
        sky = spawn(unreal.SkyLight, unreal.Vector(0, 0, 500), unreal.Rotator(0, 0, 0))
        sc = sky.get_editor_property("light_component")
        try:
            sc.set_mobility(unreal.ComponentMobility.MOVABLE)
        except Exception:
            pass
        note("sky light ok")
    except Exception as exc:
        note("sky light 失败: %s" % exc)

    # 3) 相机
    try:
        origin, extent = actor.get_actor_bounds(False)
    except Exception as exc:
        note("bounds 失败: %s" % exc)
        origin, extent = unreal.Vector(0, 0, 0), unreal.Vector(100, 100, 100)
    state["bounds"] = {"origin": [origin.x, origin.y, origin.z],
                       "extent": [extent.x, extent.y, extent.z]}
    radius = max(extent.x, extent.y, extent.z, 1.0)
    fov = 45.0
    dist = radius / math.tan(math.radians(fov) * 0.5) * 1.25
    cam_loc = unreal.Vector(origin.x - dist, origin.y, origin.z + radius * 0.15)
    look = unreal.MathLibrary.find_look_at_rotation(cam_loc, origin)
    state["camera"] = {"loc": [cam_loc.x, cam_loc.y, cam_loc.z],
                       "rot": [look.pitch, look.yaw, look.roll],
                       "fov": fov, "dist": dist}
    note("camera loc=%s dist=%.1f" % (cam_loc, dist))

    cap_actor = spawn(unreal.SceneCapture2D, cam_loc, look)
    # 注意：SceneCapture2D 没有暴露 capture_component_2d 属性（实测报 Failed to find property），
    # 只能按组件类型查。
    cap = None
    for prop in ("capture_component_2d", "capture_component"):
        try:
            cap = cap_actor.get_editor_property(prop)
            if cap is not None:
                note("拿到 capture 组件，属性名 = %s" % prop)
                break
        except Exception:
            cap = None
    if cap is None:
        cap = cap_actor.get_component_by_class(unreal.SceneCaptureComponent2D)
        note("capture 组件通过 get_component_by_class 获取")
    if cap is None:
        raise RuntimeError("拿不到 SceneCaptureComponent2D")
    try:
        cap.set_editor_property("fov_angle", fov)
    except Exception as exc:
        note("fov 失败: %s" % exc)
    try:
        cap.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR)
    except Exception as exc:
        note("capture_source 失败: %s" % exc)

    rt = unreal.new_object(unreal.TextureRenderTarget2D)
    rt.set_editor_property("size_x", RES_X)
    rt.set_editor_property("size_y", RES_Y)
    try:
        rt.set_editor_property("render_target_format", unreal.TextureRenderTargetFormat.RTF_RGBA8)
    except Exception:
        pass
    cap.set_editor_property("texture_target", rt)
    note("RT %dx%d 就绪" % (RES_X, RES_Y))

    # 4) 逐帧
    length = state["anim_length"] or 1.0
    times = [round(length * i / (NUM_FRAMES + 1.0), 4) for i in range(1, NUM_FRAMES + 1)]
    note("采样时间 = %s" % times)

    for i, t in enumerate(times):
        try:
            comp.set_position(t, False)
            how = "comp.set_position"
        except Exception:
            inst = comp.get_anim_instance()
            if inst is not None and hasattr(inst, "set_position"):
                inst.set_position(t, False)
                how = "anim_instance.set_position"
            else:
                raise RuntimeError("无法定位动画时间")
        cap.capture_scene()
        name = "cmdf_%02d" % i
        try:
            unreal.RenderingLibrary.export_render_target(
                world, rt, OUT_DIR.replace("/", "\\"), name)
        except Exception as exc:
            note("export 异常: %s" % exc)
        p = os.path.join(OUT_DIR, name + ".png")
        ok = os.path.isfile(p)
        state["captures"].append({"frame": i, "time": t, "how": how,
                                  "path": p, "exported": ok,
                                  "bytes": os.path.getsize(p) if ok else 0})
        note("frame %d t=%.3f %s -> %s" % (i, t, how, "OK" if ok else "失败"))


if __name__ == "__main__":
    try:
        run()
    except Exception:
        state["error"] = traceback.format_exc()
        unreal.log_error("[ASBX-C] 失败:\n" + state["error"])
    finally:
        write_result()
        try:
            with open(DONE_MARK, "w") as fh:
                fh.write("done")
        except Exception:
            pass
