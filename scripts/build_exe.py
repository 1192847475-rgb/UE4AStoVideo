# -*- coding: utf-8 -*-
"""打包 UE4toVideo.exe

为什么要单独一个脚本：打 exe 的解释器必须自带 tkinter。
WorkBuddy / 一些精简版 Python 没编 tkinter，用它打出来的包一启动就
ModuleNotFoundError: tkinter，然后弹出 "Unhandled exception in script"。
本脚本先挑一个能 import tkinter 的解释器，再补 PyInstaller。

  python scripts/build_exe.py
  set AS_BUILD_PYTHON=D:\\Python311\\python.exe && python scripts/build_exe.py
"""
import json
import os
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(ROOT, "UE4toVideo.spec")
TOOLS = os.path.join(ROOT, ".buildtools")          # 本地 PyInstaller，不污染系统环境
CFG = os.path.join(ROOT, "config", "build_env.json")


def candidates():
    """按优先级列出候选解释器：环境变量 > 配置文件 > 当前 > 常见安装位置。"""
    out = []
    env = os.environ.get("AS_BUILD_PYTHON")
    if env:
        out.append(env)
    try:
        with open(CFG, encoding="utf-8") as fh:
            for p in (json.load(fh).get("python") or []):
                out.append(p)
    except Exception:
        pass
    out.append(sys.executable)
    for p in (
        r"C:\LetsGoEditor\Editor\LetsGo\Tools\Python311\python.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python311\python.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python312\python.exe"),
        r"C:\Python311\python.exe",
        r"C:\Python312\python.exe",
    ):
        out.append(p)
    seen, uniq = set(), []
    for p in out:
        key = os.path.normcase(os.path.abspath(p)) if p else ""
        if p and key not in seen and os.path.isfile(p):
            seen.add(key)
            uniq.append(p)
    return uniq


def probe(py):
    """返回 (版本, tkinter版本, PyInstaller版本)；缺的项为 None。"""
    code = (
        "import sys\n"
        "d={'v':sys.version.split()[0]}\n"
        "try:\n"
        "    import tkinter, PIL.ImageTk; d['tk']=str(tkinter.TkVersion)\n"
        "except Exception: d['tk']=None\n"
        "try:\n"
        "    import PyInstaller; d['pyi']=PyInstaller.__version__\n"
        "except Exception: d['pyi']=None\n"
        "import json; print('PROBE'+json.dumps(d))\n"
    )
    env = dict(os.environ, PYTHONPATH=TOOLS)
    try:
        r = subprocess.run([py, "-c", code], capture_output=True, text=True,
                           env=env, timeout=60)
    except Exception:
        return None
    for line in (r.stdout or "").splitlines():
        if line.startswith("PROBE"):
            return json.loads(line[5:])
    return None


def main():
    print("=" * 60)
    picked = None
    for py in candidates():
        info = probe(py)
        if not info:
            continue
        print("%-62s py%s tk=%-5s pyi=%s" % (
            py, info["v"], info.get("tk") or "无", info.get("pyi") or "无"))
        if picked is None and info.get("tk"):
            picked = (py, info)
    if not picked:
        print("\n需要带 tkinter 和 Pillow 的 Python 3.11/3.12。请安装 Pillow 后重试。")
        return 1

    py, info = picked
    print("\n使用: %s  (Python %s, tkinter %s)" % (py, info["v"], info["tk"]))

    if not info.get("pyi"):
        print("装 PyInstaller 到 %s ..." % TOOLS)
        r = subprocess.run([py, "-m", "pip", "install", "pyinstaller", "--target", TOOLS,
                            "--quiet", "--disable-pip-version-check"],
                           cwd=ROOT)
        if r.returncode != 0:
            print("装 PyInstaller 失败")
            return 1

    for junk in (os.path.join(ROOT, "build"), os.path.join(ROOT, "dist")):
        shutil.rmtree(junk, ignore_errors=True)

    env = dict(os.environ, PYTHONPATH=TOOLS, PYTHONIOENCODING="utf-8")
    print("\n开始打包 ...")
    r = subprocess.run([py, "-m", "PyInstaller", SPEC, "--noconfirm"], cwd=ROOT, env=env)
    if r.returncode != 0:
        print("打包失败")
        return 1

    src = os.path.join(ROOT, "dist", "UE4toVideo.exe")
    if not os.path.isfile(src):
        print("没找到产物: %s" % src)
        return 1

    # 一启动就崩的那种包，体积会明显偏小；tkinter 进来一般 +2MB 左右
    size = os.path.getsize(src)
    warn = os.path.join(ROOT, "build", "UE4toVideo", "warn-UE4toVideo.txt")
    if os.path.isfile(warn):
        with open(warn, encoding="utf-8", errors="replace") as fh:
            bad = [ln for ln in fh if "missing module named tkinter" in ln
                   or "missing module named _tkinter" in ln]
        if bad:
            print("\n警告：包里仍然没有 tkinter，这个 exe 打不开。")
            for ln in bad:
                print("  " + ln.strip())
            return 1

    dst = os.path.join(ROOT, "UE4toVideo.exe")
    note = ""
    try:
        shutil.copy2(src, dst)
    except PermissionError:
        # Windows 不允许覆盖正在运行的 exe，但允许把它改名挪开
        old = dst + ".old"
        try:
            if os.path.isfile(old):
                os.remove(old)
        except Exception:
            old = dst + ".%s.old" % time.strftime("%H%M%S")
        try:
            os.replace(dst, old)
            shutil.copy2(src, dst)
            note = "旧版本当时正在运行，已改名为 %s（关掉工具后可删）" % os.path.basename(old)
        except Exception as exc:
            print("\n目标 exe 正被占用，且无法挪开：%s" % exc)
            print("关掉 UE4toVideo 再跑一次。")
            return 1

    print("\n完成: %s  (%.1f MB)" % (dst, size / 1024.0 / 1024.0))
    # build/ 是分析中间产物，dist/ 是 exe 的副本（真正要的那份已经拷到根目录），
    # 都留着只是白占 20 多 MB，打完就收掉，下次打包会重建
    freed = 0
    for junk in (os.path.join(ROOT, "build"), os.path.join(ROOT, "dist")):
        try:
            freed += sum(os.path.getsize(os.path.join(r, f))
                         for r, _, fs in os.walk(junk) for f in fs)
            shutil.rmtree(junk, ignore_errors=True)
        except Exception:
            pass
    if freed:
        print("已清理 build/ dist/，省 %.1f MB（下次打包会重建）" % (freed / 1048576.0))
    if note:
        print(note)
        print("注意：正在运行的那个窗口还是旧代码，关掉重开才会用上新版。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
