# -*- coding: utf-8 -*-
"""AS -> PNG 帧序列渲染器（在 UE4 编辑器内运行，由外部驱动）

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
from __future__ import division, unicode_literals
from io import open
import json
import math
import os
import re
import time

import unreal

def _detect_root():
    """推导工具根目录，不写死本机路径。

    注入进编辑器后 __file__ 是脚本真实路径，可以往上推四级；
    cwd / 环境变量作为兜底。校验标准是目录下有 config 或 runtime。
    """
    cands = []
    try:
        here = os.path.abspath(__file__)
        cands.append(os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.dirname(here)))))
    except NameError:
        pass
    cands.extend([os.environ.get("AS_TOOL_ROOT"), os.getcwd()])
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

# 舞台放在世界原点附近：Persona 预览也是以原点为基准，远离原点会放大浮点误差、
# 并让部分后处理/阴影行为与预览不一致。对象靠 label 前缀识别，不靠位置。
STAGE_OFFSET = unreal.Vector(0.0, 0.0, 0.0)
STAGE_PREFIX = "ASBX_STAGE"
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


def az_radians(cmd, default=0.0):
    return math.radians(num(cmd, "azimuth_deg", default) + num(cmd, "az_offset_deg", AZ_OFFSET_DEFAULT))

_state = {"handle": None}
_CB = None  # 保留回调引用，防止被 GC


TRACE_FILE = os.path.join(ROOT, "runtime", "logs", "ue_trace.log")


def log(msg):
    unreal.log("[ASBX-R] %s" % msg)
    # 同时落盘一份：UE 日志在终端里看不到，排查机位/背板这类问题时很费劲
    try:
        with open(TRACE_FILE, "a", encoding="utf-8") as fh:
            fh.write("%s\n" % msg)
    except Exception:
        pass


def warn(msg):
    unreal.log_warning("[ASBX-R] %s" % msg)


def write_json(path, obj):
    """外部进程在轮询这些文件，Windows 下 remove+rename 会撞共享冲突，
    用 os.replace 原子替换并退避重试；状态写失败也不能中断渲染。"""
    tmp = path + ".tmp"
    try:
        data = json.dumps(obj, ensure_ascii=False, indent=2)
        if not isinstance(data, type("")):
            data = data.decode("utf-8")
        if not hasattr(os, "replace"):
            # UE 内置 Python 2 在 Windows 没有 replace，避免先删除旧状态文件。
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(data)
            return True
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(data)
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
            fh.write(data)
        return True
    except Exception:
        pass
    warn("status write skipped: %s" % str(last)[:80])
    return False


# ---------- 通知层音效：提取 AS / AM 里的声音通知 ----------
# 渲染时 set_position(t, True) 会触发引擎自己的动画通知（粒子/自定义通知由
# 各自的 C++ Notify 类处理）；声音通知背后的 Wwise 事件无法在离屏渲染里
# 直接发声，这里把"什么时候播哪个事件"落盘，出片时由外部进程解析 Wwise
# 工程并混进 MP4 音轨。Voice 通知只有 ActionName（角色语音动作名），没有
# 可定位的事件名，只记录不乱猜。
_NOTIFY_LINE_RE = re.compile(r"^\s*Notifies\(\d+\)=\(.*\)\s*$")
# 只认实例通知（Notify=Class'"Inst"'）；NotifyStateClass 是状态类，声音状态没有
# 可播放的事件属性，且不是 Subobject 实例，不在这里处理
_NOTIFY_REF_RE = re.compile(r"\bNotify=(\w+)'\"([^\"]+)\"'")
_LINK_VALUE_RE = re.compile(r"LinkValue=([-+0-9.eE]+)")


def _ue_prop(obj, *names):
    for n in names:
        try:
            v = obj.get_editor_property(n)
            if v is not None:
                return v
        except Exception:
            pass
    return None


def _sound_notify_record(obj, t, inst_name=""):
    """把一个通知对象转成音效记录；不是声音通知返回 None"""
    try:
        cls = obj.get_class().get_name()
    except Exception:
        return None
    if "Sound" not in cls and "Voice" not in cls:
        return None
    rec = {"time": round(float(t), 4), "cls": cls}
    ev = _ue_prop(obj, "PlayEvent", "play_event")
    ev3 = _ue_prop(obj, "PlayEvent3P", "play_event3_p")
    bank = _ue_prop(obj, "BankName", "bank_name")
    action = _ue_prop(obj, "ActionName", "action_name")
    is3d = _ue_prop(obj, "Is3D", "is_3d")
    if ev:
        rec["event"] = str(ev)
    if ev3:
        rec["event3p"] = str(ev3)
    if bank:
        rec["bank"] = str(bank)
    if action:
        rec["action"] = str(action)
    if is3d is not None:
        rec["is_3d"] = bool(is3d)
    # 没有任何事件/动作名的"声音"通知（如 REDSoundAnimNotifyState 占位状态）
    # 无法定位音频，直接不收录，免得流水线报一堆空事件
    if not (ev or ev3 or action):
        return None
    if inst_name:
        rec["name"] = inst_name
    return rec


def _collect_montage_sound_notifies(anim):
    """AnimMontage 的通知存在自身 Notifies 数组，AnimationLibrary 只认
    AnimSequence（对 Montage 会报 Cannot nativize）。导出 .t3d 拿到
    每个通知的实例名和触发时间（顶层 LinkValue），再按子对象路径回读属性。
    """
    out = []
    tmp = os.path.join(ROOT, "runtime", "temp",
                       "notify_%d_%d.t3d" % (os.getpid(), int(time.time() * 1000) % 1000000))
    try:
        if not os.path.isdir(os.path.dirname(tmp)):
            os.makedirs(os.path.dirname(tmp))
        task = unreal.AssetExportTask()
        for key, val in (("object", anim), ("filename", tmp), ("automated", True),
                         ("prompt", False), ("replace_identical", True),
                         ("use_file_archive", False), ("write_empty_files", False)):
            try:
                task.set_editor_property(key, val)
            except Exception:
                pass
        try:
            unreal.Exporter.run_asset_export_task(task)
        except Exception as exc:
            warn("montage t3d export failed: %s" % str(exc)[:120])
        if not os.path.isfile(tmp):
            warn("montage t3d 未生成，跳过 AM 音效提取")
            return out
        with open(tmp, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        base = anim.get_path_name()
        for line in text.splitlines():
            if not _NOTIFY_LINE_RE.match(line):
                continue
            ref = _NOTIFY_REF_RE.search(line)
            if not ref:
                continue
            cls_name, inst = ref.group(1), ref.group(2)
            if "Sound" not in cls_name and "Voice" not in cls_name:
                continue
            vals = _LINK_VALUE_RE.findall(line)
            if not vals:
                continue
            try:
                t = float(vals[-1])  # 顶层 LinkValue 是该通知在 Montage 上的时间
            except ValueError:
                continue
            obj = None
            try:
                obj = unreal.load_object(None, base + ":" + inst)
            except Exception:
                obj = None
            if obj is None:
                warn("声音通知对象加载失败: %s:%s" % (base, inst))
                continue
            rec = _sound_notify_record(obj, t, inst)
            if rec:
                out.append(rec)
    finally:
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except Exception:
            pass
    return out


def collect_sound_notifies(anim):
    """返回资产里所有可解析的声音通知（按触发时间升序）"""
    out = []
    if anim is None:
        return out
    try:
        cls = anim.get_class().get_name()
    except Exception:
        return out
    if cls == "AnimSequence":
        try:
            lib = getattr(unreal, "AnimationLibrary", None) or unreal.AnimationBlueprintLibrary
            for ev in lib.get_animation_notify_events(anim):
                nt = _ue_prop(ev, "notify", "Notify")
                if nt is None:
                    continue
                try:
                    t = float(lib.get_anim_notify_event_trigger_time(ev))
                except Exception:
                    continue
                rec = _sound_notify_record(nt, t)
                if rec:
                    out.append(rec)
        except Exception as exc:
            warn("AS 声音通知提取失败: %s" % str(exc)[:140])
    elif cls == "AnimMontage":
        try:
            out = _collect_montage_sound_notifies(anim)
        except Exception as exc:
            warn("AM 声音通知提取失败: %s" % str(exc)[:140])
    out.sort(key=lambda r: r["time"])
    return out


def check_render_api():
    required = ("EditorLevelLibrary.get_editor_world", "EditorLevelLibrary.spawn_actor_from_class",
                "RenderingLibrary.export_render_target", "SceneCapture2D", "TextureRenderTarget2D",
                "SkeletalMeshActor", "AnimationMode.ANIMATION_SINGLE_NODE", "load_asset",
                "new_object", "register_slate_post_tick_callback", "unregister_slate_post_tick_callback")
    missing = []
    for name in required:
        obj = unreal
        for part in name.split("."):
            obj = getattr(obj, part, None)
        if obj is None:
            missing.append(name)
    if missing:
        raise RuntimeError("Missing UE4 API: %s. Check Editor Scripting Utilities and Python plugin."
                           % ", ".join(missing))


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
        self._original_particles = None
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
        self.sound_notifies = []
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
        # 粒子时间校准：每帧实际墙钟耗时（EMA）与告警去重
        self._fx_wall_prev = 0.0
        self._fx_wall_ema = None
        self._fx_ctd = None
        self._fx_ctd_warned = False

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
        # 打 label 前缀：舞台挪到原点后不能再靠 z 坐标识别自己放的对象，
        # 只清理带这个前缀的 actor，绝不会误删用户关卡里的东西。
        try:
            actor.set_actor_label("%s_%s" % (STAGE_PREFIX, cls.__name__))
        except Exception:
            pass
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
        try:
            comp.set_skeletal_mesh(mesh)
        except TypeError:
            comp.set_skeletal_mesh(mesh, True)
        # 角色不投影：背板就贴在他身后几十厘米处，一投影就在背景上多出一团
        # 黑色人形，非常容易被误认为"画面里有两个模型"。原地表演场景里没有
        # 其他物体承影，关掉后只损失一点自阴影。
        for prop, val in (("cast_shadow", False), ("cast_dynamic_shadow", False)):
            try:
                comp.set_editor_property(prop, val)
            except Exception:
                pass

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
        # 项目引擎版：默认关闭的动画通知开关
        try:
            comp.set_enable_anim_notify(True)
        except Exception as exc:
            warn("set_enable_anim_notify failed: %s" % str(exc)[:100])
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

        # 灯光：主光 + 补光 + 天光。强度与方向都可从配置覆盖（对齐 Persona 预览时要调）。
        ls = num(self.cmd, "light_scale", 1.0)
        key_i = num(self.cmd, "light_key", 7.0) * ls
        fill_i = num(self.cmd, "light_fill", 2.5) * ls
        sky_i = num(self.cmd, "light_sky", 1.0) * ls
        key = self.spawn(unreal.DirectionalLight, STAGE_OFFSET,
                         unreal.Rotator(0, num(self.cmd, "light_key_pitch", -35.0),
                                        num(self.cmd, "light_key_yaw", -25.0)))
        try:
            kc = key.get_component_by_class(unreal.DirectionalLightComponent)
            kc.set_mobility(unreal.ComponentMobility.MOVABLE)
            kc.set_intensity(key_i)
        except Exception as exc:
            warn("key light tune failed: %s" % str(exc)[:100])
        fill = self.spawn(unreal.DirectionalLight, STAGE_OFFSET,
                          unreal.Rotator(0, num(self.cmd, "light_fill_pitch", 35.0),
                                         num(self.cmd, "light_fill_yaw", 160.0)))
        try:
            fc = fill.get_component_by_class(unreal.DirectionalLightComponent)
            fc.set_mobility(unreal.ComponentMobility.MOVABLE)
            fc.set_intensity(fill_i)
        except Exception:
            pass
        sky = self.spawn(unreal.SkyLight, STAGE_OFFSET)
        try:
            sc = sky.get_component_by_class(unreal.SkyLightComponent)
            sc.set_mobility(unreal.ComponentMobility.MOVABLE)
            sc.set_intensity(sky_i)
        except Exception as exc:
            warn("sky light tune failed: %s" % str(exc)[:100])
        log("lights: scale=%.3f key=%.2f fill=%.2f sky=%.2f"
            % (ls, key_i, fill_i, sky_i))

        self.mesh = mesh
        self.anim = anim
        self.duration = float(task.get("duration_sec") or 0.0)
        if self.duration <= 0:
            try:
                self.duration = float(self.mesh_comp.get_play_length())
            except Exception:
                warn("未读取到动画时长，将使用单帧预览")
        # 通知层音效：只收集，不发声；setup_camera 算完帧数后落盘给流水线混音
        self.sound_notifies = collect_sound_notifies(anim)
        if self.sound_notifies:
            log("sound notifies=%d: %s" % (
                len(self.sound_notifies),
                ", ".join("%.3fs %s" % (r["time"], r.get("event") or r.get("action") or "?")
                          for r in self.sound_notifies[:12])))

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
                     lambda: comp.set_enable_anim_notify(True),
                     lambda: self._enable_editor_anim(comp),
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
        fov = num(self.cmd, "fov", 90.0)
        az = az_radians(self.cmd)
        el = math.radians(num(self.cmd, "elevation_deg", 8.0))
        margin = num(self.cmd, "margin", 1.6)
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
        fov = num(self.cmd, "fov", 90.0)
        az = az_radians(self.cmd)
        el = math.radians(num(self.cmd, "elevation_deg", 8.0))
        margin = num(self.cmd, "margin", 1.6)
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
        if not self.cmd.get("lock_actor", False) or self.lock_target is None:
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

        if self.cmd.get("lock_actor", False):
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
        # 机位变了，背板要跟着重摆，否则会露出黑边
        fov = num(self.cmd, "fov", 90.0)
        w = int(num(self.cmd, "width", 640))
        h = int(num(self.cmd, "height", 360))
        self._spawn_backdrop(loc, rot, origin, dist, fov, float(w) / max(1.0, float(h)))

    def setup_camera(self, task):
        w = int(num(self.cmd, "width", 640))
        h = int(num(self.cmd, "height", 360))
        fov = num(self.cmd, "fov", 90.0)
        az = az_radians(self.cmd)
        el = math.radians(num(self.cmd, "elevation_deg", 10.0))
        margin = num(self.cmd, "margin", 1.6)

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
        # 背景色：RT 的 clear_color 只在显式 ClearRenderTarget 时生效，
        # capture_scene 会整帧覆盖，所以真正决定背景的是场景里的东西。
        # 这里仍设一下（对某些清屏路径有用），实际靠 _spawn_backdrop 的背板。
        bg = num(self.cmd, "bg_gray", 0.07)
        try:
            self.rt.set_editor_property("clear_color", unreal.LinearColor(bg, bg, bg * 1.1, 1.0))
        except Exception:
            pass
        cap.set_editor_property("texture_target", self.rt)

        # 抗锯齿：Persona 预览用 TAA，单帧抓取默认是无 AA（边缘发硬）。
        # 只写 anti_aliasing_method 这一项，绝不碰手动曝光/色彩增益
        # （实测那些会把画面压成全黑）。
        self._try_enable_taa(cap)

        self._spawn_backdrop(cam_loc, look, origin, dist, fov, float(w) / float(h))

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
        self._write_sfx_plan(task)
        self.status()

    def _write_sfx_plan(self, task):
        """把本任务的音效通知清单写给流水线（出片时解析 Wwise 事件混音轨）。
        时间戳是动画时间；start_sec / video_sec 让外部据此裁剪到本次成片区间。"""
        fps = num(self.cmd, "fps", 60.0)
        payload = {
            "version": 1,
            "as_name": task.get("as_name") or "",
            "start_sec": num(self.cmd, "start_sec", 0.0),
            "fps": fps,
            "frames": self.frame_count,
            "duration_sec": round(self.duration, 4),
            "video_sec": round(self.frame_count / fps, 4) if fps > 0 else 0.0,
            "sounds": self.sound_notifies,
        }
        try:
            write_json(os.path.join(self.out_dir, "notify_sfx.json"), payload)
        except Exception as exc:
            warn("notify_sfx.json write failed: %s" % str(exc)[:100])

    def _drop_backdrop(self):
        """拆掉上一块背景（背板或天空球）：refit 换机位后要重摆，不能叠两块。"""
        if getattr(self, "backdrop_actor", None) is not None:
            try:
                self.backdrop_actor.destroy_actor()
            except Exception:
                pass
            try:
                self.actors.remove(self.backdrop_actor)
            except ValueError:
                pass
            self.backdrop_actor = None

    def _spawn_sky(self, cam_loc, origin, dist, mode):
        """天空盒背景：把引擎自带的天空球罩在相机位置，替代纯色/纯黑背景。

        默认 /Engine/EngineSky/SM_SkySphere（预览用的蓝天白云球，自带材质）；
        backdrop=persona 或 --sky-mesh/--sky-material 可换成 Persona 预览天空球
        （/Engine/EditorMeshes/EditorSkySphere + /Engine/EditorMaterials/PersonaSky）。
        球心放在相机处、半径按取景距离放大，保证相机与角色都在球内，
        任何机位下背景都是天空而不是黑边。"""
        self._drop_backdrop()
        if mode == "persona":
            mesh_path = str(self.cmd.get("sky_mesh") or "/Engine/EditorMeshes/EditorSkySphere")
            mat_path = str(self.cmd.get("sky_material") or "/Engine/EditorMaterials/PersonaSky")
        else:
            mesh_path = str(self.cmd.get("sky_mesh") or "/Engine/EngineSky/SM_SkySphere")
            mat_path = str(self.cmd.get("sky_material") or "")
        try:
            mesh = unreal.load_asset(mesh_path)
        except Exception as exc:
            warn("sky load failed: %s" % str(exc)[:100])
            mesh = None
        if mesh is None:
            warn("sky mesh missing: %s" % mesh_path)
            return
        mat = None
        if mat_path:
            try:
                mat = unreal.load_asset(mat_path)
            except Exception as exc:
                warn("sky material load failed: %s" % str(exc)[:100])
            if mat is None:
                warn("sky material missing: %s" % mat_path)
        # 天空球原始半径约 4096：相机到模型最远点再留 5000 余量，全程罩得住
        want = max(float(dist) + 5000.0, 6000.0)
        scale_v = max(1.0, want / 4096.0)
        # 球心比相机下沉约 0.35 半径：相机位置在球心上方，朝下看时看到的是天空球上半部，
        # 地平线被压到画面下部（上半蓝天白云、下部地平线亮雾），不会整幅都是白雾或纯黑
        lift = 4096.0 * scale_v * float(self.cmd.get("sky_drop", 0.35))
        sky_loc = unreal.Vector(cam_loc.x, cam_loc.y, cam_loc.z - lift)
        try:
            actor = self.spawn(unreal.StaticMeshActor, sky_loc, unreal.Rotator(0, 0, 0))
            comp = actor.get_editor_property("static_mesh_component")
            comp.set_static_mesh(mesh)
            if mat is not None:
                try:
                    comp.set_material(0, mat)
                except Exception as exc:
                    warn("sky material apply failed: %s" % str(exc)[:100])
            # 只当背景：不投影、不参与间接光/距离场，避免把角色压暗或留影子
            for prop, val in (("cast_shadow", False),
                              ("affect_dynamic_indirect_lighting", False),
                              ("affect_distance_field_lighting", False),
                              ("cast_static_shadow", False)):
                try:
                    comp.set_editor_property(prop, val)
                except Exception:
                    pass
            scale = unreal.Vector(scale_v, scale_v, scale_v)
            scaled = False
            last_err = None
            for setter in (lambda: actor.set_actor_scale3d(scale),
                           lambda: comp.set_world_scale3d(scale),
                           lambda: comp.set_relative_scale3d(scale)):
                try:
                    setter()
                    scaled = True
                    break
                except Exception as exc:
                    last_err = exc
            if not scaled:
                warn("sky scale failed: %s" % str(last_err)[:100])
            self.backdrop_actor = actor
            log("sky backdrop: mesh=%s mat=%s scale=%.2f (r=%.0f) drop=%.0f cam=(%.0f,%.0f,%.0f) dist=%.0f%s"
                % (mesh_path, mat_path or "builtin", scale_v, 4096.0 * scale_v, lift,
                   cam_loc.x, cam_loc.y, cam_loc.z, float(dist), "" if scaled else " (SCALE FAILED)"))
        except Exception as exc:
            warn("sky backdrop spawn failed: %s" % str(exc)[:140])

    def _spawn_backdrop(self, cam_loc, cam_rot, origin, dist, fov, aspect):
        """背景：默认 sky 天空盒（预览天空球）；on/e 旧灰背板；off 纯黑。

        为什么要摆东西：SceneCaptureComponent2D 没有 background/clear_color 接口，
        TextureRenderTarget2D 的 clear_color 只在显式 ClearRenderTarget 时生效，
        capture_scene 会整帧覆盖。所以背景只能靠场景里的对象：天空球或背板。
        板子放在相机→模型的延长线上，尺寸按该距离的视野算，所以换方位角也能盖满。
        """
        mode = str(self.cmd.get("backdrop") or "sky").lower()
        if mode in ("off", "none", "0", "false"):
            self._drop_backdrop()
            return
        if mode in ("sky", "skybox", "persona", "persona_sky"):
            self._spawn_sky(cam_loc, origin, dist, mode)
            return
        # refit 之后相机位置会变，旧的板要先拆掉，否则会叠成好几块
        self._drop_backdrop()
        try:
            mesh = unreal.load_asset("/Engine/BasicShapes/Cube.Cube")
            lit = str(self.cmd.get("backdrop_mat") or "lit").lower() not in (
                "emissive", "unlit", "glow")
            if lit:
                # 受光板：和角色吃同一盏灯、同一次曝光，背景亮度会自然跟随
                # 角色亮度，不会出现"背景一亮角色就变剪影"的问题。
                # DefaultMaterial 在这个引擎里显示成世界网格（棋盘），换 BasicShapes
                # 自带的纯灰材质，才是干净的背景
                mat = unreal.load_asset(
                    "/Engine/BasicShapes/BasicShapeMaterial.BasicShapeMaterial")
            else:
                mat = unreal.load_asset(
                    "/Engine/EngineMaterials/EmissiveMeshMaterial.EmissiveMeshMaterial")
        except Exception as exc:
            warn("backdrop load failed: %s" % str(exc)[:100])
            return
        if mesh is None:
            warn("backdrop mesh missing")
            return

        dx, dy, dz = origin.x - cam_loc.x, origin.y - cam_loc.y, origin.z - cam_loc.z
        L = math.sqrt(dx * dx + dy * dy + dz * dz) or 1.0
        plate_dist = max(dist, L) * 1.7
        px = cam_loc.x + dx / L * plate_dist
        py = cam_loc.y + dy / L * plate_dist
        pz = cam_loc.z + dz / L * plate_dist
        half_w = math.tan(math.radians(fov * 0.5)) * plate_dist * 1.25
        half_h = half_w / max(aspect, 0.1) * 1.25
        try:
            actor = self.spawn(
                unreal.StaticMeshActor, unreal.Vector(px, py, pz),
                unreal.MathLibrary.find_look_at_rotation(unreal.Vector(px, py, pz), cam_loc))
            comp = actor.get_editor_property("static_mesh_component")
            comp.set_static_mesh(mesh)
            # 背板只负责"当背景"，绝不能参与光照/阴影：
            # 主光方向(-35/-25)从相机后上方打来，背板会横在光与模型之间，
            # 一旦投影就把角色压成纯黑剪影（实测就是这个问题）。
            for prop, val in (("cast_shadow", False),
                              ("affect_dynamic_indirect_lighting", False),
                              ("affect_distance_field_lighting", False),
                              ("cast_static_shadow", False)):
                try:
                    comp.set_editor_property(prop, val)
                except Exception:
                    pass

            # 背景材质：统一走 MID。
            #   lit      -> BasicShapeMaterial（受光，Color/Roughness 可调，不影响曝光）
            #   emissive -> EmissiveMeshMaterial（UNLIT+ADDITIVE，可挂 LinearColor 贴图）
            # 绝不直接改 /Engine 里的共享材质资源（会污染整个工程）。
            g = num(self.cmd, "bg_gray", 0.35 if lit else 0.07)
            mid = None
            try:
                mid = comp.create_dynamic_material_instance(0, mat)
            except Exception as exc:
                warn("backdrop MID failed: %s" % str(exc)[:100])
            if mid is None:
                try:
                    comp.set_material(0, mat)
                except Exception as exc:
                    warn("backdrop material failed: %s" % str(exc)[:100])
            else:
                tex_path = str(self.cmd.get("backdrop_image") or "")
                tex_ok = False
                if tex_path:
                    try:
                        tex = unreal.load_asset(tex_path)
                        if tex is not None:
                            for pname in ("LinearColor", "Texture", "BaseColor"):
                                try:
                                    mid.set_texture_parameter_value(pname, tex)
                                    tex_ok = True
                                except Exception:
                                    pass
                            if tex_ok:
                                log("backdrop image: %s" % tex_path)
                            else:
                                warn("该背景材质没有贴图参数，退回纯色")
                        else:
                            warn("backdrop image 不存在: %s" % tex_path)
                    except Exception as exc:
                        warn("backdrop image failed: %s" % str(exc)[:120])
                if not tex_ok:
                    try:
                        mid.set_vector_parameter_value(
                            "Color", unreal.LinearColor(g, g, g, 1.0))
                    except Exception as exc:
                        warn("backdrop color failed: %s" % str(exc)[:100])
                try:
                    mid.set_scalar_parameter_value("Roughness", 0.95)
                except Exception:
                    pass
                try:
                    comp.set_material(0, mid)
                except Exception as exc:
                    warn("backdrop mid apply failed: %s" % str(exc)[:100])
                log("backdrop mat=%s gray=%.2f tex=%s"
                    % ("lit" if lit else "emissive", g, "yes" if tex_ok else "no"))
            # Cube 是 100cm 边长：X 做成薄片，Y/Z 撑到视野尺寸。
            # set_actor_scale3d 在某些 4.26 定制版本上静默失败（板子仍是 1m 方块），
            # 所以依次退到组件的世界/相对缩放。
            scale = unreal.Vector(0.02, 2.0 * half_w / 100.0, 2.0 * half_h / 100.0)
            scaled = False
            last_err = None
            for setter in (lambda: actor.set_actor_scale3d(scale),
                           lambda: comp.set_world_scale3d(scale),
                           lambda: comp.set_relative_scale3d(scale)):
                try:
                    setter()
                    scaled = True
                    break
                except Exception as exc:
                    last_err = exc
            if not scaled:
                warn("backdrop scale failed: %s" % str(last_err)[:100])
            self.backdrop_actor = actor
            log("backdrop pos=(%.0f,%.0f,%.0f) cam=(%.0f,%.0f,%.0f) origin=(%.0f,%.0f,%.0f)"
                % (px, py, pz, cam_loc.x, cam_loc.y, cam_loc.z,
                   origin.x, origin.y, origin.z))
            log("backdrop: dist=%.0f size=%.0fx%.0f scale=(%.2f,%.2f,%.2f)%s"
                % (plate_dist, 2.0 * half_w, 2.0 * half_h,
                   scale.x, scale.y, scale.z, "" if scaled else " (FAILED)"))
        except Exception as exc:
            warn("backdrop spawn failed: %s" % str(exc)[:140])

    def _try_enable_taa(self, cap):
        """写后处理：固定曝光（锁定直方图曝光上下限）。

        为什么要固定曝光：SceneCapture 默认走自动/直方图曝光，会把整帧平均亮度
        往中灰拉。背景一亮（天空盒/背板），整体曝光就被压低，7 lux 直射光照下的角色
        直接压成纯黑剪影 —— 这也是"和 Persona 预览不一致"的主因之一。

        实测本引擎 4.26 的 PostProcessSettings 没有抗锯齿属性（SceneCapture 也没有
        anti_aliasing_method），因此这里只写曝光，其余 override 保持 false。
        早先 aa 枚举写错（AAM_TAA 不存在）会让整块后处理一起失败、曝光锁从未生效，
        现在曝光设置独立执行，不再受 AA 影响。
        """
        exp_mode = str(self.cmd.get("exposure_mode") or "manual").lower()
        manual = exp_mode not in ("auto", "off", "0", "false")
        ev = num(self.cmd, "exposure_ev", 0.0)
        lock = num(self.cmd, "exposure_lock", 1.0)
        if not manual:
            log("post: exposure=auto (按引擎默认曝光)")
            return False
        try:
            pps = cap.get_editor_property("post_process_settings")
            # 4.26 的 SceneCapture 上 AEM_MANUAL + bias 实测无效（EV 0/4/8
            # 输出完全一样），真正能锁住曝光的是把直方图曝光的上下限设成同一值。
            pps.set_editor_property("override_auto_exposure_method", True)
            pps.set_editor_property("auto_exposure_method",
                                    unreal.AutoExposureMethod.AEM_HISTOGRAM)
            pps.set_editor_property("override_auto_exposure_min_brightness", True)
            pps.set_editor_property("auto_exposure_min_brightness", lock)
            pps.set_editor_property("override_auto_exposure_max_brightness", True)
            pps.set_editor_property("auto_exposure_max_brightness", lock)
            pps.set_editor_property("override_auto_exposure_bias", True)
            pps.set_editor_property("auto_exposure_bias", ev)
            cap.set_editor_property("post_process_settings", pps)
            log("post: exposure=manual EV=%.2f lock=%.2f" % (ev, lock))
            return True
        except Exception as exc:
            warn("后处理曝光设置失败: %s" % str(exc)[:140])
            return False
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
        try:
            self._purge_world_particles("cleanup")
        except Exception:
            pass

    def purge_stale(self):
        """只按工具舞台标记清理，不能用关卡里的 Z 坐标判断所有权。"""
        try:
            actors = unreal.EditorLevelLibrary.get_all_level_actors()
        except Exception as exc:
            warn("purge: get_all_level_actors failed: %s" % str(exc)[:100])
            return 0
        removed = 0
        for a in actors:
            try:
                label = a.get_actor_label()
            except Exception:
                label = ""
            if not str(label).startswith(STAGE_PREFIX + "_"):
                continue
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
                log("purge 残留: %s" % (label or "?"))
        if removed:
            warn("已清理 %d 个上次残留的舞台对象" % removed)
        try:
            self._purge_world_particles("purge")
        except Exception:
            pass
        return removed

    # ---------- 逐帧 ----------
    def sample_time(self):
        fps = num(self.cmd, "fps", 60.0)
        t = self.frame_i / fps + num(self.cmd, "start_sec", 0.0)
        return min(t, max(0.0, self.duration - 1e-4))

    def _iter_particle_comps(self):
        """通知触发的粒子组件：附着在角色身上的（子组件）+ 不附着时挂在
        WorldSettings 下的发射器组件（PlayParticleEffect attached=False 走这里）"""
        comps = []
        try:
            if self.mesh_comp is not None:
                for c in self.mesh_comp.get_children_components(True):
                    if isinstance(c, unreal.ParticleSystemComponent):
                        comps.append(c)
        except Exception:
            pass
        try:
            comps.extend(self._new_world_particles())
        except Exception:
            pass
        return comps

    def _world_particles(self):
        world = self.world or unreal.EditorLevelLibrary.get_editor_world()
        for ws in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.WorldSettings):
            for component in ws.get_components_by_class(unreal.ParticleSystemComponent):
                yield ws, component

    def _new_world_particles(self):
        if self._original_particles is not None:
            for _, component in self._world_particles():
                if component.get_path_name() not in self._original_particles:
                    yield component

    def _sync_particle_time(self):
        """粒子按编辑器墙钟 dt 推进，而动画时间是每帧人工步进的 1/fps。
        不校准的话，出片时粒子会按真实时间跑完（60fps 下几帧就消失），
        与预览不一致。按实测每帧墙钟耗时给粒子组件设 custom_time_dilation，
        让粒子年龄与成片时间轴对齐。

        注意：在本工程引擎里改这个属性会让 PSC 反激活（PostEditChange），
        必须紧接着 activate(True) 重新激活；改过的组件不要再改第二次，
        否则每帧都会重启粒子。"""
        fps = num(self.cmd, "fps", 60.0)
        if fps <= 0:
            return
        now = time.time()
        prev = self._fx_wall_prev
        self._fx_wall_prev = now
        target = 1.0 / fps
        if prev > 0:
            dt = now - prev
            if 0.0005 < dt < 10.0:
                self._fx_wall_ema = (dt if self._fx_wall_ema is None
                                     else self._fx_wall_ema * 0.6 + dt * 0.4)
        est = self._fx_wall_ema if self._fx_wall_ema else max(target, 0.1)
        cand = max(0.02, min(target / est, 2.0))
        comps = self._iter_particle_comps()
        if not comps:
            return
        # 第一次真的看到粒子组件时把倍率定死（之后墙钟抖动也不改，
        # 改属性会重启粒子）；此前每帧用最新 EMA 更新候选值
        ctd = self._fx_ctd if self._fx_ctd is not None else cand
        if abs(ctd - 1.0) < 0.02:
            return  # 帧耗时本来就接近 1/fps，无需补偿
        for c in comps:
            try:
                cur = float(c.get_editor_property("custom_time_dilation"))
            except Exception:
                continue
            if abs(cur - ctd) < 0.005:
                continue  # 已校准过，绝不能再改（会重启效果）
            if self._fx_ctd is None:
                self._fx_ctd = ctd
            try:
                c.set_editor_property("custom_time_dilation", ctd)
                c.activate(True)  # 属性编辑后 PSC 会被反激活，重新激活才出粒子
            except Exception as exc:
                if not self._fx_ctd_warned:
                    self._fx_ctd_warned = True
                    warn("particle time sync failed: %s" % str(exc)[:120])

    def _purge_world_particles(self, reason=""):
        """保留渲染前已有的世界粒子。"""
        removed = 0
        if self._original_particles is None:
            return 0
        try:
            for ws, c in list(self._world_particles()):
                if c.get_path_name() in self._original_particles:
                    continue
                try:
                    c.destroy_component(ws)
                    removed += 1
                except Exception:
                    pass
        except Exception:
            pass
        if removed:
            log("purged %d world particle comp(s) %s" % (removed, reason))
        return removed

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
                try:
                    self._original_particles = {c.get_path_name() for _, c in self._world_particles()}
                except Exception:
                    warn("Cannot identify world particles; leaving them untouched")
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
            self.mesh_comp.set_position(t, True)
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
                        inst.set_position(t, True)
                        pos = self.mesh_comp.get_position()
                except Exception:
                    pass
            if self.frame_i in (0, 1, self.frame_count // 2, self.frame_count - 1):
                log("frame %d set_position %.4f readback %.4f" % (self.frame_i, t, pos or 0.0))
            # 只在前两帧校验：时间轴写不进去说明根本没在求值，早失败胜过错出整段静图
            if self.frame_i == 1 and pos is not None and abs(pos - t) > 0.01:
                raise RuntimeError("set_position 未生效 (want %.4f got %.4f)" % (t, pos))
            # 通知层粒子此刻刚被触发：立即把粒子时间倍率校准到动画时间步长
            self._sync_particle_time()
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
                unreal._asbx_tick_handle = None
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
    check_render_api()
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
