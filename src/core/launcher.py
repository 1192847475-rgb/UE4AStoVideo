# -*- coding: utf-8 -*-
"""统一的子进程启动方式。

源码运行时是 `python -u xxx.py args`；
打包成 exe 后没有外部解释器，改成 `工具.exe --run xxx.py args`，
由 app/desktop.py 用 runpy 执行同一份脚本（优先用 exe 同级的源码副本，
这样改了脚本不用重新打包）。
"""
import os
import sys


def frozen():
    return bool(getattr(sys, "frozen", False))


def root():
    if frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def script_cmd(script_path, args=(), unbuffered=True):
    """拼出执行某个脚本的命令行。script_path 用绝对路径即可。"""
    if frozen():
        rel = os.path.relpath(script_path, root()).replace("\\", "/")
        return [sys.executable, "--run", rel] + [str(a) for a in args]
    cmd = [sys.executable]
    if unbuffered:
        cmd.append("-u")
    return cmd + [script_path] + [str(a) for a in args]
