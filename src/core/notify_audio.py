# -*- coding: utf-8 -*-
"""通知层音效：把 AS / AM 里的声音通知混成视频音轨。

流程：
    1. 渲染器（render_jobs.py）在提取帧时把声音通知清单写到帧目录
       notify_sfx.json（触发时间 + Wwise 事件名）
    2. 本模块解析 Wwise 工程（Events / Actor-Mixer Hierarchy 的 .wwu XML），
       把事件解析到它引用的原始 WAV 文件（Originals 目录）
    3. 用 ffmpeg 按触发时间把音频叠到与视频等长的音轨 notify_mix.wav

只依赖标准库 + ffmpeg。Wwise 工程路径走配置（audio.wwise_project_dir），
没配或路径不存在时直接跳过音效，不影响出片。
"""
import json
import os
import subprocess
import xml.etree.ElementTree as ET
import zlib

PLAN_NAME = "notify_sfx.json"
MIX_NAME = "notify_mix.wav"
MIX_RATE = 48000
BATCH_SIZE = 48

try:
    import procutil  # 同目录 core 模块，隐藏子进程黑窗
except Exception:  # pragma: no cover
    procutil = None


def _run(cmd, timeout=300):
    if procutil is not None:
        return procutil.run(cmd, capture_output=True, timeout=timeout)
    flags = 0x08000000 if os.name == "nt" else 0
    return subprocess.run(cmd, capture_output=True, timeout=timeout,
                          creationflags=flags)


def _norm_guid(s):
    if not s:
        return ""
    return str(s).strip().strip("{}").upper()


def _iter_wwu(root_dir):
    if not os.path.isdir(root_dir):
        return
    for base, _dirs, files in os.walk(root_dir):
        for name in files:
            if name.lower().endswith(".wwu"):
                yield os.path.join(base, name)


def _is_play_action(act):
    """Wwise XML 里 Play 是 ActionType 默认值（通常整个属性被省略）；
    Stop/Pause/SetSwitch 等会显式写 ActionType 数值。只保留 Play。"""
    prop = act.find("./PropertyList/Property[@Name='ActionType']")
    if prop is None:
        return True
    val = (prop.get("Value") or "").strip()
    if not val:
        txt = prop.findtext("./ValueList/Value")
        val = (txt or "").strip()
    return val in ("", "1")


def _volume_offset(el):
    """读取节点自身声明的 VolumeOffset（dB），没有返回 0"""
    try:
        pl = el.find("PropertyList")
        if pl is None:
            return 0.0
        for prop in pl.findall("Property"):
            if prop.get("Name") == "VolumeOffset":
                v = prop.find("./ValueList/Value")
                if v is not None and v.text:
                    return float(v.text)
    except Exception:
        pass
    return 0.0


