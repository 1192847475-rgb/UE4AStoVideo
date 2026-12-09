# -*- coding: utf-8 -*-
"""
Phase 0 · 渲染探针（真实编辑器实例版）

为什么必须分帧
--------------
2026-12-09 实测教训：
- `capture_scene()` 是"排队渲染"，同一帧内 export 会拿到上一帧内容；
- `set_position(t)` 后立刻 capture，骨骼姿势还没求值 → 5 帧里 4 帧哈希完全相同。
所以每个采样点拆成三个 tick：设姿势 → 等一帧 → 抓图 → 等一帧 → 导出。

另一个坑：`RenderingLibrary.export_render_target` 不会自动补扩展名，
文件名必须自带 ".png"，否则得到无后缀文件。

红线
----
不保存任何关卡/资产；不写公司工程目录；只往 G:\\ASBatchExporter\\runtime\\temp 写 PNG。
"""

import json
import math
import os
import traceback

import unreal

OUT_DIR = "G:/ASBatchExporter/runtime/temp/render_probe"
RESULT_JSON = "G:/ASBatchExporter/runtime/logs/render_probe_result.json"
DONE_MARK = "G:/ASBatchExporter/runtime/logs/render_probe.DONE"

AS_PATH = "/Game/Feature/RED/Assets/Character/Monster/Teapot/Animation/AS_Teapot_Relax_Run.AS_Teapot_Relax_Run"
MESH_PATH = "/Game/Feature/RED/Assets/Character/Monster/Teapot/Mesh/SK_Teapot.SK_Teapot"

RES_X, RES_Y = 1920, 1080
NUM_FRAMES = 5
WARMUP_TICKS = 20      # 等 World 就绪
SETTLE_TICKS = 300     # 建好场景后再等，让材质着色器编译完（BK-dist 异步编译，实测 1 秒内抓到的是默认材质）

state = {
    "tick": 0, "phase": "wait", "frame": 0,
    "log": [], "captures": [], "bones": [],
    "error": None, "anim_length": None, "bounds": None, "camera": None,
}


def note(msg):
    state["log"].append(str(msg))
    unreal.log("[ASBX-R] " + str(msg))


def write_result():
    try:
        d = os.path.dirname(RESULT_JSON)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with open(RESULT_JSON, "w") as fh:
            json.dump(state, fh, indent=2, ensure_ascii=False, default=str)
    except Exception as exc:
        unreal.log_error("[ASBX-R] 写结果失败: %s" % exc)


def finish():
    write_result()
    try:
        with open(DONE_MARK, "w") as fh:
            fh.write("done")
    except Exception:
        pass
    unreal.log("[ASBX-R] 完成，已写 DONE 标记")


