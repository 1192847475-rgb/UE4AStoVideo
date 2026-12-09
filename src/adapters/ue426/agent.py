# -*- coding: utf-8 -*-
"""
UE4.26.2 渲染 Agent（常驻编辑器内进程）

设计目标
--------
一次启动编辑器，之后反复接活，避免每次都重新加载项目 + 重编译着色器
（大项目冷启动代价极高：项目加载约 90 秒，BK-dist 材质编译更久）。

工作方式
--------
- 启动时：建好渲染舞台（模型 + 灯光 + SceneCapture + RT），写 status.json 表示就绪
- 之后每个 tick 轮询 IPC 目录，发现 cmd_*.json 就执行，写出 res_*.json 并删除命令文件
- 永不主动退出；由外部决定何时结束

IPC
---
G:/ASBatchExporter/runtime/ipc/
    status.json      {ready, pid, engine, ts}
    cmd_<id>.json    任务
    res_<id>.json    结果
    error_<id>.txt   异常

命令字段
--------
{
  "job_id": "j001",
  "as_path": "/Game/....AS_XXX",
  "mesh_path": "/Game/....SK_XXX",     // 可空，空则按骨架自动找
  "out_dir": "G:/.../out",
  "res_x": 1920, "res_y": 1080,
  "frames": 5,                          // 采样帧数
  "mode": "sample" | "full",            // sample=均匀抽样  full=按 60fps 全帧
  "fps": 60,
  "hide_mesh": false                    // 诊断用：隐藏模型只出背景
}
"""

import json
import math
import os
import traceback

import unreal

IPC_DIR = "G:/ASBatchExporter/runtime/ipc"
STATUS = os.path.join(IPC_DIR, "status.json")
RES_X_DEFAULT, RES_Y_DEFAULT = 1920, 1080

state = {"tick": 0, "ready": False, "busy": False, "scene": None,
         "log": [], "last_job": None}


# ------------------------------------------------------------------ 工具
def note(msg):
    state["log"].append(str(msg))
    if len(state["log"]) > 300:
        state["log"] = state["log"][-300:]
    unreal.log("[ASBX-A] " + str(msg))


