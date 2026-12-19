"""Interactive camera lessons. All animation uses the same geometry as the inspector."""
import math
import time
import tkinter as tk
from tkinter import ttk

from camera_diagram import Shot, View, BLUE, INK, FAINT

TOPICS = {
    "overview": ("空间关系", "蓝色是相机，橙色是角色。拖动左侧场景，右边的成片视角保持不变。"),
    "az": ("方位角", "相机绕角色水平移动。观察头盔的深色面罩，从正脸转到侧面，再转到背面。"),
    "el": ("仰角", "负值从下往上拍，0° 平视，正值抬高相机。观察脚下的网格和头顶。"),
    "fov": ("视野角", "演示固定相机距离。视野角越大，画面包含的环境越多，角色越小。实际导出会自动调整拍摄距离。"),
    "margin": ("留白", "视野角保持不变。留白倍数增大，相机后退，角色周围能容纳更多动作。"),
    "mode:0": ("保留位移", "相机固定，角色从画面左侧走向右侧。适合核对动作的实际移动距离。"),
    "mode:1": ("原地表演", "每帧抵消角色的根位移。观察脚步和网格，角色在原地运动，镜头固定。"),
    "mode:2": ("跟随视角", "角色与相机一起移动。角色保持居中，地面网格在画面里移动。"),
}
MODES = ("mode:0","mode:1","mode:2")
FONT = "Microsoft YaHei UI"


def lesson(key, t, current, target):
    """Sample a normalized timeline. Pause at each end for visual comparison."""
    progress = min(1., max(0., (t-.09)/.82))
    u = .5-.5*math.cos(progress*math.pi)
    if key == "overview":
        return current
    if key in MODES:
        x = 3*(u-.5) if key != "mode:1" else 0
        return Shot(az=0, el=15, fov=78, subject=x,
                    track=x if key=="mode:2" else 0, stride=progress*math.tau*4, distance=4.6, show_path=True)
    if key.startswith("preset:"):
        start = (0,8,90,1.6)
        if target == start:
            start = (75,30,55,1.15)
        return Shot(*(a+(b-a)*u for a,b in zip(start,target)))
    if key=="az":
        return Shot(az=180*u)
    if key=="el":
        return Shot(az=20,el=-25+90*u)
    if key=="fov":
        return Shot(az=20,fov=42+66*u,distance=5.25)
    return Shot(az=24,el=12,fov=65,margin=1.02+1.28*u)


