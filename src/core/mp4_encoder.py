# -*- coding: utf-8 -*-
"""PNG 序列 -> MP4（H.264 / yuv420p），以及 ffprobe 校验

纯标准库，任意 Python 3.6+ 可运行。
"""
import json
import os

import procutil
import subprocess


def encode(frames_dir, out_mp4, ffmpeg, fps=60.0, crf=18, pattern="frame_%06d.png",
           audio=None, audio_bitrate="192k"):
    """返回 (ok, 错误信息, 实际命令)

    audio: 可选的 WAV 音轨路径（通知层音效混音）。文件不存在时退回无声视频，
    不让整段成片因为音轨缺失而失败。
    """
    out_dir = os.path.dirname(out_mp4)
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-framerate", "%g" % fps,
        "-i", os.path.join(frames_dir, pattern).replace("\\", "/"),
    ]
    use_audio = bool(audio) and os.path.isfile(audio) and os.path.getsize(audio) > 64
    if use_audio:
        cmd += ["-i", audio.replace("\\", "/")]
    cmd += [
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-crf", str(crf),
    ]
    if use_audio:
        cmd += ["-c:a", "aac", "-b:a", str(audio_bitrate), "-ar", "48000", "-ac", "2"]
    cmd += [
        "-movflags", "+faststart",
        out_mp4.replace("\\", "/"),
    ]
    r = procutil.run(cmd, capture_output=True)
    err = (r.stderr or b"").decode("utf-8", "replace")
    ok = os.path.isfile(out_mp4) and os.path.getsize(out_mp4) > 2048
    return ok, err[-800:], cmd


def probe(mp4, ffprobe):
    cmd = [
        ffprobe, "-v", "error",
        "-show_entries", "stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,nb_frames,channels",
        "-show_entries", "format=duration,size",
        "-of", "json", mp4.replace("\\", "/"),
    ]
    r = procutil.run(cmd, capture_output=True)
    try:
        d = json.loads((r.stdout or b"{}").decode("utf-8", "replace"))
        streams = d.get("streams") or []
        st = next((s for s in streams if s.get("codec_type") == "video"), {}) or {}
        au = next((s for s in streams if s.get("codec_type") == "audio"), None)
        fm = d.get("format") or {}
        return {
            "codec": st.get("codec_name"),
            "width": st.get("width"),
            "height": st.get("height"),
            "pix_fmt": st.get("pix_fmt"),
            "fps": st.get("r_frame_rate"),
            "frames": st.get("nb_frames"),
            "duration": float(fm.get("duration") or 0.0),
            "size": int(fm.get("size") or 0),
            "has_audio": bool(au),
            "audio_codec": (au or {}).get("codec_name"),
            "audio_channels": (au or {}).get("channels"),
        }
    except Exception:
        return {}


def unique_path(path):
    """不覆盖已有文件：同名时加 _2 / _3 后缀

    保留函数但默认不再使用：工具统一走"同名覆盖 + 界面弹窗确认"的语义。
    """
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 2
    while os.path.exists("%s_%d%s" % (base, i, ext)):
        i += 1
    return "%s_%d%s" % (base, i, ext)
