# -*- coding: utf-8 -*-
"""AS / AM 批量渲染 - 本地界面服务（纯标准库，不依赖任何第三方包）

启动后自动打开浏览器。界面文件在 app/ui/index.html。
所有实际工作仍然交给 run_pipeline.py 完成，这里只做参数拼装和日志转发。
"""
import json
import mimetypes
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    # 打包成 exe 后：数据目录跟 exe 同级，界面文件在解包目录里
    ROOT = os.path.dirname(os.path.abspath(sys.executable))
    BUNDLE = getattr(sys, "_MEIPASS", ROOT)
    # 脚本目录是 exe 同级的 scripts/（源码随 exe 一起发布），不是 exe 所在目录
    HERE = os.path.join(ROOT, "scripts")
else:
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    BUNDLE = ROOT
    HERE = os.path.dirname(os.path.abspath(__file__))
UI_DIR = os.path.join(BUNDLE, "app", "ui")
IPC = os.path.join(ROOT, "runtime", "ipc")
JOBS = os.path.join(ROOT, "runtime", "jobs")
PORT_FILE = os.path.join(ROOT, "runtime", "ui.port")
DESKTOP = bool(os.environ.get("AS_DESKTOP"))

sys.path.insert(0, os.path.join(BUNDLE, "src", "core"))
sys.path.insert(0, os.path.join(ROOT, "src", "core"))
import procutil  # noqa: E402
from launcher import script_cmd  # noqa: E402

LOG = []


# ---------------------------------------------------------------- 用户设置
# 输出目录这类"用户自己的选择"不写进仓库，统一放在 %LOCALAPPDATA%\ASBatchExporter\，
# 否则一提交就把个人路径带进 git，或者渲染产物落进工作区污染提交。
def user_cfg_path():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"),
                                                          "AppData", "Local")
    return os.path.join(base, "ASBatchExporter", "user_settings.json")


def load_user_cfg():
    return read_json(user_cfg_path()) or {}


def save_user_cfg(patch):
    doc = load_user_cfg()
    doc.update(patch or {})
    path = user_cfg_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=2)
    except Exception as exc:
        add_log("保存用户设置失败: %s" % str(exc)[:120])
    return doc


def suggest_out_dir():
    """首次使用的建议目录：用户的「视频」目录，一定在仓库外。"""
    home = os.path.expanduser("~")
    for name in ("Videos", "视频", "Movies"):
        p = os.path.join(home, name)
        if os.path.isdir(p):
            return p.replace("\\", "/")
    return home.replace("\\", "/")


def inside_repo(path):
    """判断路径是否落在工具目录（git 仓库）里。"""
    try:
        p = os.path.abspath(path).replace("\\", "/").rstrip("/").lower()
        r = os.path.abspath(ROOT).replace("\\", "/").rstrip("/").lower()
        return p == r or p.startswith(r + "/")
    except Exception:
        return False


def out_dir_error(path):
    """校验用户选的输出目录，返回错误信息；没问题返回 None。"""
    if not path:
        return "还没有选择输出目录。点「浏览…」选一个仓库外的空目录，第一次渲染必须先选。"
    if inside_repo(path):
        return ("不能放在工具目录（仓库）里：%s\n换一个仓库外的目录，否则渲染产物会被 git 扫到。"
                % os.path.abspath(path))
    return None

LOG_LOCK = threading.Lock()
LOG_LIMIT = 6000
STATE = {"running": False, "code": None, "started": 0.0, "job": "", "out_dir": ""}
PROC = None
STOP_FILE = os.path.join(IPC, "stop.flag")

# 独立进程里跑的目录选择框（避免在 HTTP 线程里动 tkinter）
TK_PICK_CODE = (
    "import os, tkinter as tk\n"
    "from tkinter import filedialog\n"
    "r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True)\n"
    "p = filedialog.askdirectory(title='选择输出目录',"
    " initialdir=os.environ.get('AS_PICK_INITIAL') or None)\n"
    "print(p or '')\n"
)


LOCAL_CFG = os.path.join(ROOT, "config", "settings.local.json")
EXAMPLE_CFG = os.path.join(ROOT, "config", "settings.local.example.json")

