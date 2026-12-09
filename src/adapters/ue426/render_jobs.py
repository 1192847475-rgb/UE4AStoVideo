# -*- coding: utf-8 -*-
"""AS -> PNG 帧序列渲染器（在 UE4.26 编辑器内运行，由外部驱动）

外部先写 runtime/ipc/command.json，再执行本文件。本文件只注册一个 tick 状态机
然后立刻返回，渲染在编辑器 tick 里逐帧推进，进度写入 runtime/ipc/status.json。

command.json 字段：
    job_file     任务清单 JSON（cbx.py 产出）
    out_dir      帧输出目录
    width/height 分辨率
    fps          帧率（默认 60）
    max_frames   每任务最多渲染帧数，0 = 全部
    material_mode  "asset"(默认) | "default"(强制引擎默认材质，防棋盘格)
    task_limit   只渲染前 N 个任务，0 = 全部

安全约定：
    1. 只在当前关卡临时 spawn actor，放在远离内容的位置，退出时全部销毁
    2. 不保存关卡、不创建资产、不修改任何原始资源
    3. 任一步出错都走 cleanup，并写 status.error
"""
import json
import math
import os
import time

import unreal

def _detect_root():
    """推导工具根目录，不写死本机路径。

    注入进编辑器后 __file__ 是脚本真实路径，可以往上推四级；
    cwd / 环境变量作为兜底。校验标准是目录下有 config 或 runtime。
    """
    cands = [os.environ.get("AS_TOOL_ROOT") or ""]
    try:
        here = os.path.abspath(__file__)
        cands.append(os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.dirname(here)))))
    except NameError:
        pass
    cands.append(os.getcwd())
    for c in cands:
        if not c:
            continue
        if os.path.isdir(os.path.join(c, "config")) or os.path.isdir(os.path.join(c, "runtime")):
            return c.replace("\\", "/")
    raise RuntimeError("推导不到工具根目录，请设置环境变量 AS_TOOL_ROOT")


ROOT = _detect_root()
IPC = os.path.join(ROOT, "runtime", "ipc")
CMD_FILE = os.path.join(IPC, "command.json")
STATUS_FILE = os.path.join(IPC, "status.json")
DONE_FILE = os.path.join(IPC, "done.json")
STOP_FILE = os.path.join(IPC, "stop.flag")

STAGE_OFFSET = unreal.Vector(0.0, 0.0, -300000.0)
DEFAULT_MATERIAL = "/Engine/EngineMaterials/DefaultMaterial.DefaultMaterial"

# 方位角语义：0 = 相机正对模型正面。模型资产的"正面"未必是 -X，
# 用一个水平偏移把它折算到世界方位角。当前工程资产（SK_Teapot 系列）正面朝 +Y，
# 对应偏移 -90；换成正面朝 -X 的资产时把 az_offset_deg 设为 0 即可。
AZ_OFFSET_DEFAULT = -90.0


def num(cmd, key, default):
    """取数值参数。

    不能用 `cmd.get(k) or default`：0 是合法取值（方位角 0 = 正对、仰角 0 = 平视），
    但 `0 or -30` 会静默换成 -30，用户在界面上填的 0 从来没生效过。
    """
    v = cmd.get(key)
    if v is None or v == "":
        return float(default)
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)


def az_radians(cmd, default=-30.0):
    return math.radians(num(cmd, "azimuth_deg", default) + num(cmd, "az_offset_deg", AZ_OFFSET_DEFAULT))

_state = {"handle": None}
_CB = None  # 保留回调引用，防止被 GC


def log(msg):
    unreal.log("[ASBX-R] %s" % msg)


def warn(msg):
    unreal.log_warning("[ASBX-R] %s" % msg)


def write_json(path, obj):
    """外部进程在轮询这些文件，Windows 下 remove+rename 会撞共享冲突，
    用 os.replace 原子替换并退避重试；状态写失败也不能中断渲染。"""
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=2)
    except Exception as exc:
        warn("tmp write failed: %s" % str(exc)[:80])
        return False
    last = None
    for _ in range(40):
        try:
            os.replace(tmp, path)
            return True
        except OSError as exc:
            last = exc
            time.sleep(0.005)
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=2)
        return True
    except Exception:
        pass
    warn("status write skipped: %s" % str(last)[:80])
    return False