class WwiseProject(object):
    """只读解析 Wwise 工程，事件名 -> 原始 WAV 候选列表"""

    def __init__(self, project_dir, originals_dir="", language="SFX"):
        self.project_dir = project_dir
        self.originals_dir = originals_dir or os.path.join(project_dir, "Originals")
        self.language = (language or "SFX").strip()
        self.events = None        # 事件名 -> [(target_guid, target_name)]（仅 Play 动作）
        self.event_names = set()  # 所有事件名（含只有 Stop 等动作的）
        self._resolved = {}

    # ---------- 事件表 ----------
    def _load_events(self):
        play = {}
        names = set()
        ev_dir = os.path.join(self.project_dir, "Events")
        for path in _iter_wwu(ev_dir):
            try:
                root = ET.parse(path).getroot()
            except Exception:
                continue
            for ev in root.iter("Event"):
                nm = ev.get("Name")
                if not nm:
                    continue
                names.add(nm)
                for act in ev.iter("Action"):
                    if not _is_play_action(act):
                        continue
                    for ref in act.findall(".//Reference[@Name='Target']/ObjectRef"):
                        gid = _norm_guid(ref.get("ID"))
                        if gid:
                            play.setdefault(nm, []).append((gid, ref.get("Name") or ""))
        self.events = play
        self.event_names = names

    # ---------- 目标节点定位 ----------
    def _find_nodes(self, guids):
        """在一次目录遍历里把所有目标 GUID 的节点找出来（只解析命中的 wwu）"""
        need = set(g for g in guids if g)
        found = {}
        if not need:
            return found
        for sub in ("Actor-Mixer Hierarchy", "Interactive Music Hierarchy"):
            base = os.path.join(self.project_dir, sub)
            if not os.path.isdir(base):
                continue
            for path in _iter_wwu(base):
                if not need:
                    break
                try:
                    with open(path, "rb") as fh:
                        data = fh.read()
                except Exception:
                    continue
                hit = [g for g in need if ("{%s}" % g).encode("ascii") in data]
                if not hit:
                    continue
                try:
                    root = ET.fromstring(data)
                except Exception:
                    continue
                for el in root.iter():
                    gid = _norm_guid(el.get("ID"))
                    if gid in hit and gid not in found:
                        found[gid] = el
                        need.discard(gid)
        return found

    # ---------- 音频源解析 ----------
    def _resolve_audio_path(self, lang, rel):
        rel = (rel or "").replace("\\", os.sep).replace("/", os.sep).lstrip("\\/")
        lang = (lang or "").strip()
        if not rel:
            return None
        cands = []
        if lang in ("SFX", ""):
            cands.append(os.path.join(self.originals_dir, "SFX", rel))
            cands.append(os.path.join(self.originals_dir, rel))
        else:
            # 语音类文件放在 Originals/Voices/<语言>/ 下
            cands.append(os.path.join(self.originals_dir, "Voices", lang, rel))
            cands.append(os.path.join(self.originals_dir, lang, rel))
            cands.append(os.path.join(self.originals_dir, rel))
            cands.append(os.path.join(self.originals_dir, "SFX", rel))
        for c in cands:
            if os.path.isfile(c):
                return c
        return None

    def _pick_language_source(self, sources):
        """一个 Sound 下可能挂着多语言的 AudioFileSource，优先取配置语言"""
        if not sources:
            return None
        def rank(el):
            lang = (el.findtext("Language") or "").strip()
            if lang == self.language:
                return 0
            if lang == "SFX":
                return 1
            if lang == "Chinese(PRC)":
                return 2
            return 3
        return sorted(sources, key=rank)[0]

    def _make_sound(self, src_el, vol_acc):
        lang = (src_el.findtext("Language") or "").strip()
        rel = (src_el.findtext("AudioFile") or "").strip()
        if not rel:
            return None
        vol = vol_acc + _volume_offset(src_el)
        return {
            "name": src_el.get("Name") or "",
            "rel": rel,
            "lang": lang,
            "volume_db": round(vol, 2),
            "path": self._resolve_audio_path(lang, rel),
        }

    def _sounds_under(self, el):
        out = []
        self._walk(el, out, 0.0)
        return out

    def _walk(self, el, out, vol_acc):
        tag = el.tag
        if tag == "AudioFileSource":
            s = self._make_sound(el, vol_acc)
            if s:
                out.append(s)
            return
        vol = vol_acc + _volume_offset(el)
        children = el.find("ChildrenList")
        if children is None:
            return
        if tag == "Sound":
            # 一个 Sound 节点 = 一个可选变体；多语言源里挑一个
            srcs = [c for c in children if c.tag == "AudioFileSource"]
            pick = self._pick_language_source(srcs)
            if pick is not None:
                s = self._make_sound(pick, vol)
                if s:
                    out.append(s)
            return
        for c in children:
            self._walk(c, out, vol)

    # ---------- 对外：批量解析事件 ----------
    def resolve_events(self, names):
        """返回 {event_name: {"status": ok|non_play|no_audio|not_found,
                              "sounds": [{path,name,lang,rel,volume_db}]}}"""
        names = [n for n in dict.fromkeys(names) if n]
        result = {}
        todo = []
        for n in names:
            if n in self._resolved:
                result[n] = self._resolved[n]
                continue
            if self.events is None:
                self._load_events()
            entries = self.events.get(n) or []
            if entries:
                result[n] = {"status": "pending", "targets": entries, "sounds": []}
                todo.append(n)
            elif n in self.event_names:
                result[n] = {"status": "non_play", "sounds": []}
            else:
                result[n] = {"status": "not_found", "sounds": []}
        if todo:
            guids = set()
            for n in todo:
                for gid, _nm in result[n]["targets"]:
                    guids.add(gid)
            nodes = self._find_nodes(guids)
            for n in todo:
                rec = result[n]
                sounds = []
                seen = set()
                for gid, _nm in rec["targets"]:
                    el = nodes.get(gid)
                    if el is None:
                        continue
                    for s in self._sounds_under(el):
                        key = (s.get("path"), s.get("rel"), s.get("name"))
                        if key in seen:
                            continue
                        seen.add(key)
                        sounds.append(s)
                if sounds:
                    rec = {"status": "ok", "sounds": sounds}
                else:
                    rec = {"status": "no_audio", "sounds": []}
                result[n] = rec
        for n in names:
            rec = result.get(n)
            if rec and rec.get("status") != "pending":
                rec.pop("targets", None)
                self._resolved[n] = rec
        return result