# 首次使用必须自己填的三类路径：缺了它们渲染跑不起来，但工具本身能开
REQUIRED_PATHS = (
    ("ue", "engine_root", "UE 引擎根目录"),
    ("ue", "project_file", "工程 .uproject"),
    ("ffmpeg", "ffmpeg_exe", "ffmpeg.exe"),
    ("ffmpeg", "ffprobe_exe", "ffprobe.exe"),
)


def load_cfg():
    with open(LOCAL_CFG, encoding="utf-8") as fh:
        return json.load(fh)


def save_ui(patch):
    """写界面状态（更新说明读到哪一版、是否永久静音）。

    与 save_paths 的区别：这里允许写 False / 空值 —— "以后不再提示"
    本身就是一个 false 语义的开关，不能像路径那样跳过空值。
    """
    doc = read_json(LOCAL_CFG) or {}
    cur = doc.get("ui")
    if not isinstance(cur, dict):
        cur = {}
    for k, v in (patch or {}).items():
        cur[k] = v
    doc["ui"] = cur
    try:
        with open(LOCAL_CFG, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=2)
    except Exception as exc:
        add_log("写界面状态失败: %s" % str(exc)[:120])
    return doc


def save_paths(patch):
    """把自动识别到的路径写回 settings.local.json（只动本工具自己的配置）

    patch 形如 {"ue": {...}, "ffmpeg": {...}}，按节合并、其余字段原样保留。
    不碰 ~/.gitconfig，也不碰任何 git 仓库里的配置。
    """
    doc = read_json(LOCAL_CFG) or {}
    for sect, kv in (patch or {}).items():
        if not isinstance(kv, dict):
            continue
        cur = doc.get(sect)
        if not isinstance(cur, dict):
            cur = {}
        for k, v in kv.items():
            if v:
                cur[k] = v
        doc[sect] = cur
    try:
        with open(LOCAL_CFG, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=2)
    except Exception as exc:
        add_log("写回路径配置失败: %s" % str(exc)[:120])
        raise
    return doc


def missing_paths(cfg=None):
    """返回还没填的必填路径（中文名 + 配置键），空列表表示可以直接跑"""
    if cfg is None:
        cfg = read_json(LOCAL_CFG) or {}
    miss = []
    for sect, key, label in REQUIRED_PATHS:
        val = ((cfg.get(sect) or {}).get(key) or "").strip()
        if not val:
            miss.append("%s（%s.%s）" % (label, sect, key))
    return miss


def ensure_local_cfg():
    """首次使用：把示例配置复制成 settings.local.json，返回 (是否刚创建, 还缺哪些路径)

    只复制一次，不覆盖用户已经填好的文件；复制出来的路径都是空的，
    工具能正常开窗口，点「读取选中 AS」时才提示去填。
    """
    created = False
    if not os.path.isfile(LOCAL_CFG) and os.path.isfile(EXAMPLE_CFG):
        try:
            shutil.copyfile(EXAMPLE_CFG, LOCAL_CFG)
            created = True
        except Exception as exc:
            add_log("生成配置模板失败: %s" % str(exc)[:120])
    return created, missing_paths()


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def add_log(line):
    with LOG_LOCK:
        LOG.append(line)
        if len(LOG) > LOG_LIMIT:
            del LOG[: len(LOG) - LOG_LIMIT]


def kill_tree(pid, wait=3.0):
    """连子进程一起杀：直接 terminate 只杀到 run_pipeline，
    留在下面的 ffmpeg 会继续占着输出文件，下次渲染就成了"文件被占用"。"""
    try:
        procutil.run(["taskkill", "/F", "/T", "/PID", str(int(pid))],
                     capture_output=True, timeout=wait)
    except Exception:
        pass


def tail_log():
    with LOG_LOCK:
        return len(LOG)


def slice_log(since):
    with LOG_LOCK:
        since = max(0, min(int(since or 0), len(LOG)))
        return LOG[since:], len(LOG)


