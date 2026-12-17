# -*- coding: utf-8 -*-
"""成片排布：重复次数 + 每段动画末尾用黑屏补到 0.5 秒刻度。

规则（与界面「重复」列、帧率 24 / 30 / 60 对齐）：
    · 每段动画实际时长 D，渲染器按 round(D * fps) 帧拍出来；
    · 成片里每段的时长向上补到最近的 0.5 秒刻度（整数或 x.5）：
        2.33s -> 2.5s、2.8s -> 3.0s、2.5s -> 2.5s、2.0s -> 2.0s
    · 差出来的时间用纯黑帧补在每段动画之后（也就是间隔黑屏）；
    · 54/60 等偶数帧率下 0.5s 都是整数帧（24fps=12 帧、30fps=15 帧、60fps=30 帧），
      所以每段帧数、黑屏帧数、总帧数全部精确对齐，不会出现拖尾半帧；
    · 重复 N 次 = 上述「动画 + 黑屏」这一段依次排 N 遍，成片总时长 = N * 每段时长。

只依赖标准库（zlib 生成黑屏 PNG），打包成 exe 也能直接运行。
"""
import math
import os
import shutil
import struct
import zlib

DEFAULT_REPEAT = 1
MIN_REPEAT = 1
MAX_REPEAT = 5
DEFAULT_FPS = 30.0
HALF_SEC_EPS = 0.002        # 浮点时长容差：2.4999 视为 2.5，不再多补 0.5s


def repeat_of(task):
    """任务里的重复次数，缺省 / 非法值都按 1，并夹在 1~5。"""
    try:
        n = int((task or {}).get("repeat", DEFAULT_REPEAT))
    except (TypeError, ValueError):
        n = DEFAULT_REPEAT
    return max(MIN_REPEAT, min(MAX_REPEAT, n))


def padded_duration(duration, eps=HALF_SEC_EPS):
    """把时长向上补到最近的 0.5 秒刻度（整数或 x.5）。"""
    d = float(duration or 0.0)
    if d <= 0:
        return 0.0
    twice = d * 2.0
    nearest = round(twice)
    if abs(twice - nearest) <= eps * 2.0:
        return nearest / 2.0
    return math.ceil(twice) / 2.0


def clip_plan(duration, fps, repeat=1):
    """算出一段动画补黑屏后的帧数 / 重复次数 / 成片总时长。

    返回的字典：
        anim_frames  单段动画帧数（渲染器实际拍出来的帧数）
        pad_frames   单段末尾黑屏帧数
        seg_frames   单段总帧数 = anim_frames + pad_frames，对应 0.5s 刻度
        seg_sec      单段时长（秒）
        repeat       重复次数 1~5
        total_frames 成片总帧数
        total_sec    成片总时长（秒）
    """
    fps = float(fps or DEFAULT_FPS)
    if fps <= 0:
        fps = DEFAULT_FPS
    try:
        rep = int(repeat or DEFAULT_REPEAT)
    except (TypeError, ValueError):
        rep = DEFAULT_REPEAT
    rep = max(MIN_REPEAT, min(MAX_REPEAT, rep))

    d = float(duration or 0.0)
    if d <= 0:
        d = 1.0 / fps
    target = padded_duration(d)
    if target <= 0:
        target = 0.5
    anim_frames = max(1, int(round(d * fps)))
    seg_frames = max(1, int(round(target * fps)))
    if anim_frames > seg_frames:
        anim_frames = seg_frames
    pad_frames = seg_frames - anim_frames
    total_frames = seg_frames * rep
    return {
        "duration": round(d, 6),
        "padded_sec": target,
        "fps": fps,
        "repeat": rep,
        "anim_frames": anim_frames,
        "pad_frames": pad_frames,
        "seg_frames": seg_frames,
        "seg_sec": round(seg_frames / fps, 6),
        "total_frames": total_frames,
        "total_sec": round(total_frames / fps, 6),
    }


