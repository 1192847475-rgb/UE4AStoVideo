# -*- coding: utf-8 -*-
"""从 GIF 文件里读出每帧的停留时间。

Tk 的 PhotoImage 能把 GIF 拆成帧，但拿不到帧间隔；不读就只能用一个固定值，
动画会偏快或偏慢。这里按 GIF 规范手工走一遍块结构，纯标准库、毫秒级开销。
"""
import os

DELAY_MIN = 20      # 太小的值会让 Tk 疯狂重绘，夹一下
DELAY_MAX = 500


def _skip_sub_blocks(data, pos):
    while pos < len(data):
        size = data[pos]
        pos += 1
        if size == 0:
            break
        pos += size
    return pos


def gif_delays(path, default=70):
    """返回每帧毫秒数列表；解析失败返回 []，调用方退回 default。"""
    try:
        data = open(path, "rb").read()
    except Exception:
        return []
    if data[:6] not in (b"GIF87a", b"GIF89a"):
        return []

    pos = 6
    lsd = data[pos:pos + 7]
    if len(lsd) < 7:
        return []
    packed = lsd[4]
    pos += 7
    if packed & 0x80:                                   # 全局调色板
        pos += 3 * (2 ** ((packed & 0x07) + 1))

    delays = []
    pending = None
    while pos < len(data):
        block = data[pos]
        if block == 0x3B:                               # trailer
            break
        if block == 0x21:                               # extension
            label = data[pos + 1]
            pos += 2
            while pos < len(data):
                size = data[pos]
                if size == 0:
                    pos += 1
                    break
                if label == 0xF9 and size >= 4 and pending is None:
                    # GCE: block size / packed / delay(2) / transparent index
                    pending = int.from_bytes(data[pos + 2:pos + 4], "little")
                pos += 1 + size
        elif block == 0x2C:                             # image descriptor
            frame_packed = data[pos + 9] if pos + 9 < len(data) else 0
            pos += 10
            if frame_packed & 0x80:                     # 局部调色板
                pos += 3 * (2 ** ((frame_packed & 0x07) + 1))
            pos += 1                                    # LZW 最小码长
            pos = _skip_sub_blocks(data, pos)
            ms = (pending or 0) * 10 or default
            delays.append(max(DELAY_MIN, min(DELAY_MAX, ms)))
            pending = None
        else:                                           # 不认识的块，别死循环
            pos += 1
    return delays


def gif_frames_hint(path):
    """(宽, 高, 帧数) —— 给界面决定要不要缩放用。"""
    try:
        data = open(path, "rb").read()
    except Exception:
        return (0, 0, 0)
    if data[:6] not in (b"GIF87a", b"GIF89a"):
        return (0, 0, 0)
    return (int.from_bytes(data[6:8], "little"),
            int.from_bytes(data[8:10], "little"),
            max(1, data.count(b"\x21\xf9\x04")))


if __name__ == "__main__":
    import sys
    p = sys.argv[1] if len(sys.argv) > 1 else ""
    if not p or not os.path.isfile(p):
        print("用法: python gifmeta.py <file.gif>")
    else:
        print(gif_frames_hint(p), gif_delays(p)[:20])