def render_progress():
    """读编辑器里渲染器写的 status.json，给界面显示「第几个 AS / 第几帧」。

    日志被管道缓冲时界面会像卡死，这个进度是绕开日志的独立通道。
    """
    data = read_json(os.path.join(IPC, "status.json")) or {}
    if not data:
        return {}
    try:
        return {
            "phase": data.get("phase") or "",
            "task_index": int(data.get("task_index") or 0),
            "task_count": int(data.get("task_count") or 0),
            "task_name": data.get("task_name") or "",
            "frame": int(data.get("frame") or 0),
            "frame_count": int(data.get("frame_count") or 0),
        }
    except (TypeError, ValueError):
        return {}


def recent_outputs(out_dir, n=4):
    try:
        items = []
        for name in os.listdir(out_dir):
            if not name.lower().endswith(".mp4"):
                continue
            p = os.path.join(out_dir, name)
            items.append((os.path.getmtime(p), p, os.path.getsize(p)))
        items.sort(reverse=True)
        return [{"path": p, "name": os.path.basename(p), "size": sz}
                for _, p, sz in items[:n]]
    except Exception:
        return []


def collect_selection():
    miss = missing_paths()
    if miss:
        return None, ("还没有填配置：%s\n\n打开 config/settings.local.json 填上路径"
                      "（可参照同目录的 settings.local.example.json），存盘后重启工具。"
                      % "、".join(miss))
    latest = os.path.join(JOBS, "latest.json")
    previous = os.stat(latest).st_mtime_ns if os.path.isfile(latest) else None
    remote = os.path.join(HERE, "ue_remote.py")
    entry = os.path.join(ROOT, "src", "adapters", "ue426", "cbx.py")
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        r = procutil.run(script_cmd(remote, ["--file", entry.replace("\\", "/")]),
                           capture_output=True, env=env, timeout=240)
    except subprocess.TimeoutExpired:
        return None, "读取超时：UE 编辑器可能正忙，等一下再试。"
    out = (r.stdout or b"").decode("utf-8", "replace")
    if r.returncode or "成功: True" not in out:
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        detail = (out + "\n" + err).strip()
        if "EditorUtilityLibrary" in detail:
            return None, "请在 UE 启用 Editor Scripting Utilities 并重启编辑器。"
        reason = next((line[3:] for line in detail.splitlines() if line.startswith("!! ")), "")
        return None, (reason or err or "请确认工程已打开并启用 Python 远程执行。") + "\n" + detail[-600:]
    if not os.path.isfile(latest) or os.stat(latest).st_mtime_ns == previous:
        return None, "本次读取未生成新清单，请检查工具目录和编辑器日志。"
    payload = read_json(latest)
    if not payload:
        return None, "读取失败：任务清单没有生成。"
    return payload, None


def pump(proc, out_dir):
    global PROC
    for raw in iter(proc.stdout.readline, b""):
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if line:
            add_log(line)
    code = proc.wait()
    STATE["running"] = False
    STATE["code"] = code
    STATE["outputs"] = recent_outputs(out_dir)
    add_log("")
    add_log("=== 渲染进程结束，退出码 %d ===" % code)
    PROC = None


def pick_dir(initial=""):
    """弹出系统原生的文件夹选择框。
    单独开一个进程跑 tkinter：调色板/对话框必须在主线程，不能让服务线程带崩。"""
    env = dict(os.environ, AS_PICK_INITIAL=initial or "")
    if FROZEN:
        cmd = [sys.executable, "--pickdir"]
    else:
        cmd = [sys.executable, "-c", TK_PICK_CODE]
    try:
        r = procutil.run(cmd, capture_output=True, env=env, timeout=300)
    except subprocess.TimeoutExpired:
        return "", "选择目录超时"
    out = (r.stdout or b"").decode("utf-8", "replace").strip()
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line and os.path.isdir(line):
            return line, None
    return "", None


def request_stop(reason="stop"):
    """给编辑器里的渲染器写停止标记：当前任务取消，已出的片不受影响。

    渲染器只在 tick 里读这个文件，写完不会立即生效 —— 下一帧就停，
    所以界面上先说"正在中断"，等进程真的退出再弹汇总。
    """
    try:
        os.makedirs(IPC, exist_ok=True)
        with open(STOP_FILE, "w", encoding="utf-8") as fh:
            fh.write(reason)
        return True
    except Exception:
        return False