def jload(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def jdump(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2, ensure_ascii=False, default=str)
    if os.path.isfile(path):
        os.remove(path)
    os.rename(tmp, path)


def write_status():
    try:
        if not os.path.isdir(IPC_DIR):
            os.makedirs(IPC_DIR)
        jdump(STATUS, {
            "ready": state["ready"],
            "busy": state["busy"],
            "pid": os.getpid(),
            "engine": unreal.SystemLibrary.get_engine_version(),
            "tick": state["tick"],
            "log_tail": state["log"][-12:],
        })
    except Exception as exc:
        note("status 写入失败: %s" % exc)


# ------------------------------------------------------------------ 舞台
class Stage(object):
    def __init__(self):
        self.actor = None
        self.comp = None
        self.cap = None
        self.rt = None
        self.world = None
        self.mesh_path = None
        self.settle = 0

    # -- 建场景 ------------------------------------------------------
    def build(self):
        self.world = unreal.EditorLevelLibrary.get_editor_world()
        if self.world is None:
            raise RuntimeError("没有 editor world")
        note("world = %s" % self.world.get_path_name())

        self.actor = unreal.EditorLevelLibrary.spawn_actor_from_class(
            unreal.SkeletalMeshActor, unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0))
        if self.actor is None:
            raise RuntimeError("spawn SkeletalMeshActor 失败")
        self.comp = self.actor.get_editor_property("skeletal_mesh_component")
        if self.comp is None:
            self.comp = self.actor.get_component_by_class(unreal.SkeletalMeshComponent)
        try:
            self.comp.set_animation_mode(unreal.AnimationMode.ANIMATION_SINGLE_NODE)
        except Exception as exc:
            note("set_animation_mode: %s" % exc)
        try:
            self.comp.set_update_animation_in_editor(True)
        except Exception:
            pass
        try:
            self.comp.set_play_rate(0.0)
        except Exception:
            pass
        note("SkeletalMeshActor 就绪: %s" % self.actor.get_name())

        # 灯光
        try:
            sun = unreal.EditorLevelLibrary.spawn_actor_from_class(
                unreal.DirectionalLight, unreal.Vector(0, 0, 500), unreal.Rotator(-45, 0, 0))
            lc = sun.get_editor_property("light_component")
            lc.set_mobility(unreal.ComponentMobility.MOVABLE)
            lc.set_intensity(5.0)
            note("directional light ok")
        except Exception as exc:
            note("灯光失败: %s" % exc)
        try:
            sky = unreal.EditorLevelLibrary.spawn_actor_from_class(
                unreal.SkyLight, unreal.Vector(0, 0, 500), unreal.Rotator(0, 0, 0))
            sc = sky.get_editor_property("light_component")
            sc.set_mobility(unreal.ComponentMobility.MOVABLE)
            note("sky light ok")
        except Exception as exc:
            note("sky light: %s" % exc)

        # SceneCapture
        cap_actor = unreal.EditorLevelLibrary.spawn_actor_from_class(
            unreal.SceneCapture2D, unreal.Vector(-300, 0, 50), unreal.Rotator(0, 0, 0))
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
        self.cap = cap
        self.cap_actor = cap_actor
        try:
            cap.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR)
        except Exception as exc:
            note("capture_source: %s" % exc)
        self.rt = unreal.new_object(unreal.TextureRenderTarget2D)
        cap.set_editor_property("texture_target", self.rt)
        note("SceneCapture 就绪")
        self.settle = 0

    # -- 应用任务 ----------------------------------------------------
    def apply(self, job):
        as_path = job["as_path"]
        out_dir = job.get("out_dir") or "G:/ASBatchExporter/runtime/temp/ue_out"
        rx = int(job.get("res_x") or RES_X_DEFAULT)
        ry = int(job.get("res_y") or RES_Y_DEFAULT)

        mesh_path = job.get("mesh_path")
        if not mesh_path:
            mesh_path = self.find_mesh(as_path)
        if not mesh_path:
            raise RuntimeError("找不到可用 SkeletalMesh，请在任务里显式指定 mesh_path")

        if self.mesh_path != mesh_path:
            mesh = unreal.load_asset(mesh_path)
            if mesh is None:
                raise RuntimeError("加载 Mesh 失败: %s" % mesh_path)
            self.comp.set_skeletal_mesh(mesh)
            self.mesh_path = mesh_path
            note("mesh = %s" % mesh_path)

        anim = unreal.load_asset(as_path)
        if anim is None:
            raise RuntimeError("加载 AS 失败: %s" % as_path)
        try:
            length = float(anim.get_editor_property("sequence_length"))
        except Exception:
            length = 1.0
        self.comp.set_animation(anim)
        note("anim = %s length=%.4f" % (as_path, length))

        # 相机按包围盒自动取景
        origin, extent = self.actor.get_actor_bounds(False)
        radius = max(extent.x, extent.y, extent.z, 1.0)
        fov = float(job.get("fov") or 45.0)
        dist = radius / math.tan(math.radians(fov) * 0.5) * float(job.get("margin") or 2.0)
        cam = job.get("camera")
        if cam:
            loc = unreal.Vector(cam["loc"][0], cam["loc"][1], cam["loc"][2])
            rot = unreal.Rotator(cam["rot"][0], cam["rot"][1], cam["rot"][2])
        else:
            loc = unreal.Vector(origin.x - dist, origin.y, origin.z + radius * 0.1)
            rot = unreal.MathLibrary.find_look_at_rotation(loc, origin)
        self.cap.set_editor_property("fov_angle", fov)
        owner = self.cap.get_owner() if hasattr(self.cap, "get_owner") else None
        if owner is not None:
            owner.set_actor_location(loc, False, False)
            owner.set_actor_rotation(rot, False)
        note("camera loc=%s dist=%.1f" % (loc, dist))

        if rx != self.rt.get_editor_property("size_x") or ry != self.rt.get_editor_property("size_y"):
            self.rt.set_editor_property("size_x", rx)
            self.rt.set_editor_property("size_y", ry)
        try:
            self.rt.set_editor_property("render_target_format",
                                        unreal.TextureRenderTargetFormat.RTF_RGBA8)
        except Exception:
            pass
        note("RT %dx%d" % (rx, ry))

        self.actor.set_actor_hidden_in_game(bool(job.get("hide_mesh")))
        if not os.path.isdir(out_dir):
            os.makedirs(out_dir)
        return {"as_path": as_path, "mesh_path": mesh_path, "length": length,
                "out_dir": out_dir, "res": [rx, ry], "radius": radius,
                "camera": {"loc": [loc.x, loc.y, loc.z],
                           "rot": [rot.pitch, rot.yaw, rot.roll]},
                "times": self.frame_times(job, length)}

    def frame_times(self, job, length):
        fps = float(job.get("fps") or 60)
        mode = job.get("mode") or "sample"
        if mode == "full":
            n = max(1, int(round(length * fps)))
            return [round(i / fps, 6) for i in range(n)]
        n = int(job.get("frames") or 5)
        return [round(length * i / (n + 1.0), 6) for i in range(1, n + 1)]

    def find_mesh(self, as_path):
        anim = unreal.load_asset(as_path)
        if anim is None:
            return None
        sk = anim.get_editor_property("skeleton")
        if sk is None:
            return None
        sk_pkg = sk.get_path_name().split(".")[0]
        ar = unreal.AssetRegistryHelpers.get_asset_registry()
        try:
            refs = ar.get_referencers(sk_pkg, unreal.AssetRegistryDependencyOptions())
        except Exception:
            refs = []
        for ref in refs:
            for ad in ar.get_assets_by_package_name(ref):
                if str(ad.asset_class) == "SkeletalMesh":
                    return str(ad.object_path)
        return None


# ------------------------------------------------------------------ 任务执行
stage = Stage()
JOB = {"id": None, "i": 0, "times": [], "caps": [], "meta": None, "phase": "idle"}