def list_frames(frames_dir):
    """按文件名顺序列出帧目录里的 frame_*.png（渲染器按 frame_%06d 编号）。"""
    try:
        names = [n for n in os.listdir(frames_dir)
                 if n.lower().startswith("frame_") and n.lower().endswith(".png")]
    except OSError:
        return []
    names.sort()
    return [os.path.join(frames_dir, n) for n in names]


def png_size(path):
    """从 PNG 头里读宽高（IHDR 固定在偏移 16..24）。"""
    with open(path, "rb") as fh:
        head = fh.read(24)
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("不是有效 PNG: %s" % path)
    w, h = struct.unpack(">II", head[16:24])
    if w <= 0 or h <= 0:
        raise ValueError("PNG 尺寸异常: %s (%dx%d)" % (path, w, h))
    return int(w), int(h)


def _png_chunk(tag, data):
    return (struct.pack(">I", len(data)) + tag + data +
            struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def write_black_png(path, width, height):
    """生成一张纯黑 RGB PNG（只用标准库，避免依赖 PIL）。"""
    width, height = int(width), int(height)
    row = b"\x00" + b"\x00\x00\x00" * width
    raw = row * height
    data = (b"\x89PNG\r\n\x1a\n" +
            _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) +
            _png_chunk(b"IDAT", zlib.compress(raw, 6)) +
            _png_chunk(b"IEND", b""))
    with open(path, "wb") as fh:
        fh.write(data)


def _link_or_copy(src, dst):
    try:
        if os.path.exists(dst):
            os.remove(dst)
        os.link(src, dst)
    except Exception:
        shutil.copyfile(src, dst)


def assemble_frames(src_frames, out_dir, plan):
    """把单段动画帧按 plan 排成「动画 + 黑屏」重复 N 段，依次编号 frame_%06d.png。

    重复段与原动画帧共用同一批文件（硬链接优先，失败退回复制），不重复占用磁盘。
    返回成片总帧数。
    """
    files = list(src_frames or [])
    if not files:
        raise ValueError("没有可用的动画帧")
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    width, height = png_size(files[0])
    black = os.path.join(out_dir, "_black.png")
    write_black_png(black, width, height)

    anim_n = int(plan.get("anim_frames") or 0)
    pad_n = int(plan.get("pad_frames") or 0)
    rep = int(plan.get("repeat") or 1)
    if anim_n <= 0:
        anim_n = len(files)
    idx = 0
    for _k in range(rep):
        for j in range(anim_n):
            src = files[j] if j < len(files) else black
            _link_or_copy(src, os.path.join(out_dir, "frame_%06d.png" % idx))
            idx += 1
        for _j in range(pad_n):
            _link_or_copy(black, os.path.join(out_dir, "frame_%06d.png" % idx))
            idx += 1
    return idx


def expand_sfx_plan(plan, layout):
    """把单段动画的通知音效清单扩成重复后的成片清单。

    layout 是 clip_plan() 的返回值。每段逻辑相同：声音通知跟着动画一起重复，
    时间整体后移 k * seg_sec；段与段之间黑屏时段自然留空（无声音）。
    """
    if not plan:
        return plan
    rep = int(layout.get("repeat") or 1)
    seg = float(layout.get("seg_sec") or 0.0)
    start = float(plan.get("start_sec") or 0.0)
    anim_end = start + float(plan.get("duration_sec") or 0.0)
    base_sounds = []
    for s in plan.get("sounds") or []:
        if not isinstance(s, dict):
            continue
        try:
            t = float(s.get("time"))
        except (TypeError, ValueError):
            continue
        if t < start - 0.0005 or t >= anim_end + 0.0005:
            continue
        base_sounds.append((t, s))
    out = dict(plan)
    out["sounds"] = [dict(s, time=round(t + k * seg, 6))
                     for k in range(rep) for t, s in base_sounds]
    out["fps"] = layout.get("fps")
    out["frames"] = layout.get("total_frames")
    out["video_sec"] = layout.get("total_sec")
    out["seg_sec"] = round(seg, 4)
    out["repeat"] = rep
    return out