class Renderer(object):
    def __init__(self, cmd):
        self.cmd = cmd
        self.tasks = []
        self.task_i = -1
        self.frame_i = 0
        self.frames = []
        self.phase = "init"
        self.error = ""
        self.wait = 0
        self.started = time.time()
        self.world = None
        self.actors = []
        self.mesh_actor = None
        self.mesh = None
        self.anim = None
        self.mesh_comp = None
        self.cap_actor = None
        self.cap = None
        self.rt = None
        self.duration = 0.0
        self.lock_target = None
        self.scan_i = 0
        self.scan_n = 16
        self.frame_count = 1
        self.out_dir = ""
        # 计时探针：每帧吃几个 tick、capture/export 各花多久
        self.timing = {"ticks": 0, "frame_ticks": [], "capture_ms": [],
                       "export_ms": [], "tick_gap_ms": []}
        self._last_tick = 0.0
        self._ticks_this_frame = 0
        self._tick_warned = False

    # ---------- 状态输出 ----------
    def status(self, **kw):
        st = {
            "phase": self.phase,
            "task_index": self.task_i,
            "task_count": len(self.tasks),
            "task_name": self.tasks[self.task_i]["as_name"] if 0 <= self.task_i < len(self.tasks) else "",
            "frame": self.frame_i,
            "frame_count": self.frame_count,
            "frames": self.frames,
            "error": self.error,
            "elapsed": round(time.time() - self.started, 1),
        }
        st.update(kw)
        write_json(STATUS_FILE, st)

    # ---------- 场景 ----------
    def spawn(self, cls, loc, rot=None):
        rot = rot or unreal.Rotator(0, 0, 0)
        sub = None
        for getter in (
            lambda: unreal.get_editor_subsystem(unreal.EditorActorSubsystem),
            lambda: unreal.EditorActorSubsystem.get(),
        ):
            try:
                sub = getter()
                if sub is not None:
                    break
            except Exception:
                sub = None
        actor = None
        if sub is not None:
            try:
                actor = sub.spawn_actor_from_class(cls, loc, rot)
            except Exception as exc:
                warn("subsystem spawn failed: %s" % str(exc)[:120])
        if actor is None:
            # 编辑器内（有 Viewport）这条是安全的；命令线模式才会崩
            actor = unreal.EditorLevelLibrary.spawn_actor_from_class(cls, loc, rot)
        if actor is None:
            raise RuntimeError("spawn failed: %s" % cls)
        self.actors.append(actor)
        return actor

    def build_stage(self, task):
        self.world = unreal.EditorLevelLibrary.get_editor_world()

        mesh = unreal.load_asset(task["mesh"])
        if mesh is None:
            raise RuntimeError("mesh load failed: %s" % task["mesh"])
        anim = unreal.load_asset(task["as_path"])
        if anim is None:
            raise RuntimeError("anim load failed: %s" % task["as_path"])

        self.mesh_actor = self.spawn(unreal.SkeletalMeshActor, STAGE_OFFSET)
        comp = None
        for getter in (
            lambda: self.mesh_actor.get_editor_property("skeletal_mesh_component"),
            lambda: self.mesh_actor.get_component_by_class(unreal.SkeletalMeshComponent),
        ):
            try:
                comp = getter()
                if comp is not None:
                    break
            except Exception:
                comp = None
        if comp is None:
            raise RuntimeError("skeletal mesh component not found")
        self.mesh_comp = comp
        comp.set_skeletal_mesh(mesh)

        if self.cmd.get("material_mode") == "default":
            try:
                mat = unreal.load_asset(DEFAULT_MATERIAL)
                if mat is not None:
                    n = len(mesh.get_editor_property("materials"))
                    for i in range(n):
                        comp.set_material(i, mat)
                    log("forced default material on %d slots" % n)
            except Exception as exc:
                warn("force material failed: %s" % str(exc)[:120])

        # 1) 先切到 AnimationSingleNode 模式。
        #    刚 spawn 的 SkeletalMeshActor 不在这个模式时，set_animation()
        #    不会创建 AnimScriptInstance，是一次空操作；后面 set_position
        #    写不到任何东西（回读恒为 0），出图就是一张静止参考姿势。
        mode_ok = False
        for setter in (
            lambda: comp.set_animation_mode(unreal.AnimationMode.ANIMATION_SINGLE_NODE),
            lambda: comp.set_editor_property(
                "animation_mode", unreal.AnimationMode.ANIMATION_SINGLE_NODE),
        ):
            try:
                setter()
                mode_ok = True
                break
            except Exception:
                pass
        if not mode_ok:
            warn("set_animation_mode 失败")

        comp.set_animation(anim)
        self._enable_editor_anim(comp)
        # play_rate=0：时间不自己往前走，由 set_position 每帧指定。
        # 实测顺序必须是 mode -> set_animation -> rate0 -> set_position；
        # 中间不要再调 play()，否则单节点实例会被重置，CurrentAsset 丢失，
        # 之后 set_position 全部被钳到 0（画面静止）。
        try:
            comp.set_play_rate(0.0)
        except Exception as exc:
            warn("set_play_rate failed: %s" % str(exc)[:100])

        # 诊断：确认实例上真的挂着动画资产
        try:
            inst = comp.get_anim_instance()
            log("mode=%s inst=%s rate=%s pos=%s"
                % (comp.get_animation_mode(), "ok" if inst else None,
                   comp.get_play_rate(), comp.get_position()))
            if inst is None:
                warn("AnimInstance 为空：动画不会被求值，画面必然静止")
        except Exception as exc:
            warn("anim instance probe failed: %s" % str(exc)[:120])

        # 打点：建好后马上写一次时间轴，确认这条链路当下是通的
        try:
            comp.set_position(0.3, False)
        except Exception:
            pass
        self._dbg("build")

        # 灯光：主光 + 补光 + 天光
        ls = float(self.cmd.get("light_scale") or 1.0)
        key = self.spawn(unreal.DirectionalLight, STAGE_OFFSET,
                         unreal.Rotator(0, -35, -25))
        try:
            kc = key.get_component_by_class(unreal.DirectionalLightComponent)
            kc.set_mobility(unreal.ComponentMobility.MOVABLE)
            kc.set_intensity(7.0 * ls)
        except Exception as exc:
            warn("key light tune failed: %s" % str(exc)[:100])
        fill = self.spawn(unreal.DirectionalLight, STAGE_OFFSET,
                          unreal.Rotator(0, 35, 160))
        try:
            fc = fill.get_component_by_class(unreal.DirectionalLightComponent)
            fc.set_mobility(unreal.ComponentMobility.MOVABLE)
            fc.set_intensity(2.5 * ls)
        except Exception:
            pass
        sky = self.spawn(unreal.SkyLight, STAGE_OFFSET)
        try:
            sc = sky.get_component_by_class(unreal.SkyLightComponent)
            sc.set_mobility(unreal.ComponentMobility.MOVABLE)
            sc.set_intensity(1.0 * ls)
        except Exception as exc:
            warn("sky light tune failed: %s" % str(exc)[:100])
        log("lights: scale=%.3f key=%.2f fill=%.2f sky=%.2f"
            % (ls, 7.0 * ls, 2.5 * ls, ls))

        self.mesh = mesh
        self.anim = anim
        self.duration = float(task.get("duration_sec") or 0.0)

    def _enable_editor_anim(self, comp):
        """编辑器世界里让 SkeletalMeshComponent 真的逐帧求值动画。
        4.26 需要 bUpdateAnimationInEditor，否则组件不 tick pose。
        优先用函数版：直接写属性不会触发内部重建流程。"""
        ok = False
        for setter in (lambda: comp.set_update_animation_in_editor(True),
                       lambda: comp.set_editor_property("update_animation_in_editor", True)):
            try:
                setter()
                ok = True
                break
            except Exception:
                pass
        if not ok:
            warn("update_animation_in_editor 设置失败")
        else:
            try:
                log("update_animation_in_editor=%s"
                    % comp.get_editor_property("update_animation_in_editor"))
            except Exception:
                pass

    def _rearm_anim(self):
        """重新把动画挂到单节点实例上。

        开启 update_animation_in_editor 后，编辑器 tick 会重建一次
        AnimScriptInstance；重建出来的实例上不带资产，此后 set_position
        一律被钳到 0，出图就是一张静止参考姿势。所以必须在实例稳定之后
        再挂一遍动画。
        """
        comp = self.mesh_comp
        if comp is None or self.anim is None:
            return
        for step in (lambda: comp.set_animation_mode(unreal.AnimationMode.ANIMATION_SINGLE_NODE),
                     lambda: comp.set_animation(self.anim),
                     lambda: comp.set_update_animation_in_editor(True),
                     lambda: comp.set_play_rate(0.0),
                     lambda: comp.set_position(0.0, False)):
            try:
                step()
            except Exception as exc:
                warn("rearm step failed: %s" % str(exc)[:100])
        # 关掉根运动。跑动/位移类 AS 会把角色整体推到镜头前甚至穿出画面，
        # 只有原地播放才能稳定取景。
        try:
            inst = comp.get_anim_instance()
            rmm = getattr(unreal.RootMotionMode, "IGNORE_ROOT_MOTION", None)
            if inst is not None and rmm is not None:
                inst.set_editor_property("root_motion_mode", rmm)
                log("root_motion_mode=%s" % inst.get_editor_property("root_motion_mode"))
        except Exception as exc:
            warn("root motion off failed: %s" % str(exc)[:100])

    def _dbg(self, tag):
        """打点：实例指针 + 时间轴 + 资产是否还在"""
        try:
            inst = self.mesh_comp.get_anim_instance()
            asset = "?"
            try:
                asset = str(inst.get_editor_property("current_asset"))
            except Exception:
                pass
            log("dbg[%s] inst=%s pos=%.4f asset=%s"
                % (tag, hex(id(inst)) if inst else None,
                   self.mesh_comp.get_position(), asset[:60]))
        except Exception as exc:
            warn("dbg[%s] failed: %s" % (tag, str(exc)[:100]))

    def _measure(self):
        """包围盒：优先关卡内 Actor（已挂 Mesh 且 tick 过），回退到 Mesh 资产"""
        try:
            origin, extent = self.mesh_actor.get_actor_bounds(False)
            if extent.x > 0.1 and extent.z > 0.1:
                return origin, extent, "actor"
        except Exception:
            pass
        try:
            b = self.mesh.get_bounds()
            o, e = b.origin, b.box_extent
            origin = unreal.Vector(STAGE_OFFSET.x + o.x,
                                   STAGE_OFFSET.y + o.y,
                                   STAGE_OFFSET.z + o.z)
            if e.x > 0.1:
                return origin, e, "asset"
        except Exception as exc:
            warn("mesh.get_bounds failed: %s" % str(exc)[:100])
        return (unreal.Vector(STAGE_OFFSET.x, STAGE_OFFSET.y, STAGE_OFFSET.z),
                unreal.Vector(50.0, 50.0, 50.0), "fallback")

    def _fit_distance(self, center, minp, maxp):
        """把包围盒 8 个角点投影到相机平面，反推刚好装下它所需的距离。
        比用轴对齐 extent 估更准：斜向的位移不会被虚高放大，角色也就不会缩得过小。"""
        w = int(num(self.cmd, "width", 640))
        h = int(num(self.cmd, "height", 360))
        fov = num(self.cmd, "fov", 45.0)
        az = az_radians(self.cmd)
        el = math.radians(num(self.cmd, "elevation_deg", 8.0))
        margin = num(self.cmd, "margin", 1.4)
        ca, sa = math.cos(az), math.sin(az)
        ce, se = math.cos(el), math.sin(el)
        f = (ce * ca, ce * sa, -se)          # 相机前向
        r = (-sa, ca, 0.0)                    # 相机右向
        u = (ca * se, sa * se, ce)            # 相机上向
        tan_v = math.tan(math.radians(fov * 0.5))
        aspect = float(w) / float(h)
        need = 0.0
        for px in (minp[0], maxp[0]):
            for py in (minp[1], maxp[1]):
                for pz in (minp[2], maxp[2]):
                    d = (px - center[0], py - center[1], pz - center[2])
                    df = d[0] * f[0] + d[1] * f[1] + d[2] * f[2]
                    dr = abs(d[0] * r[0] + d[1] * r[1] + d[2] * r[2])
                    du = abs(d[0] * u[0] + d[1] * u[1] + d[2] * u[2])
                    need = max(need,
                               dr / (tan_v * aspect) - df,
                               du / tan_v - df)
        return max(need, 1.0) * margin

    def _camera_pose(self, origin, extent):
        """固定机位：按包围盒算一次相机位姿，之后整段不再变。
        角度对齐 UE 里双击 AS 打开的预览视口（侧前方 3/4、轻微俯视）。"""
        w = int(num(self.cmd, "width", 640))
        h = int(num(self.cmd, "height", 360))
        fov = num(self.cmd, "fov", 45.0)
        az = az_radians(self.cmd)
        el = math.radians(num(self.cmd, "elevation_deg", 8.0))
        margin = num(self.cmd, "margin", 1.9)
        tan_v = math.tan(math.radians(fov * 0.5))
        aspect = float(w) / float(h)
        dist_v = max(extent.z, 1.0) / tan_v
        dist_h = max(extent.x, extent.y, 1.0) / (tan_v * aspect)
        dist = max(dist_v, dist_h) * margin
        loc = unreal.Vector(
            origin.x - dist * math.cos(el) * math.cos(az),
            origin.y - dist * math.cos(el) * math.sin(az),
            origin.z + dist * math.sin(el),
        )
        rot = unreal.MathLibrary.find_look_at_rotation(loc, origin)
        return loc, rot

    def _frame_camera(self):
        """每帧跟随取景。默认关闭 —— 固定机位才看得出角色在画面里真的移动。
        需要时用 --follow-camera 打开（会让角色恒定大小、看起来像原地动）。"""
        if self.cap_actor is None:
            return
        if not self.cmd.get("auto_frame"):
            return
        try:
            origin, extent, _ = self._measure()
            loc, rot = self._camera_pose(origin, extent)
            self.cap_actor.set_actor_location(loc, False, False)
            self.cap_actor.set_actor_rotation(rot, False)
        except Exception:
            pass

    # ---------- 整段包围盒扫描：固定机位也要保证全程不出画 ----------
    def scan_begin(self):
        self.lock_target = None
        self.scan_boxes = []
        self.scan_i = 0
        self.scan_n = max(2, int(self.cmd.get("scan_samples") or 16))

    def scan_time(self):
        n = self.scan_n
        if n <= 1:
            return 0.0
        return self.duration * (self.scan_i / float(n - 1))

    def scan_accumulate(self):
        origin, extent, src = self._measure()
        self.scan_boxes.append((origin.x, origin.y, origin.z,
                                extent.x, extent.y, extent.z))
        log("scan %02d c=(%.1f,%.1f,%.1f) e=(%.1f,%.1f,%.1f) %s"
            % (self.scan_i, origin.x, origin.y, origin.z,
               extent.x, extent.y, extent.z, src))

    def lock_actor(self):
        """抵消根位移，让角色原地表演（等于 UE 预览视口的效果）。
        相机固定不动，角色也就不会跑出画，可以拉近取景。
        返回 True 表示已贴到目标位置。"""
        if not self.cmd.get("lock_actor", True) or self.lock_target is None:
            return True
        try:
            origin, _, _ = self._measure()
            dx = origin.x - self.lock_target[0]
            dy = origin.y - self.lock_target[1]
            dz = origin.z - self.lock_target[2]
            if max(abs(dx), abs(dy), abs(dz)) < 1.0:
                return True
            loc = self.mesh_actor.get_actor_location()
            self.mesh_actor.set_actor_location(
                unreal.Vector(loc.x - dx, loc.y - dy, loc.z - dz), False, False)
            return False
        except Exception as exc:
            warn("lock_actor failed: %s" % str(exc)[:100])
            return True

    def refit_camera(self):
        """用整段包围盒并集一次性定机位，此后固定不动。
        采样里偶尔会混进未初始化的包围盒（z 会跑到 -30 万这种），
        所以按分位截断，别让一两个离群值把镜头拽飞。"""
        boxes = getattr(self, "scan_boxes", None) or []
        if self.cap_actor is None or not boxes:
            return

        def trim(vals, keep_low):
            """去掉极端值：keep_low=True 保留下界一侧，False 保留上界一侧"""
            v = sorted(vals)
            n = len(v)
            k = 0 if n < 5 else max(1, int(round(n * 0.1)))
            return v[k] if keep_low else v[n - 1 - k]

        if self.cmd.get("lock_actor", True):
            # 角色会被拉回原地表演，画面只需覆盖姿态本身的尺寸
            cx = sorted(b[0] for b in boxes)[len(boxes) // 2]
            cy = sorted(b[1] for b in boxes)[len(boxes) // 2]
            cz = sorted(b[2] for b in boxes)[len(boxes) // 2]
            ex = max(b[3] for b in boxes)
            ey = max(b[4] for b in boxes)
            ez = max(b[5] for b in boxes)
            self.lock_target = (cx, cy, cz)
            lows = [cx - ex, cy - ey, cz - ez]
            highs = [cx + ex, cy + ey, cz + ez]
        else:
            self.lock_target = None
            lows, highs = [], []
            for axis in range(3):
                lo = trim([b[axis] - b[axis + 3] for b in boxes], True)
                hi = trim([b[axis] + b[axis + 3] for b in boxes], False)
                lows.append(lo)
                highs.append(hi)
            cx = (lows[0] + highs[0]) * 0.5
            cy = (lows[1] + highs[1]) * 0.5
            cz = (lows[2] + highs[2]) * 0.5
        ex = (highs[0] - lows[0]) * 0.5
        ey = (highs[1] - lows[1]) * 0.5
        ez = (highs[2] - lows[2]) * 0.5
        origin = unreal.Vector(cx, cy, cz)

        az = az_radians(self.cmd)
        el = math.radians(num(self.cmd, "elevation_deg", 8.0))
        dist = self._fit_distance((cx, cy, cz), lows, highs)
        loc = unreal.Vector(
            cx - dist * math.cos(el) * math.cos(az),
            cy - dist * math.cos(el) * math.sin(az),
            cz + dist * math.sin(el),
        )
        rot = unreal.MathLibrary.find_look_at_rotation(loc, origin)
        self.cap_actor.set_actor_location(loc, False, False)
        self.cap_actor.set_actor_rotation(rot, False)
        log("fixed camera: center=(%.1f,%.1f,%.1f) half=(%.1f,%.1f,%.1f) dist=%.1f"
            % (cx, cy, cz, ex, ey, ez, dist))

    def setup_camera(self, task):
        w = int(num(self.cmd, "width", 640))
        h = int(num(self.cmd, "height", 360))
        fov = num(self.cmd, "fov", 40.0)
        az = az_radians(self.cmd, 0.0)
        el = math.radians(num(self.cmd, "elevation_deg", 10.0))
        margin = num(self.cmd, "margin", 1.75)

        origin, extent, src = self._measure()
        tan_v = math.tan(math.radians(fov * 0.5))
        aspect = float(w) / float(h)
        dist_v = max(extent.z, 1.0) / tan_v
        dist_h = max(extent.x, extent.y, 1.0) / (tan_v * aspect)
        dist = max(dist_v, dist_h) * margin
        cam_loc = unreal.Vector(
            origin.x - dist * math.cos(el) * math.cos(az),
            origin.y - dist * math.cos(el) * math.sin(az),
            origin.z + dist * math.sin(el),
        )
        look = unreal.MathLibrary.find_look_at_rotation(cam_loc, origin)
        log("bounds(%s) e=%.1f,%.1f,%.1f dist=%.1f"
            % (src, extent.x, extent.y, extent.z, dist))

        self.cap_actor = self.spawn(unreal.SceneCapture2D, cam_loc, look)
        cap = None
        for getter in (
            lambda: self.cap_actor.get_editor_property("capture_component_2d"),
            lambda: self.cap_actor.get_editor_property("capture_component"),
            lambda: self.cap_actor.get_component_by_class(unreal.SceneCaptureComponent2D),
        ):
            try:
                cap = getter()
                if cap is not None:
                    break
            except Exception:
                cap = None
        if cap is None:
            raise RuntimeError("capture component not found")
        self.cap = cap
        cap.set_editor_property("fov_angle", fov)
        try:
            cap.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR)
        except Exception:
            pass

        self.rt = unreal.new_object(unreal.TextureRenderTarget2D)
        self.rt.set_editor_property("size_x", w)
        self.rt.set_editor_property("size_y", h)
        try:
            self.rt.set_editor_property("render_target_format",
                                        unreal.TextureRenderTargetFormat.RTF_RGBA8)
        except Exception:
            pass
        try:
            self.rt.set_editor_property("clear_color", unreal.LinearColor(0.02, 0.02, 0.03, 1.0))
        except Exception:
            pass
        cap.set_editor_property("texture_target", self.rt)

        # 不写后处理设置。实测这套引擎里给 SceneCapture 写手动曝光/色彩增益
        # 会直接把画面压成全黑（RGB 全 0），而默认参数下的自动曝光是正常的。

        fps = num(self.cmd, "fps", 60.0)
        if self.duration <= 0:
            self.duration = 1.0 / fps
        total = max(1, int(round(self.duration * fps)))
        cap_frames = int(self.cmd.get("max_frames") or 0)
        self.frame_count = min(total, cap_frames) if cap_frames > 0 else total
        self.frames = []
        self.frame_i = 0
        self.out_dir = os.path.join(self.cmd["out_dir"], task["as_name"])
        if not os.path.isdir(self.out_dir):
            os.makedirs(self.out_dir)
        self.status()

    def cleanup(self):
        for a in list(self.actors)[::-1]:
            try:
                a.destroy_actor()
            except Exception:
                try:
                    unreal.EditorLevelLibrary.destroy_actor(a)
                except Exception:
                    pass
        self.actors = []
        self.mesh_actor = None
        self.mesh_comp = None
        self.cap_actor = None
        self.cap = None
        self.rt = None

    def purge_stale(self):
        """清掉上一轮留在关卡里的舞台对象。

        STAGE_OFFSET 在 z=-300000（远在地下），所以「z < -250000」的一定是我们放的，
        不会误删用户自己的场景。历史版本正常结束不调 cleanup，残留的模型停在最后一帧，
        下一轮就会看到两个模型：一个不动（残留）、一个在动（新建）。
        """
        try:
            actors = unreal.EditorLevelLibrary.get_all_level_actors()
        except Exception as exc:
            warn("purge: get_all_level_actors failed: %s" % str(exc)[:100])
            return 0
        removed = 0
        for a in actors:
            try:
                loc = a.get_actor_location()
            except Exception:
                continue
            if loc.z > -250000:
                continue
            try:
                label = a.get_actor_label()
            except Exception:
                label = "?"
            done = False
            try:
                a.destroy_actor()
                done = True
            except Exception:
                try:
                    unreal.EditorLevelLibrary.destroy_actor(a)
                    done = True
                except Exception:
                    pass
            if done:
                removed += 1
                log("purge 残留: %s z=%.0f" % (label, loc.z))
        if removed:
            warn("已清理 %d 个上次残留的舞台对象" % removed)
        return removed

    # ---------- 逐帧 ----------
    def sample_time(self):
        fps = num(self.cmd, "fps", 60.0)
        t = self.frame_i / fps
        return min(t, max(0.0, self.duration - 1e-4))

    def capture_current(self):
        # 先按当前姿势重新取景，再抓图
        t0 = time.time()
        self._frame_camera()
        self.cap.capture_scene()
        self.timing["capture_ms"].append(round((time.time() - t0) * 1000, 1))
        self.status(phase="capture")

    def export_current(self):
        # 4.26 签名：export_render_target(world, rt, file_path, file_name)
        # file_path 是目录，file_name 必须自带 .png 后缀（UE 不自动补）
        t0 = time.time()
        name = "frame_%06d.png" % self.frame_i
        path = os.path.join(self.out_dir, name)
        unreal.RenderingLibrary.export_render_target(self.world, self.rt, self.out_dir, name)
        if not os.path.isfile(path):
            raise RuntimeError("export produced no file: %s" % path)
        self.timing["export_ms"].append(round((time.time() - t0) * 1000, 1))
        self.timing["frame_ticks"].append(self._ticks_this_frame)
        self._ticks_this_frame = 0
        self._warn_if_tick_starved()
        self.frames.append({"frame": self.frame_i, "t": round(self.sample_time(), 4),
                            "path": path, "bytes": os.path.getsize(path)})
        self.frame_i += 1
        self.status(phase="export")

    # ---------- tick ----------
    def tick(self, delta_seconds):
        try:
            now = time.time()
            if self._last_tick:
                self.timing["tick_gap_ms"].append(round((now - self._last_tick) * 1000, 1))
            self._last_tick = now
            self._ticks_this_frame += 1
            self.timing["ticks"] += 1
            # 外部要求停止（关窗口 / Ctrl-C）时优雅收尾，避免留下半截帧继续跑
            if self.phase not in ("done", "error", "cancelled") and os.path.isfile(STOP_FILE):
                warn("收到停止标记，提前结束")
                self.cleanup()
                self.error = "cancelled by user"
                self.phase = "cancelled"
                self.status()
                self.finish()
                return
            self.step()
        except Exception as exc:
            import traceback
            tb = traceback.format_exc()
            self.error = str(exc)[:400]
            try:
                with open(os.path.join(IPC, "error_trace.txt"), "w", encoding="utf-8") as fh:
                    fh.write(tb)
            except Exception:
                pass
            warn("error: %s" % self.error)
            log("trace: %s" % tb.replace("\n", " | ")[-600:])
            self.cleanup()
            self.phase = "error"
            self.status()
            self.finish()

    def step(self):
        if self.wait > 0:
            self.wait -= 1
            return

        if self.phase in ("init", "next_task"):
            if self.phase == "init":
                self.purge_stale()
                self.load_tasks()
                if not self.tasks:
                    raise RuntimeError("no renderable task in job file")
            self.cleanup()
            self.task_i += 1
            if self.task_i >= len(self.tasks):
                self.phase = "done"
                self.status()
                self.finish()
                return
            self.phase = "setup"
            self.status()
            self.build_stage(self.tasks[self.task_i])
            # 等两拍让 Mesh 注册进场景，此时包围盒才是准的
            self.phase = "measure"
            self.wait = 2
            self.status()
            return

        if self.phase == "measure":
            self.setup_camera(self.tasks[self.task_i])
            self._dbg("camera")
            # 着色器/材质预热：等够 tick 再开始抓图
            self.phase = "warmup"
            self.wait = int(self.cmd.get("warmup_ticks") or 90)
            self.status()
            return

        if self.phase == "warmup":
            self._dbg("warmup_end")
            # 实例已重建完，重新挂动画，之后才开始逐帧定位
            self._rearm_anim()
            self.phase = "arm"
            self.wait = 3
            self.status()
            return

        if self.phase == "arm":
            self._dbg("armed")
            # 固定机位：先扫一遍整段包围盒并集，再一次性定机位
            self.scan_begin()
            self.phase = "scan"
            self.status()
            return

        if self.phase == "scan":
            if self.scan_i >= self.scan_n:
                self.refit_camera()
                self.phase = "render"
                self.status()
                return
            self.mesh_comp.set_position(self.scan_time(), False)
            self.phase = "scan_read"
            self.wait = 1
            return

        if self.phase == "scan_read":
            self.scan_accumulate()
            self.scan_i += 1
            self.phase = "scan"
            return

        if self.phase == "render":
            if self.frame_i >= self.frame_count:
                self.phase = "next_task"
                self.status()
                return
            t = self.sample_time()
            self.mesh_comp.set_position(t, False)
            pos = None
            try:
                pos = self.mesh_comp.get_position()
            except Exception:
                pass
            if pos is None or abs(pos - t) > 0.005:
                # 组件级没写进去，退到实例级再试一次
                try:
                    inst = self.mesh_comp.get_anim_instance()
                    if inst is not None:
                        inst.set_position(t, False)
                        pos = self.mesh_comp.get_position()
                except Exception:
                    pass
            if self.frame_i in (0, 1, self.frame_count // 2, self.frame_count - 1):
                log("frame %d set_position %.4f readback %.4f" % (self.frame_i, t, pos or 0.0))
            # 只在前两帧校验：时间轴写不进去说明根本没在求值，早失败胜过错出整段静图
            if self.frame_i == 1 and pos is not None and abs(pos - t) > 0.01:
                raise RuntimeError("set_position 未生效 (want %.4f got %.4f)" % (t, pos))
            self.phase = "post_set"
            # 2 拍：给 TickPose 足够时间把新时间点求值成骨骼姿势
            self.wait = 2
            return

        if self.phase == "post_set":
            self.lock_tries = 0 if self.lock_actor() else 1
            self.phase = "lock_fix"
            self.wait = 1
            return

        if self.phase == "lock_fix":
            # 位移补偿有 1 拍延迟，迭代几次把残差压到 1cm 内，避免画面轻微抖
            if self.lock_tries < 3 and not self.lock_actor():
                self.lock_tries += 1
                self.wait = 1
                return
            self.capture_current()
            self.phase = "post_capture"
            self.wait = 1
            return

        if self.phase == "post_capture":
            self.export_current()
            self.phase = "render"
            return

    # ---------- 任务 ----------
    def load_tasks(self):
        path = self.cmd.get("job_file") or os.path.join(ROOT, "runtime", "jobs", "latest.json")
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh)
        tasks = [t for t in payload.get("tasks", []) if t.get("status") == "ready" and t.get("mesh")]
        limit = int(self.cmd.get("task_limit") or 0)
        if limit > 0:
            tasks = tasks[:limit]
        self.tasks = tasks
        log("tasks=%d from %s" % (len(tasks), path))

    def _warn_if_tick_starved(self):
        """编辑器 tick 掉到 10fps 以下时提醒：这是渲染慢 10 倍的主因，
        不是分辨率也不是 PNG。典型诱因是开着 AS/Sequencer 预览窗口。"""
        if self._tick_warned:
            return
        gaps = self.timing["tick_gap_ms"][-30:]
        if len(gaps) < 20:
            return
        avg = sum(gaps) / len(gaps)
        if avg < 100:
            return
        self._tick_warned = True
        warn("编辑器 tick 只有 %.1f fps（间隔 %.0fms），渲染会慢好几倍。"
             "关掉双击 AS 打开的预览窗口、Sequencer 预览，或把编辑器切到前台再渲"
             % (1000.0 / avg, avg))

    def _write_timing(self):
        """把计时摘要写到 runtime/logs/timing.json，优化前先看清楚钱花在哪。"""
        def stat(xs):
            if not xs:
                return {}
            v = sorted(xs)
            return {"n": len(v), "avg": round(sum(v) / len(v), 1),
                    "p50": round(v[len(v) // 2], 1), "max": round(v[-1], 1)}

        try:
            payload = {
                "ticks_total": self.timing["ticks"],
                "frames": len(self.frames),
                "tick_gap_ms": stat(self.timing["tick_gap_ms"]),
                "ticks_per_frame": stat([float(x) for x in self.timing["frame_ticks"]]),
                "capture_ms": stat(self.timing["capture_ms"]),
                "export_ms": stat(self.timing["export_ms"]),
            }
            write_json(os.path.join(ROOT, "runtime", "logs", "timing.json"), payload)
            log("timing: %s" % json.dumps(payload, ensure_ascii=False))
        except Exception as exc:
            warn("timing write failed: %s" % exc)

    def finish(self):
        self._write_timing()
        # 正常结束也要清场：否则关卡里会留一个静止的模型，
        # 下次渲染就变成"两个模型，一个不动一个动"
        try:
            self.cleanup()
        except Exception as exc:
            warn("cleanup on finish failed: %s" % str(exc)[:120])
        try:
            write_json(DONE_FILE, {
                "phase": self.phase,
                "error": self.error,
                "task_count": len(self.tasks),
                "frames": self.frames,
                "elapsed": round(time.time() - self.started, 1),
            })
        except Exception as exc:
            warn("done write failed: %s" % exc)
        try:
            if _state.get("handle") is not None:
                unreal.unregister_slate_post_tick_callback(_state["handle"])
                _state["handle"] = None
        except Exception:
            pass
        log("finished phase=%s frames=%d error=%s" % (self.phase, len(self.frames), self.error))


def main():
    if not os.path.isfile(CMD_FILE):
        warn("command.json missing")
        return
    log("tool root=%s" % ROOT)
    with open(CMD_FILE, encoding="utf-8") as fh:
        cmd = json.load(fh)
    if not cmd.get("out_dir"):
        warn("out_dir missing")
        return
    if not os.path.isdir(cmd["out_dir"]):
        os.makedirs(cmd["out_dir"])

    # 清掉上一轮的完成标记，外部据此判断本轮是否结束
    for p in (DONE_FILE, STATUS_FILE):
        if os.path.isfile(p):
            os.remove(p)

    # 若上一轮回调没清干净（比如外部强杀），先注销，避免两个渲染器同时跑
    prev = getattr(unreal, "_asbx_tick_handle", None)
    if prev is not None:
        try:
            unreal.unregister_slate_post_tick_callback(prev)
            warn("unregistered stale tick callback")
        except Exception:
            pass
        unreal._asbx_tick_handle = None

    global _CB
    renderer = Renderer(cmd)
    _CB = renderer.tick
    renderer.status(phase="init")
    handle = unreal.register_slate_post_tick_callback(_CB)
    _state["handle"] = handle
    unreal._asbx_tick_handle = handle
    log("registered tick callback, out=%s" % cmd["out_dir"])


main()
