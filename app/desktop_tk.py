# -*- coding: utf-8 -*-
"""UE4toVideo · 桌面窗口（Tkinter + Pillow）

界面结构沿用网页版：任务列表 / 机位预设与参数 / 输出目录 / 日志。
窗口可任意拉伸，各区域按比例伸缩；参数旁有 ? 悬停说明。

  UE4toVideo.exe                  开窗口
  UE4toVideo.exe --run <脚本> ...  在打包环境里执行 .py（内部子进程用）
"""
import os
import re
import sys

FROZEN = bool(getattr(sys, "frozen", False))
ROOT = os.path.dirname(os.path.abspath(sys.executable)) if FROZEN \
    else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUNDLE = getattr(sys, "_MEIPASS", ROOT)


def _icon_file():
    """窗口图标的路径。

    优先级：exe 内打包的那份（PyInstaller 解包到 _MEIPASS）→ 程序旁边的
    assets/icon.ico（使用版手工放一份，方便换图标不用重新打包）。
    都没有就返回空串，窗口用系统默认图标，不报错。
    """
    for _b in (BUNDLE, ROOT):
        _p = os.path.join(_b, "assets", "icon.ico")
        if os.path.isfile(_p):
            return _p
    return ""

for _base in (BUNDLE, ROOT):
    for _sub in ("scripts", "src/core"):
        _p = os.path.join(_base, _sub)
        if _p not in sys.path:
            sys.path.insert(0, _p)


def run_script(rel, argv):
    # 打包成窗口程序后没有控制台，stdout/stderr 可能是 None，
    # 子进程里 print 会直接抛异常。这里兜一层。
    # 冻结环境里子脚本是运行时才加载的，编码统一成 UTF-8，
    # 否则 Windows 默认 GBK，run_pipeline 打 ✔/✗ 会直接抛 UnicodeEncodeError
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        try:
            os.makedirs(os.path.join(ROOT, "runtime"), exist_ok=True)
            sys.stderr = open(os.path.join(ROOT, "runtime", "child_error.log"),
                              "a", encoding="utf-8")
        except Exception:
            sys.stderr = open(os.devnull, "w", encoding="utf-8")

    rel = rel.replace("\\", "/")
    for base in (ROOT, BUNDLE):
        path = os.path.normpath(os.path.join(base, rel))
        if os.path.isfile(path):
            break
    else:
        sys.stderr.write("找不到脚本: %s\n" % rel)
        return 2
    sys.argv = [path] + list(argv)
    here = os.path.dirname(path)
    if here not in sys.path:
        sys.path.insert(0, here)
    import runpy
    try:
        runpy.run_path(path, run_name="__main__")
    except SystemExit as exc:
        code = exc.code
        if isinstance(code, int):
            return code
        if code is not None:
            # 脚本用 SystemExit("一句话") 退出时，消息默认会被吞掉、
            # 调用方只看到退出码 1：写进 stderr，父进程才拿得到原因
            try:
                sys.stderr.write(str(code).strip() + "\n")
                sys.stderr.flush()
            except Exception:
                pass
        return 0 if code is None else 1
    return 0


# ---------------------------------------------------------------- 界面

import glob
import hashlib
import json
import shutil
import subprocess
import threading
import time
import webbrowser
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import camera_demo
from camera_diagram import CameraDiagram, Shot
import clip_layout
import gifmeta
import detect_env
import selfclean
import gui_server
import update_check
import updater
from version import APP_NAME, APP_VERSION, RELEASE_NOTES, RELEASE_BANNERS, UPDATE_REPO

FONT = ("Microsoft YaHei UI", 9)
MONO = ("Consolas", 9)
MONO_BAD = ("Consolas", 9, "bold")
BG = "#eff3f8"
NAVY = "#132239"
INK = "#162b46"
TINT = "#e8f1ff"
CARD = "#ffffff"
LINE = "#dbe3ef"
MUTED = "#60728a"
ACCENT = "#205fe4"
ACCENT_HOVER = "#164cc1"
OK = "#12805c"
WARN = "#b45309"
# Mesh 缩略图只活在这个进程里：关掉工具就整个删掉，不占用户的盘
THUMB_ROOT = os.path.join(ROOT, "runtime", "thumb_cache")
# 按 Mesh 存而不是按 AS 存：同一个模型在不同动画里长得一样，没必要各渲一遍
THUMB_POOL = os.path.join(THUMB_ROOT, "mesh")
THUMB_W, THUMB_H = 480, 270


def mesh_short_name(path):
    return (path or "未指定").split(".")[-1].split("/")[-1]


def plain_notes(text, limit=600):
    """把 Release 说明（Markdown）转成弹窗里好读的纯文本：去掉 # / ** / ` 这些记号。"""
    lines = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line or line == "---":
            continue
        if line.startswith("#"):
            line = line.lstrip("#").strip()
        line = line.replace("**", "").replace("`", "")
        if line.startswith("- "):
            line = "· " + line[2:]
        lines.append(line)
    out = "\n".join(lines)
    if limit and len(out) > limit:
        out = out[:limit] + "…"
    return out


def clean_thumb_cache():
    """缩略图只服务当前这次选择：关掉工具就整个删掉，不占用户的盘。"""
    try:
        shutil.rmtree(THUMB_ROOT, ignore_errors=True)
    except Exception:
        pass


def enable_dpi_awareness():
    """告诉 Windows「这个程序的缩放我自己处理」。

    不做这一步，系统会把整个窗口按 150% 当位图放大，界面上的字就是糊的；
    必须在 tk.Tk() 之前调用，Tk 才会按真实 DPI 取字号（96 → 144 时 9pt 自动变大）。
    """
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        # 1 = PROCESS_SYSTEM_DPI_AWARE：单屏统一缩放，窗口在双屏之间拖动也不会错位
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return
    except Exception:
        pass
    try:
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


class ToolTip:
    """鼠标悬停弹出说明，替代网页里的 ? 提示。"""

    def __init__(self, widget, text, delay=350):
        self.widget = widget
        self.text = text
        self.delay = delay
        self.tip = None
        self.job = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _evt=None):
        self._cancel()
        self.job = self.widget.after(self.delay, self._show)

    def _cancel(self):
        if self.job:
            try:
                self.widget.after_cancel(self.job)
            except Exception:
                pass
            self.job = None

    def _show(self):
        if self.tip or not self.text:
            return
        try:
            x = self.widget.winfo_rootx() + 10
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        except Exception:
            return
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.configure(bg="#1f2328")
        tk.Label(tip, text=self.text, justify="left", bg="#1f2328", fg="#f3f4f6",
                 font=("Microsoft YaHei UI", 9), padx=10, pady=7).pack()
        tip.update_idletasks()
        # 不让提示框跑出屏幕
        sw = tip.winfo_screenwidth()
        th = tip.winfo_reqheight()
        tw = tip.winfo_reqwidth()
        if x + tw > sw - 8:
            x = sw - tw - 8
        if y + th > tip.winfo_screenheight() - 8:
            y = self.widget.winfo_rooty() - th - 4
        tip.wm_geometry("+%d+%d" % (x, y))
        self.tip = tip

    def _hide(self, _evt=None):
        self._cancel()
        if self.tip:
            try:
                self.tip.destroy()
            except Exception:
                pass
            self.tip = None


class GifBadge:
    """标题旁的小动画徽标：自己循环播放，点一下触发回调。

    Tk 只提供「按帧号取图」，帧间隔要自己算（gifmeta.gif_delays），
    否则统一用 70ms 播，动作快的素材会拖成慢动作。
    缩放只能用整数倍 subsample —— 徽标位就几十像素高，够用了。
    """

    def __init__(self, parent, path, bg, height_px=None, on_click=None, tip=""):
        self.path = path
        self.frames = []
        self.delays = []
        self.index = 0
        self.job = None
        self.on_click = on_click
        self.label = tk.Label(parent, bg=bg, bd=0, highlightthickness=0,
                              cursor="hand2", takefocus=0)
        self._load(path, height_px)
        if self.frames:
            self.label.configure(image=self.frames[0])
            if on_click:
                self.label.bind("<Button-1>", lambda _e: on_click())
            if tip:
                ToolTip(self.label, tip)

    def _load(self, path, height_px):
        if not path or not os.path.isfile(path):
            return
        try:
            _w, h, _n = gifmeta.gif_frames_hint(path)
        except Exception:
            h = 0
        k = 1
        if height_px and h:
            k = max(1, int(round(float(h) / float(height_px))))
        i = 0
        while i < 2000:
            try:
                img = tk.PhotoImage(file=path, format="gif -index %d" % i)
            except Exception:
                break
            if k > 1:
                try:
                    img = img.subsample(k, k)
                except Exception:
                    pass
            self.frames.append(img)
            i += 1
        delays = gifmeta.gif_delays(path) if self.frames else []
        if len(delays) != len(self.frames):
            delays = [70] * len(self.frames)
        self.delays = delays

    def start(self):
        if len(self.frames) > 1 and self.job is None:
            self._tick()

    def _tick(self):
        if len(self.frames) < 2:
            return
        self.index = (self.index + 1) % len(self.frames)
        try:
            self.label.configure(image=self.frames[self.index])
        except Exception:
            return
        self.job = self.label.after(self.delays[self.index], self._tick)

    def stop(self):
        if self.job is not None:
            try:
                self.label.after_cancel(self.job)
            except Exception:
                pass
            self.job = None

    def set_cursor(self, cursor):
        try:
            self.label.configure(cursor=cursor)
        except Exception:
            pass


def _asset_file(name):
    """素材查找：exe 内打包的那份优先，其次程序旁 assets/。"""
    for base in (BUNDLE, ROOT):
        path = os.path.join(base, "assets", name)
        if os.path.isfile(path):
            return path
    return ""


