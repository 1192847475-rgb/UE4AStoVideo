# -*- coding: utf-8 -*-
"""无 Remote Execution 的编辑器可手动运行本文件，再次运行关闭。
只接受当前工具目录内的两种固定任务，不监听网络，不接收脚本或命令行。
"""
from __future__ import unicode_literals
import io
import json
import os
import re
import time
import traceback
import uuid

import unreal


class LocalBridge(object):
    def __init__(self, filename):
        self.folder = os.path.dirname(os.path.abspath(filename))
        self.ipc = os.path.abspath(os.path.join(self.folder, "../../../runtime/bridge"))
        self.session_file = os.path.join(self.ipc, "session.json")
        self.session = uuid.uuid4().hex
        self.project = os.path.splitext(os.path.basename(unreal.Paths.get_project_file_path()))[0]
        if not self.project:
            raise RuntimeError("Open a project first")
        if os.path.isfile(self.session_file):
            try:
                with io.open(self.session_file, encoding="utf-8") as fh:
                    ping = json.load(fh).get("time", 0)
            except (IOError, ValueError):
                ping = 0
            if abs(time.time() - ping) < 8:
                raise RuntimeError("Another UE editor is already using this bridge")
        if not os.path.isdir(self.ipc):
            os.makedirs(self.ipc)
        self.last_check = self.last_ping = 0
        self.handle = unreal.register_slate_post_tick_callback(self.tick)
        self.tick(0)
        unreal.log("[ASBX] Local bridge ON: " + self.project)

    def stop(self):
        unreal.unregister_slate_post_tick_callback(self.handle)
        if os.path.isfile(self.session_file):
            with io.open(self.session_file, encoding="utf-8") as fh:
                session = json.load(fh)
            if session.get("session") == self.session:
                os.remove(self.session_file)
        unreal.log("[ASBX] Local bridge OFF")

    def tick(self, dt):
        now = time.time()
        if now - self.last_check < 0.3:
            return
        self.last_check = now
        try:
            if now - self.last_ping > 2:
                with io.open(self.session_file, "w", encoding="utf-8") as fh:
                    fh.write("%s" % json.dumps(dict(project=self.project, session=self.session, time=now)))
                self.last_ping = now
            for name in os.listdir(self.ipc):
                if re.match(r"^[a-f0-9]{32}[.]request$", name):
                    self.process(os.path.join(self.ipc, name), now)
        except Exception:
            unreal.log_warning("[ASBX] " + traceback.format_exc()[-300:])

    def process(self, path, now):
        with io.open(path, encoding="utf-8") as fh:
            request = json.load(fh)
        if request.get("session") != self.session:
            return
        os.remove(path)
        entry = request.get("entry")
        try:
            if entry not in ("cbx.py", "render_jobs.py") or abs(now - request["time"]) > 12:
                raise RuntimeError("Invalid or expired request")
            if getattr(unreal, "_asbx_tick_handle", None) is not None:
                raise RuntimeError("Renderer busy")
            filename = os.path.join(self.folder, entry)
            with io.open(filename, "rb") as fh:
                code = compile(fh.read(), filename, "exec", 0, True)
            eval(code, {"__file__": filename, "__name__": "__main__"})
            reply = dict(success=True)
        except Exception:
            reply = dict(success=False, error=traceback.format_exc()[-500:])
        dest = os.path.splitext(path)[0] + ".reply"
        with io.open(dest + ".tmp", "w", encoding="utf-8") as fh:
            fh.write("%s" % json.dumps(reply))
        os.rename(dest + ".tmp", dest)


def toggle(filename):
    previous = getattr(unreal, "_asbx_bridge", None)
    if previous is not None:
        previous.stop()
        unreal._asbx_bridge = None
    else:
        unreal._asbx_bridge = LocalBridge(filename)


toggle(__file__)
