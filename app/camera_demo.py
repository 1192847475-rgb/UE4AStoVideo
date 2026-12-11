# -*- coding: utf-8 -*-
"""机位原理演示（tkinter Canvas 动画，纯标准库）

点机位参数旁的 ? 打开：白底画布上用点、线、面和角度弧解释
方位角 / 仰角 / 视野角 / 留白 / 机位模式，比纯文字直观。

坐标全部现算：固定一个虚拟观察点（正前偏左上方），把世界坐标正交投影到画布，
再用 create_line / create_polygon / create_oval 画出来。不依赖任何第三方库。
"""
import math
import tkinter as tk

WHITE = "#ffffff"
INK = "#1f2328"
MUTED = "#6b7280"
GRID = "#eef1f6"
GRID_HI = "#dde3ec"
X_AXIS = "#e03131"
Y_AXIS = "#2f9e44"
Z_AXIS = "#1971c2"
CAM = "#1668dc"
CAM_SOFT = "#9dc0f5"
ARC_AZ = "#f08c00"
ARC_EL = "#9c36b5"
FRAME_LINE = "#1668dc"
FRAME_FILL = "#f6faff"
CHAR = "#343a40"
SHADOW = "#e9edf3"
PATH = "#adb5bd"

FONT = "Microsoft YaHei UI"

TEXTS = {
    "az": ("方位角 az · 相机绕角色转多少度",
           "0° = 正对角色正面 · 90° = 纯侧面 · ±180° = 背面 · 60° ≈ 3/4 侧前",
           "橙色弧线就是方位角：相机在地面上绕着角色走的那段角度。"),
    "el": ("仰角 el · 相机抬高多少度",
           "0° = 平视 · 8° = 轻微俯视（默认）· 35° 以上 ≈ 从头顶往下看 · 负值 = 仰视",
           "紫色弧线是仰角：相机在竖直方向抬起的高度角，越大越接近俯视。"),
    "fov": ("视野角 fov · 镜头广角 / 长焦",
            "越大越广角：同一距离装下更多、角色显得更小 · 越小越长焦：角色更大、透视更平",
            "蓝色虚线方框就是画面边界：fov 变大时框变宽，角色在框里占比变小。"),
    "margin": ("留白 margin · 相机退远多少（半径 r 变化）",
               "1.0 = 角色恰好贴边 · 1.6 = 四周留 60%（默认）· 数值越大相机退得越远",
               "视野角不动，相机沿视线前后移动：r 变大 = 退远 = 画面框变大 = 角色占比变小。"),
    "preset": ("机位预设 · 一键套用常用机位",
               "对齐预览 / 3/4 侧前 / 纯侧面 / 俯视 / 特写 —— 每个预设就是一组 az·el·fov·margin",
               "相机在几个预设之间移动，虚线框是取景范围：框里的角色占比就是成片里的样子。"),
    "mode": ("机位模式 · 角色要不要被拉回原点",
             "保留位移 = 与 Persona 预览一致 · 原地表演 = 只看肢体动作 · 跟随视角 = 画面跟着角色走",
             "三种模式循环演示：看画面框里的角色是怎么跑的、相机有没有跟着。"),
}


# 预设演示用到的几档：和 config/camera_presets.json 里的代表档一致
PRESETS = (
    ("对齐预览", 0.0, 8.0, 90.0, 1.6),
    ("3/4 侧前", 60.0, 8.0, 90.0, 1.6),
    ("纯侧面", 90.0, 8.0, 90.0, 1.6),
    ("俯视", 0.0, 35.0, 90.0, 1.6),
    ("特写", 0.0, 8.0, 32.0, 1.1),
)

# 每个预设的演示都从这一档出发（对齐 Persona 预览的默认参数）
DEFAULT_LABEL = "对齐预览"
DEFAULT_PARAMS = (0.0, 8.0, 90.0, 1.6)
SIDE_LABEL = "3/4 侧前"
MODE_NAMES = ("保留位移", "原地表演", "跟随视角")