def clear_stop():
    """上一轮中断留下的标记必须清掉，否则一开渲就被判为"用户中断"。"""
    try:
        if os.path.isfile(STOP_FILE):
            os.remove(STOP_FILE)
    except Exception:
        pass


def start_render(params):
    global PROC
    if STATE["running"]:
        return False, "已经有渲染任务在跑，等它结束。"
    job = params.get("job") or os.path.join(JOBS, "latest.json")
    if not os.path.isfile(job):
        return False, "没有任务清单，先点「读取选中 AS / AM」。"
    payload = read_json(job) or {}
    ready = [t for t in payload.get("tasks", [])
             if t.get("status") == "ready" and t.get("mesh")]
    if not ready:
        return False, "任务清单里没有可渲染的 AS / AM。"

    cfg = load_cfg()
    # 输出目录：界面传的 > 用户上次选的（仓库外）> 空。绝不再回退到仓库内的 runtime/output
    out_dir = (params.get("out_dir") or "").strip() or load_user_cfg().get("output_dir") or ""
    err = out_dir_error(out_dir)
    if err:
        return False, err
    out_dir = out_dir.replace("\\", "/")
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception as exc:
        return False, "输出目录不可用：%s" % str(exc)[:120]
    save_user_cfg({"output_dir": out_dir})
    width = int(params.get("width") or cfg["render"]["width"])
    height = int(params.get("height") or cfg["render"]["height"])
    fps = float(params.get("fps") or cfg["render"]["fps"])

    if FROZEN:
        cmd = [sys.executable, "--run", "scripts/run_pipeline.py"]
    else:
        cmd = script_cmd(os.path.join(HERE, "run_pipeline.py"))
    cmd += ["--job", job, "--yes",
            "--out", out_dir,
            "--width", str(width), "--height", str(height), "--fps", "%g" % fps,
            "--az", "%g" % float(params.get("az", 0)),
            "--el", "%g" % float(params.get("el", 8)),
            "--fov", "%g" % float(params.get("fov", 90)),
            "--margin", "%g" % float(params.get("margin", 1.6))]
    # 默认保留根位移（与 Persona 预览一致）；只有显式选"原地表演"才锁角色
    if params.get("inplace"):
        cmd.append("--inplace")
    if params.get("follow"):
        cmd.append("--follow-camera")

    with LOG_LOCK:
        LOG.clear()
    clear_stop()          # 上一轮「中断」留下的标记不能带进这一轮
    add_log("$ " + " ".join(cmd[1:]))
    add_log("")
    STATE["running"] = True
    STATE["code"] = None
    STATE["started"] = time.time()
    STATE["outputs"] = []
    STATE["out_dir"] = out_dir
    # PYTHONUNBUFFERED：不设的话管道里的 print 会攒到进程结束才吐，
    # 界面上日志区一直空着，看起来像卡死
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    try:
        PROC = procutil.popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, env=env)
    except OSError as exc:
        STATE["running"] = False
        PROC = None
        message = "无法启动渲染进程：%s" % exc
        add_log(message)
        return False, message
    threading.Thread(target=pump, args=(PROC, out_dir), daemon=True).start()
    return True, "已开始渲染 %d 个动画（AS / AM）" % len(ready)