# ------------------------------------------------------------------ setup
def build_scene():
    world = unreal.EditorLevelLibrary.get_editor_world()
    if world is None:
        raise RuntimeError("找不到 editor world")
    note("world = %s" % world.get_path_name())

    mesh = unreal.load_asset(MESH_PATH)
    anim = unreal.load_asset(AS_PATH)
    if mesh is None or anim is None:
        raise RuntimeError("资产加载失败")
    note("mesh = %s" % mesh.get_path_name())
    try:
        state["anim_length"] = float(anim.get_editor_property("sequence_length"))
    except Exception:
        state["anim_length"] = 1.0
    note("anim = %s length=%s" % (anim.get_path_name(), state["anim_length"]))

    actor = unreal.EditorLevelLibrary.spawn_actor_from_class(
        unreal.SkeletalMeshActor, unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0))
    if actor is None:
        raise RuntimeError("spawn SkeletalMeshActor 失败")
    note("spawned actor = %s" % actor.get_name())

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
    except Exception as exc:
        note("set_update_animation_in_editor 失败: %s" % exc)
    try:
        comp.set_play_rate(0.0)
    except Exception:
        pass
    note("动画已挂载（play_rate=0）")

    # 灯光：空地图无光，不补光必黑屏
    try:
        sun = unreal.EditorLevelLibrary.spawn_actor_from_class(
            unreal.DirectionalLight, unreal.Vector(0, 0, 500), unreal.Rotator(-45, 0, 0))
        lc = sun.get_editor_property("light_component")
        lc.set_mobility(unreal.ComponentMobility.MOVABLE)
        lc.set_intensity(3.0)
        note("directional light ok")
    except Exception as exc:
        note("灯光失败（可能全黑）: %s" % exc)
    try:
        sky = unreal.EditorLevelLibrary.spawn_actor_from_class(
            unreal.SkyLight, unreal.Vector(0, 0, 500), unreal.Rotator(0, 0, 0))
        sc = sky.get_editor_property("light_component")
        sc.set_mobility(unreal.ComponentMobility.MOVABLE)
        note("sky light ok")
    except Exception as exc:
        note("sky light 失败: %s" % exc)

    # 相机
    try:
        origin, extent = actor.get_actor_bounds(False)
        state["bounds"] = {"origin": [origin.x, origin.y, origin.z],
                           "extent": [extent.x, extent.y, extent.z]}
    except Exception as exc:
        note("bounds 失败: %s" % exc)
        origin, extent = unreal.Vector(0, 0, 0), unreal.Vector(100, 100, 100)
    radius = max(extent.x, extent.y, extent.z, 1.0)
    fov = 45.0
    # 1.9 倍是为了留边距：1.25 倍时模型会把画面撑满（实测）
    dist = radius / math.tan(math.radians(fov) * 0.5) * 1.9
    cam_loc = unreal.Vector(origin.x - dist, origin.y, origin.z + radius * 0.15)
    look = unreal.MathLibrary.find_look_at_rotation(cam_loc, origin)
    state["camera"] = {"loc": [cam_loc.x, cam_loc.y, cam_loc.z],
                       "rot": [look.pitch, look.yaw, look.roll],
                       "fov": fov, "dist": dist}
    note("camera loc=%s dist=%.1f" % (cam_loc, dist))

    cap_actor = unreal.EditorLevelLibrary.spawn_actor_from_class(
        unreal.SceneCapture2D, cam_loc, look)
    cap = None
    for prop in ("capture_component_2d", "capture_component"):
        try:
            cap = cap_actor.get_editor_property(prop)
            if cap is not None:
                break
        except Exception:
            cap = None
    if cap is None:
        cap = cap_actor.get_component_by_class(unreal.SceneCaptureComponent2D)
    if cap is None:
        raise RuntimeError("拿不到 SceneCaptureComponent2D")
    try:
        cap.set_editor_property("fov_angle", fov)
    except Exception:
        pass
    try:
        cap.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR)
    except Exception:
        note("capture_source 设置失败（用默认）")

    # 曝光：默认走引擎自动曝光（实测能出有细节的画面）。
    # 若需要固定曝光再打开 USE_MANUAL_EXPOSURE。
    USE_MANUAL_EXPOSURE = False
    if USE_MANUAL_EXPOSURE:
        try:
            pps = cap.get_editor_property("post_process_settings")
            applied = []
            for key, val in (
                ("override_auto_exposure_method", True),
                ("auto_exposure_method", unreal.AutoExposureMethod.AEM_MANUAL),
                ("override_auto_exposure_bias", True),
                ("auto_exposure_bias", 0.0),
            ):
                try:
                    pps.set_editor_property(key, val)
                    applied.append(key)
                except Exception as exc:
                    note("PP 设置 %s 失败: %s" % (key, str(exc)[:80]))
            cap.set_editor_property("post_process_settings", pps)
            note("手动曝光已设置（%d 项）" % len(applied))
        except Exception as exc:
            note("后处理设置失败: %s" % exc)
    else:
        note("使用引擎自动曝光")

    rt = unreal.new_object(unreal.TextureRenderTarget2D)
    rt.set_editor_property("size_x", RES_X)
    rt.set_editor_property("size_y", RES_Y)
    try:
        rt.set_editor_property("render_target_format", unreal.TextureRenderTargetFormat.RTF_RGBA8)
    except Exception:
        pass
    cap.set_editor_property("texture_target", rt)
    note("RT %dx%d 已绑定" % (RES_X, RES_Y))

    # 骨骼数量（用于姿势校验）
    try:
        state["bone_count"] = comp.get_num_bones()
        state["bone_sample"] = comp.get_bone_name(1) if state["bone_count"] > 1 else ""
    except Exception as exc:
        note("骨骼查询失败: %s" % exc)

    return comp, cap, rt, world