# ---------- 配置与计划 ----------
def audio_config(cfg_raw):
    a = (cfg_raw or {}).get("audio") or {}
    return {
        "enabled": a.get("enabled", True) is not False,
        "wwise_project_dir": (a.get("wwise_project_dir") or "").strip(),
        "originals_dir": (a.get("originals_dir") or "").strip(),
        "language": (a.get("language") or "SFX").strip(),
        "prefer": (a.get("prefer") or "play_event").strip().lower(),
        "gain_db": float(a.get("gain_db") or 0.0),
    }


def load_plan(frames_dir):
    path = os.path.join(frames_dir, PLAN_NAME)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def _event_name_of(rec, prefer):
    ev = (rec.get("event") or "").strip()
    ev3 = (rec.get("event3p") or "").strip()
    if prefer == "play_event_3p":
        return ev3 or ev
    return ev or ev3


def _ff_exec(ffmpeg):
    if not ffmpeg:
        return False
    if os.path.isfile(ffmpeg):
        return True
    return os.path.sep not in ffmpeg and "/" not in ffmpeg  # 交给 PATH 查找


def _run_mix(items, out_wav, video_sec, ffmpeg, final):
    """把一批 {file, offset_ms, volume_db} 叠成完整长度音轨"""
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostdin"]
    for it in items:
        cmd += ["-i", it["file"].replace("\\", "/")]
    parts = []
    for i, it in enumerate(items):
        chain = ("[%d:a]aresample=%d,aformat=sample_fmts=fltp:sample_rates=%d:channel_layouts=stereo,"
                 % (i, MIX_RATE, MIX_RATE))
        vol = float(it.get("volume_db") or 0.0)
        if abs(vol) > 0.01:
            chain += "volume=%.2fdB," % vol
        chain += "adelay=%d:all=1[a%d]" % (max(0, int(it.get("offset_ms") or 0)), i)
        parts.append(chain)
    mix_in = "".join("[a%d]" % i for i in range(len(items)))
    tail = ("amix=inputs=%d:duration=longest:normalize=0,apad=whole_dur=%.3f,"
            "atrim=0:%.3f,asetpts=N/SR/TB" % (len(items), video_sec, video_sec))
    if final:
        tail += ",alimiter=limit=0.891:attack=5:release=80"
    parts.append(mix_in + tail + "[out]")
    out_path = out_wav.replace("\\", "/")
    cmd += ["-filter_complex", ";".join(parts), "-map", "[out]",
            "-c:a", "pcm_f32le" if not final else "pcm_s16le",
            "-ar", str(MIX_RATE), "-ac", "2", out_path]
    try:
        r = _run(cmd, timeout=300)
    except Exception as exc:
        return False, str(exc)[:300]
    err = (r.stderr or b"").decode("utf-8", "replace").strip()
    if r.returncode != 0 or not os.path.isfile(out_wav) or os.path.getsize(out_wav) < 64:
        return False, (err or "ffmpeg 退出码 %s" % r.returncode)[-400:]
    return True, ""


def _mix_all(items, out_wav, video_sec, ffmpeg):
    tmp_files = []
    try:
        if len(items) <= BATCH_SIZE:
            return _run_mix(items, out_wav, video_sec, ffmpeg, final=True)
        batches = [items[i:i + BATCH_SIZE] for i in range(0, len(items), BATCH_SIZE)]
        merged = []
        for bi, batch in enumerate(batches):
            bp = "%s.b%02d.wav" % (out_wav, bi)
            tmp_files.append(bp)
            ok, err = _run_mix(batch, bp, video_sec, ffmpeg, final=False)
            if not ok:
                return False, "分批混音失败: %s" % err
            merged.append({"file": bp, "offset_ms": 0, "volume_db": 0.0})
        return _run_mix(merged, out_wav, video_sec, ffmpeg, final=True)
    finally:
        for p in tmp_files:
            try:
                if os.path.isfile(p):
                    os.remove(p)
            except Exception:
                pass


