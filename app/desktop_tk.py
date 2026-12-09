# -*- coding: utf-8 -*-
"""AS 批量渲染 · 桌面窗口（tkinter，纯标准库）

界面结构沿用网页版：任务列表 / 机位预设与参数 / 输出目录 / 日志。
窗口可任意拉伸，各区域按比例伸缩；参数旁有 ? 悬停说明。

  AS渲染工具.exe                  开窗口
  AS渲染工具.exe --run <脚本> ...  在打包环境里执行 .py（内部子进程用）
"""
import os
import sys

FROZEN = bool(getattr(sys, "frozen", False))
ROOT = os.path.dirname(os.path.abspath(sys.executable)) if FROZEN \
    else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUNDLE = getattr(sys, "_MEIPASS", ROOT)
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
        return code if isinstance(code, int) else (0 if code is None else 1)
    return 0


# ---------------------------------------------------------------- 界面

import json
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import gui_server

FONT = ("Microsoft YaHei UI", 9)
MONO = ("Consolas", 9)
BG = "#f6f7f9"
CARD = "#ffffff"
LINE = "#e5e7eb"
MUTED = "#6b7280"
ACCENT = "#1668dc"
OK = "#12805c"
WARN = "#b45309"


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


class App:
    def __init__(self, root):
        self.root = root
        self.tasks = []
        self.job = ""
        self.last_log = 0
        self.preset_id = ""
        self.preset_widgets = {}
        self.presets = self._load_presets()

        root.title("AS 渲染工具")
        root.geometry("1180x840")
        root.minsize(900, 560)
        root.configure(bg=BG)
        self._init_style()
        self._build()
        self._apply_preset(self.presets[0] if self.presets else None)
        self._load_config()
        self.root.after(600, self._poll)
        self.root.after(400, self._auto_load)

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
        style.configure("BgMuted.TLabel", background=BG, foreground=MUTED, font=("Microsoft YaHei UI", 9))
        style.configure("H1.TLabel", background=CARD, font=("Microsoft YaHei UI", 13, "bold"))
        style.configure("H2.TLabel", background=CARD, font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("TButton", font=FONT, padding=(10, 4))
        style.configure("Primary.TButton", font=FONT, padding=(16, 6))
        style.map("Primary.TButton",
                  background=[("!disabled", ACCENT), ("disabled", "#9dbdf0")],
                  foreground=[("!disabled", "#ffffff"), ("disabled", "#ffffff")])
        style.configure("Chip.TButton", font=("Microsoft YaHei UI", 9), padding=(10, 3))
        style.configure("Treeview", font=FONT, rowheight=24, background=CARD,
                        fieldbackground=CARD, borderwidth=0)
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9), foreground=MUTED)
        style.configure("TEntry", font=FONT, fieldbackground="#ffffff")
        style.configure("TCombobox", font=FONT)
        style.configure("TCheckbutton", background=CARD, font=FONT)
        style.configure("TLabelframe", background=CARD, borderwidth=1, relief="solid")
        style.configure("TLabelframe.Label", background=BG, foreground="#1f2328",
                        font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("TFloat.TFrame", background=CARD)

    def _card(self, parent, pad=12):
        outer = tk.Frame(parent, bg=LINE, bd=0)
        inner = tk.Frame(outer, bg=CARD, padx=pad, pady=pad)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        return outer, inner

    # ------------------------------------------------------------ 布局
    def _build(self):
        root = self.root
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)   # 任务列表

        pad = tk.Frame(root, bg=BG, padx=14, pady=12)
        pad.grid(row=0, column=0, rowspan=6, sticky="nsew")
        pad.columnconfigure(0, weight=1)
        pad.rowconfigure(1, weight=2)
        pad.rowconfigure(4, weight=3)
        self.pad = pad

        # ---- 标题行
        head = tk.Frame(pad, bg=BG)
        head.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        head.columnconfigure(1, weight=1)
        tk.Label(head, text="AS 批量渲染", bg=BG, fg="#1f2328",
                 font=("Microsoft YaHei UI", 14, "bold")).grid(row=0, column=0, sticky="w")
        tk.Label(head, text="Animation Sequence → MP4 · UE 4.26", bg=BG, fg=MUTED,
                 font=FONT).grid(row=1, column=0, sticky="w")
        self.btn_load = ttk.Button(head, text="读取选中 AS", command=self.load_selection)
        self.btn_load.grid(row=0, column=2, rowspan=2, sticky="e")

        # ---- 任务列表
        task_outer, task = self._card(pad)
        task_outer.grid(row=1, column=0, sticky="nsew")
        task.columnconfigure(0, weight=1)
        task.rowconfigure(1, weight=1)
        self.task_hint = ttk.Label(task, text="先在 Content Browser 里 Ctrl 多选 AS，再点右上角读取",
                                   style="Muted.TLabel")
        self.task_hint.grid(row=0, column=0, sticky="w", pady=(0, 6))
        cols = ("no", "name", "dur", "frames", "mesh", "state")
        tree_box = tk.Frame(task, bg=CARD)
        tree_box.grid(row=1, column=0, sticky="nsew")
        tree_box.columnconfigure(0, weight=1)
        tree_box.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(tree_box, columns=cols, show="headings", selectmode="none")
        for key, title, width, anchor, stretch in (
                ("no", "#", 40, "center", False),
                ("name", "AS 名称", 380, "w", True),
                ("dur", "时长", 80, "e", False),
                ("frames", "帧数", 60, "e", False),
                ("mesh", "Mesh", 180, "w", True),
                ("state", "状态", 90, "center", False)):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor=anchor, stretch=stretch)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(tree_box, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.tag_configure("bad", foreground=WARN)
        self.tree.tag_configure("ok", foreground="#1f2328")

        # ---- 机位
        cam_outer, cam = self._card(pad)
        cam_outer.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        cam.columnconfigure(0, weight=1)
        cam_head = tk.Frame(cam, bg=CARD)
        cam_head.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(cam_head, text="机位", style="H2.TLabel").pack(side="left")
        ttk.Label(cam_head, text="  鼠标停在参数旁的 ? 上看说明", style="Muted.TLabel").pack(side="left")

        chips = tk.Frame(cam, bg=CARD)
        chips.grid(row=1, column=0, sticky="ew")
        self.chip_box = chips

        fields = tk.Frame(cam, bg=CARD)
        fields.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        for i in range(4):
            fields.columnconfigure(i, weight=1)
        self.v_az = tk.StringVar(value="60")
        self.v_el = tk.StringVar(value="8")
        self.v_fov = tk.StringVar(value="45")
        self.v_margin = tk.StringVar(value="1.4")
        self._field(fields, 0, "方位角 az", self.v_az,
                    "相机绕角色的水平角度，0 = 正对模型正面\n0 = 正面 / 90 = 纯侧面 / ±180 = 背面\n60 = 正面偏 60° 的 3/4 侧前视角（默认，接近 UE 预览视口）\n模型自身正面若不在 -X，由配置 camera.az_offset_deg 补偿，界面上不用管")
        self._field(fields, 1, "仰角 el", self.v_el,
                    "相机抬高的角度\n0 = 平视\n8 = 轻微俯视（默认）\n35 以上 = 接近从头顶看\n负值 = 仰视")
        self._field(fields, 2, "视野角 fov", self.v_fov,
                    "等于换焦距\n越大越广角：角色更小、近大远小更夸张\n越小越长焦：角色更大、透视更平\n默认 45")
        self._field(fields, 3, "留白 margin", self.v_margin,
                    "在「刚好装下角色」的距离上再乘的倍数\n1.0 = 恰好贴边\n1.4 = 四周留 40%（默认）\n想放大角色优先调这个，它不改变透视")

        toggles = tk.Frame(cam, bg=CARD)
        toggles.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(toggles, text="机位模式", style="Muted.TLabel").pack(side="left", padx=(0, 8))
        self.v_mode = tk.StringVar(value="inplace")
        mode_tip = ("三种模式的区别只在「角色要不要被拉回原点」和「相机动不动」：\n"
                    "· 原地表演：相机固定，角色每帧被拉回原点 → 背景不动、角色也不位移，"
                    "最容易看清肢体动作，等同于双击 AS 的预览视口（默认）\n"
                    "· 保留位移：相机固定，角色按根位移真实跑动 → 能看出位移和走位，但角色可能跑出画\n"
                    "· 跟随视角：相机每帧重新取景 → 角色大小位置恒定，只适合看循环动作")
        for val, text in (("inplace", "原地表演"), ("raw", "保留位移"), ("follow", "跟随视角")):
            rb = ttk.Radiobutton(toggles, text=text, value=val, variable=self.v_mode,
                                 command=self._clear_preset)
            rb.pack(side="left", padx=(0, 10))
            ToolTip(rb, mode_tip)
        q3 = tk.Label(toggles, text="?", bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 8),
                      cursor="hand2")
        q3.pack(side="left")
        ToolTip(q3, mode_tip)

        # ---- 输出目录
        out_outer, out = self._card(pad)
        out_outer.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        out.columnconfigure(0, weight=1)
        head2 = tk.Frame(out, bg=CARD)
        head2.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 6))
        ttk.Label(head2, text="输出目录", style="H2.TLabel").pack(side="left")
        ttk.Label(head2, text="  渲染出的 mp4 存到这里，不存在会自动创建；同名文件直接覆盖",
                  style="Muted.TLabel").pack(side="left")
        self.v_out = tk.StringVar(value="")
        self.entry_out = ttk.Entry(out, textvariable=self.v_out, font=("Consolas", 9))
        self.entry_out.grid(row=1, column=0, sticky="ew", ipady=2)
        ttk.Button(out, text="浏览…", command=self.pick_dir).grid(row=1, column=1, padx=(8, 0))
        ttk.Button(out, text="打开", command=self.open_out).grid(row=1, column=2, padx=(6, 0))
        self.out_hint = tk.Label(out, text="", bg=CARD, fg="#d14343", font=("Microsoft YaHei UI", 8),
                                 anchor="w", justify="left")
        self.out_hint.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(5, 0))

        # ---- 状态 + 渲染
        actions = tk.Frame(pad, bg=BG)
        actions.grid(row=5, column=0, sticky="ew", pady=(10, 8))
        actions.columnconfigure(1, weight=1)
        self.dot = tk.Label(actions, text="●", bg=BG, fg="#c9ced6", font=("Microsoft YaHei UI", 10))
        self.dot.grid(row=0, column=0, sticky="w")
        self.status = tk.Label(actions, text="就绪", bg=BG, fg=MUTED, font=FONT)
        self.status.grid(row=0, column=1, sticky="w", padx=(4, 0))
        self.v_size = tk.StringVar(value="1280×720")
        ttk.Label(actions, text="分辨率", style="BgMuted.TLabel").grid(row=0, column=2, padx=(0, 6))
        self.cmb_size = ttk.Combobox(actions, textvariable=self.v_size, width=12, state="readonly",
                                     values=("1920×1080", "1280×720", "960×540"))
        self.cmb_size.grid(row=0, column=3, padx=(0, 12))
        self.v_fps = tk.StringVar(value="30")
        ttk.Label(actions, text="帧率", style="BgMuted.TLabel").grid(row=0, column=4, padx=(0, 6))
        self.cmb_fps = ttk.Combobox(actions, textvariable=self.v_fps, width=5, state="readonly",
                                    values=("60", "30", "24"))
        self.cmb_fps.grid(row=0, column=5, padx=(0, 12))
        ToolTip(self.cmb_size, "1280×720 是预览档，比 1080p 快约 4 倍\n要看细节再切 1920×1080")
        ToolTip(self.cmb_fps, "帧率越低帧数越少、渲染越快\n对轨看动作 30 够用，60 只在高速动作上有差别")
        self.btn_render = ttk.Button(actions, text="开始渲染", style="Primary.TButton",
                                     command=self.start_render)
        self.btn_render.grid(row=0, column=6)
        # 进度条：日志被缓冲或渲染慢的时候，靠它证明还活着
        self.pbar = ttk.Progressbar(actions, mode="determinate", maximum=100, value=0)
        self.pbar.grid(row=1, column=1, columnspan=6, sticky="ew", pady=(6, 0))

        # ---- 日志（放在 actions 之上？修正行号：日志占 row 4）
        log_outer, log = self._card(pad)
        log_outer.grid(row=4, column=0, sticky="nsew", pady=(10, 0))
        log.columnconfigure(0, weight=1)
        log.rowconfigure(1, weight=1)
        ttk.Label(log, text="日志", style="H2.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 6))
        self.log_text = tk.Text(log, font=MONO, bg="#0f1115", fg="#d6dae1", bd=0,
                                insertbackground="#d6dae1", wrap="word", padx=10, pady=8,
                                height=8, state="disabled")
        self.log_text.grid(row=1, column=0, sticky="nsew")
        logsb = ttk.Scrollbar(log, orient="vertical", command=self.log_text.yview)
        logsb.grid(row=1, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=logsb.set)

        # 让日志区在竖直方向随窗口伸缩
        pad.rowconfigure(4, weight=1)
        self.root.rowconfigure(0, weight=1)

        self._build_chips()

    def _field(self, parent, col, label, var, tip):
        box = tk.Frame(parent, bg=CARD)
        box.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 8, 0))
        head = tk.Frame(box, bg=CARD)
        head.pack(anchor="w")
        lbl = tk.Label(head, text=label, bg=CARD, fg=MUTED, font=FONT)
        lbl.pack(side="left")
        q = tk.Label(head, text="?", bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 8),
                     cursor="hand2")
        q.pack(side="left", padx=(4, 0))
        ToolTip(q, tip)
        ToolTip(lbl, tip)
        e = ttk.Entry(box, textvariable=var, font=("Consolas", 9))
        e.pack(fill="x", pady=(3, 0), ipady=2)
        var.trace_add("write", lambda *_: self._clear_preset())

    def _build_chips(self):
        for w in self.chip_box.winfo_children():
            w.destroy()
        self.preset_widgets = {}
        for p in self.presets:
            b = ttk.Button(self.chip_box, text=p.get("label") or p.get("id"),
                           style="Chip.TButton",
                           command=lambda pp=p: self._apply_preset(pp))
            b.pack(side="left", padx=(0, 6), pady=2)
            if p.get("tip"):
                ToolTip(b, p["tip"])
            self.preset_widgets[p.get("id")] = b
        self._mark_preset()

    def _mark_preset(self):
        for pid, btn in self.preset_widgets.items():
            try:
                btn.state(["pressed"] if pid == self.preset_id else ["!pressed"])
            except Exception:
                pass

    def _clear_preset(self, *_):
        if self.preset_id:
            self.preset_id = ""
            self._mark_preset()

    def _apply_preset(self, p):
        if not p:
            return
        self.preset_id = p.get("id") or ""
        self.v_az.set(str(p.get("az", 60)))
        self.v_el.set(str(p.get("el", 8)))
        self.v_fov.set(str(p.get("fov", 45)))
        self.v_margin.set(str(p.get("margin", 1.4)))
        mode = "follow" if p.get("follow") else ("raw" if p.get("raw") else "inplace")
        self.v_mode.set(mode)
        # trace 会把 preset 清掉，重新标记回来
        self.preset_id = p.get("id") or ""
        self._mark_preset()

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
        return [{"id": "default", "label": "默认", "az": 60, "el": 8, "fov": 45,
                 "margin": 1.4, "raw": False, "follow": False,
                 "tip": "固定机位 + 角色原地表演，等同于 UE 预览视口"}]

    def _load_config(self):
        try:
            cfg = gui_server.load_cfg()
        except Exception:
            return
        # 输出目录只在用户自己选过之后才回填；首次启动是空的，
        # 且绝不默认到仓库里的 runtime/output —— 渲染产物不该落进 git 工作区
        try:
            out_dir = gui_server.load_user_cfg().get("output_dir") or ""
        except Exception:
            out_dir = ""
        if out_dir and not gui_server.inside_repo(out_dir):
            self.v_out.set(out_dir.replace("\\", "/"))
            self.out_hint.configure(text="同名 mp4 会被覆盖（渲染前会再确认一次）", fg=MUTED)
        else:
            self.v_out.set("")
            self.out_hint.configure(
                text="首次渲染前必须先选一个输出目录，且不能选工具目录内部（会污染 git 提交）",
                fg="#d14343")
        # 分辨率/帧率保持界面默认（720p30 预览档），不再被配置文件覆盖，
        # 否则每次启动都会被拉回 1080p60，慢得让人以为卡死

    # ------------------------------------------------------------ 动作
    def set_status(self, text, kind=""):
        color = {"run": ACCENT, "ok": OK, "err": "#d14343"}.get(kind, "#c9ced6")
        self.status.configure(text=text, fg=MUTED if kind == "" else color)
        self.dot.configure(fg=color)

    def _auto_load(self):
        # 编辑器没开也没关系：读取会快速失败并把原因写在提示行
        self.load_selection()

    def load_selection(self):
        self.btn_load.state(["disabled"])
        self.btn_load.configure(text="读取中…")
        self.task_hint.configure(text="正在让 UE 读取 Content Browser 选中项")
        self.set_status("读取选中项…", "run")

        def work():
            payload, err = gui_server.collect_selection()
            self.root.after(0, lambda: self._selection_done(payload, err))

        threading.Thread(target=work, daemon=True).start()

    def _selection_done(self, payload, err):
        self.btn_load.state(["!disabled"])
        self.btn_load.configure(text="读取选中 AS")
        if err:
            self.task_hint.configure(text="读取失败：%s" % err.splitlines()[0][:80])
            self.set_status("读取失败", "err")
            self.tasks = []
            self._render_tasks()
            return
        self.tasks = payload.get("tasks", [])
        self.job = os.path.join(gui_server.JOBS, "latest.json")
        ready = [t for t in self.tasks if t.get("status") == "ready" and t.get("mesh")]
        self.task_hint.configure(text="共 %d 个，可渲染 %d 个" % (len(self.tasks), len(ready)))
        self._render_tasks()
        self.set_status("就绪")

    def _render_tasks(self):
        self.tree.delete(*self.tree.get_children())
        if not self.tasks:
            self.tree.insert("", "end", values=("", "没有读到选中项", "", "", "", ""))
            return
        for i, t in enumerate(self.tasks, 1):
            ok = t.get("status") == "ready" and t.get("mesh")
            mesh = (t.get("mesh") or "").split(".")[-1].split("/")[-1]
            label = "就绪" if ok else ("无 Mesh" if t.get("status") == "no_mesh"
                                       else (t.get("status") or "跳过"))
            name = t.get("as_name") or ""
            notes = "；".join(t.get("notes") or [])
            if notes:
                name = "%s（%s）" % (name, self._translate(notes))
            self.tree.insert("", "end", tags=("ok" if ok else "bad",),
                             values=(i, name, "%.3fs" % (t.get("duration_sec") or 0),
                                     t.get("frames_at_60") or "—", mesh, label))

    @staticmethod
    def _translate(note):
        low = note.lower()
        if "no skeletal mesh" in low:
            return "找不到骨骼对应的 Mesh"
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
                messagebox.showerror("输出目录不可用", err, parent=self.root)
            else:
                self.v_out.set(path)
                self.out_hint.configure(text="同名 mp4 会被覆盖（渲染前会再确认一次）", fg=MUTED)
                try:
                    gui_server.save_user_cfg({"output_dir": path})
                except Exception:
                    pass
        self.root.lift()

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
        ready = [t for t in self.tasks if t.get("status") == "ready" and t.get("mesh")]
        if not self.tasks:
            self.set_status("先点右上角「读取选中 AS」", "err")
            return
        if not ready:
            self.set_status("选中的动画都缺 Mesh，无法渲染", "err")
            return
        if not self.job:
            self.set_status("先点右上角「读取选中 AS」", "err")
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
        ok, msg = gui_server.start_render(params)
        if not ok:
            self.set_status(msg, "err")
            return
        self.btn_render.state(["disabled"])
        self.last_log = 0
        self._clear_log()
        self.pbar.configure(value=0)
        self.set_status("渲染中…", "run")

    def _clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _append_log(self, lines):
        if not lines:
            return
        at_bottom = True
        try:
            at_bottom = self.log_text.yview()[1] > 0.995
        except Exception:
            pass
        self.log_text.configure(state="normal")
        self.log_text.insert("end", "\n".join(lines) + "\n")
        self.log_text.configure(state="disabled")
        if at_bottom:
            self.log_text.see("end")

    def _show_progress(self):
        """用编辑器写的 status.json 显示进度，不依赖日志是否刷出来。"""
        try:
            prog = gui_server.render_progress()
        except Exception:
            prog = {}
        if not prog or not prog.get("task_count"):
            self.set_status("渲染中…", "run")
            return
        ti = prog["task_index"] + 1
        tc = prog["task_count"]
        fr = prog["frame"]
        fc = max(1, prog["frame_count"])
        phase = {"export": "导出帧", "render": "渲染", "measure": "测量"}.get(prog["phase"],
                                                                     prog["phase"] or "渲染")
        overall = ((ti - 1) + min(1.0, fr / fc)) / tc
        self.pbar.configure(value=overall * 100)
        self.set_status("第 %d/%d 个 · %s · %s %d/%d 帧 · 总进度 %d%%"
                        % (ti, tc, prog["task_name"], phase, fr, fc, overall * 100), "run")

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
            else:
                self.btn_render.state(["!disabled"])
                if code == 0:
                    self.pbar.configure(value=100)
                    self.set_status("完成", "ok")
                elif code is None:
                    if self.status.cget("text").startswith("渲染中"):
                        self.set_status("就绪")
                else:
                    self.set_status("结束，退出码 %s" % code, "err")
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
    if argv and argv[0] == "--run":
        return run_script(argv[1], argv[2:])
    if argv and argv[0] == "--pickdir":
        return pick_dir_cli()
    if argv:
        # 关键护栏：不认识的参数绝不能开窗口，否则子进程被误当成交互启动会越开越多
        sys.stderr.write("unknown arguments: %r\n" % (argv,))
        return 2
    root = tk.Tk()
    try:
        root.iconbitmap(default="")
    except Exception:
        pass
    App(root)
    root.mainloop()
    _request_stop()
    proc = getattr(gui_server, "PROC", None)
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            pass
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
    try:
        from tkinter import messagebox
        messagebox.showerror("AS 渲染工具 · 启动失败", text[-1200:])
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
