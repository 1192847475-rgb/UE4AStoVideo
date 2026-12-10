# -*- coding: utf-8 -*-
"""从一张方形图（照片 / 插画）生成应用图标 assets/icon.ico

用法:
    python scripts/make_icon.py                       # 用 assets/icon_source.jpg
    python scripts/make_icon.py --src D:/pic.png      # 指定源图
    python scripts/make_icon.py --center 0.46,0.55 --size 0.44

为什么要自己裁：
  Windows 图标要方形，而插画/照片是横的。直接缩放会在两侧留白，
  缩到任务栏 32px 时人物只剩一条。所以按「脸部中心 + 占比」裁正方形，
  再降细节、提饱和 —— 小尺寸下靠色块（紫眼/银发/粉帽）辨识。

生成 16/24/32/48/64/128/256 七个尺寸打进一个 ico（Windows 会按 DPI 自选），
外加 assets/icon_preview.png 便于肉眼检查。
"""
import argparse
import os
import sys

try:
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps
except ImportError:
    sys.exit("需要 Pillow: python -m pip install pillow")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ASSETS = os.path.join(ROOT, "assets")
SIZES = (16, 24, 32, 48, 64, 128, 256)


def crop_square(img, center=(0.5, 0.5), size=0.5, zoom=1.0):
    """按比例裁正方形。

    center: 正方形中心在源图里的相对位置 (0~1)
    size:   正方形边长占「短边」的比例
    zoom:   再放大裁剪（>1 更聚焦，<1 更松）
    """
    w, h = img.size
    side = min(w, h) * size / max(0.05, zoom)
    side = min(side, w, h)
    cx, cy = w * center[0], h * center[1]
    left = max(0, min(w - side, cx - side / 2.0))
    top = max(0, min(h - side, cy - side / 2.0))
    return img.crop((int(round(left)), int(round(top)),
                     int(round(left + side)), int(round(top + side))))


def polish(img):
    """色彩处理：只提饱和与对比，锐化留到缩放阶段做（先缩再锐会二次损失）。"""
    img = ImageEnhance.Color(img).enhance(1.10)
    img = ImageEnhance.Contrast(img).enhance(1.08)
    return img


def render(sq, s, sharp=150):
    """两段式缩放：先缩到目标尺寸的 2 倍，在那里锐化，再缩到目标。

    直接「大图 -> 目标尺寸 + 锐化」会先丢掉高频再补锐，边缘发虚（就是之前
    32px 看着糊的原因）。在 2 倍尺寸上锐化，缩小时这些边缘会被保留下来。
    锐化半径随尺寸变：大图标用大半径，小图标用小半径，否则 16px 会起噪点。
    """
    mid = max(64, s * 2)
    f = sq.resize((mid, mid), Image.LANCZOS)
    f = f.filter(ImageFilter.UnsharpMask(radius=max(0.7, s / 46.0),
                                         percent=sharp, threshold=2))
    return f.resize((s, s), Image.LANCZOS)


def build(src, center, size, zoom, out_ico, out_png):
    raw = Image.open(src)
    raw = ImageOps.exif_transpose(raw)          # 手机照片可能带旋转信息
    raw = raw.convert("RGB")
    sq = polish(crop_square(raw, center, size, zoom))

    frames = [render(sq, s) for s in SIZES]

    os.makedirs(os.path.dirname(out_ico), exist_ok=True)
    frames[-1].save(out_ico, format="ICO", sizes=[(s, s) for s in SIZES])
    frames[-1].save(out_png, format="PNG")

    print("源图   : %s (%dx%d)" % (src, raw.size[0], raw.size[1]))
    print("裁切   : %dpx 方形，中心 %s" % (sq.size[0], tuple(round(c, 3) for c in center)))
    print("尺寸   : %s" % ", ".join(str(s) for s in SIZES))
    print("ico    : %s (%.1f KB)" % (out_ico, os.path.getsize(out_ico) / 1024.0))
    print("preview: %s" % out_png)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=os.path.join(ASSETS, "icon_source.jpg"))
    ap.add_argument("--center", default="0.470,0.500", help="方形中心，相对坐标 x,y")
    ap.add_argument("--size", type=float, default=0.96, help="边长占短边比例")
    ap.add_argument("--zoom", type=float, default=1.0)
    ap.add_argument("--out", default=os.path.join(ASSETS, "icon.ico"))
    a = ap.parse_args()

    if not os.path.isfile(a.src):
        sys.exit("找不到源图: %s" % a.src)
    cx, cy = (float(v) for v in a.center.split(","))
    build(a.src, (cx, cy), a.size, a.zoom,
          a.out, os.path.join(ASSETS, "icon_preview.png"))


if __name__ == "__main__":
    main()