def _smooth(x):
    """0..1 之间的平滑过渡（smoothstep），切换预设时不会突然跳"""
    x = max(0.0, min(1.0, x))
    return x * x * (3.0 - 2.0 * x)


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _norm(a):
    n = math.sqrt(_dot(a, a)) or 1.0
    return (a[0] / n, a[1] / n, a[2] / n)


class CameraDemo(tk.Toplevel):
    """一个演示窗口 = 一块白底画布 + 标题 + 底部说明。"""

    _open = {}

    # ------------------------------------------------------------ 构造
    def __init__(self, master, kind, values=None):
        tk.Toplevel.__init__(self, master)
        # kind 允许带后缀区分"同一个模块、不同预设"：
        #   preset:top = 俯视这一档的演示   mode:1 = 固定演「原地表演」
        # 不带后缀的就是原来那个通用演示
        self.kind_raw = kind
        self.values = values or {}
        head, _, tail = kind.partition(":")
        self.kind = head if head in TEXTS else "az"
        self.pin_mode = int(tail) if (self.kind == "mode" and tail.isdigit()) else None
        # 模式演示改成手动翻页：这里记当前是第几种，不再按时间自动轮播
        self.mode_idx = self.pin_mode if self.pin_mode is not None else 0
        self.label = self.values.get("label") or ""
        self.target = None
        if self.kind == "preset":
            t = self.values.get("target")
            try:
                if t and len(t) == 4:
                    self.target = tuple(float(x) for x in t)
            except (TypeError, ValueError):
                self.target = None
        self.S = max(1.0, min(2.0, float(master.winfo_fpixels("1i")) / 96.0))
        self.W = int(700 * self.S)
        self.H = int(396 * self.S)
        self.title("机位原理演示")
        self.configure(bg=WHITE)
        self.resizable(False, False)
        self.transient(master)
        self.attributes("-topmost", True)
        self._job = None
        self._t = 0.0

        title, sub, footer = self._header()
        head = tk.Frame(self, bg=WHITE, padx=int(16 * self.S), pady=int(11 * self.S))
        head.pack(fill="x")
        self.lbl_title = tk.Label(head, text=title, bg=WHITE, fg=INK,
                                  font=(FONT, 12, "bold"), anchor="w")
        self.lbl_title.pack(fill="x")
        self.lbl_sub = tk.Label(head, text=sub, bg=WHITE, fg=MUTED, font=(FONT, 9),
                                anchor="w", justify="left")
        self.lbl_sub.pack(fill="x", pady=(int(3 * self.S), 0))

        self.c = tk.Canvas(self, width=self.W, height=self.H, bg=WHITE,
                           highlightthickness=0)
        self.c.pack(padx=int(12 * self.S), pady=0)

        # 模式演示：只有这一档才给「上一个 / 下一个」，其他参数的演示是连续动画
        self.btn_prev = self.btn_next = None

        foot = tk.Frame(self, bg=WHITE, padx=int(16 * self.S), pady=int(9 * self.S))
        foot.pack(fill="x")
        self.lbl_foot = tk.Label(foot, text=footer, bg=WHITE, fg=MUTED, font=(FONT, 9),
                                 anchor="w", justify="left", wraplength=self.W)
        self.lbl_foot.pack(fill="x")

        if self.kind == "mode":
            self._build_nav()

        self.ox = self.W * 0.46
        self.oy = self.H * 0.63
        self.k = 1.15 * self.S          # 一个世界单位 = 多少像素
        self._setup_view()
        self._place_near_mouse()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", lambda _e: self._close())
        self._tick()

    def _header(self):
        """标题 / 副标题 / 底部说明：按具体预设、具体模式分别写，不写笼统的一句"""
        title, sub, footer = TEXTS[self.kind]
        if self.kind == "preset" and self.target:
            taz, tel, tfov, tmar = self.target
            label = self.label or "这个预设"
            title = "机位预设 · %s" % label
            if self._is_default_slot():
                sub = ("这一档就是默认参数（和「%s」完全相同）：az %.0f · el %.0f · fov %.0f · 留白 %.2f"
                       % ((DEFAULT_LABEL,) + DEFAULT_PARAMS))
                footer = ("镜头一动没动，所以演示反过来走：从 3/4 侧前退回正面。"
                          "虚线方框 = 成片取景范围。")
            else:
                sub = ("从「%s」（默认 az %.0f · el %.0f · fov %.0f · 留白 %.2f）走到这一档"
                       "（az %.0f · el %.0f · fov %.0f · 留白 %.2f）"
                       % ((DEFAULT_LABEL,) + DEFAULT_PARAMS + (taz, tel, tfov, tmar)))
                changed = []
                if abs(taz - DEFAULT_PARAMS[0]) > 0.5:
                    changed.append("方位角 %.0f°" % taz)
                if abs(tel - DEFAULT_PARAMS[1]) > 0.5:
                    changed.append("仰角 %.0f°" % tel)
                if abs(tfov - DEFAULT_PARAMS[2]) > 0.5:
                    changed.append("视野角 %.0f°" % tfov)
                if abs(tmar - DEFAULT_PARAMS[3]) > 0.02:
                    changed.append("留白 %.2f" % tmar)
                footer = ("和默认相比只改了：%s。预设没有魔法，就是把这几项一次性填好。"
                          "虚线方框 = 成片取景范围，框里的角色占比就是成片里的样子。"
                          % ("、".join(changed) if changed else "没有改参数"))
        elif self.kind == "mode":
            i = max(0, min(len(MODE_NAMES) - 1, self.mode_idx))
            title = "机位模式 · %s" % MODE_NAMES[i]
            sub = ("相机固定，角色按根位移真实跑动 → 与双击 AS 打开的 Persona 预览一致"
                   if i == 0 else
                   ("相机固定，角色每帧被拉回原点踏步 → 看不到位移，只看得到肢体动作"
                    if i == 1 else
                    "相机每帧跟着角色重新取景 → 角色在画面里的大小和位置恒定"))
            footer = ("虚线方框 = 成片取景范围，框里的角色占比就是成片里的样子。"
                      "用下面的按钮切换三种模式，不会自己往下滚动。")
        return title, sub, footer

    # ------------------------------------------------------------ 翻页（模式演示）
    def _build_nav(self):
        nav = tk.Frame(self, bg=WHITE, padx=int(16 * self.S), pady=int(2 * self.S))
        nav.pack(fill="x", pady=(0, int(10 * self.S)))
        self.btn_prev = self._nav_button(nav, "← 上一个", -1)
        self.btn_prev.pack(side="left")
        self.btn_next = self._nav_button(nav, "下一个 →", +1)
        self.btn_next.pack(side="right")
        self._sync_nav()

    def _nav_button(self, parent, text, delta):
        b = tk.Button(parent, text=text, command=lambda: self._step(delta),
                      bg="#eef1f6", fg=INK, activebackground="#dfe6f0",
                      activeforeground=INK, font=(FONT, 9, "bold"),
                      relief="flat", bd=0, highlightthickness=0,
                      padx=int(14 * self.S), pady=int(5 * self.S),
                      cursor="hand2", disabledforeground="#b6bcc6")
        return b

    def _step(self, delta):
        i = self.mode_idx + delta
        if 0 <= i < len(MODE_NAMES):
            self._apply_mode(i)

    def _apply_mode(self, i):
        self.mode_idx = i
        title, sub, footer = self._header()
        self.lbl_title.configure(text=title)
        self.lbl_sub.configure(text=sub)
        self.lbl_foot.configure(text=footer)
        self._sync_nav()

    def _sync_nav(self):
        """第一档只能往后翻，最后一档只能往前翻"""
        if self.btn_prev is None:
            return
        for btn, off in ((self.btn_prev, self.mode_idx <= 0),
                         (self.btn_next, self.mode_idx >= len(MODE_NAMES) - 1)):
            try:
                btn.configure(state="disabled" if off else "normal")
            except Exception:
                pass

    def _is_default_slot(self):
        """目标预设和默认参数完全相同（对齐预览 / 原地表演 / 跟随视角这几个镜头没动）"""
        if not self.target:
            return False
        return all(abs(self.target[i] - DEFAULT_PARAMS[i]) < 0.05 for i in range(4))

    def _setup_view(self):
        """固定观察点：正前偏左、抬高 22°，正交投影（相当于无限远的长焦镜头）"""
        vaz, vel = math.radians(-52.0), math.radians(22.0)
        eye = (1200.0 * math.cos(vel) * math.cos(vaz),
               1200.0 * math.cos(vel) * math.sin(vaz),
               1200.0 * math.sin(vel))
        self.eye = eye
        self.fwd = _norm((-eye[0], -eye[1], -eye[2]))
        self.right = _norm(_cross(self.fwd, (0.0, 0.0, 1.0)))
        self.up = _cross(self.right, self.fwd)

    def _place_near_mouse(self):
        try:
            x = self.winfo_pointerx() - self.W // 2
            y = self.winfo_pointery() - self.H // 2
            sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
            x = max(20, min(x, sw - self.W - 60))
            y = max(20, min(y, sh - self.H - 120))
            self.geometry("+%d+%d" % (x, y))
        except Exception:
            pass

    # ------------------------------------------------------------ 投影
    def _p(self, x, y, z):
        """世界坐标 → 画布坐标"""
        d = (x - self.eye[0], y - self.eye[1], z - self.eye[2])
        return (self.ox + _dot(d, self.right) * self.k,
                self.oy - _dot(d, self.up) * self.k)

    def _cam(self, az_deg, el_deg, r=236.0):
        az, el = math.radians(az_deg), math.radians(el_deg)
        return (r * math.cos(el) * math.cos(az),
                r * math.cos(el) * math.sin(az),
                r * math.sin(el))

    def _frame_size(self, fov, margin, honest=False):
        """取景框半高（像素）。

        基准：fov 90 + margin 1.6 时，框高正好是角色高度的 1.6 倍（和工具里的
        margin 语义一致）；fov 变大 → 同一距离装下更多 → 框变大、角色占比变小。

        honest=True 用于预设演示：工具实际构图里，框的大小**只由留白决定**
        （fov 变小是靠相机退远补回来的），按这个算才不会把「特写」画成
        「框比角色还小」的错图。
        """
        if honest:
            return 59.0 * margin * self.k
        world = 60.0 * margin * math.tan(math.radians(fov) / 2.0)
        return world * self.k

    # ------------------------------------------------------------ 图元
    def _line(self, pts, color, width=1, dash=None):
        flat = []
        for p in pts:
            flat.extend(p)
        kw = {"fill": color, "width": width, "capstyle": "round", "joinstyle": "round"}
        if dash:
            kw["dash"] = dash
        return self.c.create_line(*flat, **kw)

    def _text(self, xy, text, color=INK, size=9, anchor="w", bold=False):
        return self.c.create_text(xy[0], xy[1], text=text, fill=color,
                                  font=(FONT, size, "bold") if bold else (FONT, size),
                                  anchor=anchor)

    def _ground(self):
        for i in range(-180, 181, 30):
            self._line([self._p(i, -180, 0), self._p(i, 180, 0)],
                       GRID_HI if i % 90 == 0 else GRID, 1)
            self._line([self._p(-180, i, 0), self._p(180, i, 0)],
                       GRID_HI if i % 90 == 0 else GRID, 1)

    def _axes(self):
        self._line([self._p(0, 0, 0), self._p(195, 0, 0)], X_AXIS, 2)
        self._line([self._p(0, 0, 0), self._p(0, 195, 0)], Y_AXIS, 2)
        self._line([self._p(0, 0, 0), self._p(0, 0, 150)], Z_AXIS, 2)
        self._text(self._p(210, 0, 0), "X", X_AXIS, 9, "w", True)
        self._text(self._p(0, 210, 0), "Y", Y_AXIS, 9, "w", True)
        self._text(self._p(0, 0, 163), "Z", Z_AXIS, 9, "s", True)

    def _char(self, pos=(0.0, 0.0, 0.0), legs=0.0):
        """角色 = 圆头 + 胶囊身体；外面套一圈白边，挡住穿过身体的辅助线"""
        x, y, z = pos
        foot = self._p(x, y, z)
        neck = self._p(x, y, z + 102)
        head = self._p(x, y, z + 118)
        w = max(8.0, 20.0 * self.k)           # 身体宽
        hr = max(4.0, 8.5 * self.k)           # 头半径
        halo = max(2, int(3.0 * self.S))
        self.c.create_oval(foot[0] - w * 1.05, foot[1] - w * 0.26,
                           foot[0] + w * 1.05, foot[1] + w * 0.26,
                           fill=SHADOW, outline="")
        if legs:
            for sgn in (-1, 1):
                sw = math.sin(legs * math.pi * 2.0) * sgn * 16 * self.k
                self.c.create_line(foot[0], foot[1], foot[0] + sw, foot[1],
                                   fill=CHAR, width=max(2, int(3.2 * self.S)),
                                   capstyle="round")
        for width, color in ((w + halo * 2, WHITE), (w, CHAR)):
            self.c.create_line(foot[0], foot[1], neck[0], neck[1], fill=color,
                               width=width, capstyle="round")
        self.c.create_oval(head[0] - hr - halo, head[1] - hr - halo,
                           head[0] + hr + halo, head[1] + hr + halo,
                           fill=WHITE, outline="")
        self.c.create_oval(head[0] - hr, head[1] - hr, head[0] + hr, head[1] + hr,
                           fill=CHAR, outline="")

    def _camera(self, cam_pos, show_label=True):
        cp = self._p(*cam_pos)
        g = self._p(cam_pos[0], cam_pos[1], 0.0)
        self._line([cp, g], CAM_SOFT, 1, (3, 4))
        self.c.create_oval(g[0] - 2.5 * self.S, g[1] - 1.2 * self.S,
                           g[0] + 2.5 * self.S, g[1] + 1.2 * self.S,
                           fill=CAM_SOFT, outline="")
        s = 9 * self.S
        self.c.create_oval(cp[0] - s * 1.7, cp[1] - s * 1.7,
                           cp[0] + s * 1.7, cp[1] + s * 1.7,
                           fill=WHITE, outline="")
        self.c.create_rectangle(cp[0] - s, cp[1] - s * 0.78,
                                cp[0] + s, cp[1] + s * 0.78,
                                fill=CAM, outline=WHITE,
                                width=max(1, int(2 * self.S)))
        self.c.create_oval(cp[0] - s * 0.45, cp[1] - s * 0.45,
                           cp[0] + s * 0.45, cp[1] + s * 0.45,
                           fill=WHITE, outline=CAM, width=max(1, int(1.4 * self.S)))
        if show_label:
            if cp[1] > self.oy + int(40 * self.S):
                # 相机在画面下半部：标签放右边，免得压在 X 轴的字上
                self._text((cp[0] + s * 2.2, cp[1]), "相机", CAM, 9, "w", True)
            else:
                self._text((cp[0], cp[1] - s * 2.0), "相机", CAM, 9, "s", True)

    def _frustum(self, cam_pos, center, fov, margin, honest=False):
        """从相机拉出四根视线到取景框四角，框本身画成正对观察者的 16:9 矩形"""
        cp = self._p(*cam_pos)
        cc = self._p(*center)
        half = self._frame_size(fov, margin, honest)
        hw, hh = half * 16.0 / 9.0, half
        box = (cc[0] - hw, cc[1] - hh, cc[0] + hw, cc[1] + hh)
        for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            self._line([cp, (cc[0] + hw * sx, cc[1] + hh * sy)], CAM_SOFT, 1)
        self.c.create_rectangle(*box, fill=FRAME_FILL, outline="", stipple="gray12")
        self.c.create_rectangle(*box, outline=FRAME_LINE,
                                width=max(1, int(1.5 * self.S)), dash=(6, 4))
        self._line([cp, cc], CAM_SOFT, 1, (2, 4))

    def _az_arc(self, az, cam_r=270.0, ref=True):
        """方位角：地面上一段橙弧（量角器放在角色身上）+ 指向相机的射线"""
        radius = 104.0
        sweep = az if abs(az) > 0.4 else 0.4
        pts = []
        for i in range(49):
            a = math.radians(sweep * i / 48.0)
            pts.append(self._p(radius * math.cos(a), radius * math.sin(a), 0))
        # 相机在地面的投影方向（一直连到相机脚下，和相机的垂线接上）
        self._line([self._p(0, 0, 0),
                    self._p(cam_r * math.cos(math.radians(sweep)),
                            cam_r * math.sin(math.radians(sweep)), 0)],
                   ARC_AZ, 1, (3, 4))
        self._line([self._p(0, 0, 0), self._p(58, 0, 0)], ARC_AZ, 2, (4, 3))
        if ref:
            self._text(self._p(60, -18, 0), "正面 0°（参考）", ARC_AZ, 8, "w")
        self._line(pts, ARC_AZ, max(2, int(2.4 * self.S)))
        mid = math.radians(sweep / 2.0)
        self._text(self._p((radius + 26) * math.cos(mid),
                           (radius + 26) * math.sin(mid), 24),
                   "az %.0f°" % az, ARC_AZ, 10, "center", True)

    def _el_arc(self, az_deg, el, cam_r=270.0):
        """仰角：竖直面里的紫弧 + 从弧端连到相机的虚线（同一方向，看着是连续的）"""
        radius = 104.0
        a = math.radians(az_deg)
        ground = (cam_r * math.cos(a), cam_r * math.sin(a), 0.0)
        self._line([self._p(0, 0, 0), self._p(*ground)], ARC_EL, 1, (3, 4))
        pts = []
        for i in range(37):
            e = math.radians(el * i / 36.0)
            pts.append(self._p(radius * math.cos(e) * math.cos(a),
                               radius * math.cos(e) * math.sin(a),
                               radius * math.sin(e)))
        if len(pts) > 1:
            self._line(pts, ARC_EL, max(2, int(2.4 * self.S)))
        tip = (cam_r * math.cos(math.radians(el)) * math.cos(a),
               cam_r * math.cos(math.radians(el)) * math.sin(a),
               cam_r * math.sin(math.radians(el)))
        self._line([pts[-1], self._p(*tip)], ARC_EL, 1, (3, 4))
        e2 = math.radians(el)
        self._text(self._p((radius + 24) * math.cos(e2) * math.cos(a),
                           (radius + 24) * math.cos(e2) * math.sin(a),
                           (radius + 24) * math.sin(e2)),
                   "el %.0f°" % el, ARC_EL, 10, "w", True)

    def _radius(self, cam_pos, center, r):
        """相机到角色的距离（半径 r）：橙色虚线 + 当前数值"""
        cp = self._p(*cam_pos)
        cc = self._p(*center)
        self._line([cp, cc], ARC_AZ, max(2, int(2.2 * self.S)), (6, 4))
        mx, my = (cp[0] + cc[0]) / 2.0, (cp[1] + cc[1]) / 2.0
        # 沿法线方向挪开，别压在坐标轴的字母上
        dx, dy = cp[0] - cc[0], cp[1] - cc[1]
        n = math.hypot(dx, dy) or 1.0
        off = int(20 * self.S)
        self._text((mx - dy / n * off, my + dx / n * off),
                   "r = %.0f" % r, ARC_AZ, 10, "center", True)

    # ------------------------------------------------------------ 动画
    def _tick(self):
        if not self.winfo_exists():
            return
        try:
            self.c.delete("all")
            self._draw()
        except Exception:
            pass
        self._t += 0.05
        self._job = self.after(50, self._tick)

    def _preset_tween(self, t):
        """从默认参数（对齐预览）平滑走到这一档，停一会儿再回来，循环。

        返回 (az, el, fov, margin, k, 当前阶段名字)
        """
        if self._is_default_slot():
            # 这一档镜头没动（只换了机位模式），从 3/4 侧前走回正面才看得出东西
            a = (60.0, 8.0, 90.0, 1.6)
            start = SIDE_LABEL
        else:
            a = DEFAULT_PARAMS
            start = DEFAULT_LABEL
        b = self.target
        seg = (t / 4.6) % 1.0
        if seg < 0.22:
            k = 0.0
        elif seg < 0.56:
            k = _smooth((seg - 0.22) / 0.34)
        elif seg < 0.90:
            k = 1.0
        else:
            k = 1.0 - _smooth((seg - 0.90) / 0.10)
        vals = [a[i] + (b[i] - a[i]) * k for i in range(4)]
        dest = self.label or "目标预设"
        if k <= 0.02:
            pname = start
        elif k >= 0.98:
            pname = dest
        else:
            pname = "%s → %s" % (start, dest)
        return vals[0], vals[1], vals[2], vals[3], k, pname

    def _draw(self):
        kind, t = self.kind, self._t
        az, el, fov, margin = 42.0, 10.0, 90.0, 1.6
        pname = ""
        center = (0.0, 0.0, 62.0)      # 画面框对准胸口高度，框才不会一半埋进地面
        phase, walk, char_pos = 0, 0.0, (0.0, 0.0, 0.0)

        if kind == "az":
            az = (t * 30.0) % 360.0
            el = 12.0
        elif kind == "el":
            el = 22.5 - 22.5 * math.cos(t * 0.85)
            az = 34.0
        elif kind == "fov":
            fov = 62.0 - 32.0 * math.cos(t * 0.8)
            az = 34.0
        elif kind == "margin":
            # 留白：视野角不动，相机沿视线前后走 —— 变的是相机半径 r
            az = 34.0
            ph = 0.5 - 0.5 * math.cos(t * 0.8)       # 0..1 往返
            margin = 1.0 + 0.85 * ph
        elif kind == "preset":
            if self.target:
                az, el, fov, margin, _k, pname = self._preset_tween(t)
            else:
                # 在几个预设之间来回切：相机真的走到那一档的位置上
                seg = t / 3.2
                i = int(seg) % len(PRESETS)
                f = seg - int(seg)
                k = _smooth((f - 0.55) / 0.45)
                a, b = PRESETS[i], PRESETS[(i + 1) % len(PRESETS)]
                pname = (a[0] if k <= 0.02 else
                         (b[0] if k >= 0.98 else "%s → %s" % (a[0], b[0])))
                az = a[1] + (b[1] - a[1]) * k
                el = a[2] + (b[2] - a[2]) * k
                fov = a[3] + (b[3] - a[3]) * k
                margin = a[4] + (b[4] - a[4]) * k
        elif kind == "mode":
            az, el, fov, margin = 22.0, 12.0, 78.0, 1.5
            # 不再按时间轮播：翻到哪一档就演哪一档，按钮才动
            phase = self.mode_idx
            walk = (t / 3.4) % 1.0
            path_x = -92.0 + 184.0 * walk
            char_pos = (0.0 if phase == 1 else path_x, 0.0, 0.0)
            if phase == 2:
                center = (char_pos[0], 0.0, 62.0)

        self._ground()
        self._axes()
        if kind == "mode":
            self._line([self._p(-92, 0, 0), self._p(92, 0, 0)], PATH, 2, (5, 4))

        # 相机半径：方位角/仰角演示固定一个远机位看得全，
        # 留白与预设按各自的 margin 前后移动（这才是「留白」看得见的部分）
        cam_r = 270.0 if kind in ("az", "el") else 236.0
        if kind == "margin":
            cam_r = 236.0 * margin / 1.6
        elif kind == "preset":
            # 预设按真实光学来：fov 越小（长焦）相机退得越远。
            # 但等比缩放会退到画布外，这里用 0.35 次幂压一压，看着清楚又不失真方向
            zoom = (1.0 / max(0.05, math.tan(math.radians(fov) / 2.0))) ** 0.35
            cam_r = 236.0 * margin / 1.6 * zoom
        cam_pos = self._cam(az, el, cam_r)
        if kind == "mode" and phase == 2:
            cam_pos = (cam_pos[0] + char_pos[0], cam_pos[1], cam_pos[2])
        self._frustum(cam_pos, center, fov, margin, honest=(kind == "preset"))

        if kind == "mode":
            self._text(self._p(-92, 0, 0), "位移起点", MUTED, 8, "ne")
            self._text(self._p(92, 0, 0), "位移终点", MUTED, 8, "nw")

        if kind == "az":
            self._az_arc(az, math.hypot(cam_pos[0], cam_pos[1]))
        elif kind == "el":
            self._el_arc(az, el, math.hypot(cam_pos[0], cam_pos[1]))
        elif kind == "margin":
            self._radius(cam_pos, center, cam_r)
        elif kind == "preset":
            if abs(az) > 6:
                self._az_arc(az, math.hypot(cam_pos[0], cam_pos[1]), ref=False)
            if abs(margin - 1.6) > 0.03:
                # 留白变了：把"相机退远/靠近"的 r 也标出来，不然看不出它改了什么
                self._radius(cam_pos, center, cam_r)

        self._char(char_pos, legs=(walk * 3.0) if (kind == "mode" and phase) else 0.0)
        self._camera(cam_pos, show_label=(kind != "mode"))
        self._legend(kind, az, el, fov, margin, phase, cam_r, pname)

    def _legend(self, kind, az, el, fov, margin, phase, cam_r=236.0, pname=""):
        if kind == "az":
            where = "正面" if az < 15 or az > 345 else (
                "侧面" if 75 <= az <= 105 or 255 <= az <= 285 else "斜侧")
            lines = [("现在：az = %.0f°（%s）" % (az, where), INK, True),
                     ("橙弧 = 绕角色的水平角，相机在这一圈上走", ARC_AZ, False)]
        elif kind == "el":
            lines = [("现在：el = %.0f°（%s）"
                      % (el, "俯视" if el > 20 else ("平视" if el < 4 else "轻俯")), INK, True),
                     ("紫弧 = 相机抬起的角度，地面小点就是它的正下方", ARC_EL, False)]
        elif kind == "fov":
            lines = [("现在：fov = %.0f°（%s）"
                      % (fov, "广角" if fov >= 72 else ("标准" if fov >= 45 else "长焦")),
                      INK, True),
                     ("虚线方框 = 画面边界，框里的角色就是成片里的大小", FRAME_LINE, False)]
        elif kind == "margin":
            lines = [("现在：r = %.0f（相机到角色的距离）" % cam_r, INK, True),
                     ("fov 不动，相机沿视线前后走：margin %.2f → 框变大 = 角色占比变小"
                      % margin, ARC_AZ, False)]
        elif kind == "preset":
            if self.target:
                lines = [("现在：%s（az %.0f · el %.0f · fov %.0f · 留白 %.2f）"
                          % (pname, az, el, fov, margin), INK, True),
                         ("框的大小只跟留白有关；fov 越小相机越退远、透视越平 —— 框里的占比就是成片",
                          FRAME_LINE, False)]
            else:
                lines = [("预设：%s（az %.0f · el %.0f · fov %.0f · 留白 %.2f）"
                          % (pname, az, el, fov, margin), INK, True),
                         ("预设只是把这几个数字一次性改掉，机位本身没有魔法", FRAME_LINE, False)]
        else:
            name = ("① 保留位移：角色真实跑动，相机不动 → 与 Persona 预览一致",
                    "② 原地表演：角色被拉回原点踏步，只看得到肢体动作",
                    "③ 跟随视角：相机跟着角色走，画面里的位置恒定")[phase]
            lines = [(name, (FRAME_LINE, ARC_AZ, ARC_EL)[phase], True),
                     ("地上的虚线是这段动画的真实位移轨迹", MUTED, False)]

        y = self.H - int(14 * self.S)
        for i, (text, color, bold) in enumerate(reversed(lines)):
            self._text((int(14 * self.S), y - i * int(20 * self.S)), text,
                       color, 10 if bold else 9, "sw", bold)

    # ------------------------------------------------------------ 收尾
    def _close(self):
        try:
            if self._job:
                self.after_cancel(self._job)
        except Exception:
            pass
        self._job = None
        CameraDemo._open.pop(self.kind_raw, None)
        self.destroy()


def show(master, kind, values=None):
    """同一个 kind 只留一个窗口，重复点就把旧的拎到前面"""
    old = CameraDemo._open.get(kind)
    if old is not None:
        try:
            if old.winfo_exists():
                old.deiconify()
                old.lift()
                old.focus_force()
                return old
        except Exception:
            pass
        CameraDemo._open.pop(kind, None)
    win = CameraDemo(master, kind, values)
    CameraDemo._open[kind] = win
    return win