def start_job(cmd_path, job):
    global JOB
    job_id = str(job.get("job_id") or os.path.basename(cmd_path))
    note("收到任务 %s" % job_id)
    meta = stage.apply(job)
    JOB = {"id": job_id, "i": 0, "times": meta["times"], "caps": [],
           "meta": meta, "phase": "set", "ok": True, "error": None}
    state["busy"] = True
    state["last_job"] = job_id
    write_status()
    try:
        os.remove(cmd_path)
    except Exception:
        pass


def finish_job(job, error=None):
    global JOB
    res = {
        "job_id": JOB["id"],
        "ok": error is None,
        "error": error,
        "meta": JOB.get("meta"),
        "captures": JOB.get("caps", []),
        "log": state["log"][-40:],
    }
    path = os.path.join(IPC_DIR, "res_%s.json" % JOB["id"])
    try:
        jdump(path, res)
    except Exception as exc:
        note("结果写入失败: %s" % exc)
    note("任务 %s 结束 ok=%s" % (JOB["id"], error is None))
    JOB = {"id": None, "i": 0, "times": [], "caps": [], "meta": None, "phase": "idle"}
    state["busy"] = False
    write_status()


def step_job():
    """每个 tick 推进一小步：设定姿势 -> 抓图 -> 导出"""
    if JOB["id"] is None:
        return
    try:
        meta = JOB["meta"]
        n = len(JOB["times"])
        i = JOB["i"]
        if i >= n:
            finish_job(None)
            return

        if JOB["phase"] == "set":
            t = JOB["times"][i]
            try:
                stage.comp.set_position(t, False)
                how = "set_position"
            except Exception:
                inst = stage.comp.get_anim_instance()
                if inst is None or not hasattr(inst, "set_position"):
                    raise RuntimeError("无法定位动画时间")
                inst.set_position(t, False)
                how = "anim_instance.set_position"
            JOB["how"] = how
            JOB["phase"] = "capture"
            return

        if JOB["phase"] == "capture":
            stage.cap.capture_scene()
            JOB["phase"] = "export"
            return

        if JOB["phase"] == "export":
            name = "frame_%06d.png" % i
            out_dir = meta["out_dir"].replace("/", "\\")
            try:
                unreal.RenderingLibrary.export_render_target(stage.world, stage.rt, out_dir, name)
            except Exception as exc:
                note("export 异常: %s" % exc)
            p = os.path.join(meta["out_dir"], name)
            ok = os.path.isfile(p)
            JOB["caps"].append({"i": i, "time": JOB["times"][i], "file": p,
                                "ok": ok, "bytes": os.path.getsize(p) if ok else 0})
            JOB["i"] = i + 1
            JOB["phase"] = "set"
            if JOB["i"] % 10 == 0:
                note("进度 %d/%d" % (JOB["i"], n))
            return
    except Exception:
        finish_job(traceback.format_exc())


# ------------------------------------------------------------------ tick
def tick(delta):
    try:
        state["tick"] += 1
        if not state["ready"]:
            return
        if JOB["id"] is not None:
            step_job()
            return
        # 空转时轮询命令
        if state["tick"] % 5 != 0:
            return
        try:
            names = sorted(n for n in os.listdir(IPC_DIR)
                           if n.startswith("cmd_") and n.endswith(".json"))
        except Exception:
            return
        if not names:
            return
        cmd_path = os.path.join(IPC_DIR, names[0])
        try:
            job = jload(cmd_path)
        except Exception as exc:
            note("命令解析失败: %s" % exc)
            try:
                os.remove(cmd_path)
            except Exception:
                pass
            return
        try:
            start_job(cmd_path, job)
        except Exception:
            err = traceback.format_exc()
            note("任务启动失败:\n" + err)
            try:
                with open(os.path.join(IPC_DIR, "error_%s.txt" %
                                       job.get("job_id", "unknown")), "w") as fh:
                    fh.write(err)
            except Exception:
                pass
            try:
                os.remove(cmd_path)
            except Exception:
                pass
    except Exception:
        unreal.log_error("[ASBX-A] tick 异常:\n" + traceback.format_exc())


# ------------------------------------------------------------------ main
def main():
    note("Agent 启动")
    if not os.path.isdir(IPC_DIR):
        os.makedirs(IPC_DIR)
    write_status()
    try:
        stage.build()
        state["ready"] = True
        note("舞台构建完成，进入待命")
    except Exception:
        state["ready"] = False
        err = traceback.format_exc()
        note("舞台构建失败:\n" + err)
        try:
            with open(os.path.join(IPC_DIR, "fatal.txt"), "w") as fh:
                fh.write(err)
        except Exception:
            pass
    write_status()
    if hasattr(unreal, "register_slate_post_tick_callback"):
        unreal.register_slate_post_tick_callback(tick)
        note("tick 回调已注册")
    else:
        note("!! 无 tick 回调接口")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        unreal.log_error("[ASBX-A] 启动失败:\n" + traceback.format_exc())