class Handler(BaseHTTPRequestHandler):
    server_version = "ASBatchExporterUI"

    def log_message(self, fmt, *args):
        # 排查界面问题时可开 AS_DEBUG_HTTP=1 看请求
        if os.environ.get("AS_DEBUG_HTTP"):
            sys.stderr.write("[http] " + (fmt % args) + "\n")
            sys.stderr.flush()

    def _send(self, body, ctype, code=200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(body, "application/json; charset=utf-8", code)

    def _static(self, rel):
        base = UI_DIR
        path = os.path.normpath(os.path.join(base, rel.lstrip("/")))
        if not path.startswith(base) or not os.path.isfile(path):
            self._json({"error": "not found"}, 404)
            return
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(path, "rb") as fh:
            self._send(fh.read(), ctype)

    def do_GET(self):
        path = self.path.split("?")[0]
        query = {}
        if "?" in self.path:
            for kv in self.path.split("?", 1)[1].split("&"):
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    query[k] = v

        if path == "/utv.jpeg":
            with open(os.path.join(ROOT, "assets", "utv.jpeg"), "rb") as fh:
                self._send(fh.read(), "image/jpeg")
            return
        if path == "/api/ping":
            self._json({"ok": True})
            return
        if path == "/api/config":
            cfg = load_cfg()
            self._json({
                "width": cfg["render"]["width"],
                "height": cfg["render"]["height"],
                "fps": cfg["render"]["fps"],
                "out_dir": load_user_cfg().get("output_dir") or "",
                "suggest_out": suggest_out_dir(),
                "desktop": DESKTOP,
            })
            return
        if path == "/api/presets":
            doc = read_json(os.path.join(ROOT, "config", "camera_presets.json")) or {}
            self._json({"presets": doc.get("presets") or []})
            return
        if path == "/api/selection":
            payload, err = collect_selection()
            if err:
                self._json({"ok": False, "error": err})
                return
            self._json({"ok": True, "tasks": payload.get("tasks", []),
                        "job": os.path.join(JOBS, "latest.json")})
            return
        if path == "/api/log":
            lines, nxt = slice_log(query.get("since", 0))
            # 每次重新扫目录，手动删掉的文件不会继续挂在列表里
            out_dir = STATE.get("out_dir") or load_user_cfg().get("output_dir") or ""
            outputs = [] if STATE["running"] or not out_dir else recent_outputs(out_dir)
            self._json({"lines": lines, "next": nxt,
                        "running": STATE["running"], "code": STATE["code"],
                        "outputs": outputs})
            return
        if path == "/":
            self._static("index.html")
            return
        self._static(path)

    def do_POST(self):
        path = self.path.split("?")[0]
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}

        if path == "/api/render":
            ok, msg = start_render(body)
            self._json({"ok": ok, "message": msg})
            return
        if path == "/api/pickdir":
            cur = body.get("initial") or load_user_cfg().get("output_dir") or suggest_out_dir()
            p, err = pick_dir(cur)
            self._json({"ok": bool(p), "path": p, "error": err})
            return
        if path == "/api/open":
            target = body.get("path") or load_user_cfg().get("output_dir") or suggest_out_dir()
            try:
                os.startfile(target)  # noqa: S606 - 本地工具，打开资源管理器
                self._json({"ok": True})
            except Exception as exc:
                self._json({"ok": False, "error": str(exc)[:200]})
            return
        self._json({"error": "not found"}, 404)


def already_running():
    try:
        with open(PORT_FILE, encoding="utf-8") as fh:
            port = int(fh.read().strip())
    except Exception:
        return None
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/ping" % port, timeout=1.2) as r:
            if r.status == 200:
                return port
    except Exception:
        return None
    return None


def pick_port(start=8765):
    for p in range(start, start + 30):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    return start


def open_browser(url):
    if os.environ.get("AS_NO_BROWSER"):
        return
    try:
        webbrowser.open(url)
    except Exception:
        pass


def start_server():
    """起本地服务，返回 (port, server)。桌面窗口和浏览器两种模式都用它。"""
    os.makedirs(os.path.join(ROOT, "runtime"), exist_ok=True)
    port = pick_port()
    with open(PORT_FILE, "w", encoding="utf-8") as fh:
        fh.write(str(port))
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return port, srv


def main():
    existing = already_running()
    if existing:
        print("界面已在运行: http://127.0.0.1:%d" % existing)
        open_browser("http://127.0.0.1:%d" % existing)
        return 0

    port, srv = start_server()
    url = "http://127.0.0.1:%d" % port
    print("UE4toVideo: %s" % url)
    print("关闭本窗口即停止服务。")
    threading.Timer(0.8, lambda: open_browser(url)).start()
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
        try:
            with open(os.path.join(IPC, "stop.flag"), "w", encoding="utf-8") as fh:
                fh.write("stop")
        except Exception:
            pass
        try:
            os.remove(PORT_FILE)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