class App:
    def __init__(self, root):
        self.root = root
        clean_thumb_cache()          # 上次没关干净（崩溃/强杀）的缩略图，这里收掉
        self.tasks = []
        self.job = ""
        self.cfg_missing = []        # 首次使用还没填的必填路径（空 = 可以直接跑）
        self.last_log = 0
        self.render_started = 0.0
        self.done_notified = False   # 批量的"全部完成"提醒只响一次
        self.produced = set()        # 本次已提醒过的 mp4 名字：每出一个提醒一次
        self.alert_hold = 0.0        # 提醒期间暂不刷新进度文字，免得盖掉"已出片"
        self.last_alert_at = 0.0
        self.ready_count = 0
        self.blink_job = None
        self.badge = None            # 标题旁的更新小动画（没有素材时为 None）
        self._update_busy = False
        self._tour_badge = None      # 流程演示时右下角的翻书动画
        self._tour_card = None
        self.bad_log = []            # 标红行：(时间, 文本)，用于导出问题日志
        self.warn_log = []
        self._tour_job = None
        self._tour_items = []
        self._tour_i = -1
        self._tour_steps = []
        self.preset_id = ""
        # 用户手动指定的 Mesh：AS 名 -> mesh 路径，存在 %LOCALAPPDATA% 里
        try:
            self.mesh_overrides = gui_server.load_user_cfg().get("mesh_overrides") or {}
        except Exception:
            self.mesh_overrides = {}
        self.preset_widgets = {}
        self.presets = self._load_presets()
        # 中断：只有用户自己点「中断渲染」才算，进程异常退出不能当成中断
        self.interrupting = False
        self.interrupt_name = ""
        self.batch_finished = False

        # 界面缩放：96dpi 记 1.0，150% 缩放的屏记 1.5
        # 字号由 Tk 按 DPI 自动放大（点数→像素），像素单位的尺寸在这里手动乘
        try:
            self.S = max(1.0, min(2.2, float(root.winfo_fpixels("1i")) / 96.0))
        except Exception:
            self.S = 1.0

        root.title("%s   %s    |    动画批量渲染" % (APP_NAME, APP_VERSION))
        gw, gh = int(1280 * self.S), int(820 * self.S)
        gw = min(gw, int(root.winfo_screenwidth() * 0.92))
        gh = min(gh, int(root.winfo_screenheight() * 0.90))
        root.geometry("%dx%d" % (gw, gh))
        root.minsize(min(gw, int(980 * self.S)), min(gh, int(640 * self.S)))
        root.configure(bg=BG)
        self._init_style()
        self._build()
        try:
            root.after(1200, self._log_layout)
        except Exception:
            pass
        self._apply_preset(self.presets[0] if self.presets else None)
        self._load_config()
        self._render_tasks()
        self.root.after(600, self._poll)
        # 更新公告：让窗口先画出来再弹，否则弹窗位置会跑偏
        self.root.after(900, self.show_notes)
        # 双击启动时把自己顶到最前：Tk 的新窗口在某些机器上不会自动抢前台，
        # 用户看到的就是"双击了没反应"（其实窗口被别的程序压在下面）
        self.root.after(60, self._raise_on_start)

    def _raise_on_start(self):
        try:
            self.root.lift()
            self.root.focus_force()
            self.root.attributes("-topmost", True)
            self.root.after(800, self._drop_topmost)
        except Exception:
            pass

    # ------------------------------------------------------------ 样式
    def _init_style(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(".", font=FONT, background=CARD)
        style.configure("TFrame", background=CARD)
        style.configure("Bg.TFrame", background=BG)
        style.configure("TLabel", background=CARD, foreground="#1f2328")
        style.configure("Muted.TLabel", background=CARD, foreground=MUTED, font=("Microsoft YaHei UI", 9))
        # 提示行需要变红时切这个样式（ttk 的 style 优先级高于 widget 的 foreground 参数）
        style.configure("Warn.TLabel", background=CARD, foreground="#d14343",
                        font=("Microsoft YaHei UI", 9))
        style.configure("BgMuted.TLabel", background=BG, foreground=MUTED, font=("Microsoft YaHei UI", 9))
        style.configure("H1.TLabel", background=CARD, font=("Microsoft YaHei UI", 13, "bold"))
        style.configure("H2.TLabel", background=CARD, font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("H2.TLabel", font=(FONT[0], 11, "bold"), foreground=INK)
        style.configure("TButton", font=FONT, padding=(10, 5), relief="solid", borderwidth=1,
                        background="#f4f7fc", foreground=INK, bordercolor="#d9e4f3",
                        lightcolor="#f4f7fc", darkcolor="#f4f7fc", focuscolor=ACCENT)
        style.map("TButton", background=[("disabled", "#f4f6fa"), ("pressed", "#dae9ff"),
                                         ("active", TINT)], foreground=[("disabled", "#8292aa")],
                  bordercolor=[("active", ACCENT)])
        style.configure("Chip.TButton", padding=(6, 4))
        for name, normal, hover, fg in (("Primary", ACCENT, ACCENT_HOVER, CARD),
                                        ("Selected", TINT, "#d8e9ff", ACCENT),
                                        ("Read", "#3275ff", ACCENT, CARD)):
            key = name + ".TButton"
            style.configure(key, padding=(6, 4) if name == "Selected" else (16, 8),
                            font=(FONT[0], 9, "bold"), foreground=fg, background=normal,
                            lightcolor=normal, darkcolor=normal)
            style.map(key, background=[("disabled", "#90ade5"), ("active", hover), ("!disabled", normal)],
                      bordercolor=[("disabled", "#90ade5"), ("!disabled", ACCENT if name == "Selected" else normal)],
                      foreground=[("disabled", CARD), ("!disabled", fg)])
        style.configure("Treeview", bordercolor=LINE, lightcolor=LINE, darkcolor=LINE, font=FONT, rowheight=int(33 * self.S), background=CARD,
                        fieldbackground=CARD, borderwidth=0, relief="flat")
        style.map("Treeview", background=[("selected", "#dbe9ff")], foreground=[("selected", "#1246a5")])
        style.configure("Treeview.Heading", font=(FONT[0], 9, "bold"), foreground="#506680",
                        background="#f0f4fa", relief="flat", padding=(4, 6), borderwidth=0)
        for key in ("TEntry", "TCombobox"):
            style.configure(key, font=FONT, padding=4, fieldbackground="#f8fafd",
                            bordercolor=LINE, lightcolor="#f8fafd", darkcolor="#f8fafd", foreground=INK)
            style.map(key, bordercolor=[("focus", ACCENT)], fieldbackground=[("readonly", "#f8fafd")])
        style.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor="#d9e3f1",
                        lightcolor=ACCENT, darkcolor=ACCENT, borderwidth=0, thickness=int(5 * self.S))
        style.configure("Vertical.TScrollbar", background=LINE, troughcolor="#f6f8fc",
                        arrowcolor=MUTED, borderwidth=0, relief="flat", arrowsize=12)
        style.configure("TCheckbutton", background=CARD, font=FONT)
        style.configure("TLabelframe", background=CARD, borderwidth=1, relief="solid")
        style.configure("TLabelframe.Label", background=BG, foreground="#1f2328",
                        font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("TFloat.TFrame", background=CARD)

    def _card(self, parent, pad=12):
        outer = tk.Frame(parent, bg=LINE, bd=0)
        inner = tk.Frame(outer, bg=CARD, padx=pad, pady=pad if self.S > 1.1 else 9)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        return outer, inner

    # ------------------------------------------------------------ 布局
    def _build(self):
        root = self.root
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)
        gap = int(12 * self.S)
        pad = tk.Frame(root, bg=BG, padx=gap, pady=gap)
        pad.grid(row=1, column=0, sticky="nsew")
        pad.columnconfigure(0, weight=1)
        pad.rowconfigure(1, weight=3, minsize=int(174 * self.S))
        pad.rowconfigure(4, weight=1, minsize=int(106 * self.S))
        self.pad = pad

        head = tk.Frame(root, bg=NAVY, padx=gap + 5, pady=int(9 * self.S))
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(1, weight=1)
        title_box = tk.Frame(head, bg=NAVY)
        title_box.grid(row=0, column=0, sticky="w")
        # 从随包原图直接显示，画布视口聚焦人脸，不改写用户文件。
        size = int(42 * self.S)
        logo = tk.Canvas(title_box, width=size, height=size, bg=NAVY, highlightthickness=0)
        logo.pack(side="left", padx=(0, gap))
        try:
            from PIL import Image, ImageTk
            with Image.open(_asset_file("utv.jpeg")) as source:
                source.thumbnail((size*3, size*2), Image.Resampling.LANCZOS)
                self.brand_image = ImageTk.PhotoImage(source, master=root)
            logo.create_image(size*.5-self.brand_image.width()*.35,
                              size*.5-self.brand_image.height()*.34,
                              image=self.brand_image, anchor="nw")
        except (ImportError, OSError, tk.TclError, AttributeError):
            logo.create_text(size/2, size/2, text="UTV", fill="white", font=("Segoe UI", 10, "bold"))
        tk.Label(title_box, text=APP_NAME, bg=NAVY, fg=CARD,
                 font=("Segoe UI", 15, "bold")).pack(side="left")
        tk.Label(title_box, text="UTV   " + APP_VERSION, bg="#263e60", fg="#bfdbff",
                 padx=6, pady=2, font=("Segoe UI", 9, "bold")).pack(side="left", padx=8)
        # 在真实控件上演示导出流程
        q_all = tk.Label(title_box, text="操作演示", bg=NAVY, fg="#a8cdff", cursor="hand2",
                         font=("Microsoft YaHei UI", 9, "bold"))
        q_all.pack(side="left", padx=(int(7 * self.S), 0))
        ToolTip(q_all, "点一下看整个工具的流程演示\n（读取选中 AS / AM → 选机位 → 选输出目录 → 开始渲染）\n演示会在真实的按钮上逐个框出来，Esc 可随时停止")
        q_all.bind("<Button-1>", lambda _e: self.start_tour())
        # 标题右侧的伊蕾娜：点一下检查更新（有新版才弹下载询问）
        upd_box = tk.Frame(head, bg=NAVY)
        upd_box.grid(row=0, column=1, sticky="e",
                     padx=(int(14 * self.S), 0), pady=(0, int(2 * self.S)))
        self.badge = GifBadge(
            upd_box, _asset_file("update_elaina.gif"), NAVY,
            height_px=int(38 * self.S), on_click=self.check_update,
            tip="点一下检查更新\n当前版本 %s" % APP_VERSION)
        if self.badge.frames:
            self.badge.label.pack(side="left")
            self.badge.start()
        else:
            # 没放 GIF 也不能少入口：退化成普通文字按钮
            self.badge = None
            self.btn_update = ttk.Button(upd_box, text="检查更新", style="Chip.TButton",
                                         command=self.check_update)
            self.btn_update.pack(side="left")
        # 图右边的小字引导：箭头指着 GIF，点哪儿都能触发检查
        guide = tk.Frame(upd_box, bg=NAVY, cursor="hand2")
        guide.pack(side="left", padx=(int(6 * self.S), 0))
        g_text = tk.Label(guide, text="检查更新", bg=NAVY, fg="#c5d5ec", font=FONT, cursor="hand2")
        g_text.pack()
        for w in (guide, g_text):
            w.bind("<Button-1>", lambda _e: self.check_update())
        ToolTip(guide, "看看有没有新版本\n"
                       "有新版本会直接下载安装，装完自动重启成新版\n"
                       "进度会显示在这里：上面是百分比，下面是已下载 / 总大小")
        # 更新进度：百分比在上、字节在下（左=已下载，右=总大小），平时不占位
        self.upd_prog = tk.Frame(upd_box, bg=NAVY)
        self.lbl_upd_pct = tk.Label(self.upd_prog, text="", bg=NAVY, fg="#a8cdff",
                                    font=("Microsoft YaHei UI", 10, "bold"))
        self.lbl_upd_pct.pack(anchor="w")
        self.lbl_upd_bytes = tk.Label(self.upd_prog, text="", bg=NAVY, fg="#c5d5ec",
                                      font=("Microsoft YaHei UI", 8))
        self.lbl_upd_bytes.pack(anchor="w")
        self.btn_load = ttk.Button(head, text="读取选中 AS / AM", style="Read.TButton",
                                   command=self.load_selection)
        self.btn_load.grid(row=0, column=2, sticky="e", padx=(gap * 2, 0))
        ToolTip(self.btn_load,
                "让编辑器列出它当前选中的 Animation Sequence / Anim Montage\n"
                "· 两种动画都能直接批量出片，时长与帧数按资产本身读取\n"
                "· 优先使用回环发现，仅连接本机编辑器\n"
                "· 首次运行 Windows 可能弹一次防火墙授权：允许或拒绝都能用，\n"
                "  拒绝只是可能要多点一次\n"
                "· 失败时红字会写具体原因（编辑器没开 / 插件没开 / 路径层数不对）")

        # ---- 任务列表
        task_outer, task = self._card(pad)
        task_outer.grid(row=1, column=0, sticky="nsew")
        task.columnconfigure(0, weight=1)
        task.rowconfigure(1, weight=1)
        queue_header = tk.Frame(task, bg=CARD)
        queue_header.grid(row=0, column=0, sticky="ew", pady=(0, 9))
        ttk.Label(queue_header, text="渲染队列", style="H2.TLabel").pack(side="left")
        self.queue_count = tk.Label(queue_header, text="0", bg=TINT, fg=ACCENT,
                                    font=("Segoe UI", 9, "bold"), padx=7)
        self.queue_count.pack(side="left", padx=8)
        self.task_hint = ttk.Label(queue_header, text="Animation Sequence  /  Montage", style="Muted.TLabel")
        self.task_hint.pack(side="left")
        # 提示里的路径清单可能很长：按卡片宽度折行，否则会把整行撑宽、
        # 把右边的按钮挤出窗口（实测 1195 宽的窗口就会截断）
        task.bind("<Configure>", self._on_task_resize)
        # 自动识别：读运行中的编辑器进程 → 选一个 → 把引擎/工程/ffmpeg 路径写进配置
        self.btn_detect = ttk.Button(task, text="自动检测 UE", style="Chip.TButton",
                                     command=self.detect_ue)
        self.btn_detect.grid(row=0, column=1, sticky="e", pady=(0, 6))
        ToolTip(self.btn_detect,
                "从本机正在运行的 UE 编辑器里读出引擎与工程路径，自动填进配置\n"
                "· 只读查询进程的启动参数，不改任何 git 配置\n"
                "· 先打开带工程的编辑器（不是启动器），再点这里")
        cols = ("no", "name", "dur", "frames", "repeat", "mesh", "state")
        tree_box = tk.Frame(task, bg=CARD)
        tree_box.grid(row=1, column=0, columnspan=2, sticky="nsew")
        tree_box.columnconfigure(0, weight=1)
        tree_box.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(tree_box, columns=cols, show="headings", selectmode="browse", height=5)
        for key, title, width, anchor, stretch in (
                ("no", "#", 34, "center", False),
                ("name", "动画名称", 134, "w", True),
                ("dur", "时长", 68, "e", False),
                ("frames", "帧 @60", 60, "e", False),
                ("repeat", "重复", 50, "center", False),
                ("mesh", "Mesh  /  点击更换", 120, "w", True),
                ("state", "状态", 84, "center", False)):
            self.tree.heading(key, text=title, anchor=anchor)
            self.tree.column(key, width=int(width * self.S), minwidth=int(width * 0.6 * self.S),
                             anchor=anchor, stretch=stretch)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(tree_box, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.tag_configure("bad", foreground=WARN)
        self.tree.tag_configure("guess", foreground="#866117")
        self.tree.tag_configure("stripe", background="#f7faff")
        self.tree.tag_configure("ok", foreground="#1f2328")
        # 渲染结束后的三种结果：出片 / 被中断 / 没轮到
        self.tree.tag_configure("doneok", foreground=OK)
        self.tree.tag_configure("cut", foreground="#d14343")
        self.tree.tag_configure("left", foreground=MUTED)
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<Double-1>", self._on_tree_click)

        self.empty = tk.Frame(tree_box, bg=CARD)
        film = tk.Canvas(self.empty, width=int(42*self.S), height=int(32*self.S),
                         highlightthickness=0, bg=CARD)
        def fit_empty(event):
            if event.height > 148*self.S:
                if not film.winfo_manager():
                    film.pack(before=self.empty_title, pady=(0, 8))
            else:
                film.pack_forget()
        film.create_rectangle(1, 1, 41*self.S, 31*self.S, fill=TINT, outline="#b8cefa")
        film.create_polygon(*(n*self.S for n in (17, 9, 28, 16, 17, 23)), fill=ACCENT)
        for x in (4, 34):
            for y in (5, 12, 19, 26):
                film.create_rectangle(x*self.S, y*self.S, (x+3)*self.S, (y+2)*self.S,
                                      fill="#94b6f3", outline="")
        tree_box.bind("<Configure>", fit_empty)
        self.empty_title = tk.Label(self.empty, bg=CARD, fg=INK, font=(FONT[0], 11, "bold"))
        self.empty_title.pack()
        tk.Label(self.empty, text="在内容浏览器中多选动画，然后点击右上方的读取按钮",
                 bg=CARD, fg=MUTED, font=FONT).pack(pady=(4, 0))

        # ---- 机位
        cam_outer, cam = self._card(pad)
        cam_outer.grid(row=1, column=1, rowspan=4, sticky="nsew", padx=(gap, 0))
        cam.rowconfigure(4, weight=1)
        cam.grid_columnconfigure(0, minsize=int(260 * self.S))
        cam.columnconfigure(0, weight=1)
        cam_head = tk.Frame(cam, bg=CARD)
        cam_head.grid(row=0, column=0, sticky="ew", pady=(0, 5))
        lbl_cam = ttk.Label(cam_head, text="机位与构图", style="H2.TLabel")
        lbl_cam.pack(side="left")
        self._q_hint(cam_head, "打开三维机位与镜头画面对照，切换不同参数的动画演示。",
                     on_click=lambda: self._open_demo("overview"))
        lbl_cam.configure(cursor="hand2")
        lbl_cam.bind("<Button-1>", lambda _: self._open_demo("overview"))
        expand = tk.Label(cam_head, text="3D ↗", bg=CARD, fg=ACCENT, cursor="hand2",
                          font=("Segoe UI", 9, "bold"))
        expand.pack(side="left", padx=(int(7*self.S),0))
        expand.bind("<Button-1>", lambda _: self._open_demo("overview"))
        ToolTip(expand, "放大观察当前机位和 16:9 镜头画面")
        self.cam_heading = cam_head

        chips = tk.Frame(cam, bg=CARD)
        chips.grid(row=1, column=0, sticky="ew")
        self.chip_box = chips

        fields = self.fields_panel = tk.Frame(cam, bg=CARD)
        fields.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        for i in range(2):
            fields.columnconfigure(i, weight=1, uniform="field")
        self.v_az = tk.StringVar(value="0")
        self.v_el = tk.StringVar(value="8")
        self.v_fov = tk.StringVar(value="90")
        self.v_margin = tk.StringVar(value="1.6")
        self._field(fields, 0, "方位角 az", self.v_az, "az",
                    "相机绕角色的水平角度，0 = 正对模型正面\n0 = 正面（默认）/ 90 = 纯侧面 / ±180 = 背面\n60 = 正面偏 60° 的 3/4 侧前视角，需要看立体感时可填\n模型自身正面若不在 -X，由配置 camera.az_offset_deg 补偿，界面上不用管")
        self._field(fields, 1, "仰角 el", self.v_el, "el",
                    "相机抬高的角度\n0 = 平视\n8 = 轻微俯视（默认）\n35 以上 = 接近从头顶看\n负值 = 仰视")
        self._field(fields, 2, "视野角 fov", self.v_fov, "fov",
                    "等于换焦距\n越大越广角：角色更小、近大远小更夸张\n越小越长焦：角色更大、透视更平\n默认 90 = 编辑器视口 / Persona 预览的广角")
        self._field(fields, 3, "留白 margin", self.v_margin, "margin",
                    "在「刚好装下角色」的距离上再乘的倍数\n1.0 = 恰好贴边\n1.6 = 四周留 60%（默认）\n想放大角色优先调这个，它不改变透视")

        toggles = tk.Frame(cam, bg=CARD)
        toggles.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(toggles, text="机位模式", style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        self.v_mode = tk.StringVar(value="raw")
        mode_tip = ("三种模式的区别只在「角色要不要被拉回原点」和「相机动不动」：\n"
                    "· 保留位移：相机固定，角色按根位移真实跑动 → 与编辑器里预览动画的效果一致（默认）\n"
                    "· 原地表演：相机固定，角色每帧被拉回原点 → 看不到位移，只看得到肢体动作\n"
                    "· 跟随视角：相机每帧重新取景 → 角色大小位置恒定，只适合看循环动作")
        for val, text in (("raw", "保留位移"), ("inplace", "原地表演"), ("follow", "跟随视角")):
            rb = ttk.Radiobutton(toggles, text=text, value=val, variable=self.v_mode,
                                 command=self._clear_preset)
            rb.grid(row=1, column={"raw": 0, "inplace": 1, "follow": 2}[val], padx=(0, 6), pady=(4, 0))
            ToolTip(rb, mode_tip)
        q3 = tk.Label(toggles, text="?", bg=CARD, fg=ACCENT, font=("Microsoft YaHei UI", 9, "bold"),
                      cursor="hand2")
        q3.grid(row=0, column=0, sticky="e")
        ToolTip(q3, mode_tip + "\n\n点一下打开三种模式的动画演示（可手动前后翻）")
        q3.bind("<Button-1>", lambda _e: self._open_demo("mode"))

        self.diagram = CameraDiagram(cam, (self.v_az, self.v_el, self.v_fov, self.v_margin), self.S)
        self.diagram.grid(row=4, column=0, sticky="nsew", pady=(6, 0))
        for view in self.diagram.views[:2]:
            view.configure(cursor="hand2")
            key = "az" if view.kind == "top" else "el"
            view.bind("<Button-1>", lambda _, k=key: self._open_demo(k))
            ToolTip(view, "点击查看角度变化和镜头画面的对照演示")
        ToolTip(self.diagram.views[2], "左键旋转 · 中键或右键平移 · 滚轮缩放 · 双击复位。\n"
                "蓝色是相机，橙色是角色。点「机位与构图」旁的 ? 放大观察。", delay=900)

        # ---- 输出目录
        out_outer, out = self._card(pad)
        out_outer.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        out.columnconfigure(0, weight=1)
        head2 = tk.Frame(out, bg=CARD)
        head2.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 6))
        lbl_out = ttk.Label(head2, text="输出目录", style="H2.TLabel")
        lbl_out.pack(side="left")
        self._q_hint(head2,
                     "渲染出的 mp4 存到这里。\n"
                     "· 目录不存在会自动创建\n"
                     "· 建议一个动作一个子文件夹，Reaper 对轨时好找", label=lbl_out)
        self.v_out = tk.StringVar(value="")
        self.entry_out = ttk.Entry(out, textvariable=self.v_out, font=("Consolas", 9))
        self.entry_out.grid(row=1, column=0, sticky="ew", ipady=2)
        ttk.Button(out, text="浏览…", command=self.pick_dir).grid(row=1, column=1, padx=(8, 0))
        ttk.Button(out, text="打开", command=self.open_out).grid(row=1, column=2, padx=(6, 0))
        self.out_hint = tk.Label(out, text="", bg=CARD, fg="#d14343", font=("Microsoft YaHei UI", 8),
                                 anchor="w", justify="left")
        self.out_hint.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(5, 0))
        self.out_hint.grid_remove()          # 只有真有问题时才出现，平时不占一行

        # ---- 状态 + 渲染
        actions = tk.Frame(pad, bg=BG)
        actions.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(gap, 0))
        actions.columnconfigure(1, weight=1)
        self.dot = tk.Label(actions, text="●", bg=BG, fg="#c9ced6", font=("Microsoft YaHei UI", 10))
        self.dot.grid(row=0, column=0, sticky="w")
        status_box = tk.Frame(actions, bg=BG)
        status_box.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        self.status = tk.Label(status_box, text="就绪", bg=BG, fg=MUTED, font=FONT, anchor="w", width=1)
        self.status.pack(side="left", fill="x", expand=True)
        self.status_tip = ToolTip(self.status, "就绪")
        # 整批跑完后浮在「完成」右边：只开这一批实际写入的那个文件夹
        self.btn_open_done = ttk.Button(status_box, text="打开文件夹", style="Chip.TButton",
                                        command=self.open_batch_dir)
        ToolTip(self.btn_open_done, "打开这一批 mp4 所在的文件夹")
        specs = self.specs_panel = ttk.Frame(cam)
        specs.grid(row=5, column=0, sticky="ew", pady=(10, 0))
        specs.columnconfigure(0, weight=1)
        specs.columnconfigure(1, weight=1)
        ttk.Separator(specs).grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        ttk.Label(specs, text="视频规格", style="H2.TLabel").grid(row=1, column=0, sticky="w")
        ttk.Label(specs, text="MP4  /  H.264", style="Muted.TLabel").grid(row=1, column=1, sticky="e")
        self.v_size = tk.StringVar(value="1280×720")
        ttk.Label(specs, text="分辨率", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=(8, 4))
        self.cmb_size = ttk.Combobox(specs, textvariable=self.v_size, width=12, state="readonly",
                                     values=("1920×1080", "1280×720", "960×540"))
        self.cmb_size.grid(row=3, column=0, sticky="ew", padx=(0, 10))
        self.v_fps = tk.StringVar(value="30")
        ttk.Label(specs, text="帧率  /  FPS", style="Muted.TLabel").grid(row=2, column=1, sticky="w", pady=(8, 4))
        self.cmb_fps = ttk.Combobox(specs, textvariable=self.v_fps, width=5, state="readonly",
                                    values=("24", "30", "60"))
        self.cmb_fps.grid(row=3, column=1, sticky="ew", padx=(0, 0))
        ToolTip(self.cmb_size, "1280×720 是预览档，比 1080p 快约 4 倍\n要看细节再切 1920×1080")
        ToolTip(self.cmb_fps,
                "帧率越低帧数越少、渲染越快\n对轨看动作 30 够用，60 只在高速动作上有差别\n"
                "每段动画结束后会自动补黑屏，把该段时长补到 0.5 秒刻度（24/30/60 自动对齐帧数）")
        self.btn_interrupt = ttk.Button(actions, text="中断渲染", command=self.request_interrupt)
        self.btn_interrupt.grid(row=0, column=6, padx=(0, 8))
        self.btn_interrupt.state(["disabled"])
        ToolTip(self.btn_interrupt,
                "中断这次渲染：会先问你一次\n"
                "已经出好的 mp4 不受影响；正在渲的那一个会被取消，\n"
                "半成品帧自动清理（不会生成半截 mp4），日志里这一条标红、可导出")
        self.btn_render = ttk.Button(actions, text="开始渲染", style="Primary.TButton",
                                     command=self.start_render)
        self.btn_render.grid(row=0, column=7)
        # 进度条：日志被缓冲或渲染慢的时候，靠它证明还活着
        track = tk.Frame(actions, bg=LINE, height=max(4, int(4 * self.S)))
        track.grid(row=1, column=0, columnspan=8, sticky="ew", pady=(8, 0))
        self.pbar = ttk.Progressbar(track, mode="determinate", maximum=100, value=0)
        self.pbar.place(relwidth=1, relheight=1)

        self.engine_label = tk.Label(cam_head, bg="#f0f5fc", fg="#3c587b", font=(FONT[0], 8), pady=3, padx=4)
        self.engine_label.pack(side="right")
        ToolTip(self.engine_label, "显示本地配置中的版本，未检测连接状态。\n"
                "UE 4.26 / 4.27 · 4.20–4.25 实验适配 · UE5 暂不支持\n"
                "需 Python Editor Script Plugin 和 Editor Scripting Utilities。\n"
                "没有远程执行时，请在 UE 中手动运行 ue426/local_bridge.py。")
        # ---- 最底下：项目主页，点一下开浏览器（版本、源码、问题反馈都在这）
        self.link_repo = tk.Label(actions, text="项目主页  ↗", bg=BG,
                                  fg=ACCENT, cursor="hand2",
                                  font=("Microsoft YaHei UI", 9, "underline"))
        self.link_repo.grid(row=0, column=5, padx=(6, 20))
        self.link_repo.bind("<Button-1>", lambda _e: self._open_repo())
        self.link_repo.bind("<Enter>", lambda _e: self.link_repo.configure(fg=ACCENT_HOVER))
        self.link_repo.bind("<Leave>", lambda _e: self.link_repo.configure(fg=ACCENT))
        ToolTip(self.link_repo, "打开项目主页\n源码、历史版本、使用说明、问题反馈都在这里")

        # ---- 日志
        log_outer, log = self._card(pad)
        log_outer.grid(row=4, column=0, sticky="nsew", pady=(int(10 * self.S), 0))
        log.columnconfigure(0, weight=1)
        log.rowconfigure(1, weight=1)
        log_head = tk.Frame(log, bg=CARD)
        log_head.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, int(6 * self.S)))
        lbl_log = ttk.Label(log_head, text="渲染日志", style="H2.TLabel")
        lbl_log.pack(side="left")
        self.log_badge = tk.Label(log_head, text="", bg=CARD, fg="#d14343",
                                  font=("Microsoft YaHei UI", 8))
        self.log_badge.pack(side="left", padx=(int(8 * self.S), 0))
        self._q_hint(log_head,
                     "出问题的行会自动上色：\n"
                     "· 红 = 失败 / 超时 / 路径错\n"
                     "· 黄 = 警告，不影响出片\n"
                     "· 绿 = 某个动作渲染完成\n"
                     "右上「导出问题日志」会把标红行存成 txt，反馈问题时直接发它。", label=lbl_log)
        self.btn_export_log = ttk.Button(log_head, text="导出问题日志",
                                         command=self.export_bad_log)
        self.btn_export_log.pack(side="right")
        self.btn_export_log.state(["disabled"])
        self.log_text = tk.Text(log, font=MONO, bg=NAVY, fg="#d6dae1", bd=0,
                                insertbackground="#d6dae1", wrap="word", padx=int(10 * self.S),
                                pady=int(8 * self.S), height=3, state="disabled")
        self.log_text.grid(row=1, column=0, sticky="nsew")
        # 标红 / 标黄：报错、失败、超时这类行看颜色就能定位
        self.log_text.tag_configure("err", foreground="#ff7b72", font=MONO_BAD)
        self.log_text.tag_configure("warn", foreground="#f5b642")
        self.log_text.tag_configure("ok", foreground="#5cd0a0")
        logsb = ttk.Scrollbar(log, orient="vertical", command=self.log_text.yview)
        logsb.grid(row=1, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=logsb.set)

        self.log_placeholder = tk.Label(self.log_text, text="等待渲染任务…", bg=NAVY,
                                        fg="#99aecb", font=FONT)
        self.log_placeholder.place(x=10, y=6)
        self._build_chips()

    def _q_hint(self, parent, text, on_click=None, label=None):
        """卡片标题后的说明。

        没有点击行为的，说明直接挂到标题文字上（鼠标停在「机位」上就出提示），
        界面上不再多画一个没用的 ? ；只有能点开演示的才留一个蓝色 ?，
        和参数旁的问号保持一致。
        """
        if on_click is None:
            if label is not None:
                ToolTip(label, text)
                try:
                    label.configure(cursor="question_arrow")
                except Exception:
                    pass
            return None
        q = tk.Label(parent, text="?", bg=CARD, fg=ACCENT, cursor="hand2",
                     font=("Microsoft YaHei UI", 9, "bold"))
        q.pack(side="left", padx=(int(6 * self.S), 0))
        ToolTip(q, text)
        q.bind("<Button-1>", lambda _e: on_click())
        return q

    def _field(self, parent, col, label, var, kind, tip):
        box = tk.Frame(parent, bg=CARD)
        box.grid(row=col // 2, column=col % 2, sticky="ew", pady=(0, 5),
                 padx=(0 if col % 2 == 0 else int(8 * self.S), 0))
        head = tk.Frame(box, bg=CARD)
        head.pack(anchor="w")
        lbl = tk.Label(head, text=label, bg=CARD, fg=MUTED, font=FONT)
        lbl.pack(side="left")
        q = tk.Label(head, text="?", bg=CARD, fg=ACCENT, cursor="hand2",
                     font=("Microsoft YaHei UI", 9, "bold"))
        q.pack(side="left", padx=(int(4 * self.S), 0))
        ToolTip(q, tip + "\n\n点一下看这个参数的三维演示")
        ToolTip(lbl, tip)
        q.bind("<Button-1>", lambda _e, k=kind: self._open_demo(k))
        e = ttk.Entry(box, textvariable=var, width=10, font=("Consolas", 10))
        e.pack(fill="x", pady=(int(3 * self.S), 0), ipady=int(2 * self.S))
        var.trace_add("write", lambda *_: self._clear_preset())

    def _build_chips(self):
        for w in self.chip_box.winfo_children():
            w.destroy()
        self.preset_widgets = {}
        for col in (0, 2):
            self.chip_box.columnconfigure(col, weight=1, uniform="preset")
        for i, p in enumerate(self.presets):
            col = (i % 2) * 2
            b = ttk.Button(self.chip_box, text=p.get("label") or p.get("id"),
                           style="Chip.TButton",
                           command=lambda pp=p: self._apply_preset(pp))
            b.grid(row=i // 2, column=col, sticky="ew", pady=2)
            if p.get("tip"):
                ToolTip(b, p["tip"])
            self.preset_widgets[p.get("id")] = b
            # 每个预设后面跟一个小 ?：只看这一个预设的动画，
            # 内容是「对齐预览（默认参数）→ 这个预设」，不再给笼统的总结演示
            q = tk.Label(self.chip_box, text="?", bg=CARD, fg=ACCENT, cursor="hand2",
                         font=("Microsoft YaHei UI", 9, "bold"))
            q.grid(row=i // 2, column=col + 1, padx=int(6 * self.S))
            ToolTip(q, "%s：\n从「对齐预览」（默认参数）过渡到这一档的演示动画"
                       % (p.get("label") or p.get("id")))
            q.bind("<Button-1>", lambda _e, pp=p: self._open_preset_demo(pp))
        self._mark_preset()

    def _preset_is_camera_same_as_default(self, p):
        """这一档的镜头参数和默认一样（只换了机位模式）"""
        try:
            return (abs(float(p.get("az") or 0)) < 0.5
                    and abs(float(p.get("el") or 8) - 8) < 0.5
                    and abs(float(p.get("fov") or 90) - 90) < 0.5
                    and abs(float(p.get("margin") or 1.6) - 1.6) < 0.02)
        except (TypeError, ValueError):
            return False

    def _open_preset_demo(self, p):
        """单个预设的 ? 点开：只演这一档，起点固定是默认参数"""
        label = p.get("label") or p.get("id") or "预设"
        if p.get("follow"):
            # 「跟随视角」镜头参数没变，变的是相机动不动 → 演模式，且固定这一档
            return self._open_demo("mode:2", {"label": label})
        if not p.get("raw") and self._preset_is_camera_same_as_default(p):
            return self._open_demo("mode:1", {"label": label})
        vals = {"label": label,
                "target": [p.get("az", 0), p.get("el", 8),
                           p.get("fov", 90), p.get("margin", 1.6)]}
        return self._open_demo("preset:%s" % (p.get("id") or label), vals)

    def _mark_preset(self):
        for pid, btn in self.preset_widgets.items():
            btn.configure(style="Selected.TButton" if pid == self.preset_id else "Chip.TButton")

    def _clear_preset(self, *_):
        if self.preset_id:
            self.preset_id = ""
            self._mark_preset()

    def _apply_preset(self, p):
        if not p:
            return
        self.preset_id = p.get("id") or ""
        self.v_az.set(str(p.get("az", 0)))
        self.v_el.set(str(p.get("el", 8)))
        self.v_fov.set(str(p.get("fov", 90)))
        self.v_margin.set(str(p.get("margin", 1.6)))
        mode = "follow" if p.get("follow") else ("raw" if p.get("raw") else "inplace")
        self.v_mode.set(mode)
        # trace 会把 preset 清掉，重新标记回来
        self.preset_id = p.get("id") or ""
        self._mark_preset()

    # ------------------------------------------------------------ 演示
    def _open_demo(self, kind, extra=None):
        """机位参数的 ? 点开：白底画布上的三维动画，比文字直观"""
        vals = {}
        try:
            vals = {"az": self.v_az.get(), "el": self.v_el.get(),
                    "fov": self.v_fov.get(), "margin": self.v_margin.get(),
                    "mode": self.v_mode.get()}
        except Exception:
            pass
        if extra:
            vals.update(extra)
        try:
            camera_demo.show(self.root, kind, vals)
        except Exception as exc:
            self._trace("demo failed: %r" % (exc,))
            self.set_status("演示未能打开，请检查机位参数", "err")

    def start_tour(self):
        """每一步定位真实控件，不调用编辑器，也不改动任务。"""
        self._tour_stop()
        self._tour_mascot_show()
        self._tour_steps = [
            (self.btn_detect, "先连接编辑器",
             "打开 UE4 工程后点击自动检测。若仍缺少路径，只需在弹出的窗口中选择对应文件。"),
            (self.btn_load, "导入 AS 与 AM",
             "在 UE 内容浏览器中按住 Ctrl 多选动画序列或蒙太奇，再点这里读取。"),
            (self.tree, "检查渲染队列",
             "点击 Mesh 列选择角色或预渲染缩略图。点击重复次数可选 1 至 5 次，只有就绪的任务会出片。"),
            (self.chip_box, "选择机位预设",
             "点击名称套用机位，点击旁边的 ? 只看效果。保留位移、原地表演和跟随视角可分别对比。"),
            (self.fields_panel, "调整构图",
             "方位角决定从哪一面拍，仰角控制高度，视野角控制视野范围，留白决定相机后退多少。点击 ? 可暂停或拖动动画。"),
            (self.diagram if self.diagram.winfo_height() >= 80*self.S else self.cam_heading,
             "观察三维空间",
             "蓝色是相机，橙色是角色。左键旋转，中键或右键平移，滚轮缩放，双击复位。点机位与构图旁的 ? 打开放大视图。"),
            (self.specs_panel, "选择视频规格",
             "先用 720p、30 FPS 预览。需要观察快速动作时可切换到 60 FPS。"),
            (self.entry_out, "指定输出目录",
             "选择工具目录以外的文件夹。每段动画会用黑屏补齐到最近的半秒刻度，再按所选次数重复。"),
            (self.btn_render, "开始渲染",
             "点击开始后可在下方查看进度。中断会保留已经生成的视频。若有异常，可从渲染日志导出问题记录。"),
        ]
        self._tour_i = -1
        self.set_status("演示中… 点「下一步」继续，Esc 或「跳过」可停止", "run")
        self.root.bind("<Escape>", lambda _e: self._tour_stop(all_done=True))
        self._tour_next()

    def _tour_next(self, delta=1):
        """手动翻页，允许回看上一步。"""
        self._tour_i = max(0, self._tour_i + delta)
        if self._tour_i >= len(self._tour_steps):
            self._tour_stop(all_done=True)
            return
        widget, title, desc = self._tour_steps[self._tour_i]
        self._tour_point(widget, title, desc, self._tour_i + 1)
        self._tour_job = None       # 不再挂定时器，避免自己跑掉

    def _tour_point(self, widget, title, desc, idx):
        self._tour_clear()
        try:
            widget.update_idletasks()
            x = widget.winfo_rootx() - self.root.winfo_rootx()
            y = widget.winfo_rooty() - self.root.winfo_rooty()
            w, h = widget.winfo_width(), widget.winfo_height()
        except Exception:
            return
        total = len(self._tour_steps)
        hot = "#18365d"
        pad = int(5 * self.S)
        frame_w = max(2, int(3 * self.S))
        for px, py, pw, ph in (
                (x - pad, y - pad, w + 2 * pad, frame_w),
                (x - pad, y + h + pad - frame_w, w + 2 * pad, frame_w),
                (x - pad, y - pad, frame_w, h + 2 * pad),
                (x + w + pad - frame_w, y - pad, frame_w, h + 2 * pad)):
            f = tk.Frame(self.root, bg=hot, bd=0)
            f.place(x=max(0, px), y=max(0, py), width=max(2, pw), height=max(2, ph))
            f.lift()
            self._tour_items.append(f)

        bubble = tk.Frame(self.root, bg=hot, bd=0)
        inner = tk.Frame(bubble, bg=hot)
        inner.pack(fill="both", expand=True, padx=int(12 * self.S), pady=int(9 * self.S))
        head = tk.Frame(inner, bg=hot)
        head.pack(fill="x")
        tk.Label(head, text="%d / %d · %s" % (idx, total, title), bg=hot, fg="#ffffff",
                 font=("Microsoft YaHei UI", 10, "bold"), anchor="w").pack(side="left")
        skip = tk.Label(head, text="跳过 ✕", bg=hot, fg="#bad5fa", cursor="hand2",
                        font=("Microsoft YaHei UI", 8, "underline"))
        skip.pack(side="right")
        skip.bind("<Button-1>", lambda _e: self._tour_stop(all_done=True))
        # 「下一步」放在「跳过」左边：跟跳过同一个样式，但语义是往下走一步
        nxt = tk.Label(head, text=("完成 ✓" if idx >= total else "下一步 →"),
                       bg=hot, fg="#ffffff", cursor="hand2",
                       font=("Microsoft YaHei UI", 8, "underline"))
        nxt.pack(side="right", padx=(0, int(14 * self.S)))
        nxt.bind("<Button-1>", lambda _e: self._tour_next())
        if idx > 1:
            prev = tk.Label(head, text="← 上一步", bg=hot, fg="#bad5fa", cursor="hand2",
                            font=("Microsoft YaHei UI", 8, "underline"))
            prev.pack(side="right")
            prev.bind("<Button-1>", lambda _: self._tour_next(-1))
        tk.Label(inner, text=desc, bg=hot, fg="#e3efff", justify="left", anchor="w",
                 font=("Microsoft YaHei UI", 9),
                 wraplength=int(360 * self.S)).pack(fill="x", pady=(int(4 * self.S), 0))

        bubble.update_idletasks()
        bw = bubble.winfo_reqwidth()
        bh = bubble.winfo_reqheight()
        root_w = self.root.winfo_width()
        root_h = self.root.winfo_height()
        bx = x + w // 2 - bw // 2
        by = y + h + pad + int(6 * self.S)
        if x > bw + 3*pad and (h > 70*self.S or widget is self.diagram):
            bx, by = x - bw - 3*pad, y
        if self._tour_card is not None:
            card = self._tour_card
            card.place_configure(x=12 if x+w > root_w*.6 else root_w-card.winfo_reqwidth()-12)
        if by + bh > root_h - 8:                 # 下面放不下就翻到上面
            by = y - pad - bh - int(6 * self.S)
        bx = max(8, min(bx, root_w - bw - 8))
        by = max(8, min(by, root_h - bh - 8))
        bubble.place(x=bx, y=by)
        bubble.lift()
        self._tour_items.append(bubble)

    def _tour_clear(self):
        for item in self._tour_items:
            try:
                item.destroy()
            except Exception:
                pass
        self._tour_items = []

    def _tour_stop(self, all_done=False):
        if self._tour_job:
            try:
                self.root.after_cancel(self._tour_job)
            except Exception:
                pass
        self._tour_job = None
        self._tour_clear()
        self._tour_mascot_hide()
        try:
            self.root.unbind("<Escape>")
        except Exception:
            pass
        if all_done and self._tour_i >= 0:
            self.set_status("演示结束 · 有不懂的地方点参数旁的 ? 看动画", "ok")
        elif self._tour_i >= 0:
            self.set_status("就绪")
        self._tour_i = -1

    # ------------------------------------------------------------ 演示里的小动画
    def _tour_mascot_show(self):
        """流程演示时右下角出现「翻书」动画：纯装饰，不拦点击，演示结束即收掉。

        四步演示每步只讲一句话，右边空着也是空着；放张翻书的图，
        正好对上「一边看教程一边翻手册」的感觉。
        素材没有就安静跳过，不影响演示本身。
        """
        self._tour_mascot_hide()
        path = _asset_file("tutorial_flipbook.gif")
        if not path:
            return
        card = tk.Frame(self.root, bg=CARD, bd=0,
                        highlightbackground=LINE, highlightthickness=1)
        badge = GifBadge(card, path, CARD, height_px=int(96 * self.S))
        if not badge.frames:
            card.destroy()
            return
        pad = int(8 * self.S)
        badge.label.pack(padx=pad, pady=(pad, int(2 * self.S)))
        tk.Label(card, text="边看边翻书", bg=CARD, fg=MUTED,
                 font=("Microsoft YaHei UI", 8)).pack(padx=pad, pady=(0, int(6 * self.S)))
        card.update_idletasks()
        w, h = card.winfo_reqwidth(), card.winfo_reqheight()
        x = max(8, self.root.winfo_width() - w - int(18 * self.S))
        y = max(8, self.root.winfo_height() - h - int(56 * self.S))
        card.place(x=x, y=y)
        card.lift()
        self._tour_card = card
        self._tour_badge = badge
        badge.start()

    def _tour_mascot_hide(self):
        badge = getattr(self, "_tour_badge", None)
        if badge is not None:
            badge.stop()
            self._tour_badge = None
        card = getattr(self, "_tour_card", None)
        if card is not None:
            try:
                card.destroy()
            except Exception:
                pass
            self._tour_card = None

    # ------------------------------------------------------------ 数据
    def _load_presets(self):
        path = os.path.join(ROOT, "config", "camera_presets.json")
        if not os.path.isfile(path):
            path = os.path.join(BUNDLE, "config", "camera_presets.json")
        try:
            with open(path, encoding="utf-8") as fh:
                items = json.load(fh).get("presets") or []
            if items:
                return items
        except Exception:
            pass
        return [{"id": "default", "label": "默认", "az": 0, "el": 8, "fov": 90,
                 "margin": 1.6, "raw": True, "follow": False,
                 "tip": "固定机位 + 保留根位移 + 90° 广角，正对模型正面（az 0），对齐 Persona 预览"}]

    def _load_config(self):
        # 首次使用（刚 clone 下来）：把示例配置复制成 settings.local.json，
        # 让它能直接开窗口；缺哪些路径由 hint 明确写出来，不让用户猜
        try:
            created, miss = gui_server.ensure_local_cfg()
            cfg = gui_server.load_cfg()
        except Exception as exc:
            self._trace("load config failed: %r" % (exc,))
            return
        ue = cfg.get("ue") or {}
        version = detect_env.engine_version(ue.get("engine_root")) or ue.get("engine_version", "").split("-")[0]
        self.engine_label.configure(text=detect_env.version_label(version))
        self.cfg_missing = miss
        if miss:
            self._append_log(["待配置  config/settings.local.json", "、".join(miss)])
            self.task_hint.configure(
                text="请先自动检测 UE，或手动补齐 %d 项路径" % len(miss),
                style="Warn.TLabel")
            self._trace("first-run cfg created=%s missing=%s" % (created, miss))
        # 输出目录只在用户自己选过之后才回填；首次启动是空的，
        # 且绝不默认到仓库里的 runtime/output —— 渲染产物不该落进 git 工作区
        try:
            out_dir = gui_server.load_user_cfg().get("output_dir") or ""
        except Exception:
            out_dir = ""
        if out_dir and not gui_server.inside_repo(out_dir):
            self.v_out.set(out_dir.replace("\\", "/"))
            self._set_out_hint("")
        else:
            self.v_out.set("")
            self._set_out_hint("请选择工具文件夹以外的输出目录")
        # 分辨率/帧率保持界面默认（720p30 预览档），不再被配置文件覆盖，
        # 否则每次启动都会被拉回 1080p60，慢得让人以为卡死

    def _log_layout(self):
        """排查用：窗口与右侧按钮的真实位置（打包后看不到控制台，只能落盘）"""
        try:
            r = self.root
            x0 = r.winfo_rootx()
            self._trace(
                "layout win=%dx%d req=%dx%d S=%.2f dpi=%.0f | load rootx=%d..%d | detect rootx=%d..%d"
                % (r.winfo_width(), r.winfo_height(), r.winfo_reqwidth(), r.winfo_reqheight(),
                   self.S, float(r.winfo_fpixels("1i")),
                   self.btn_load.winfo_rootx() - x0,
                   self.btn_load.winfo_rootx() - x0 + self.btn_load.winfo_width(),
                   self.btn_detect.winfo_rootx() - x0,
                   self.btn_detect.winfo_rootx() - x0 + self.btn_detect.winfo_width()))
        except Exception:
            pass

    def _on_task_resize(self, evt):
        """任务卡宽度变了就把提示文字的折行宽度跟着改（给右边的按钮留位置）"""
        try:
            reserve = self.btn_detect.winfo_reqwidth() + int(154 * self.S)
        except Exception:
            reserve = 130
        self.task_hint.configure(wraplength=max(140, evt.width - reserve))

    # ------------------------------------------------------------ 自动识别
    def detect_ue(self):
        """点按钮：列出本机正在运行的 UE 编辑器，选一个就把路径写进配置"""
        if gui_server.STATE.get("running"):
            self.set_status("请等本批渲染完成后再切换工程", "run")
            return
        if getattr(self, "_detect_busy", False) or self.btn_load.instate(["disabled"]):
            return
        self._detect_busy = True
        self.btn_detect.state(["disabled"])
        self.btn_detect.configure(text="检测中…")
        self.task_hint.configure(text="正在查询本机运行中的 UE 编辑器…", style="Muted.TLabel")
        self.set_status("检测编辑器…", "run")

        # 工作线程只做查询；主线程轮询结果，窗口关闭后不再访问 Tk。
        import queue
        results = queue.Queue()

        def work():
            try:
                results.put((detect_env.list_editors(), ""))
            except Exception as exc:
                results.put(([], str(exc) or "进程查询失败"))

        def finish():
            try:
                items, err = results.get_nowait()
            except queue.Empty:
                self.root.after(75, finish)
                return
            self._detect_done(items, err)

        threading.Thread(target=work, daemon=True).start()
        self.root.after(75, finish)

    def _detect_done(self, items, err):
        self._detect_busy = False
        try:
            self.btn_detect.state(["!disabled"])
            self.btn_detect.configure(text="自动检测 UE")
        except Exception:
            pass
        if err:
            self.task_hint.configure(text="检测失败：%s" % err[:110], style="Warn.TLabel")
            self._append_log(["UE 检测失败  " + err])
            self.set_status("检测失败", "err")
            return
        if not items:
            msg = ("没有找到正在运行的 UE 编辑器。\n\n"
                   "请先打开 UE 编辑器并加载工程（例如 RED.uproject），再点一次「自动检测 UE」。")
            try:
                engines = detect_env.list_engines()
            except Exception:
                engines = []
            if engines:
                msg += "\n\n注册表里记录了 %d 个引擎安装：\n%s" % (
                    len(engines), "\n".join(e.get("engine_root", "") for e in engines[:5]))
            messagebox.showinfo("没有检测到编辑器", msg, parent=self.root)
            self.task_hint.configure(
                text="没有检测到运行中的编辑器 —— 打开工程后再点「自动检测 UE」",
                style="Warn.TLabel")
            self.set_status("未检测到编辑器")
            return
        pick = items[0] if len(items) == 1 else self._pick_editor(items)
        if pick is None:
            self.set_status("已取消")
            self._load_config()
            self.cfg_missing = gui_server.missing_paths()
            self._render_tasks()
            return
        if gui_server.STATE.get("running"):
            self.set_status("渲染中，未切换工程", "run")
            return
        self._apply_env(pick)

    def _pick_editor(self, items):
        """多个 UE 进程同时在跑时，让用户挑一个作为配置来源；取消返回 None"""
        dlg = tk.Toplevel(self.root)
        dlg.title("选择要配置的 UE 编辑器")
        dlg.configure(bg=BG)
        dlg.transient(self.root)
        dlg.resizable(False, False)
        tk.Label(dlg, text="检测到 %d 个 UE 进程，选一个作为配置来源：" % len(items),
                 bg=BG, fg="#1f2328", font=FONT).pack(anchor="w", padx=16, pady=(14, 8))
        var = tk.StringVar(value="0")
        for i, it in enumerate(items):
            head = it.get("project_name") or "（工程名不可读）"
            ttk.Radiobutton(
                dlg, text="%s   ·   pid %s   ·   %s" % (head, it.get("pid"),
                                                       it.get("version") or "版本未知"),
                value=str(i), variable=var).pack(anchor="w", padx=20)
            tk.Label(dlg, text=it.get("engine_root") or "引擎目录未识别", bg=BG, fg=MUTED,
                     font=("Consolas", 9)).pack(anchor="w", padx=(42, 16))
        result = {"pick": None}

        def ok():
            try:
                result["pick"] = items[int(var.get())]
            except Exception:
                result["pick"] = None
            dlg.destroy()

        bar = tk.Frame(dlg, bg=BG)
        bar.pack(fill="x", padx=16, pady=(12, 14))
        ttk.Button(bar, text="使用这个", command=ok).pack(side="right")
        ttk.Button(bar, text="取消", style="Chip.TButton",
                   command=dlg.destroy).pack(side="right", padx=(0, 8))
        dlg.bind("<Return>", lambda _e: ok())
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.update_idletasks()
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - dlg.winfo_width()) // 2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - dlg.winfo_height()) // 3)
        dlg.geometry("+%d+%d" % (x, y))
        dlg.grab_set()
        self.root.wait_window(dlg)
        return result["pick"]

    def _confirm_editor_paths(self, info):
        """只让用户补选缺失项。取消或文件不匹配时不写入任何路径。"""
        if not info.get("engine_root"):
            exe = filedialog.askopenfilename(
                parent=self.root, title="请选择当前运行的 " + info["name"],
                filetypes=[("UE 编辑器", info["name"])])
            if not exe:
                return False
            root = detect_env.engine_root_from_exe(exe)
            if not root or os.path.basename(exe).casefold() != info["name"].casefold():
                messagebox.showwarning("编辑器不匹配", "请选择当前引擎 Engine/Binaries/Win64 下的 "
                                       + info["name"], parent=self.root)
                return False
            info.update(engine_root=root, editor_exe=exe, version=detect_env.engine_version(root),
                        cmd_exe=detect_env._cmd_exe(root, info["name"]))
        if not info.get("project"):
            name = info.get("project_name") or ""
            project = filedialog.askopenfilename(
                parent=self.root, title="请选择当前打开的工程  " + (name or "UE"),
                initialdir=os.path.dirname(info["engine_root"]),
                filetypes=[("UE 工程", "*.uproject")])
            if not project:
                return False
            stem, ext = os.path.splitext(os.path.basename(project))
            if ext.lower() != ".uproject" or (name and name.casefold() != stem.casefold()):
                messagebox.showwarning("工程不匹配", "请选择当前编辑器打开的 %s.uproject" % (name or "工程"),
                                       parent=self.root)
                return False
            info.update(project=os.path.normpath(project), project_name=stem)
        return True

    def _apply_env(self, info):
        """把选中的编辑器信息写进 config/settings.local.json，然后重新读一遍配置"""
        try:
            cfg = gui_server.load_cfg()
            saved = cfg.get("ue") or {}
            info = detect_env.resolve_editor(info, saved)
            if not self._confirm_editor_paths(info):
                self.task_hint.configure(text="已检测到编辑器，未确认路径。保留原配置。", style="Warn.TLabel")
                self.set_status("已保留原配置")
                return
            if gui_server.STATE.get("running"):
                self.set_status("渲染中，未切换工程", "run")
                return
            patch = detect_env.to_patch(info)
            old = saved.get("project_file") or ""
            new = patch["ue"]["project_file"]
            if info["reused"]:
                # 检测成功但进程不提供完整路径，避免把推断值写回配置。
                if "引擎" in info["reused"]:
                    patch["ue"] = {"project_file": new}
                if ("引擎" in info["reused"] and not gui_server.missing_paths(cfg)
                        and os.path.normcase(new) == os.path.normcase(old)):
                    patch = {}
            if patch:
                gui_server.save_paths(patch)
            if os.path.normcase(new) != os.path.normcase(old):
                self.tasks = []
                self.job = ""
        except Exception as exc:
            messagebox.showerror("写入配置失败", str(exc)[:300], parent=self.root)
            self.set_status("写入配置失败", "err")
            return
        self._load_config()
        self.cfg_missing = gui_server.missing_paths()
        self._render_tasks()
        if self.cfg_missing:
            self.task_hint.configure(
                text="已填入 UE 路径，还缺：%s" % "、".join(self.cfg_missing),
                style="Warn.TLabel")
            self.set_status("还缺 %d 项" % len(self.cfg_missing), "err")
            return
        parts = []
        if info.get("project_name"):
            parts.append(info["project_name"])
        if info.get("version"):
            parts.append("UE %s" % info["version"])
        if patch.get("ffmpeg"):
            parts.append("ffmpeg 已找到")
        if info["reused"]:
            parts.append("沿用%s路径" % "和".join(info["reused"]))
        self.task_hint.configure(
            text="已检测到 %s" % ("  ·  ".join(parts)),
            style="Muted.TLabel")
        self.set_status("已检测到 UE" if not patch else "配置已写入", "ok")
        self._trace("detected pid=%s project=%s reused=%s" % (info.get("pid"), info.get("project_name"), info.get("reused")))

    # ------------------------------------------------------------ 动作
    def _open_repo(self):
        """底部那行地址：点一下开默认浏览器，失败就只把链接写进日志"""
        url = "https://github.com/%s" % UPDATE_REPO
        try:
            webbrowser.open(url)
        except Exception:
            self._append_log(["打不开浏览器，手动访问 %s" % url])

    def set_status(self, text, kind=""):
        color = {"run": ACCENT, "ok": OK, "err": "#d14343"}.get(kind, "#c9ced6")
        self.status_tip.text = text
        self.status.configure(text=text, fg=MUTED if kind == "" else color)
        self.dot.configure(fg=color)

    def _set_out_hint(self, text):
        """输出目录下方的提醒：只有缺目录/不可用这类错才显示，没字就整行收起"""
        if text:
            self.out_hint.configure(text=text, fg="#d14343")
            self.out_hint.grid()
        else:
            self.out_hint.configure(text="")
            self.out_hint.grid_remove()

    def load_selection(self):
        """读取 Content Browser 选中项：只在用户点按钮时触发，启动不去碰编辑器"""
        if gui_server.STATE.get("running"):
            self.set_status("渲染时不能替换当前队列", "run")
            return
        if getattr(self, "_detect_busy", False):
            self.set_status("请等待 UE 检测完成", "run")
            return
        self.btn_load.state(["disabled"])
        self.btn_load.configure(text="读取中…")
        self.task_hint.configure(text="正在读取内容浏览器中的选中项…", style="Muted.TLabel")
        self.set_status("读取选中项…", "run")

        def work():
            try:
                payload, err = gui_server.collect_selection()
            except Exception as exc:
                payload, err = None, str(exc) or "读取任务清单失败"
            self.root.after(0, lambda: self._selection_done(payload, err))

        threading.Thread(target=work, daemon=True).start()

    def _selection_done(self, payload, err):
        self.btn_load.state(["!disabled"])
        self.btn_load.configure(text="读取选中 AS / AM")
        if err:
            self._append_log(["读取失败  " + err])
            first = err.splitlines()[0]
            is_cfg = first.startswith("还没有填配置")
            self.task_hint.configure(
                text=("读取失败：%s" % first[:80]) if not is_cfg else first[:160],
                style="Warn.TLabel")
            self.set_status("配置没填全" if is_cfg else "读取失败", "err")
            self._play_alert(False)
            self.tasks = []
            self._render_tasks()
            return
        self.tasks = payload.get("tasks", [])
        self.job = os.path.join(gui_server.JOBS, "latest.json")
        self._apply_mesh_overrides()
        ready = [t for t in self.tasks if t.get("status") == "ready" and t.get("mesh")]
        guessed = [t for t in ready if t.get("mesh_source") == "guessed"]
        bare = [t for t in ready if t.get("mesh_materials") == 0]
        hint = "%d 个可渲染" % len(ready) if self.tasks else "未选中动画"
        parts = []
        if guessed:
            parts.append("%d 个 Mesh 是按名字猜的，不对就点 Mesh 列换" % len(guessed))
        if bare:
            parts.append("%d 个 Mesh 材质槽是空的，渲出来是灰模" % len(bare))
        if parts:
            hint += "（" + "；".join(parts) + "）"
        self.cfg_missing = []
        self.task_hint.configure(text=hint, style="Muted.TLabel")
        self._render_tasks()
        self.set_status("就绪")

    def _render_tasks(self):
        self.tree.delete(*self.tree.get_children())
        self.queue_count.configure(text=str(len(self.tasks)))
        if not self.tasks:
            self.empty_title.configure(text="请先自动检测 UE" if self.cfg_missing else "暂无动画任务")
            self.empty.place(relx=0.5, rely=0.5, y=int(14 * self.S), anchor="center")
            return
        self.empty.place_forget()
        for i, t in enumerate(self.tasks, 1):
            ok = t.get("status") == "ready" and t.get("mesh")
            mesh = (t.get("mesh") or "").split(".")[-1].split("/")[-1]
            st = t.get("status") or ""
            if ok:
                if t.get("mesh_materials") == 0:
                    label = "就绪·无材质"
                    tag = "bad"
                else:
                    label = {"guessed": "就绪·猜", "manual": "就绪·手选"}.get(
                        t.get("mesh_source") or "", "就绪")
                    tag = "guess" if t.get("mesh_source") == "guessed" else "ok"
            else:
                label = {"need_mesh": "待选 Mesh", "no_mesh": "无 Mesh",
                         "no_skeleton": "无骨架", "skipped": "跳过"}.get(st, st or "跳过")
                tag = "bad"
            name = t.get("as_name") or ""
            notes = "；".join(t.get("notes") or [])
            if notes:
                name = "%s（%s）" % (name, self._translate(notes))
            rep = clip_layout.repeat_of(t)
            self.tree.insert("", "end", iid=str(i - 1), tags=(tag,) if i % 2 else (tag, "stripe"),
                             values=(i, name, "%.3fs" % (t.get("duration_sec") or 0),
                                     t.get("frames_at_60") or "—",
                                     "%d ▾" % rep, mesh, label))

    # --------------------------------------------------- Mesh：指定与记忆
    def _apply_mesh_overrides(self):
        """用户手选过的 Mesh 优先于任何自动判断（骨架共用时全靠这个）"""
        over = self.mesh_overrides or {}
        for t in self.tasks:
            path = over.get(t.get("as_name") or "")
            if not path:
                continue
            if path not in (t.get("mesh_candidates") or []):
                continue          # 候选里没有（资产改名/删了），忽略旧记录
            if t.get("mesh") == path and t.get("mesh_source") == "manual":
                continue
            t["mesh"] = path
            t["mesh_source"] = "manual"
            t["status"] = "ready"

    def _save_job(self):
        """界面改完立刻写回 latest.json —— 渲染器读的就是这个文件"""
        path = self.job or os.path.join(gui_server.JOBS, "latest.json")
        try:
            doc = {}
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as fh:
                    doc = json.load(fh)
            doc["tasks"] = self.tasks
            doc["task_count"] = len(self.tasks)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False, indent=2)
        except Exception as exc:
            self._trace("save job failed: %r" % (exc,))

    def _on_tree_click(self, event):
        """点「重复」列 -> 弹出 1~5 次数选择；点 Mesh 列 -> 弹出候选面板"""
        col = self.tree.identify_column(event.x)
        row = self.tree.identify_row(event.y)
        if not row:
            return
        if col == "#5":
            try:
                idx = int(row)
            except ValueError:
                return
            if 0 <= idx < len(self.tasks):
                self._pick_repeat(idx, row)
            return
        if col != "#6":
            return
        try:
            idx = int(row)
        except ValueError:
            return
        if 0 <= idx < len(self.tasks):
            self._pick_mesh(idx)

    def _pick_repeat(self, idx, row):
        """重复次数下拉：点单元格后在它下方列出 1~5 次，当前值打勾。"""
        old = getattr(self, "_repeat_menu", None)
        if old is not None:
            try:
                old.destroy()
            except Exception:
                pass
        cur = clip_layout.repeat_of(self.tasks[idx])
        menu = tk.Menu(self.root, tearoff=0)
        self._repeat_menu = menu
        for n in range(clip_layout.MIN_REPEAT, clip_layout.MAX_REPEAT + 1):
            label = ("✓ %d 次" % n) if n == cur else ("    %d 次" % n)
            menu.add_command(label=label,
                             command=lambda n=n, idx=idx: self._set_repeat(idx, n))
        x = y = 0
        try:
            box = self.tree.bbox(row, "#5") or self.tree.bbox(row)
            if box:
                bx, by, _bw, bh = box
                x = self.tree.winfo_rootx() + bx
                y = self.tree.winfo_rooty() + by + bh
            else:
                x, y = self.root.winfo_pointerxy()
        except Exception:
            try:
                x, y = self.root.winfo_pointerxy()
            except Exception:
                pass
        try:
            menu.tk_popup(x, y)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    def _set_repeat(self, idx, n):
        """改某一行的重复次数（1~5），写回任务清单并刷新该行显示。"""
        if not (0 <= idx < len(self.tasks)):
            return
        n = max(clip_layout.MIN_REPEAT, min(clip_layout.MAX_REPEAT, int(n)))
        t = self.tasks[idx]
        if clip_layout.repeat_of(t) == n and t.get("repeat") == n:
            return
        t["repeat"] = n
        self._save_job()
        iid = str(idx)
        try:
            vals = list(self.tree.item(iid, "values"))
            if len(vals) >= 5:
                vals[4] = "%d ▾" % n
                self.tree.item(iid, values=vals)
        except Exception:
            self._render_tasks()
        try:
            fps = float(self.v_fps.get() or 30)
        except (TypeError, ValueError):
            fps = 30.0
        plan = clip_layout.clip_plan(t.get("duration_sec") or 0.0, fps, n)
        self.set_status(
            "%s：重复 %d 次 · 每段 %.3fs（动画 %.3fs + 黑屏 %.3fs）· 成片 %.3fs"
            % (t.get("as_name") or "", n, plan["seg_sec"],
               plan["anim_frames"] / fps, plan["pad_frames"] / fps, plan["total_sec"]))

    def _pick_mesh(self, idx):
        """候选 Mesh 面板：左边名字，右边预渲染的缩略图。

        只有一个候选也会打开 —— 至少能看一眼它渲出来是什么样子，
        判断材质到底挂没挂上（名单里的「0材」只是槽位数量，不等于灰模）。
        """
        t = self.tasks[idx]
        cands = list(t.get("mesh_candidates") or [])
        name = t.get("as_name") or ""
        cur = t.get("mesh") or ""
        if cur and cur not in cands:
            cands = [cur] + cands
        if not cands:
            self.set_status("%s 的骨架下没有 Mesh 可选" % name, "err")
            return
        if not t.get("as_path"):
            self.set_status("%s 缺少动画路径，无法预览" % name, "err")
            return

        mat_map = t.get("mesh_candidate_materials") or {}
        dur = float(t.get("duration_sec") or 0.0)

        dlg = tk.Toplevel(self.root)
        dlg.title("选择 Mesh · %s" % name)
        dlg.configure(bg=BG)
        dlg.transient(self.root)
        dlg.geometry("%dx%d+%d+%d" % (
            int(960 * self.S), int(650 * self.S),
            self.root.winfo_rootx() + int(110 * self.S),
            self.root.winfo_rooty() + int(50 * self.S)))
        dlg.minsize(int(860 * self.S), int(560 * self.S))

        # ---------------- 顶部：说明 + 预渲染 ----------------
        head = tk.Frame(dlg, bg=BG)
        head.pack(fill="x", padx=14, pady=(12, 6))
        tk.Label(head, text="共 %d 个候选" % len(cands), bg=BG, fg="#1f2328",
                 font=FONT).pack(side="left")
        btn_thumb = ttk.Button(head, text="预渲染缩略图")
        btn_thumb.pack(side="left", padx=(14, 0))
        v_any = tk.BooleanVar(value=True)
        cb_any = tk.Checkbutton(head, text="跨动画复用", variable=v_any, bg=BG, fg=MUTED,
                                activebackground=BG, activeforeground="#1f2328",
                                selectcolor=CARD, font=FONT, bd=0, highlightthickness=0,
                                command=lambda: self._thumb_reload(dlg, v_any.get()))
        cb_any.pack(side="left", padx=(10, 0))
        dlg._tip_any = ToolTip(
            cb_any,
            "同一 Mesh 在别的动画里渲过就直接拿来用，省时间。\n"
            "但相机是按那条动画的包围盒拟合的，人物大小和姿势\n"
            "可能与这次出片不同，只适合看外观。")
        lbl_prog = tk.Label(head, text="", bg=BG, fg=MUTED, font=FONT)
        lbl_prog.pack(side="left", padx=(10, 0))
        tk.Label(head, text="当前 %s" % mesh_short_name(cur), bg=BG, fg=MUTED,
                 font=FONT).pack(side="right")

        # ---------------- 主体：左列表 / 右预览 ----------------
        body = tk.Frame(dlg, bg=BG)
        body.pack(fill="both", expand=True, padx=14)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)

        lbox = tk.Frame(body, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        lbox.grid(row=0, column=0, sticky="nsw")
        lb = tk.Listbox(lbox, font=MONO, bg=CARD, fg="#1f2328", bd=0,
                        activestyle="none", exportselection=False, width=60,
                        selectbackground="#b9d4ff", selectforeground="#0b1b33")
        lb.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(lbox, orient="vertical", command=lb.yview)
        sb.pack(side="right", fill="y")
        lb.configure(yscrollcommand=sb.set)

        right = tk.Frame(body, bg=BG)
        right.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        # 用 minsize 撑住预览区：Frame 自己不带子控件（图用 place 摆），
        # 光靠 width/height 会被 grid 压扁，实测压到了 204×78
        right.rowconfigure(0, minsize=THUMB_H)
        right.columnconfigure(0, minsize=THUMB_W)
        stage = tk.Frame(right, bg="#15171a")
        stage.grid(row=0, column=0, sticky="nsew")
        img_lbl = tk.Label(stage, bg="#15171a", fg="#8b949e", font=FONT,
                           text="点上方「预渲染缩略图」\n\n每个候选渲一张，边渲边出")
        img_lbl.place(relx=0.5, rely=0.5, anchor="center")
        lbl_cap = tk.Label(right, text="", bg=BG, fg="#1f2328", font=FONT,
                           justify="center")
        lbl_cap.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        lbl_sub = tk.Label(right, text="", bg=BG, fg=MUTED, font=FONT,
                           justify="center")
        lbl_sub.grid(row=2, column=0, sticky="ew")

        # ---------------- 列表填充 ----------------
        pre = os.path.commonprefix(cands)
        pre = pre[:pre.rfind("/") + 1] if "/" in pre else ""
        pick_at = 0
        for i, path in enumerate(cands):
            short = path.split(".")[-1].split("/")[-1]
            rel = path[len(pre):] if path.startswith(pre) else path
            rel = rel.split(".")[0]
            # 只留上一级目录名：短名已经在前面了，再拼全路径会被列表裁掉
            parts = [x for x in rel.split("/") if x]
            rel = parts[-2] if len(parts) >= 2 else ""
            if len(rel) > 17:
                rel = rel[:16] + "…"          # 超长目录名截断，别被列表裁掉半截
            n_mat = mat_map.get(path)
            tag = "?" if n_mat is None else "%d材" % n_mat
            lb.insert("end", "%02d  %-22s %-4s %s" % (i + 1, short, tag, rel))
            if n_mat == 0:
                lb.itemconfig(i, foreground="#9aa4b2")
            if path == cur:
                pick_at = i
        lb.selection_set(pick_at)
        lb.see(pick_at)

        dlg._ctx = {
            "cands": cands, "name": name, "task": t, "mat_map": mat_map,
            "dur": dur, "dir": "", "job": "", "proc": None,
            "photos": {}, "total": len(cands), "cur": pick_at,
            "user_act": 0.0, "all_cached": False, "use_any": True, "v_any": v_any,
            "ui": {"img": img_lbl, "cap": lbl_cap, "sub": lbl_sub,
                   "lb": lb, "prog": lbl_prog, "btn": btn_thumb},
        }

        def commit(_evt=None):
            sel = lb.curselection()
            if not sel:
                return
            k = int(sel[0])
            if not (0 <= k < len(cands)):
                return
            path = cands[k]
            t["mesh"] = path
            t["mesh_source"] = "manual"
            t["status"] = "ready"
            t["mesh_materials"] = (t.get("mesh_candidate_materials") or {}).get(path, 0)
            self.mesh_overrides[name] = path
            # 落盘留痕：万一以后又出现「选的和导出的不一致」，日志里能直接对账
            self._trace("pick %s row=%d %s -> %s"
                        % (name, k + 1, lb.get(k).split()[1],
                           path.split("/")[-1].split(".")[0]))
            try:
                gui_server.save_user_cfg({"mesh_overrides": self.mesh_overrides})
            except Exception as exc:
                self._trace("save overrides failed: %r" % (exc,))
            self._save_job()
            self._render_tasks()
            self.set_status("%s 已指定 %s" % (name, path.split(".")[-1].split("/")[-1]), "ok")
            self._thumb_stop(dlg)
            dlg.destroy()

        def on_select(_evt=None):
            sel = lb.curselection()
            if not sel:
                return
            dlg._ctx["cur"] = sel[0]
            dlg._ctx["user_act"] = time.time()   # 用户正在操作，别把焦点抢走
            self._thumb_show(dlg)

        def close():
            self._thumb_stop(dlg)
            dlg.destroy()

        lb.bind("<<ListboxSelect>>", on_select)
        # Tk 会把事件的 17 个 % 替换参数一起传给回调，直接绑 commit 会 TypeError
        # 并被静默吞掉（回车/双击选行一直没生效就是这个原因），必须包一层
        lb.bind("<Double-1>", lambda _e: commit())
        lb.bind("<Return>", lambda _e: commit())
        btn_thumb.configure(command=lambda: self._thumb_start(dlg))

        foot = tk.Frame(dlg, bg=BG)
        foot.pack(fill="x", padx=14, pady=12)
        ttk.Button(foot, text="取消", command=close).pack(side="right")
        ttk.Button(foot, text="用这个", command=commit).pack(side="right", padx=(0, 6))
        tk.Label(foot, text="「跨动画复用」默认开：同款 Mesh 在别的动画渲过就直接拿来用；取消勾选则严格按当前动画重渲",
                 bg=BG, fg=MUTED, font=FONT).pack(side="left")

        dlg.protocol("WM_DELETE_WINDOW", close)
        self._thumb_show(dlg)      # 先把当前选中的名字填上
        self._thumb_autoload(dlg)  # 上次渲过的直接贴回来，不用重跑
        lb.focus_set()

    # ---------------- Mesh 缩略图 ----------------
    def _thumb_show(self, dlg):
        """右侧显示当前选中候选的缩略图；没有图就显示它的名字和材质数。"""
        ctx = getattr(dlg, "_ctx", None)
        if not ctx:
            return
        ui = ctx["ui"]
        i = ctx["cur"]
        if not (0 <= i < len(ctx["cands"])):
            return
        path = ctx["cands"][i]
        short = path.split(".")[-1].split("/")[-1]
        n_mat = ctx["mat_map"].get(path)
        img = ctx["photos"].get(i)
        if img is not None:
            ui["img"].configure(image=img, text="")
            ui["img"]._photo = img          # 不留引用会被 GC 掉，图就白了
        else:
            ui["img"].configure(image="", text="尚未渲染\n\n点上方「预渲染缩略图」")
        ui["cap"].configure(text="%02d  %s" % (i + 1, short))
        bits = ["第 %d / %d 个" % (i + 1, len(ctx["cands"]))]
        if n_mat is None:
            bits.append("材质槽未知")
        elif n_mat == 0:
            bits.append("材质槽全空 → 渲出来是灰模")
        else:
            bits.append("材质槽 %d" % n_mat)
        if path == (ctx["task"].get("mesh") or ""):
            bits.append("当前使用")
        ui["sub"].configure(text=" · ".join(bits))

    def _thumb_key(self, mesh_path):
        """Mesh + 机位 + 尺寸 → 一个稳定的短哈希。"""
        cam = self._cam_params()
        raw = "|".join([
            mesh_path or "",
            "%dx%d" % (THUMB_W, THUMB_H),
            "%g,%g,%g,%g,%g" % (cam["az"], cam["el"], cam["fov"],
                                cam["margin"], cam["az_off"]),
        ])
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    def _thumb_as_key(self, as_path):
        return hashlib.sha1((as_path or "").encode("utf-8")).hexdigest()[:8]

    def _thumb_pool_path(self, mesh_path, as_path):
        """一条动画 + 一个 Mesh 一张图。

        不能只按 Mesh 存：相机是按每条动画的包围盒自动拟合的，
        Azhao 那条动作幅度大（相机拉远），Ann 那条在原地（相机贴近），
        同一模型渲出来大小能差三倍 —— 拿错图就等于预览了另一条动画。
        """
        name = "%s__%s.png" % (self._thumb_key(mesh_path), self._thumb_as_key(as_path))
        return os.path.join(THUMB_POOL, name)

    def _thumb_find_any(self, mesh_path):
        """同一个 Mesh 在别的动画里渲过的图，只作兜底参考。"""
        pat = os.path.join(THUMB_POOL, self._thumb_key(mesh_path) + "__*.png")
        hits = sorted(glob.glob(pat))
        return hits[0] if hits else ""

    def _thumb_flat_path(self, png):
        return os.path.join(THUMB_POOL, "flat", os.path.basename(png))

    def _thumb_read_png(self, png):
        """读池子里的一张图；alpha 全 0 的先拍平再读。"""
        flat = self._thumb_flat_path(png)
        use = flat if self._flatten_png(png, flat) else png
        try:
            return tk.PhotoImage(file=use)
        except Exception as exc:
            self._trace("thumb read failed %s: %r" % (os.path.basename(png), exc))
            if use != png:
                # 拍平图可能是上次渲染被打断时留下的半成品，丢掉重转一次
                try:
                    os.remove(flat)
                    use = flat if self._flatten_png(png, flat) else png
                    return tk.PhotoImage(file=use)
                except Exception as exc2:
                    self._trace("thumb reread failed: %r" % (exc2,))
            return None

    def _thumb_pool_put(self, src, mesh, as_path):
        """把刚渲好的一张搬进池子（按 AS+Mesh 命名），再读成 PhotoImage。"""
        try:
            dst = self._thumb_pool_path(mesh, as_path)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = dst + ".part"
            shutil.copyfile(src, tmp)      # 先写临时名，免得别人读到半截
            os.replace(tmp, dst)
            return self._thumb_read_png(dst)
        except Exception as exc:
            self._trace("thumb pool put failed: %r" % (exc,))
            return None

    def _thumb_load_pool(self, dlg, use_any=False):
        """把池子里已有的图读回内存，返回命中数量。

        use_any=True 时才允许拿其它动画的图顶替（姿势和构图会不一样）。
        """
        ctx = getattr(dlg, "_ctx", None)
        if not ctx:
            return 0
        as_path = ctx["task"].get("as_path") or ""
        got = 0
        for i, mesh in enumerate(ctx["cands"]):
            if i in ctx["photos"]:
                got += 1
                continue
            png = self._thumb_pool_path(mesh, as_path)
            if not os.path.isfile(png):
                if not use_any:
                    continue
                png = self._thumb_find_any(mesh)
                if not png:
                    continue
            img = self._thumb_read_png(png)
            if img is not None:
                ctx["photos"][i] = img
                got += 1
        return got

    def _thumb_autoload(self, dlg):
        """面板一开就把本动画渲过的图贴回来。"""
        ctx = getattr(dlg, "_ctx", None)
        if not ctx:
            return
        got = self._thumb_load_pool(dlg, use_any=ctx.get("use_any", False))
        if not got:
            return
        ui = ctx["ui"]
        if got >= ctx["total"]:
            ctx["all_cached"] = True
            ui["btn"].configure(text="重新渲染（已缓存）")
            ui["prog"].configure(text="已缓存 %d/%d" % (got, ctx["total"]), fg=OK)
        else:
            ui["prog"].configure(text="已缓存 %d/%d" % (got, ctx["total"]), fg=MUTED)
        for i in range(ctx["total"]):
            if i in ctx["photos"]:
                ui["lb"].itemconfig(i, background="#eaf6ef")
        self._thumb_show(dlg)
        self._trace("thumb autoload %d/%d (pool)" % (got, ctx["total"]))

    def _thumb_reload(self, dlg, use_any):
        """勾/取消「跨动画复用」后重读一遍池子。"""
        ctx = getattr(dlg, "_ctx", None)
        if not ctx:
            return
        ctx["use_any"] = use_any
        ctx["photos"] = {}
        ctx["all_cached"] = False
        ui = ctx["ui"]
        got = self._thumb_load_pool(dlg, use_any=use_any)
        for i in range(ctx["total"]):
            ui["lb"].itemconfig(i, background="#eaf6ef" if i in ctx["photos"] else CARD)
        if got >= ctx["total"]:
            ctx["all_cached"] = True
            ui["btn"].configure(text="重新渲染（已缓存）")
            ui["prog"].configure(text="已缓存 %d/%d" % (got, ctx["total"]), fg=OK)
        else:
            ui["btn"].configure(text="预渲染缩略图")
            ui["prog"].configure(text="已缓存 %d/%d" % (got, ctx["total"]) if got else "",
                                 fg=MUTED)
        self._thumb_show(dlg)
        self._trace("thumb reload any=%s %d/%d" % (use_any, got, ctx["total"]))

    def _thumb_start(self, dlg):
        ctx = getattr(dlg, "_ctx", None)
        if not ctx:
            return
        ui = ctx["ui"]
        if ctx.get("proc") is not None and ctx["proc"].poll() is None:
            return
        self._thumb_stop(dlg)
        if getattr(gui_server, "STATE", {}).get("running"):
            ui["prog"].configure(text="正在正式渲染，等它结束再预览", fg=WARN)
            return

        dur = ctx["dur"]
        # 取中段姿势：t=0 常常还是 T-pose 过渡帧，几个 mesh 长得一模一样，没法比
        start = min(max(0.0, dur * 0.34), max(0.0, dur - 0.4)) if dur > 0.4 else 0.0

        # 全都缓存过还点按钮，意思就是要重渲一遍，不是再读一次盘
        as_path = ctx["task"].get("as_path") or ""
        if ctx.get("all_cached"):
            for mesh in ctx["cands"]:
                png = self._thumb_pool_path(mesh, as_path)
                for p in (png, self._thumb_flat_path(png)):
                    try:
                        os.remove(p)
                    except Exception:
                        pass
            ctx["photos"] = {}
            ctx["all_cached"] = False
            ui["btn"].configure(text="预渲染缩略图")
        else:
            self._thumb_load_pool(dlg, use_any=ctx.get("use_any", False))

        missing = [i for i in range(ctx["total"]) if i not in ctx["photos"]]
        if not missing:
            ctx["all_cached"] = True
            ui["btn"].configure(text="重新渲染（已缓存）")
            ui["prog"].configure(text="已缓存 %d/%d" % (ctx["total"], ctx["total"]), fg=OK)
            self._thumb_show(dlg)
            return

        # 有材质的先渲：先出有用的图，灰模排在后面慢慢补
        order = sorted(missing,
                       key=lambda i: (-(ctx["mat_map"].get(ctx["cands"][i]) or 0), i))
        ctx["order"] = order

        # 渲到临时舞台目录，出图即搬进池子，舞台用完就删
        stage = os.path.join(THUMB_ROOT, "_stage_%s" % time.strftime("%H%M%S"))
        try:
            os.makedirs(stage, exist_ok=True)
        except Exception as exc:
            ui["prog"].configure(text="缓存目录不可用：%s" % str(exc)[:40], fg="#b91c1c")
            return

        tasks = []
        for n, i in enumerate(order):
            tasks.append({
                "index": n + 1,
                "as_name": "%02d" % (i + 1),      # 名字留着原序号，日志里好对
                "as_path": ctx["task"]["as_path"],
                "asset_class": ctx["task"].get("asset_class") or "AnimSequence",
                "skeleton": ctx["task"].get("skeleton") or "",
                "mesh": ctx["cands"][i],
                "mesh_source": "thumb",
                "mesh_candidates": [],
                "duration_sec": dur,
                "frames_at_60": int(dur * 60),
                "status": "ready",
                "notes": [],
            })
        job = os.path.join(gui_server.JOBS, "thumb_%s.json" % time.strftime("%H%M%S"))
        try:
            with open(job, "w", encoding="utf-8") as fh:
                json.dump({"created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                           "fps": 60.0, "task_count": len(tasks), "tasks": tasks},
                          fh, ensure_ascii=False, indent=2)
        except Exception as exc:
            ui["prog"].configure(text="写任务清单失败：%s" % str(exc)[:40], fg="#b91c1c")
            return

        if FROZEN:
            cmd = [sys.executable, "--run", "scripts/ue_render.py"]
        else:
            cmd = [sys.executable, os.path.join(ROOT, "scripts", "ue_render.py")]
        cam = self._cam_params()
        cmd += [
            "--job", job, "--out", stage,
            "--width", str(THUMB_W), "--height", str(THUMB_H),
            "--frames", "1", "--warmup", "25", "--scan-samples", "2",
            "--start-sec", "%.3f" % start, "--material", "asset",
            "--az", "%g" % cam["az"], "--el", "%g" % cam["el"],
            "--fov", "%g" % cam["fov"], "--margin", "%g" % cam["margin"],
            "--az-offset", "%g" % cam["az_off"],
        ]
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        kw = {}
        if sys.platform.startswith("win"):
            kw["creationflags"] = 0x08000000      # CREATE_NO_WINDOW，别闪黑框
        try:
            ctx["proc"] = subprocess.Popen(
                cmd, cwd=ROOT, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, env=env, **kw)
        except Exception as exc:
            ui["prog"].configure(text="起渲染失败：%s" % str(exc)[:40], fg="#b91c1c")
            return

        ctx["dir"] = stage
        ctx["job"] = job
        ctx["all_cached"] = False
        hit = len(ctx["photos"])
        ui["btn"].state(["disabled"])
        ui["prog"].configure(text="%d/%d" % (hit, ctx["total"]), fg=MUTED)
        # 渲染要把编辑器顶到前台（否则 tick 掉到 3Hz），面板自己必须压在最上层，
        # 不然用户盯着屏幕只看到 UE 跳出来，进度和图全被盖住
        try:
            dlg.attributes("-topmost", True)
            dlg.lift()
        except Exception:
            pass
        self._trace("thumb start n=%d stage=%s" % (len(tasks), stage))
        dlg.after(250, lambda: self._thumb_poll(dlg))

    def _thumb_poll(self, dlg):
        ctx = getattr(dlg, "_ctx", None)
        if not ctx or not dlg.winfo_exists():
            return
        ui = ctx["ui"]
        proc = ctx.get("proc")

        # 编辑器不在前台时 tick 会掉到 3Hz，一张图从 1.3s 变成 16s。
        # 用户正在点列表的 2 秒内不抢，避免手被打断。
        if time.time() - ctx.get("user_act", 0) > 2.0:
            self._ue_foreground()

        for i in (ctx.get("order") or []):
            if i in ctx["photos"]:
                continue
            # 目录名是任务里的 as_name，也就是候选序号 i+1；不是按材质排序后的 n+1。
            # 这两个序号不一样，用错了就会把 A 的图贴到 B 的名字上。
            src = os.path.join(ctx["dir"], "%02d" % (i + 1), "frame_000000.png")
            # 只认写完整的：图刚出现时可能还在落盘，太小就等下一轮
            if os.path.isfile(src) and os.path.getsize(src) > 1000:
                img = self._thumb_pool_put(src, ctx["cands"][i],
                                           ctx["task"].get("as_path") or "")
                if img is not None:
                    ctx["photos"][i] = img
        got = len(ctx["photos"])

        ui["prog"].configure(text="%d/%d" % (got, ctx["total"]),
                             fg=OK if got == ctx["total"] else MUTED)
        if got:
            # 有图就立刻贴上去；列表里用浅底标出已经出图的行（不动文字，灰模的灰要留着）
            self._thumb_show(dlg)
            lb = ui["lb"]
            for i in range(ctx["total"]):
                if i in ctx["photos"]:
                    lb.itemconfig(i, background="#eaf6ef")

        if proc is not None and proc.poll() is None:
            dlg.after(300, lambda: self._thumb_poll(dlg))
            return

        ctx["proc"] = None
        ui["btn"].state(["!disabled"])
        # 舞台目录只是临时落盘，图都搬进池子了，留着白占盘
        stage = ctx.get("dir") or ""
        if os.path.basename(stage).startswith("_stage_"):
            shutil.rmtree(stage, ignore_errors=True)
            ctx["dir"] = ""
        try:
            dlg.attributes("-topmost", False)      # 渲完就把置顶还回去
        except Exception:
            pass
        if got == 0:
            ui["prog"].configure(text="渲染失败：确认 UE 编辑器已打开", fg="#b91c1c")
            self._trace("thumb produced nothing, job=%s" % ctx.get("job"))
        elif got < ctx["total"]:
            ui["prog"].configure(text="完成 %d/%d" % (got, ctx["total"]), fg=WARN)
        else:
            # 齐了就把状态记下来：下次点按钮是「重渲」，不是再读一遍缓存
            ctx["all_cached"] = True
            ui["btn"].configure(text="重新渲染（已缓存）")
            ui["prog"].configure(text="完成 %d/%d" % (got, ctx["total"]), fg=OK)

    @staticmethod
    def _flatten_png(src, dst):
        """UE 导出的 PNG alpha 全 0，Tk 直接贴会是一片空白，先拍成 24 位。"""
        try:
            # 拍平过的比源新就直接用，省掉每次 40ms 的转码
            # 大小也要看一眼：渲染被打断时可能留下半截文件，mtime 却是新的
            if (os.path.isfile(dst) and os.path.getsize(dst) > 200
                    and os.path.getmtime(dst) >= os.path.getmtime(src)):
                return True
            cfg = gui_server.load_cfg()
            exe = (cfg.get("ffmpeg") or {}).get("ffmpeg_exe") or "ffmpeg"
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            kw = {}
            if sys.platform.startswith("win"):
                kw["creationflags"] = 0x08000000
            subprocess.run([exe, "-y", "-v", "error", "-i", src,
                            "-vf", "format=rgb24", dst],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=30, **kw)
            return os.path.isfile(dst) and os.path.getsize(dst) > 200
        except Exception:
            return False

    @staticmethod
    def _ue_foreground():
        """把 UE 编辑器顶到前台。前台/后台的 tick 差 12 倍，这一步是性能关键。"""
        try:
            import ctypes
            u = ctypes.windll.user32
            k = ctypes.windll.kernel32
            u.FindWindowW.restype = ctypes.c_void_p
            hwnd = u.FindWindowW("UnrealWindow", None)
            if not hwnd or u.GetForegroundWindow() == hwnd:
                return
            fg = u.GetForegroundWindow()
            tid_fg = u.GetWindowThreadProcessId(fg, None)
            tid_me = k.GetCurrentThreadId()
            u.AttachThreadInput(tid_me, tid_fg, True)
            try:
                u.SetForegroundWindow(hwnd)
                u.BringWindowToTop(hwnd)
            finally:
                u.AttachThreadInput(tid_me, tid_fg, False)
        except Exception:
            pass

    @staticmethod
    def _thumb_stop(dlg):
        ctx = getattr(dlg, "_ctx", None)
        if not ctx:
            return
        try:
            dlg.attributes("-topmost", False)
        except Exception:
            pass
        proc = ctx.get("proc")
        if proc is not None and proc.poll() is None:
            try:
                gui_server.kill_tree(proc.pid)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
        ctx["proc"] = None
        # 中途关面板：舞台里剩下的半成品一并清掉，池子里已搬好的保留
        stage = ctx.get("dir") or ""
        if os.path.basename(stage).startswith("_stage_"):
            shutil.rmtree(stage, ignore_errors=True)
            ctx["dir"] = ""

    def _cam_params(self):
        """缩略图沿用界面上的机位，保证预览和正式出片是同一个视角。"""
        cfg = gui_server.load_cfg()
        try:
            shot = Shot.parse(v.get() for v in self.diagram.variables)
        except ValueError:
            shot = Shot()
        return {"az": shot.az, "el": shot.el, "fov": shot.fov, "margin": shot.margin,
                "az_off": float((cfg.get("camera") or {}).get("az_offset_deg", -90.0))}

    @staticmethod
    def _translate(note):
        low = note.lower()
        if "no skeletal mesh" in low:
            return "骨架下没有任何 Mesh"
        m = re.search(r"(\d+) mesh candidates", low)
        if m:
            return "骨架下 %s 个 Mesh，双击 Mesh 列选一个" % m.group(1)
        if "skeleton not resolved" in low:
            return "读不到骨架"
        if "not an animation asset" in low:
            return "不是 AS / AM，已跳过"
        if "no duration" in low or "zero length" in low:
            return "动画长度为 0"
        return note

    def pick_dir(self):
        cur = self.v_out.get().strip() or gui_server.suggest_out_dir()
        path = filedialog.askdirectory(title="选择输出目录（不要选在工具目录里）",
                                       initialdir=cur, mustexist=False, parent=self.root)
        if path:
            path = path.replace("\\", "/")
            err = gui_server.out_dir_error(path)
            if err:
                self._play_alert(False)
                messagebox.showerror("输出目录不可用", err, parent=self.root)
            else:
                self.v_out.set(path)
                self._set_out_hint("")
                try:
                    gui_server.save_user_cfg({"output_dir": path})
                except Exception:
                    pass
        self.root.lift()

    def open_batch_dir(self):
        """打开上一批渲染实际写入的文件夹（中途改过输出目录也不会开错）"""
        target = getattr(self, "batch_out_dir", "") or ""
        if not target or not os.path.isdir(target):
            self.set_status("这一批的输出文件夹已不存在", "err")
            return
        try:
            os.startfile(target)  # noqa: S606
        except Exception as exc:
            self.set_status("打不开目录：%s" % str(exc)[:60], "err")

    def open_out(self):
        target = self.v_out.get().strip()
        if not target or not os.path.isdir(target):
            try:
                target = gui_server.load_user_cfg().get("output_dir") \
                    or gui_server.suggest_out_dir()
            except Exception:
                target = gui_server.suggest_out_dir()
        try:
            os.startfile(target)  # noqa: S606
        except Exception as exc:
            self.set_status("打不开目录：%s" % str(exc)[:60], "err")

    def _size(self):
        raw = self.v_size.get().replace("×", "x")
        try:
            w, h = [int(x) for x in raw.split("x")]
        except Exception:
            w, h = 1920, 1080
        return w, h

    def start_render(self):
        if self.btn_load.instate(["disabled"]) or getattr(self, "_detect_busy", False):
            self.set_status("请等待检测或读取完成", "run")
            return
        ready = [t for t in self.tasks if t.get("status") == "ready" and t.get("mesh")]
        if not self.tasks:
            self.set_status("先点右上角「读取选中 AS / AM」", "err")
            return
        if not ready:
            self._play_alert(False)
            self.set_status("选中的动画都缺 Mesh，无法渲染", "err")
            return
        if not self.job:
            self.set_status("先点右上角「读取选中 AS / AM」", "err")
            return

        # ---- 输出目录：必须由用户自己指定，且不能在仓库里 ----
        out_dir = self.v_out.get().strip()
        if not out_dir:
            messagebox.showinfo("先选输出目录",
                                "第一次渲染需要先指定输出位置。\n\n"
                                "渲染产物是 mp4 文件，放在工具目录里会被 git 当成改动，"
                                "所以默认不预设目录，请你选一个仓库外的位置。",
                                parent=self.root)
            self.pick_dir()
            out_dir = self.v_out.get().strip()
            if not out_dir:
                self.set_status("还没有选择输出目录", "err")
                return
        err = gui_server.out_dir_error(out_dir)
        if err:
            self._play_alert(False)
            messagebox.showerror("输出目录不可用", err, parent=self.root)
            self.set_status("输出目录不可用", "err")
            return

        # ---- 同名文件：覆盖前确认，像常规软件那样 ----
        clash = [t["as_name"] for t in ready
                 if os.path.isfile(os.path.join(out_dir, t["as_name"] + ".mp4"))]
        if clash:
            names = "\n".join("  · " + n + ".mp4" for n in clash[:12])
            more = "" if len(clash) <= 12 else "\n  …共 %d 个" % len(clash)
            ask = ("输出目录里已存在 %d 个同名文件：\n\n%s%s\n\n覆盖后将无法恢复，确定覆盖吗？"
                   % (len(clash), names, more))
            # 覆盖是不可逆操作：先响一声系统警告音，让人抬头看一眼
            self._play_alert(False)
            if not messagebox.askyesno("文件已存在，是否覆盖？", ask, parent=self.root):
                self.set_status("已取消（保留原有文件）", "")
                return

        w, h = self._size()
        mode = self.v_mode.get()
        try:
            params = {
                "job": self.job,
                "out_dir": self.v_out.get().strip(),
                "az": float(self.v_az.get()), "el": float(self.v_el.get()),
                "fov": float(self.v_fov.get()), "margin": float(self.v_margin.get()),
                "raw": mode in ("raw", "follow"),
                "follow": mode == "follow",
                "width": w, "height": h, "fps": float(self.v_fps.get()),
            }
        except ValueError:
            self.set_status("机位参数必须是数字", "err")
            return
        try:
            Shot.parse(params[k] for k in ("az", "el", "fov", "margin"))
        except ValueError as exc:
            self.set_status(str(exc), "err")
            return
        # 导出的就是界面这一份清单：先写回 latest.json，再核对一遍，
        # 避免「界面选的是 A、导出的却是 B」这种对不上号的情况
        self._save_job()
        try:
            saved = gui_server.read_json(self.job) or {}
            want = {t.get("as_name"): t.get("mesh") for t in ready}
            got = {t.get("as_name"): t.get("mesh")
                   for t in (saved.get("tasks") or [])
                   if t.get("status") == "ready" and t.get("mesh")}
            diff = [n for n, m in want.items() if got.get(n) != m]
            self._trace("render check: %d ready, %d mismatch%s"
                        % (len(want), len(diff),
                           (" [" + ",".join(diff[:5]) + "]") if diff else ""))
            if diff:
                messagebox.showerror(
                    "任务清单没同步",
                    "这几条的 Mesh 没写进任务清单，导出会对不上：\n\n"
                    + "\n".join("  · " + n for n in diff[:8])
                    + "\n\n请重新点一次「读取选中 AS / AM」再来。",
                    parent=self.root)
                self.set_status("任务清单与界面不一致", "err")
                return
        except Exception as exc:
            self._trace("render check failed: %r" % (exc,))
        ok, msg = gui_server.start_render(params)
        if not ok:
            self.set_status(msg, "err")
            return
        self.btn_render.state(["disabled"])
        self.btn_interrupt.state(["!disabled"])
        self.last_log = 0
        self.render_started = time.time()
        self.done_notified = False
        self.produced = set()
        self.alert_hold = 0.0
        self.last_alert_at = 0.0
        self.batch_out_dir = out_dir
        try:
            self.btn_open_done.pack_forget()
        except Exception:
            pass
        self.ready_count = len(ready)
        self.interrupting = False
        self.interrupt_name = ""
        self.batch_finished = False
        self._clear_log()
        self.pbar.configure(value=0)
        self.set_status("渲染中…（中途可以点「中断渲染」）", "run")

    def request_interrupt(self):
        """中断按钮：先确认，再写停止标记。

        停止标记只让"当前这一帧之后"停下：已完成的任务照旧出片，
        正在渲的那一个被取消、半成品帧由 run_pipeline 清掉。
        """
        if not gui_server.STATE.get("running"):
            self.set_status("当前没有在渲染", "")
            return
        try:
            prog = gui_server.render_progress() or {}
        except Exception:
            prog = {}
        name = prog.get("task_name") or ""
        tc = prog.get("task_count") or self.ready_count or 0
        ti = prog.get("task_index")
        ti = (ti if isinstance(ti, int) else 0) + 1
        done = self._count_fresh_mp4()
        ask = "确定要中断这次渲染吗？\n\n"
        if name:
            ask += "正在渲染：%s（第 %d/%d 个）\n" % (name, min(ti, tc or ti), tc or ti)
        ask += "已经出好的 mp4：%d 个，不受影响\n" % done
        if name:
            ask += "「%s」刚渲了一半的帧会被清理，不会生成半截 mp4\n" % name
        ask += "\n中断后日志里这一条会标红，可以「导出问题日志」留档排查。"
        ask += ("\n\n（编辑器很忙时可能要等当前这一帧渲完才停；实在停不下来就关掉工具，"
                "下次渲染会自动清掉舞台残留）")
        if not messagebox.askyesno("中断渲染？", ask, parent=self.root):
            self.set_status("继续渲染", "run")
            return
        self.interrupting = True
        self.interrupt_name = name
        self.btn_interrupt.state(["disabled"])
        self.set_status("正在中断…（当前帧收完就停，已出的片保留）", "err")
        self._trace("interrupt requested at %s" % name)
        if not gui_server.request_stop("interrupt"):
            self.set_status("写中断标记失败，只能等它自己跑完", "err")

    def _clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_placeholder.place(x=10, y=6)
        self.log_text.configure(state="disabled")
        self.bad_log = []
        self.warn_log = []
        try:
            self.log_badge.configure(text="")
            self.btn_export_log.state(["disabled"])
        except Exception:
            pass

    # 日志着色：报错标红、可能有问题标黄、正常成功标绿
    _ERR_WORDS = ("✗", "traceback", "error", "exception", "错误", "失败", "异常", "无法",
                  "不可用", "超时", "!!", "拒绝", "找不到", "未找到", "崩溃", "不是有效",
                  "被占用", "占用中", "中断", "no such file", "cannot", "denied", "missing")
    _WARN_WORDS = ("⚠", "警告", "warning", "注意", "跳过", "覆盖", "回退", "不匹配", "不一致")

    @classmethod
    def _log_tag(cls, line):
        s = line.strip()
        if not s:
            return ""
        if "渲染进程结束" in s:
            return "ok" if "退出码 0" in s else "err"
        low = s.lower()
        for kw in cls._ERR_WORDS:
            if kw in low:
                return "err"
        for kw in cls._WARN_WORDS:
            if kw in low:
                return "warn"
        if s.startswith("✓") or "成功" in s:
            return "ok"
        return ""

    def _append_log(self, lines):
        if not lines:
            return
        self.log_placeholder.place_forget()
        at_bottom = True
        try:
            at_bottom = self.log_text.yview()[1] > 0.995
        except Exception:
            pass
        stamp = time.strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        for line in lines:
            tag = self._log_tag(line)
            if tag:
                self.log_text.insert("end", line + "\n", (tag,))
            else:
                self.log_text.insert("end", line + "\n")
            if tag == "err":
                self.bad_log.append((stamp, line))
            elif tag == "warn":
                self.warn_log.append((stamp, line))
        self.log_text.configure(state="disabled")
        if at_bottom:
            self.log_text.see("end")
        if self.bad_log or self.warn_log:
            n, m = len(self.bad_log), len(self.warn_log)
            text = "问题 %d 行" % n if n else ""
            if m:
                text = (text + " · " if text else "") + "注意 %d 行" % m
            try:
                self.log_badge.configure(text=text, fg="#ff6b6b" if n else WARN)
                self.btn_export_log.state(["!disabled"])
            except Exception:
                pass

    # ------------------------------------------------- 导出问题日志
    def _log_report(self, full_text):
        w, h = self._size()
        mode = {"raw": "保留位移", "inplace": "原地表演", "follow": "跟随视角"}.get(
            self.v_mode.get(), self.v_mode.get())
        ready = [t for t in self.tasks if t.get("status") == "ready" and t.get("mesh")]
        head = [
            "UE4toVideo · 问题日志",
            "=" * 56,
            "导出时间   : %s" % time.strftime("%Y-%m-%d %H:%M:%S"),
            "渲染开始   : %s" % (time.strftime("%Y-%m-%d %H:%M:%S",
                                              time.localtime(self.render_started))
                                 if self.render_started else "（未开始）"),
            "工具位置   : %s" % ROOT,
            "打包运行   : %s" % ("是" if FROZEN else "否（源码）"),
            "Python     : %s" % sys.version.split()[0],
            "输出目录   : %s" % (self.v_out.get().strip() or "（空）"),
            "机位       : az=%s el=%s fov=%s margin=%s · %s"
            % (self.v_az.get(), self.v_el.get(), self.v_fov.get(),
               self.v_margin.get(), mode),
            "分辨率/帧率: %d×%d @ %s fps" % (w, h, self.v_fps.get()),
            "任务       : 共 %d 个，可渲染 %d 个" % (len(self.tasks), len(ready)),
            "标红/标黄  : %d 行 / %d 行" % (len(self.bad_log), len(self.warn_log)),
            "",
            "已被判定为问题的行（标红 %d 行，标黄 %d 行）"
            % (len(self.bad_log), len(self.warn_log)),
            "-" * 56,
        ]
        body = []
        for stamp, line in self.bad_log:
            body.append("[%s][错误] %s" % (stamp, line))
        for stamp, line in self.warn_log:
            body.append("[%s][注意] %s" % (stamp, line))
        if not body:
            body.append("（这次没有出现标红/标黄的行）")
        tail = ["", "=" * 56, "完整日志（含上下文，便于对照排查）", "-" * 56]
        return "\n".join(head + body + tail) + "\n" + full_text + "\n"

    def export_bad_log(self):
        if not (self.bad_log or self.warn_log):
            messagebox.showinfo("没有可导出的问题日志",
                                "这次渲染没有出现标红/标黄的行。\n\n"
                                "出问题时（报错、失败、超时等）日志会自动标红，\n"
                                "那时点这里就能把标红行连同上下文一起导出。",
                                parent=self.root)
            return
        out_dir = self.v_out.get().strip()
        init_dir = out_dir if out_dir and os.path.isdir(out_dir) else os.path.expanduser("~")
        name = "AS渲染问题日志_%s.txt" % time.strftime("%Y%m%d_%H%M%S")
        path = filedialog.asksaveasfilename(title="保存问题日志", initialfile=name,
                                            initialdir=init_dir, defaultextension=".txt",
                                            filetypes=[("文本文件", "*.txt"),
                                                       ("所有文件", "*.*")],
                                            parent=self.root)
        if not path:
            return
        try:
            full = self.log_text.get("1.0", "end").rstrip()
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self._log_report(full))
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc)[:300], parent=self.root)
            return
        self.set_status("问题日志已导出：%s" % os.path.basename(path), "ok")
        try:
            os.startfile(os.path.dirname(os.path.abspath(path)))  # noqa: S606
        except Exception:
            pass

    def _show_progress(self):
        """用编辑器写的 status.json 显示进度，不依赖日志是否刷出来。"""
        try:
            prog = gui_server.render_progress()
        except Exception:
            prog = {}
        if not prog or not prog.get("task_count"):
            self.set_status("渲染中…", "run")
            return
        tc = max(1, prog["task_count"])
        # 渲染器收尾时 task_index 会等于 task_count（当前任务已经不存在了），
        # 直接 +1 会显示成 "5/4" 这种越界数字，这里夹到 [1, tc]
        ti = min(tc, max(1, prog["task_index"] + 1))
        fr = prog["frame"]
        fc = max(1, prog["frame_count"])
        phase = {"export": "导出帧", "render": "渲染", "measure": "测量"}.get(prog["phase"],
                                                                     prog["phase"] or "渲染")
        overall = min(1.0, ((ti - 1) + min(1.0, fr / fc)) / tc)
        self.pbar.configure(value=overall * 100)
        if self.interrupting:
            return          # 正在中断：状态行留给"正在中断…"，别被进度覆盖
        if time.time() < self.alert_hold:
            return          # 刚出片，状态行留给提醒文字闪完
        self.set_status("第 %d/%d 个 · %s · %s %d/%d 帧 · 已出片 %d 个 · 总进度 %d%%"
                        % (ti, tc, prog["task_name"], phase, fr, fc,
                           self._count_fresh_mp4(), overall * 100), "run")

    def _fresh_mp4(self):
        """本次渲染开始之后写出的 mp4，按写入时间排序（同名覆盖也算）"""
        out_dir = self.v_out.get().strip()
        if not out_dir or not os.path.isdir(out_dir):
            return []
        found = []
        for t in self.tasks:
            name = t.get("as_name")
            if not name:
                continue
            path = os.path.join(out_dir, name + ".mp4")
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if mtime >= self.render_started - 1:
                found.append((mtime, name))
        found.sort()
        return [name for _, name in found]

    def _count_fresh_mp4(self):
        return len(self._fresh_mp4())

    # ------------------------------------------------- 渲染结束的提醒
    def _trace(self, text):
        """提醒相关的排查日志：包装成窗口程序后看不到控制台，只能落盘"""
        try:
            path = os.path.join(ROOT, "runtime", "logs", "gui_trace.log")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("%s %s\n" % (time.strftime("%H:%M:%S"), text))
        except Exception:
            pass

    def _alert_produced(self, name, n, total):
        """每出一个 mp4 只在界面上记一笔：不抢前台、不响铃、不闪烁。

        抢前台会打断人正在做的事（渲染一个动画就把窗口顶上来，很烦），
        声音和前台留给整批结束那一次。"""
        self.last_alert_at = time.time()
        self.alert_hold = self.last_alert_at + 2.5
        self._trace("produced %d/%d %s" % (n, total, name))
        try:
            self.set_status("✓ 已出片 %d/%d · %s.mp4" % (n, total, name), "ok")
        except Exception:
            pass

    def _notify_done(self, ok):
        """整批跑完（不是每出一个）：窗口上前台 + 响一声 + 闪烁，每批只响一次"""
        if self.done_notified:
            return
        self.done_notified = True
        self._trace("batch done ok=%s produced=%d" % (ok, len(self.produced)))
        try:
            self._raise_window()
        except Exception as exc:
            self._trace("raise failed: %r" % (exc,))
        try:
            self._play_alert(ok)
        except Exception as exc:
            self._trace("alert failed: %r" % (exc,))
        try:
            self._blink_status(ok)
        except Exception as exc:
            self._trace("blink failed: %r" % (exc,))

    def _interrupted_from_log(self):
        """从日志里找出"实际被中断的是哪个 AS"。

        中断是异步的：点下去那一瞬间在渲的动画很可能已经渲完出片了，
        真正被砍掉的是下一个。所以以流水线打印的 `✗ 中断: xxx` 为准，
        不能拿点击时的快照糊上去。
        """
        try:
            text = self.log_text.get("1.0", "end")
        except Exception:
            return ""
        m = re.search(r"✗\s*中断[:：]\s*([^\s（(]+)", text or "")
        return m.group(1) if m else ""

    def _batch_finished(self, code=0):
        """渲染进程退出后：给表格标结果，中断过就弹一张"渲染到哪了"的清单。"""
        try:
            done = self._fresh_mp4()
        except Exception:
            done = []
        ready = [t.get("as_name") for t in self.tasks
                 if t.get("status") == "ready" and t.get("mesh")]
        cut = self._interrupted_from_log() or (self.interrupt_name if self.interrupting else "")
        if cut and cut not in ready:
            cut = ""
        if cut and cut in done:
            # 日志说了中断，但它其实出片了：以出片为准，别自相矛盾
            cut = ""
        left = [n for n in ready if n not in done and n != cut]
        self._mark_results(set(done), cut, set(left))
        if done and getattr(self, "batch_out_dir", ""):
            try:
                self.btn_open_done.pack(side="left", padx=(10, 0))
            except Exception:
                pass
        tc = len(ready) or 1
        if self.interrupting and code == 130:
            # 用户自己点的中断（不管被中断的那个有没有报出名字，都要给一张清单）
            self.pbar.configure(value=min(100, 100.0 * len(done) / tc))
            self.set_status("已中断 · 完成 %d/%d%s"
                            % (len(done), len(ready), (" · 中断 1 个（%s）" % cut) if cut else ""),
                            "err")
            self._trace("batch interrupted done=%d cut=%s left=%d"
                        % (len(done), cut or "-", len(left)))
            self.root.after(120, lambda: self._show_interrupt_summary(done, cut, left))
        elif code == 0:
            self.set_status("完成 · 共 %d 个" % len(done) if done else "完成",
                            "ok" if done else "")
        elif code == 130:
            # 中断标记不是从这个按钮发的（关窗口 / 编辑器里手停），同样按中断收尾
            self.set_status("已中断 · 已出片 %d 个" % len(done), "err")
        else:
            self.set_status("结束 · 已出片 %d 个 · 退出码 %s" % (len(done), code), "err")

    def _mark_results(self, done, cut, left):
        """把「✓ 已出片 / ✗ 已中断 / — 未渲染」写回任务列表的状态列"""
        for i, t in enumerate(self.tasks):
            iid = str(i)
            name = t.get("as_name")
            try:
                if not self.tree.exists(iid):
                    continue
            except Exception:
                continue
            if name in done:
                label, tag = "✓ 已出片", "doneok"
            elif cut and name == cut:
                label, tag = "✗ 已中断", "cut"
            elif name in left:
                label, tag = "— 未渲染", "left"
            else:
                continue
            try:
                vals = list(self.tree.item(iid, "values"))
                if len(vals) >= 7:
                    vals[6] = label
                    self.tree.item(iid, values=vals, tags=(tag,))
            except Exception:
                pass

    def _show_interrupt_summary(self, done, cut, left):
        """中断后的完成清单：哪些出片了、哪个被中断、哪些还没轮到"""
        lines = ["渲染已被中断。已经出好的 mp4 不受影响。", ""]
        lines.append("✓ 已完成 %d 个" % len(done))
        for n in done[:12]:
            lines.append("    · %s.mp4" % n)
        if len(done) > 12:
            lines.append("    …共 %d 个，其余见输出目录" % len(done))
        if cut:
            lines += ["", "✗ 已中断 1 个", "    · %s（半成品帧已清理，没有生成 mp4）" % cut]
        if left:
            lines += ["", "— 未开始 %d 个" % len(left)]
            for n in left[:12]:
                lines.append("    · %s" % n)
            if len(left) > 12:
                lines.append("    …共 %d 个" % len(left))
        if cut:
            lines += ["", "日志里「中断」那一条已标红，点「导出问题日志」可连上下文一起导出。"]
        try:
            self._play_alert(False)
        except Exception:
            pass
        messagebox.showinfo("渲染已中断", "\n".join(lines), parent=self.root)

    def _raise_window(self):
        """把【当前这个】窗口拎到前台：不新建窗口、不重启实例、不弹任何对话框"""
        try:
            self.root.state("normal")      # 部分 Tk 版本下 deiconify 不生效
        except Exception:
            pass
        try:
            self.root.deiconify()          # 最小化过就先还原
        except Exception:
            pass
        try:
            self.root.lift()
        except Exception:
            pass
        self._win_foreground()
        try:
            self.root.focus_force()
        except Exception:
            pass
        try:
            # 置顶 3 秒兜底：Windows 拒绝后台进程抢前台时，至少让窗口浮到最上层
            self.root.attributes("-topmost", True)
            self.root.after(3000, self._drop_topmost)
        except Exception:
            pass
        # 有些窗口管理器要等一拍才接受激活，隔 250ms 再补一次
        try:
            self.root.after(250, self._win_foreground)
        except Exception:
            pass

    def _win_foreground(self):
        """直接操作本窗口的 hwnd（GetParent 拿到的才是任务栏那一层），
        比 Tk 的 lift 稳，并且绝不会创建第二个窗口。

        Windows 有前台锁：后台进程直接 SetForegroundWindow 常常被静默拒绝，
        所以按三步递进 —— 普通调用 → AttachThreadInput 借前台线程 → SwitchToThisWindow。
        """
        try:
            import ctypes
            u = ctypes.windll.user32
            k = ctypes.windll.kernel32
            hwnd = u.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            u.ShowWindow(hwnd, 9)                 # SW_RESTORE
            u.BringWindowToTop(hwnd)
            ok = bool(u.SetForegroundWindow(hwnd))
            how = "SetForegroundWindow"
            if not ok:
                fg = u.GetForegroundWindow()
                tid_fg = u.GetWindowThreadProcessId(fg, None)
                tid_me = k.GetCurrentThreadId()
                if tid_fg and tid_fg != tid_me:
                    u.AttachThreadInput(tid_fg, tid_me, True)
                    try:
                        u.BringWindowToTop(hwnd)
                        ok = bool(u.SetForegroundWindow(hwnd))
                    finally:
                        u.AttachThreadInput(tid_fg, tid_me, False)
                    how = "AttachThreadInput"
            if not ok:
                # 这条 API 是"切到指定窗口"的官方做法，前台锁拦不住
                try:
                    u.SwitchToThisWindow(hwnd, True)
                    ok = u.GetForegroundWindow() == hwnd
                    how = "SwitchToThisWindow"
                except Exception as exc:
                    how = "SwitchToThisWindow failed %r" % (exc,)
            if not ok:
                u.FlashWindow(hwnd, True)          # 抢不到焦点也让任务栏闪
            self._trace("raise hwnd=%s ok=%s via=%s fg=%s"
                        % (hwnd, ok, how, u.GetForegroundWindow()))
        except Exception as exc:
            self._trace("win_foreground failed: %r" % (exc,))

    def _drop_topmost(self):
        try:
            self.root.attributes("-topmost", False)
        except Exception:
            pass

    def _play_alert(self, ok):
        """优先用 Windows 的事件音（通知/警告），没有就走 MessageBeep"""
        try:
            import winsound
            # 别名找不到时 PlaySound 会自动退回系统默认音，所以不用再补一次 beep
            alias = "SystemNotification" if ok else "SystemExclamation"
            winsound.PlaySound(alias, winsound.SND_ALIAS | winsound.SND_ASYNC)
        except Exception:
            try:
                self.root.bell()
            except Exception:
                pass

    def _blink_status(self, ok):
        """像常规软件那样闪几下：完成=绿/红交替，失败=红/灰交替，最后停在终态"""
        # 完成：红/绿交替，最后停在绿色；失败：红/灰交替，最后停在红色
        hot = "#ff4d4f"
        calm = OK if ok else "#9aa4b2"
        final = OK if ok else "#d14343"
        try:
            if self.blink_job:
                self.root.after_cancel(self.blink_job)
        except Exception:
            pass
        self.blink_job = None
        state = {"left": 8}

        def tick():
            state["left"] -= 1
            try:
                self.status.configure(fg=hot if state["left"] % 2 == 1 else calm)
            except Exception:
                self.blink_job = None
                return
            if state["left"] > 0:
                self.blink_job = self.root.after(380, tick)
            else:
                self.blink_job = None
                try:
                    self.status.configure(fg=final)
                except Exception:
                    pass

        tick()

    # ------------------------------------------------------------ 检查更新
    def _update_token(self):
        """私有仓库自用时的 token：只从本机 settings.local.json 读，绝不进 exe。"""
        try:
            cfg = gui_server.read_json(gui_server.LOCAL_CFG) or {}
            return str(((cfg.get("update") or {}).get("token") or "")).strip()
        except Exception:
            return ""

    def check_update(self):
        """点标题旁的小图触发。查完再弹窗，网络请求绝不能卡住界面线程。"""
        if getattr(self, "_update_busy", False):
            return
        self._update_busy = True
        if self.badge is not None:
            self.badge.set_cursor("watch")
        try:
            self.root.configure(cursor="watch")
        except Exception:
            pass
        token = self._update_token()

        def work():
            rel, err = None, ""
            try:
                rel = update_check.check(token=token) if token else update_check.check()
            except update_check.UpdateError as exc:
                err = str(exc)
            except Exception as exc:                     # noqa: BLE001
                err = "检查更新失败：%s" % exc
            try:
                self.root.after(0, lambda: self._update_done(rel, err))
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _update_done(self, rel, err):
        self._update_busy = False
        self._hide_prog()          # 进度只在真正下载时才有，查完先保证干净
        try:
            self.root.configure(cursor="")
        except Exception:
            pass
        if self.badge is not None:
            self.badge.set_cursor("hand2")
        if err:
            messagebox.showwarning(
                "检查更新失败",
                "%s\n\n也可以手动打开发布页：\nhttps://github.com/%s/releases"
                % (err, UPDATE_REPO), parent=self.root)
            return
        if not rel.get("has_update"):
            messagebox.showinfo("已是最新版本",
                                "当前 %s 已是最新版本。" % APP_VERSION, parent=self.root)
            return

        asset = self._pick_asset(rel)
        notes = plain_notes(rel.get("notes"), 600)
        msg = "检查到新版本 %s（当前 %s）。\n\n" % (rel["version"], APP_VERSION)
        if asset:
            size_mb = float(asset.get("size") or 0) / 1048576.0
            msg += ("现在下载并更新？下载完会自动重启成新版，旧版本的多余文件一并清掉。\n"
                    + ("安装包 %.1f MB。" % size_mb if size_mb else "安装包大小待下载时确定。"))
        else:
            msg += "这个版本没有可直接安装的包，只能打开发布页手动下载。"
        if notes:
            msg += "\n\n" + notes

        if not messagebox.askyesno("发现新版本", msg, parent=self.root):
            return
        if not asset:
            try:
                webbrowser.open(rel["url"])
            except Exception:
                pass
            return
        if gui_server.STATE.get("running"):
            messagebox.showwarning(
                "正在渲染", "渲染还在跑，更新会替换程序文件。\n等这一批跑完再回来更新。",
                parent=self.root)
            return
        self._start_update(rel, asset)

    def _pick_asset(self, rel):
        """优先挑 win64 的 zip 附件。

        API 被匿名限流时 releases/latest 拿不到附件列表（退化成网页跳转），
        但 Release 附件的直链格式是固定的，这里按约定拼一个候选地址兜住，
        大小未知（进度百分比等拿到 Content-Length 后再显示）。
        """
        best = None
        for a in rel.get("assets") or []:
            name = (a.get("name") or "").lower()
            if not (a.get("url") or "") or not name.endswith(".zip"):
                continue
            score = ("win64" in name, name.startswith("ue4tovideo_"))
            if best is None or score > best[0]:
                best = (score, a)
        if best:
            a = dict(best[1])
            a["urls"] = [a["url"]]
            return a

        tag = rel.get("tag") or rel.get("version") or ""
        if not tag:
            return None
        base = "https://github.com/%s/releases/download/%s/" % (UPDATE_REPO, tag)
        # API 限流时网页只有标签。优先当前命名，再试历史名称与大小写。
        names = list(dict.fromkeys(
            "%s_%s_win64.zip" % (prefix, ver)
            for prefix in ("UE4toVideo", "UE4AStoVideo")
            for ver in (tag, tag.upper())
        ))
        return {"name": names[0], "size": 0, "guess": True,
                "url": base + names[0], "urls": [base + n for n in names]}

    def _start_update(self, rel, asset):
        self._update_busy = True
        self._upd_total = int(asset.get("size") or 0)
        name = asset.get("name") or "update.zip"
        dst = os.path.join(ROOT, "runtime", "update", name)
        self.status.configure(text="正在下载 %s …" % rel["version"])
        self._show_prog(0, self._upd_total)

        def work():
            urls = asset.get("urls") or [asset.get("url")]
            last = None
            for u in urls:
                if not u:
                    continue
                try:
                    path, done, total = updater.download(
                        u, dst,
                        on_progress=lambda d, t: self._prog_async(d, t),
                        ua="%s/%s" % (APP_NAME, APP_VERSION))
                except Exception as exc:                   # noqa: BLE001
                    last = exc
                    continue
                self.root.after(0, lambda p=path, d=done: self._update_ready(p, rel, d))
                return
            self.root.after(0, lambda: self._update_failed("下载失败：%s" % last))

        threading.Thread(target=work, daemon=True).start()

    def _prog_async(self, done, total):
        try:
            self.root.after(0, self._show_prog, done, total)
        except Exception:
            pass

    def _show_prog(self, done, total):
        """百分比在上、字节在下：左 = 已下载，右 = 目标大小"""
        total = int(total or self._upd_total or 0)
        self.lbl_upd_pct.configure(text=("%d%%" % int(done * 100.0 / total)) if total else "")
        self.lbl_upd_bytes.configure(
            text="%s / %s" % (updater.human(done), updater.human(total) if total else "?"))
        if not self.upd_prog.winfo_ismapped():
            self.upd_prog.pack(side="left", padx=(int(10 * self.S), 0))

    def _hide_prog(self):
        """进度区只属于「正在下载」这一小段时间，其余时候整块藏起来"""
        try:
            self.upd_prog.pack_forget()
        except Exception:
            pass
        for lbl in (getattr(self, "lbl_upd_pct", None), getattr(self, "lbl_upd_bytes", None)):
            try:
                lbl.configure(text="")
            except Exception:
                pass

    def _update_failed(self, msg):
        self._update_busy = False
        self._hide_prog()
        self.status.configure(text="就绪")
        messagebox.showerror(
            "更新失败",
            "%s\n\n可以打开发布页手动下载：\nhttps://github.com/%s/releases"
            % (msg, UPDATE_REPO), parent=self.root)

    def _update_ready(self, path, rel, done):
        """下载完 → 校验包 → 起更新程序 → 自己退出"""
        ver = updater.zip_version(path)
        if not ver:
            self._update_failed("下载到的包不完整（读不到版本信息），已丢弃。")
            try:
                os.remove(path)
            except OSError:
                pass
            return
        if update_check.parse_version(ver) != update_check.parse_version(rel["version"]):
            self._update_failed("包里的版本是 %s，和发布页的 %s 对不上，已丢弃。"
                                % (ver, rel["version"]))
            return
        self.lbl_upd_pct.configure(text="100%")
        self._show_prog(done, done)
        self.status.configure(text="正在替换为新版本 %s，界面马上重启…" % rel["version"])
        try:
            updater.spawn_apply(path, ROOT, log_cb=self._trace)
        except Exception as exc:                            # noqa: BLE001
            self._update_failed("启动更新程序失败：%s" % exc)
            return
        # 给日志线程一点时间落盘，然后退出主进程（更新程序在等这个 pid 消失）
        self.root.after(700, self._quit_for_update)

    def _quit_for_update(self):
        try:
            self.root.destroy()
        except Exception:
            pass

    # ------------------------------------------------------------ 更新说明
    def _notes_ui(self):
        try:
            cfg = gui_server.read_json(gui_server.LOCAL_CFG) or {}
        except Exception:
            cfg = {}
        ui = cfg.get("ui")
        return ui if isinstance(ui, dict) else {}

    def _save_notes(self, mute=None):
        patch = {"notes_seen": APP_VERSION}
        if mute is not None:
            patch["notes_mute"] = bool(mute)
        try:
            gui_server.save_ui(patch)
        except Exception:
            pass

    def _notes_art(self, parent):
        """更新公告左侧的封面图。

        按缩放挑最接近的那张（208 / 312 / 416 宽，都是 ffmpeg 预缩好的）：
        Tk 的 subsample 只能整数倍，代码里硬缩一定糊。
        """
        target = 208.0 * self.S
        cands = [("notice_box.png", 208), ("notice_box_15.png", 312),
                 ("notice_box_2x.png", 416)]
        cands = [c for c in cands if _asset_file(c[0])]
        if not cands:
            return
        path = _asset_file(min(cands, key=lambda c: abs(c[1] - target))[0])
        try:
            img = tk.PhotoImage(file=path)
        except Exception:
            return
        self._notes_img = img          # Tk 不替我们留引用，回收了就变白框
        holder = tk.Frame(parent, bg="#dfe3e8")   # 1px 描边，纯图贴白底太突兀
        holder.pack(side="left")
        tk.Label(holder, image=img, bd=0, padx=1, pady=1,
                 highlightthickness=0).pack()

    def show_notes(self, force=False):
        """启动时的更新说明弹窗。

        默认每次启动都弹（和 MAA 的通知一样，摆在那儿给你看）；
        只有主动勾了「以后不再提示」才彻底不弹。
        notes_seen 只用来决定标题写「欢迎使用」还是「更新说明」。
        """
        items = RELEASE_NOTES.get(APP_VERSION)
        if not items:
            return
        ui = self._notes_ui()
        if not force and ui.get("notes_mute"):
            return

        first_time = not (ui.get("notes_seen") or "")
        banner = RELEASE_BANNERS.get(APP_VERSION)
        dlg = tk.Toplevel(self.root)
        dlg.title(("重大更新 · %s" % APP_VERSION) if banner else "更新说明")
        dlg.configure(bg=BG)
        dlg.transient(self.root)
        dlg.resizable(False, False)
        w = int(568 * self.S)

        top = tk.Frame(dlg, bg=BG)
        top.pack(fill="x", padx=int(18 * self.S), pady=(int(16 * self.S), int(10 * self.S)))
        # 封面图（更新公告的海报位）：缺图就退化成纯文字，不挡启动
        self._notes_art(top)
        col = tk.Frame(top, bg=BG)
        col.pack(side="left", fill="both", expand=True, padx=(int(16 * self.S), 0))
        mid = tk.Frame(col, bg=BG)
        mid.place(relx=0, rely=0.5, anchor="w")
        tk.Label(mid, text=("欢迎使用 · %s" if first_time else "更新说明 · %s") % APP_VERSION,
                 bg=BG, fg="#1f2328", font=("Microsoft YaHei UI", 13, "bold")).pack(anchor="w")
        tk.Label(mid, text="开发者 CYEK　·　AS / AM → MP4 批量导出",
                 bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(int(3 * self.S), 0))

        body_box = tk.Frame(dlg, bg=CARD)
        body_box.pack(fill="both", expand=True, padx=int(18 * self.S))
        inner = tk.Frame(body_box, bg=CARD, padx=int(14 * self.S), pady=int(12 * self.S))
        inner.pack(fill="both", expand=True)
        # 重大更新的大字报：通栏高亮条 + 黑体大字，先声夺人；普通版本不显示
        if banner:
            strip = tk.Frame(inner, bg="#fff1f0", highlightbackground="#f0b4b0",
                             highlightcolor="#f0b4b0", highlightthickness=1)
            strip.pack(fill="x", pady=(0, int(12 * self.S)))
            tk.Label(strip, text=banner, bg="#fff1f0", fg="#cf222e",
                     font=("Microsoft YaHei UI", 22, "bold")).pack(
                         anchor="center", pady=int(8 * self.S))
        # 每条一行「标签 · 正文」，正文用 Label 的 wraplength 折行：
        # Text 的宽度按字符 0 计算，中文会折得很难看，Label 这里是精确像素
        wrap_px = int(w - int(112 * self.S))
        colors = {"新增": "#1a7f37", "修复": "#b45309", "优化": "#1f6feb", "注意": "#b91c1c"}
        for kind, text in items:
            row = tk.Frame(inner, bg=CARD)
            row.pack(fill="x", anchor="w", pady=(0, int(9 * self.S)))
            tk.Label(row, text=kind, bg=CARD, fg=colors.get(kind, "#1f2328"),
                     font=("Microsoft YaHei UI", 10, "bold"), width=3,
                     anchor="nw").pack(side="left", anchor="n")
            tk.Label(row, text="·", bg=CARD, fg=MUTED,
                     font=("Microsoft YaHei UI", 10)).pack(side="left", anchor="n", padx=(int(2 * self.S), int(6 * self.S)))
            tk.Label(row, text=text, bg=CARD, fg="#424a53",
                     font=("Microsoft YaHei UI", 10), justify="left", anchor="w",
                     wraplength=wrap_px).pack(side="left", fill="x", expand=True)

        bar = tk.Frame(dlg, bg=BG)
        bar.pack(fill="x", padx=int(18 * self.S), pady=(int(8 * self.S), int(16 * self.S)))
        mute_var = tk.BooleanVar(value=bool(ui.get("notes_mute")))
        chk = tk.Checkbutton(bar, text="以后不再提示", variable=mute_var, bg=BG,
                             fg=MUTED, font=("Microsoft YaHei UI", 9), activebackground=BG,
                             selectcolor=BG, bd=0, highlightthickness=0)
        chk.pack(side="left")

        def close():
            self._save_notes(mute=bool(mute_var.get()))
            dlg.destroy()

        ttk.Button(bar, text="我知道了", style="Primary.TButton", command=close).pack(side="right")
        dlg.protocol("WM_DELETE_WINDOW", close)
        dlg.bind("<Return>", lambda _e: close())
        dlg.bind("<Escape>", lambda _e: close())
        dlg.update_idletasks()
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - dlg.winfo_width()) // 2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - dlg.winfo_height()) // 3)
        dlg.geometry("+%d+%d" % (x, y))
        dlg.grab_set()
        dlg.focus_set()

    def _poll(self):
        try:
            lines, nxt = gui_server.slice_log(self.last_log)
            self.last_log = nxt
            self._append_log(lines)
            running = gui_server.STATE.get("running")
            code = gui_server.STATE.get("code")
            if running:
                self._show_progress()
                self.btn_render.state(["disabled"])
                if not self.interrupting:
                    self.btn_interrupt.state(["!disabled"])
                # 边渲边出片：只在状态行记一笔，不抢前台
                for name in self._fresh_mp4():
                    if name in self.produced:
                        continue
                    self.produced.add(name)
                    self._alert_produced(name, len(self.produced),
                                         max(self.ready_count, len(self.produced)))
            else:
                self.btn_render.state(["!disabled"])
                self.btn_interrupt.state(["disabled"])
                # 收尾只做一次：STATE 里的 code 会一直留着，
                # 不设这道闸就会每 600ms 重扫一遍输出目录
                if code is not None and not self.batch_finished:
                    if code == 0:
                        self.pbar.configure(value=100)
                        # 收尾再扫一遍：进程退出和最后一个 mp4 落盘可能只差一拍
                        for name in self._fresh_mp4():
                            if name not in self.produced:
                                self.produced.add(name)
                    if not self.done_notified:
                        if self.interrupting:
                            self.done_notified = True
                            self._raise_window()   # 中断：交给汇总对话框领焦点，不响铃
                        else:
                            self._notify_done(code == 0)
                    self.batch_finished = True
                    self._batch_finished(code)
                if code is None and self.status.cget("text").startswith("渲染中"):
                    self.set_status("就绪")
        except Exception:
            pass
        self.root.after(600, self._poll)