class CameraDemo(tk.Toplevel):
    def __init__(self, master, kind, values):
        super().__init__(master)
        self.withdraw()
        self.transient(master)
        self.title("UE4toVideo   /   机位与构图")
        self.configure(bg="white")
        self.scale = s = max(1,min(2.2,master.winfo_fpixels("1i")/96))
        self.job = None
        self.playing = False
        self.t = 0
        self.preset = values.get("label")
        try:
            self.target = tuple(map(float,values.get("target",(0,8,90,1.6))))
            Shot.parse(self.target)
        except (ValueError,TypeError):
            self.target = (0,8,90,1.6)
        try:
            self.current = Shot.parse(values.get(k,v) for k,v in zip(("az","el","fov","margin"),(0,8,90,1.6)))
        except (TypeError,ValueError):
            self.current = Shot()
        sw,sh = self.winfo_screenwidth(),self.winfo_screenheight()
        w,h = min(int(900*s),int(sw*.93)),min(int(535*s),int(sh*.86))
        self.geometry("%dx%d+%d+%d"%(w,h,max(0,min(sw-w,master.winfo_rootx()+(master.winfo_width()-w)//2)),
                                       max(0,min(sh-h-60,master.winfo_rooty()+(master.winfo_height()-h)//2))))
        self.minsize(min(w,int(690*s)),min(h,int(420*s)))
        self.protocol("WM_DELETE_WINDOW",self.close)
        self.bind("<Escape>",lambda _:self.close())
        self.bind("<Destroy>",self.cleanup)
        header=tk.Frame(self,bg="#132239",padx=int(16*s),pady=int(11*s))
        header.pack(fill="x")
        tk.Label(header,text="UTV    /    机位与构图",bg="#132239",fg="white",
                 font=(FONT,12,"bold")).pack(side="left")
        tk.Label(header,text="教学示意   ·   不会改动渲染参数",bg="#132239",fg="#b7cce5",
                 font=(FONT,9)).pack(side="right")
        nav=ttk.Frame(self)
        nav.pack(fill="x",padx=int(14*s),pady=int(9*s))
        self.nav={}
        for k,(name,_) in TOPICS.items():
            b=ttk.Button(nav,text=name,width=7,style="Chip.TButton",command=lambda k=k:self.select(k))
            b.pack(side="left",expand=True,fill="x",padx=2)
            self.nav[k]=b
        if kind.startswith("preset:"):
            b=ttk.Button(nav,text=self.preset,width=7,command=lambda:self.select(kind))
            b.pack(side="left",expand=True,fill="x",padx=2)
            self.nav[kind]=b

        self.note=tk.Label(self,anchor="w",justify="left",bg="white",fg=INK,
                           font=(FONT,10),wraplength=w-int(36*s))
        self.note.pack(fill="x",padx=int(16*s),pady=(0,int(7*s)))
        self.bind("<Configure>",self.resize)
        controls=ttk.Frame(self)
        controls.pack(side="bottom",fill="x",padx=int(15*s),pady=int(12*s))
        self.play=ttk.Button(controls,width=7,command=self.toggle)
        self.play.pack(side="left")
        self.restart=ttk.Button(controls,text="重播",width=5,command=self.replay)
        self.restart.pack(side="left",padx=6)
        style = ttk.Style(self)
        style.configure("Lesson.Horizontal.TScale",troughcolor="#dce8f8",background=BLUE,
                        bordercolor="#b5ceef",lightcolor=BLUE,darkcolor=BLUE)
        self.slider=ttk.Scale(controls,from_=0,to=1,style="Lesson.Horizontal.TScale")
        self.slider.pack(side="left",fill="x",expand=True,padx=8)
        self.slider.bind("<ButtonPress-1>",self.scrub)
        self.slider.bind("<B1-Motion>",self.scrub)
        self.slider.bind("<KeyRelease>",self.seek)
        ttk.Button(controls,text="复位视角",command=lambda:self.scene.reset()).pack(side="right")
        self.readout=tk.Label(self,bg="#edf4ff",fg="#1c53b0",font=(FONT,10,"bold"),pady=int(6*s))
        self.readout.pack(side="bottom",fill="x",padx=int(16*s))
        area=ttk.Frame(self)
        area.pack(fill="both",expand=True,padx=int(16*s),pady=(0,int(8*s)))
        area.rowconfigure(1,weight=1)
        area.columnconfigure((0,1),weight=1,uniform="view")
        for i,label in enumerate(("空间视图   /   左键旋转 · 中键平移 · 滚轮缩放","镜头画面   /   16 : 9")):
            tk.Label(area,text=label,bg="white",fg=FAINT,font=(FONT,9,"bold")).grid(row=0,column=i,sticky="w",pady=(0,5))
        self.scene=View(area,"3d",s,False)
        self.scene.grid(row=1,column=0,sticky="nsew",padx=(0,int(6*s)))
        frame=tk.Frame(area,bg="#15253b")
        frame.grid(row=1,column=1,sticky="nsew",padx=(int(6*s),0))
        self.lens=View(frame,"lens",s,False)
        frame.bind("<Configure>",self.fit_lens)
        self.deiconify()
        self.select("mode:0" if kind=="mode" else kind)
        self.focus_set()

    def fit_lens(self,event):
        width=min(event.width,event.height*16/9)
        self.lens.place(relx=.5,rely=.5,anchor="center",width=width,height=width*9/16)

    def resize(self,event):
        if event.widget is self:
            self.note.configure(wraplength=max(280,event.width-int(36*self.scale)))

    def select(self,key):
        self.key=key
        for k,b in self.nav.items():
            b.configure(style="Selected.TButton" if k==key else "Chip.TButton")
        if key in TOPICS:
            text=TOPICS[key][1]
        else:
            start="侧前方" if self.target==(0,8,90,1.6) else "对齐预览"
            text="从%s过渡到「%s」。观察相机的运动轨迹和角色在画面中的占比。" % (start,self.preset)
        self.note.configure(text=text)
        animated=key!="overview"
        for widget in (self.play,self.slider,self.restart):
            widget.state(["!disabled"] if animated else ["disabled"])
        self.scene.reset()
        self.replay()

    def sample(self):
        sh=lesson(self.key,self.t,self.current,self.target)
        self.scene.update_shot(sh)
        self.lens.update_shot(sh)
        self.slider.set(self.t)
        self.readout.configure(text="方位角  %.1f°        仰角  %.1f°        视野角  %.1f°        留白  %.2f×" %
                               (sh.az,sh.el,sh.fov,sh.margin))

    def pause(self):
        if self.job is not None:
            self.after_cancel(self.job)
            self.job=None
        self.playing=False
        self.play.configure(text="播放")

    def replay(self):
        self.pause()
        self.t=0
        self.sample()
        if self.key!="overview":
            self.toggle()

    def toggle(self):
        if self.playing:
            self.pause()
            return
        self.playing=True
        self.play.configure(text="暂停")
        self.epoch=time.monotonic()-self.t*5
        self.tick()

    def tick(self):
        self.job=None
        if self.playing:
            self.t=((time.monotonic()-self.epoch)/5)%1
            self.sample()
            self.job=self.after(33,self.tick)

    def seek(self,event):
        self.pause()
        self.t=self.slider.get()
        self.sample()

    def scrub(self,event):
        if self.key!="overview":
            self.pause()
            self.t=min(1,max(0,event.x/max(1,self.slider.winfo_width())))
            self.sample()
        return "break"

    def cleanup(self,event):
        if event.widget is self and self.job is not None:
            self.after_cancel(self.job)
            self.job=None

    def close(self):
        self.pause()
        self.destroy()


def show(master,kind,values=None):
    old=getattr(master,"_utv_demo",None)
    if old is not None and old.winfo_exists():
        old.close()
    win=CameraDemo(master,kind,values or {})
    master._utv_demo=win
    return win