def set_anim_time(comp, t):
    try:
        comp.set_position(t, False)
        how = "skeletal_mesh_component.set_position"
    except Exception:
        inst = comp.get_anim_instance()
        if inst is None or not hasattr(inst, "set_position"):
            raise RuntimeError("无法定位动画时间")
        inst.set_position(t, False)
        how = "anim_instance.set_position"
    # 客观证明姿势变了：记录某根骨骼的世界坐标
    try:
        bn = state.get("bone_sample")
        if bn:
            xf = comp.get_bone_transform(bn, unreal.BoneSpaces.WORLD_SPACE)
            tr = xf.translation
            state["bones"].append({"frame": state["frame"], "time": t,
                                   "bone": str(bn),
                                   "x": round(tr.x, 3), "y": round(tr.y, 3), "z": round(tr.z, 3)})
    except Exception as exc:
        note("骨骼位置读取失败: %s" % exc)
    return how


# ------------------------------------------------------------------ actions
def act_setup():
    ctx["comp"], ctx["cap"], ctx["rt"], ctx["world"] = build_scene()
    length = state["anim_length"] or 1.0
    state["times"] = [round(length * i / (NUM_FRAMES + 1.0), 4) for i in range(1, NUM_FRAMES + 1)]
    note("采样时间点 = %s" % state["times"])


def act_set():
    i = state["frame"]
    how = set_anim_time(ctx["comp"], state["times"][i])
    state["_how"] = how
    note("frame %d: 设定 t=%.3f（%s）" % (i, state["times"][i], how))


def act_capture():
    i = state["frame"]
    ctx["cap"].capture_scene()
    note("frame %d: capture_scene 已提交" % i)


def act_export():
    i = state["frame"]
    name = "probe_f%02d.png" % i          # 必须自带后缀，UE 不会补
    try:
        unreal.RenderingLibrary.export_render_target(
            ctx["world"], ctx["rt"], OUT_DIR.replace("/", "\\"), name)
    except Exception as exc:
        note("export_render_target 抛异常: %s" % exc)
    p = os.path.join(OUT_DIR, name)
    ok = os.path.isfile(p)
    state["captures"].append({"frame": i, "time": state["times"][i],
                              "how": state.get("_how"), "path": p,
                              "exported": ok, "bytes": os.path.getsize(p) if ok else 0})
    note("frame %d: 导出 %s（%d 字节）" % (i, "OK" if ok else "失败",
                                          os.path.getsize(p) if ok else 0))
    state["frame"] = i + 1


def build_queue():
    """等材质编译 -> 每个采样点：设定 -> 等 -> 抓图 -> 等 -> 导出"""
    q = [act_setup]
    # 空转若干 tick，等待着色器/材质就绪
    q += [None] * SETTLE_TICKS
    for _ in range(NUM_FRAMES):
        q += [act_set, None, act_capture, None, act_export]
    return q


def tick(delta):
    try:
        state["tick"] += 1
        if state["tick"] < WARMUP_TICKS:
            return
        q = ctx.get("queue")
        if q is None:
            ctx["queue"] = build_queue()
            q = ctx["queue"]
        if not q:
            state["phase"] = "done"
            finish()
            try:
                unreal.unregister_slate_post_tick_callback(handle)
            except Exception:
                pass
            return
        action = q.pop(0)
        if action is not None:
            action()
    except Exception:
        state["error"] = traceback.format_exc()
        unreal.log_error("[ASBX-R] 状态机异常:\n" + state["error"])
        state["phase"] = "done"
        finish()
        try:
            unreal.unregister_slate_post_tick_callback(handle)
        except Exception:
            pass


ctx = {}
handle = None

if __name__ == "__main__":
    note("渲染探针启动 v2")
    write_result()
    if hasattr(unreal, "register_slate_post_tick_callback"):
        handle = unreal.register_slate_post_tick_callback(tick)
        note("已注册 tick 回调，等待 World 就绪")
    else:
        note("!! 无 tick 回调接口，无法分帧，终止")
        state["error"] = "register_slate_post_tick_callback 不可用"
        finish()
