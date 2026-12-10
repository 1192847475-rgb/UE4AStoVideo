# -*- coding: utf-8 -*-
"""统一的子进程封装：别让控制台窗口闪出来。

打包成窗口程序（console=False）之后，主进程没有控制台，于是每次起一个
控制台子进程（ffmpeg / ffprobe / taskkill / 编辑器命令行…），Windows 都会
给它新建一个黑窗口：一闪一闪不说，子进程卡住时那个窗口还挂在桌面上关不掉。
这里统一加 CREATE_NO_WINDOW + SW_HIDE，等于给所有子进程配一个"隐形控制台"。

只包装启动方式，其他参数（capture_output / timeout / env …）原样透传。
"""
import os
import subprocess

CREATE_NO_WINDOW = 0x08000000


def _hidden():
    """Windows 下隐藏控制台窗口的参数；其他平台返回空"""
    if os.name != "nt":
        return {}
    try:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0  # SW_HIDE
    except Exception:
        return {}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", CREATE_NO_WINDOW)
    return {"startupinfo": si, "creationflags": flags}


def run(cmd, **kw):
    kw.update(_hidden())
    return subprocess.run(cmd, **kw)


def popen(cmd, **kw):
    kw.update(_hidden())
    return subprocess.Popen(cmd, **kw)


def call(cmd, **kw):
    kw.update(_hidden())
    return subprocess.call(cmd, **kw)
