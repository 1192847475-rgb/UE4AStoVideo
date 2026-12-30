# -*- coding: utf-8 -*-
"""CYEK-UTV 1.0 联动清单：写在成片同名的 .utv.json 里。

数据由 CYEK Studio 读取：分段帧数、重复次数、单遍通知事件（相对动画第一帧的秒数）
以及成片的 SHA-256。只保存一遍源动画的通知，重复段由 DAW 按 segment 秒数展开；
清单不含音频，Wwise 事件名只用于定位标记。
"""
import hashlib
import json
import math
import os
import tempfile
from fractions import Fraction


def make_manifest(target, info, layout, source, version):
    fps = int(layout["fps"])
    frames = int(layout["anim_frames"])
    pad = int(layout["pad_frames"])
    repeat = int(layout["repeat"])
    total = (frames + pad) * repeat
    if (fps != layout["fps"] or fps <= 0 or frames <= 0 or pad < 0 or
            not 1 <= repeat <= 5 or total != layout["total_frames"] or
            total != int(info["frames"]) or Fraction(info["fps"]) != fps):
        raise ValueError("视频帧率或总帧数与排布不符")
    name = os.path.basename(target)
    events = []
    if source is not None:
        if (source.get("version") != 1 or source.get("as_name") != os.path.splitext(name)[0]
                or source.get("fps") != fps or source.get("frames") != frames
                or not isinstance(source.get("sounds"), list)):
            raise ValueError("通知来源或帧数与当前动画不一致")
        start = float(source["start_sec"])
        if not math.isfinite(start):
            raise ValueError("无效的动画起点")
        for item in source["sounds"]:
            offset = round(float(item["time"]) - start, 6)
            if not math.isfinite(offset):
                raise ValueError("无效的通知时间")
            if not 0 <= offset < frames / fps:
                continue
            marker = {key: item[key] for key in ("event", "event3p", "action", "bank", "is_3d")
                      if item.get(key) is not None}
            if any(marker.get(k) for k in ("event", "event3p", "action")):
                marker["time_seconds"] = offset
                events.append(marker)
    digest = hashlib.sha256()
    with open(target, "rb") as media:
        for block in iter(lambda: media.read(1024 * 1024), b""):
            digest.update(block)
    return dict(protocol="CYEK-UTV", protocol_version="1.0", app_version=version,
                animation=os.path.splitext(name)[0], video=name, video_sha256=digest.hexdigest(),
                fps=fps, animation_frames=frames, padding_frames=pad, repeat=repeat,
                total_frames=total, events=events, notifications_available=source is not None)


def publish(target, info, layout, source, version):
    data = make_manifest(target, info, layout, source, version)
    dest = os.path.splitext(target)[0] + ".utv.json"
    if os.path.exists(dest):
        with open(dest, encoding="utf-8") as fh:
            old = json.load(fh)
        if not (isinstance(old, dict) and old.get("protocol") == "CYEK-UTV"
                and old.get("protocol_version") == "1.0" and old.get("video") == data["video"]):
            raise ValueError("已保留同名的其他清单")
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(dest)), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, allow_nan=False)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return dest
