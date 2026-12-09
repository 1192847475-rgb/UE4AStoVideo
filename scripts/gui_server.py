# -*- coding: utf-8 -*-
"""AS 批量渲染 - 本地界面服务（纯标准库，不依赖任何第三方包）

启动后自动打开浏览器。界面文件在 app/ui/index.html。
所有实际工作仍然交给 run_pipeline.py 完成，这里只做参数拼装和日志转发。
"""
import json
import mimetypes
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.dirname(os.path.abspath(__file__))
UI_DIR = os.path.join(ROOT, "app", "ui")
IPC = os.path.join(ROOT, "runtime", "ipc")
JOBS = os.path.join(ROOT, "runtime", "jobs")
PORT_FILE = os.path.join(ROOT, "runtime", "ui.port")

LOG = []
LOG_LOCK = threading.Lock()
LOG_LIMIT = 6000
STATE = {"running": False, "code": None, "started": 0.0, "job": "", "out_dir": ""}
PROC = None


def load_cfg():
    with open(os.path.join(ROOT, "config", "settings.local.json"), encoding="utf-8") as fh:
        return json.load(fh)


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


def tail_log():
    with LOG_LOCK:
        return len(LOG)


def slice_log(since):
    with LOG_LOCK:
        since = max(0, min(int(since or 0), len(LOG)))
        return LOG[since:], len(LOG)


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
    remote = os.path.join(HERE, "ue_remote.py")
    entry = os.path.join(ROOT, "src", "adapters", "ue426", "cbx.py")
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        r = subprocess.run([sys.executable, remote, "--file", entry.replace("\\", "/")],
                           capture_output=True, env=env, timeout=240)
    except subprocess.TimeoutExpired:
        return None, "读取超时：UE 编辑器可能正忙，等一下再试。"
    out = (r.stdout or b"").decode("utf-8", "replace")
    if "成功: True" not in out:
        return None, "读取失败。请确认 UE 编辑器已打开、工程已加载。\n" + out[-500:]
    payload = read_json(os.path.join(JOBS, "latest.json"))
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


def start_render(params):
    global PROC
    if STATE["running"]:
        return False, "已经有渲染任务在跑，等它结束。"
    job = params.get("job") or os.path.join(JOBS, "latest.json")
    if not os.path.isfile(job):
        return False, "没有任务清单，先点「读取选中 AS」。"
    payload = read_json(job) or {}
    ready = [t for t in payload.get("tasks", [])
             if t.get("status") == "ready" and t.get("mesh")]
    if not ready:
        return False, "任务清单里没有可渲染的 AS。"

    cfg = load_cfg()
    out_dir = cfg.get("output_dir") or os.path.join(ROOT, "runtime", "output")
    width = int(params.get("width") or cfg["render"]["width"])
    height = int(params.get("height") or cfg["render"]["height"])
    fps = float(params.get("fps") or cfg["render"]["fps"])

    cmd = [sys.executable, "-u", os.path.join(HERE, "run_pipeline.py"),
           "--job", job, "--yes",
           "--width", str(width), "--height", str(height), "--fps", "%g" % fps,
           "--az", "%g" % float(params.get("az", -30)),
           "--el", "%g" % float(params.get("el", 8)),
           "--fov", "%g" % float(params.get("fov", 45)),
           "--margin", "%g" % float(params.get("margin", 1.4))]
    if params.get("raw"):
        cmd.append("--raw-motion")
    if params.get("follow"):
        cmd.append("--follow-camera")

    with LOG_LOCK:
        LOG.clear()
    add_log("$ " + " ".join(cmd[1:]))
    add_log("")
    STATE["running"] = True
    STATE["code"] = None
    STATE["started"] = time.time()
    STATE["outputs"] = []
    STATE["out_dir"] = out_dir
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    PROC = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, env=env)
    threading.Thread(target=pump, args=(PROC, out_dir), daemon=True).start()
    return True, "已开始渲染 %d 个 AS" % len(ready)


class Handler(BaseHTTPRequestHandler):
    server_version = "ASBatchExporterUI"

    def log_message(self, *args):
        pass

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

        if path == "/api/ping":
            self._json({"ok": True})
            return
        if path == "/api/config":
            cfg = load_cfg()
            self._json({
                "width": cfg["render"]["width"],
                "height": cfg["render"]["height"],
                "fps": cfg["render"]["fps"],
                "out_dir": cfg.get("output_dir") or "",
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
            out_dir = STATE.get("out_dir") or load_cfg().get("output_dir") or ""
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
        if path == "/api/open":
            target = body.get("path") or load_cfg().get("output_dir") or ROOT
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


def main():
    existing = already_running()
    if existing:
        print("界面已在运行: http://127.0.0.1:%d" % existing)
        open_browser("http://127.0.0.1:%d" % existing)
        return 0

    port = pick_port()
    os.makedirs(os.path.join(ROOT, "runtime"), exist_ok=True)
    with open(PORT_FILE, "w", encoding="utf-8") as fh:
        fh.write(str(port))

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = "http://127.0.0.1:%d" % port
    print("AS 渲染工具: %s" % url)
    print("关闭本窗口即停止服务。")
    threading.Timer(0.8, lambda: open_browser(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            os.remove(PORT_FILE)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