def _request_stop():
    """关窗口时让编辑器里的渲染器尽早收尾，不留半截任务继续跑。"""
    try:
        ipc = os.path.join(ROOT, "runtime", "ipc")
        os.makedirs(ipc, exist_ok=True)
        with open(os.path.join(ipc, "stop.flag"), "w", encoding="utf-8") as fh:
            fh.write("stop")
    except Exception:
        pass


def pick_dir_cli():
    import tkinter as tk
    from tkinter import filedialog
    enable_dpi_awareness()
    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass
    path = filedialog.askdirectory(title="选择输出目录",
                                   initialdir=os.environ.get("AS_PICK_INITIAL") or None)
    root.destroy()
    if path:
        sys.stdout.write(path + "\n")
        sys.stdout.flush()
    return 0


def main(argv):
    if argv and argv[0] == "--apply-update":
        return updater.apply_cli(argv[1:])
    if argv and argv[0] == "--run":
        return run_script(argv[1], argv[2:])
    if argv and argv[0] == "--pickdir":
        return pick_dir_cli()
    if argv:
        # 关键护栏：不认识的参数绝不能开窗口，否则子进程被误当成交互启动会越开越多
        sys.stderr.write("unknown arguments: %r\n" % (argv,))
        return 2
    enable_dpi_awareness()      # 必须在 tk.Tk() 之前，否则字会被系统位图放大
    # 覆盖安装新版后，上一版多出来的文件（旧 exe、旧脚本、渲染临时帧）在这里清掉；
    # 只按 manifest 差集删，用户自己放的东西不碰，失败也不影响启动
    try:
        removed = selfclean.clean(ROOT)
        if removed:
            log_line = "cleaned %d old file(s): %s" % (
                len(removed), ", ".join(removed[:8]))
            try:
                log_dir = os.path.join(ROOT, "runtime", "logs")
                os.makedirs(log_dir, exist_ok=True)
                with open(os.path.join(log_dir, "gui_trace.log"),
                          "a", encoding="utf-8") as fh:
                    fh.write("%s %s\n" % (time.strftime("%H:%M:%S"), log_line))
            except Exception:
                pass
    except Exception:
        pass
    root = tk.Tk()
    _ico = _icon_file()
    if _ico:
        try:
            root.iconbitmap(default=_ico)
        except Exception:
            pass
    App(root)
    root.mainloop()
    clean_thumb_cache()
    _request_stop()
    proc = getattr(gui_server, "PROC", None)
    if proc is not None and proc.poll() is None:
        # 连它下面的 ffmpeg 一起收掉，否则关窗后还有进程占着输出文件
        gui_server.kill_tree(proc.pid)
    return 0


def _fatal(exc):
    """打包成窗口程序后没有控制台，出错要弹窗，否则只会静默退出。"""
    import traceback
    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    try:
        with open(os.path.join(ROOT, "runtime", "desktop_error.log"), "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    except Exception:
        pass
    title = "UE4toVideo · 启动失败"
    if len(sys.argv) > 1 and sys.argv[1] == "--run":
        title = "UE4toVideo · 运行出错（%s）" % (sys.argv[2] if len(sys.argv) > 2 else "任务")
    try:
        from tkinter import messagebox
        messagebox.showerror(title, text[-1200:])
    except Exception:
        pass


if __name__ == "__main__":
    try:
        code = main(sys.argv[1:])
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        _fatal(exc)
        code = 1
    sys.exit(code)
