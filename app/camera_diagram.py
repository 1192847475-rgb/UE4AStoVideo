"""UTV camera geometry shared by the inspector and the interactive lessons."""
import math
import tkinter as tk
from dataclasses import dataclass

INK, BLUE, AMBER = "#203953", "#2563eb", "#ec8432"
GRID, PAPER, FAINT = "#dce6f2", "#f5f8fd", "#607690"
UP, X, Y = (0, 0, 1), (1, 0, 0), (0, 1, 0)
ASPECT = 16 / 9


def add(a, b, k=1):
    return tuple(x + k*y for x, y in zip(a, b))


def dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def basis(az, el):
    a, e = math.radians(az % 360), math.radians(el % 360)
    sa, ca, se, ce = math.sin(a), math.cos(a), math.sin(e), math.cos(e)
    return (sa*ce, ca*ce, se), (ca, -sa, 0), (-sa*se, -ca*se, ce)


@dataclass(frozen=True)
class Shot:
    az: float = 0
    el: float = 8
    fov: float = 90
    margin: float = 1.6
    subject: float = 0
    track: float = 0
    stride: float = 0
    distance: float = 0
    show_path: bool = False

    @classmethod
    def parse(cls, values):
        numbers = tuple(float(v) for v in values)
        if len(numbers) != 4 or not all(math.isfinite(x) for x in numbers):
            raise ValueError("机位参数必须是有限数字")
        if not 0 < numbers[2] < 180 or numbers[3] <= 0:
            raise ValueError("视野角应在 0° 和 180° 之间，留白须大于 0")
        return cls(*numbers)

    def camera(self):
        normal, right, up = basis(self.az, self.el)
        tan = math.tan(math.radians(max(5, min(160, self.fov))) / 2)
        # Single subject, normalized height 2. Keep the horizontal FOV and 16:9 frame consistent.
        dist = self.distance or (ASPECT / tan + .32) * max(.4, min(4, self.margin))
        center = (self.track, 0, 1)
        return add(center, normal, dist), normal, right, up, dist, tan


def project_lens(shot):
    eye, normal, right, up, _, tan = shot.camera()

    def project(p):
        v = add(p, eye, -1)
        depth = -dot(v, normal)
        if depth < .04:
            return None
        return dot(v, right) / (depth*tan), dot(v, up) / (depth*tan)
    return project


def figure(shot):
    """Articulated mannequin. Points are in world units, with Z up."""
    x, phase = shot.subject, shot.stride
    def p(a, z, y=0):
        return x+a, y, z
    parts = []
    for sign in (-1, 1):
        swing = sign * math.sin(phase) if phase else 0
        lift = max(0, sign*math.cos(phase)) * .22 if phase else 0
        hip = p(sign*.13, .88)
        knee = p(sign*.16 + swing*.12, .5 + lift*.62, .08+lift*.4)
        foot = p(sign*.19+swing*.24,.10+lift)
        shoulder = p(sign*.25,1.43)
        elbow = p(sign*.34-swing*.09,1.17,.03)
        hand = p(sign*.39-swing*.16,.94,.14)
        parts += [(hip, knee, .18, "#425d7b"), (knee, foot, .14, INK),
                  (foot, add(foot,Y,.14), .15, INK), (shoulder, elbow, .15, "#ef8c34"),
                  (elbow, hand, .12, "#ffba65"), (hand, hand, .14, INK)]
    parts += [(p(0,.93),p(0,1.36),.44,AMBER), (p(-.19,1.40),p(.19,1.40),.27,"#ffac50"),
              (p(0,1.53),p(0,1.69),.16,INK), (p(0,1.78),p(0,1.78),.44,"#ffac50"),
              (p(-.115,1.80,.185),p(.115,1.80,.185),.125, INK),
              (p(-.12,1.31,.22),p(.12,1.31,.22),.046,"#fff5db")]
    return parts


def draw_person(canvas, shot, project, scale, depth):
    for a, b, width, color in sorted(figure(shot), key=lambda part: depth(part[0])+depth(part[1])):
        pa, pb = project(a), project(b)
        if pa is None or pb is None:
            continue
        width = max(1, scale(a)*width)
        if math.dist(pa, pb) < .5:
            r = width/2
            canvas.create_oval(pa[0]-r, pa[1]-r, pa[0]+r, pa[1]+r, fill=color, outline="")
        else:
            canvas.create_line(*pa, *pb, width=width, capstyle="round", fill=color)