def build_audio_mix(frames_dir, cfg_raw, ffmpeg, plan=None):
    """为单个任务的成片构建音轨。

    返回 (wav_path or None, info)。info 至少含 events / played / missing / note。
    任何一步失败都不抛异常给出半截 wav（调用方直接出无声视频）。
    plan: 可选的通知清单（重复渲染时由 clip_layout.expand_sfx_plan 展开后传入）；
          为 None 时读 frames_dir/notify_sfx.json。
    """
    info = {"events": 0, "played": 0, "missing": [], "stop_events": 0,
            "voice_skipped": 0, "wav": None, "note": "", "files": []}
    cfg = audio_config(cfg_raw)
    if not cfg["enabled"]:
        info["note"] = "音效已关闭"
        return None, info
    if plan is None:
        plan = load_plan(frames_dir)
    if not plan:
        info["note"] = "无通知元数据"
        return None, info
    sounds = [s for s in (plan.get("sounds") or []) if isinstance(s, dict)]
    if not sounds:
        info["note"] = "无声音通知"
        return None, info

    start = float(plan.get("start_sec") or 0.0)
    video_sec = float(plan.get("video_sec") or 0.0)
    if video_sec <= 0:
        try:
            video_sec = float(plan.get("frames") or 0) / float(plan.get("fps") or 60.0)
        except Exception:
            video_sec = 0.0
    if video_sec <= 0:
        info["note"] = "成片时长为 0"
        return None, info

    window = []
    for s in sounds:
        try:
            t = float(s.get("time"))
        except (TypeError, ValueError):
            continue
        if t < start - 0.0005 or t >= start + video_sec - 1e-6:
            continue
        rec = dict(s)
        rec["_t"] = max(t, start)
        window.append(rec)
    window.sort(key=lambda r: r["_t"])
    info["events"] = len(window)
    if not window:
        info["note"] = "成片区间内无声音通知"
        return None, info

    if not cfg["wwise_project_dir"] or not os.path.isdir(cfg["wwise_project_dir"]):
        info["note"] = "未配置 Wwise 工程目录，跳过音效"
        return None, info
    if not _ff_exec(ffmpeg):
        info["note"] = "未找到 ffmpeg，跳过音效"
        return None, info

    proj = WwiseProject(cfg["wwise_project_dir"], cfg["originals_dir"], cfg["language"])
    names = []
    picked = []
    for rec in window:
        evname = _event_name_of(rec, cfg["prefer"])
        if not evname:
            if rec.get("action"):
                info["voice_skipped"] += 1
            else:
                info["missing"].append("(空事件名)")
            picked.append(None)
        else:
            picked.append(evname)
            names.append(evname)
    resolved = proj.resolve_events(names) if names else {}

    items = []
    seen_counter = {}
    for rec, evname in zip(window, picked):
        if not evname:
            continue
        res = resolved.get(evname) or {}
        status = res.get("status")
        if status == "non_play":
            info["stop_events"] += 1
            continue
        if status != "ok":
            info["missing"].append(evname)
            continue
        playable = [c for c in (res.get("sounds") or []) if c.get("path")]
        if not playable:
            info["missing"].append(evname)
            continue
        # 同一事件多次触发（随机容器）按序号稳定地换变体，保证每次渲染一致
        idx = seen_counter.get(evname, 0)
        seen_counter[evname] = idx + 1
        seed = "%s|%s|%d" % (plan.get("as_name") or "", evname, idx)
        cand = playable[zlib.crc32(seed.encode("utf-8")) % len(playable)]
        off_ms = int(round((rec["_t"] - start) * 1000))
        items.append({
            "file": cand["path"],
            "offset_ms": max(0, off_ms),
            "volume_db": float(cand.get("volume_db") or 0.0) + cfg["gain_db"],
            "event": evname,
        })
        info["files"].append("%s @%.3fs -> %s" % (evname, rec["_t"], os.path.basename(cand["path"])))

    if not items:
        info["note"] = "通知音效未命中可播放音频"
        return None, info

    out_wav = os.path.join(frames_dir, MIX_NAME)
    ok, err = _mix_all(items, out_wav, round(video_sec, 4), ffmpeg)
    if not ok:
        info["note"] = "混音失败: %s" % err
        try:
            if os.path.isfile(out_wav):
                os.remove(out_wav)
        except Exception:
            pass
        return None, info
    info["played"] = len(items)
    info["wav"] = out_wav
    return out_wav, info


def describe(info):
    """给流水线日志用的一行摘要"""
    if not info:
        return ""
    bits = []
    if info.get("events"):
        bits.append("声音通知 %d 条" % info["events"])
    if info.get("wav"):
        bits.append("混入音效 %d 条" % info.get("played", 0))
    elif info.get("note"):
        bits.append(info["note"])
    if info.get("voice_skipped"):
        bits.append("Voice 占位 %d 条(无事件名)" % info["voice_skipped"])
    if info.get("stop_events"):
        bits.append("忽略 Stop 类事件 %d 条" % info["stop_events"])
    missing = info.get("missing") or []
    if missing:
        uniq = list(dict.fromkeys(missing))
        show = ", ".join(uniq[:3]) + (" 等" if len(uniq) > 3 else "")
        bits.append("未找到 %d 条(%s)" % (len(missing), show))
    return "；".join(bits)