class View(tk.Canvas):
    """Independent observer. No writes to the actual export parameters."""
    def __init__(self, parent, kind, scale, title=True):
        super().__init__(parent, width=1, height=1, bg=PAPER, highlightthickness=0)
        self.kind, self.s, self.title = kind, scale, title
        self.shot = Shot()
        self.job = None
        self.reset()
        self.bind("<Configure>", self.schedule)
        self.bind("<Destroy>", self.cancel)
        if kind == "3d":
            self.configure(cursor="fleur", takefocus=True)
            for button in (1, 2, 3):
                self.bind("<ButtonPress-%d>" % button, self.start)
                self.bind("<B%d-Motion>" % button, self.orbit if button == 1 else self.pan)
            self.bind("<MouseWheel>", self.wheel)
            self.bind("<Double-Button-1>", self.reset)
            self.bind("<Key-r>", self.reset)

    def reset(self, event=None):
        self.yaw, self.pitch, self.zoom = -48, 27, 1.
        self.dx = self.dy = 0
        self.last = None
        self.schedule()

    def start(self, event):
        self.focus_set()
        self.last = (event.x, event.y)

    def delta(self, event):
        x, y = self.last or (event.x, event.y)
        self.last = (event.x, event.y)
        return (event.x-x, event.y-y)

    def orbit(self, event):
        x, y = self.delta(event)
        self.yaw = (self.yaw-x*.55/self.s) % 360
        self.pitch = max(-87, min(87, self.pitch+y*.45/self.s))
        self.schedule()

    def pan(self, event):
        x, y = self.delta(event)
        self.dx = max(-self.winfo_width(), min(self.winfo_width(), self.dx+x))
        self.dy = max(-self.winfo_height(), min(self.winfo_height(), self.dy+y))
        self.schedule()

    def wheel(self, event):
        self.zoom = max(.4, min(5., self.zoom*(1.14 if event.delta > 0 else 1/1.14)))
        self.schedule()
        return "break"

    def cancel(self, *_):
        if self.job is not None:
            self.after_cancel(self.job)
            self.job = None

    def schedule(self, *_):
        if self.job is None:
            self.job = self.after_idle(self.paint)

    def update_shot(self, shot):
        self.shot = shot
        self.schedule()

    def text(self, x, y, label, color=FAINT, anchor="nw"):
        self.create_text(x,y,text=label,anchor=anchor,fill=color,font=("Microsoft YaHei UI",8,"bold"))

    def paint(self):
        self.job = None
        self.delete("all")
        w, h, s = self.winfo_width(), self.winfo_height(), self.s
        if min(w,h) < 12:
            return
        sh = self.shot
        if self.kind == "lens":
            self.draw_lens(w,h)
            return
        eye, normal, right, up, d, tan = sh.camera()
        center = (sh.track,0,1)
        large = w > 235*s and h > 150*s
        if self.kind == "top":
            axis, across, vertical = UP, X, (0,-1,0)
        elif self.kind == "side":
            axis, across, vertical = basis(sh.az+90,0)[0], basis(sh.az,0)[0], UP
        else:
            axis, across, vertical = basis(self.yaw,self.pitch)
        # Frame corners at a short distance from the lens, connected to the aim point.
        near = min(.43*d, 1.08/max(.15,tan))
        plane = add(eye, normal, -near)
        corners = [add(add(plane,right,i*near*tan),up,j*near*tan/ASPECT)
                   for i,j in ((-1,-1),(-1,1),(1,1),(1,-1))]
        top = 20*s if self.title else 4*s
        span = max(2.25, d*.70+1.1)
        pivot = add((0,0,1), normal, d*.30)
        if self.kind == "side":
            span = max(2.2,d*.68+.60)
        unit = min((w-8*s)/(span*2), (h-top-4*s)/(span*(1.2 if self.kind=="side" else 1.75)))
        unit = max(.01,unit*self.zoom)
        cx, cy = w*.5+self.dx, (h+top)*.5+self.dy
        def pt(p):
            v = add(p,pivot,-1)
            return (cx+unit*dot(across,v),cy-unit*dot(vertical,v))
        def line(a,b,fill=GRID,width=1,**kw):
            self.create_line(*pt(a),*pt(b),fill=fill,width=width,**kw)
        if self.kind != "side":
            for i in range(-6,7):
                line((i,-6,0),(i,6,0))
                line((-6,i,0),(6,i,0))
        else:
            line(add(center,across,-10)[:2]+(0,),add(center,across,10)[:2]+(0,), "#b3c7de", 2)
        if self.kind=="3d" and min(w,h) >= 120*s:
            for vec,name,color in ((X,"X","#ce5157"),(Y,"Y","#14866b"),(UP,"Z",BLUE)):
                px,py=dot(vec,across),-dot(vec,vertical)
                x,y=26*s,h-25*s
                self.create_line(x,y,x+px*16*s,y+py*16*s,fill=color,arrow="last",width=1.5*s)
                self.text(x+px*23*s,y+py*23*s,name,color,"center")
        line(eye,center,"#729cf5",max(1,s),dash=(4,3))
        line(eye,(*eye[:2],0),"#96afce",dash=(2,3))
        if self.kind != "3d":
            # The top view reads azimuth, the side view reads elevation.
            r = max(1,unit*.77)
            ox,oy = pt(center)
            angle = sh.az if self.kind=="top" else sh.el
            start = -90 if self.kind=="top" else 0
            self.create_arc(ox-r,oy-r,ox+r,oy+r,start=start,extent=math.fmod(angle,360),
                            style="arc",outline="#048675",width=2*s)
            line(center,add(center,Y if self.kind=="top" else across,1.4),"#15887b",dash=(2,2))
        if sh.show_path:
            line((-1.5,0,0),(1.5,0,0),"#c68343",2*s,arrow="last",dash=(4,2))
        def camera():
            for i,c in enumerate(corners):
                line(eye,c,"#85aaf1",max(1,s))
                line(c,corners[i-1],BLUE,max(1,s))
            x,y = pt(eye)
            tx,ty = pt(center)
            a = math.atan2(ty-y,tx-x)
            ux,uy = math.cos(a), math.sin(a)
            size = max(4*s,min(13*s,unit*.32))
            def offset(i,j):
                return x+size*(i*ux-j*uy),y+size*(i*uy+j*ux)
            self.create_polygon(*[offset(i,j) for i,j in ((-.7,-.65),(.65,-.65),(.65,.65),(-.7,.65))],
                                fill=BLUE, outline="white")
            self.create_polygon(offset(.52,0),offset(1.3,.62),offset(1.3,-.62),fill="#144599")
            if large:
                self.text(x,y-size-5*s,"相机",BLUE,"s")
        front = dot(normal,axis)>0
        if not front:
            camera()
        draw_person(self,sh,pt,lambda _:unit,lambda p:dot(p,axis))
        if front:
            camera()
        if self.title:
            label = {"top":"俯视   %g°" % sh.az,"side":"侧视   %g°" % sh.el,"3d":"3D"}[self.kind]
            self.text(6*s,3*s,label,INK)
        if large and self.kind=="3d":
            self.text(w-9*s,h-8*s,"双击复位",FAINT,"se")

    def draw_lens(self,w,h):
        sh = self.shot
        eye,n,_,_,_,tan=sh.camera()
        look = project_lens(sh)
        def pt(p):
            uv = look(p)
            if uv is not None:
                return w*.5+uv[0]*w*.5, h*.5-uv[1]*w*.5
        def scale(p):
            return w*.5/(tan*max(.05,dot(add(eye,p,-1),n)))
        self.configure(bg="#e8eff8")
        for i in range(-5,6):
            for a,b in [((i,-5,0),(i,5,0)),((-5,i,0),(5,i,0))]:
                # Clip floor lines before perspective projection at the near plane.
                da,db=dot(add(eye,a,-1),n),dot(add(eye,b,-1),n)
                if max(da,db)<.1:
                    continue
                if min(da,db)<.1:
                    mid=add(a,add(b,a,-1),(.1-da)/(db-da))
                    if da<.1:
                        a=mid
                    else:
                        b=mid
                self.create_line(*pt(a),*pt(b),fill="#d3e0ef")
        for i in (1,2):
            self.create_line(w*i/3,0,w*i/3,h,dash=(3,5),fill="#b6c8dd")
            self.create_line(0,h*i/3,w,h*i/3,dash=(3,5),fill="#b6c8dd")
        draw_person(self,sh,pt,scale,lambda p:dot(p,n))


class CameraDiagram(tk.Frame):
    def __init__(self, parent, variables, scale):
        super().__init__(parent, width=1, height=1, bg="white")
        self.variables, self.scale = variables, scale
        self.views = [View(self,k,scale) for k in ("top","side","3d")]
        self.bind("<Configure>",self.layout)
        for variable in variables:
            variable.trace_add("write",self.refresh)
        self.refresh()

    def layout(self,event):
        a,b,c=self.views
        if event.height < 80*self.scale:
            for view in self.views:
                view.place_forget()
        elif event.height < 143*self.scale:
            for i,view in enumerate(self.views):
                view.place(relx=i/3,rely=0,relwidth=1/3,width=-2,relheight=1,height=0)
        else:
            a.place(relx=0,rely=0,relwidth=.4,width=-3,relheight=.5,height=-2)
            b.place(relx=0,rely=.5,relwidth=.4,width=-3,relheight=.5,height=0)
            c.place(relx=.4,rely=0,relwidth=.6,width=0,relheight=1)

    def refresh(self,*_):
        try:
            shot=Shot.parse(v.get() for v in self.variables)
        except ValueError:
            return
        for view in self.views:
            view.update_shot(shot)
