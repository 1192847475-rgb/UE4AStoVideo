# -*- coding: utf-8 -*-
"""
通过 UE 的 Python Remote Execution 协议，向【已经开着的编辑器】注入脚本。

原理：引擎插件 PythonScriptPlugin 自带 remote_execution.py（纯标准库），
编辑器侧在 UDP 239.0.0.1:6766 上应答发现请求，本脚本发现节点后开 TCP 命令通道，
用 ExecuteFile 模式执行目标脚本。项目 DefaultEngine.ini 已开 bRemoteExecution=True。

用法：
    python scripts/ue_remote.py --file G:/ASBatchExporter/src/adapters/ue426/agent.py
    python scripts/ue_remote.py --list                # 只列出发现的节点
    python scripts/ue_remote.py --eval "1+1"          # 执行一句并打印结果
"""

import argparse
import json
import os
import socket
import sys
import time

# 引擎插件自带的远程执行客户端（纯标准库，可外部直接 import）
# 插件可能落在几种位置，取决于引擎是「...\UE_4.26\Engine」还是「...\Editor\Engine\Engine」这种定制布局：
#   <root>/Engine/Plugins/Experimental/PythonScriptPlugin/Content/Python   ← 公司定制包
#   <root>/Plugins/Experimental/PythonScriptPlugin/Content/Python          ← ue.engine_root 直接指到 Engine 层
#   以及 5.x 里去掉 Experimental 分组的写法
PLUGIN_RELS = (
    ("Engine", "Plugins", "Experimental", "PythonScriptPlugin", "Content", "Python"),
    ("Plugins", "Experimental", "PythonScriptPlugin", "Content", "Python"),
    ("Engine", "Plugins", "PythonScriptPlugin", "Content", "Python"),
    ("Plugins", "PythonScriptPlugin", "Content", "Python"),
)
PLUGIN_PY = ""


def _cfg_ue():
    cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "config", "settings.local.json")
    try:
        with open(cfg_path, encoding="utf-8") as fh:
            return json.load(fh).get("ue") or {}
    except Exception:
        return {}


def plugin_py_dir():
    """从本机配置推导插件 Python 目录，避免把引擎路径写死在代码里

    不假设 engine_root 下面就直接是 Plugins：先按几种常见相对位置试，
    再从 editor_exe 往上一层层试（定制引擎目录层数不固定），最后在
    engine_root 下扫一层 <任意目录>/Plugins/... 兜底。
    """
    ue = _cfg_ue()
    roots = [ue.get("engine_root") or "",
             os.environ.get("UE_ENGINE_ROOT", ""),
             os.environ.get("UE_ENGINE_ROOT_DIR", "")]
    roots = [r.replace("/", os.sep) for r in roots if r]

    def probe(base):
        if not base or not os.path.isdir(base):
            return ""
        for rel in PLUGIN_RELS:
            cand = os.path.join(base, *rel)
            if os.path.isdir(cand):
                return cand
        return ""

    for root in roots:
        hit = probe(root)
        if hit:
            return hit
        try:                      # 兜底：<root>/<某一层>/Plugins/...
            for name in os.listdir(root):
                hit = probe(os.path.join(root, name))
                if hit:
                    return hit
        except OSError:
            pass

    # 从编辑器 exe 往上找，最贴近实际安装位置
    exe = (ue.get("editor_exe") or "").replace("/", os.sep)
    if exe:
        d = os.path.dirname(exe)
        for _ in range(8):
            hit = probe(d)
            if hit:
                return hit
            parent = os.path.dirname(d)
            if parent == d:
                break
            d = parent

    base = roots[0] if roots else ""
    return os.path.join(base, *PLUGIN_RELS[0])

MODE_EXEC_FILE = "ExecuteFile"
MODE_EVAL = "EvaluateStatement"

# 本工具根目录（scripts/ue_remote.py 的上两层），用来定位输出目录 runtime/jobs
TOOL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 安全限制：组播会把整个办公室的开发机都发现出来（实测能看到同事机器）。
# 默认只允许操作【本机】节点，避免误连别人的编辑器。
LOCAL_MACHINE = (socket.gethostname() or "").upper()


def patch_json():
    """插件里的 remote_execution.py 是给 Python 3.7 写的，用了 json.loads(..., encoding=)，
    Python 3.11 已移除该参数，这里打个兼容补丁。"""
    orig = json.loads

    def loads(s, *a, **kw):
        kw.pop("encoding", None)
        return orig(s, *a, **kw)

    json.loads = loads


def load_client():
    global PLUGIN_PY
    PLUGIN_PY = plugin_py_dir()
    if not os.path.isdir(PLUGIN_PY):
        raise SystemExit("找不到插件 Python 目录: %s" % PLUGIN_PY)
    if PLUGIN_PY not in sys.path:
        sys.path.insert(0, PLUGIN_PY)
    patch_json()
    import remote_execution as rx
    return rx


def discover(rx, timeout=12.0, loopback_only=True):
    """发现本机 UE 节点。

    loopback_only=True 时把 UDP 只绑在 127.0.0.1：不监听所有网卡，
    Windows 防火墙一般不再弹「允许访问网络」，也收不到同事机器的节点。
    某些系统上回环绑不上组播组，则自动退回默认绑定再试一轮。
    """
    def _once(bind_to_loopback, timeout):
        cfg = rx.RemoteExecutionConfig()
        if bind_to_loopback:
            cfg.multicast_bind_address = "127.0.0.1"
        cfg.command_endpoint = ("127.0.0.1", 6776)
        session = rx.RemoteExecution(cfg)
        try:
            session.start()
        except Exception:
            return None, []
        t0 = time.time()
        while time.time() - t0 < timeout:
            nodes = session.remote_nodes
            if nodes:
                return session, nodes
            time.sleep(0.5)
        session.stop()
        return None, []

    session, nodes = _once(loopback_only, min(6.0, timeout))
    if session:
        return session, nodes
    if loopback_only:
        print("本机回环没发现节点，改用默认网卡再试一次 ...")
        session, nodes = _once(False, max(6.0, timeout - 6.0))
        if session:
            return session, nodes
    return None, []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--file")
    ap.add_argument("--eval")
    ap.add_argument("--node", help="指定节点 id（前缀匹配）")
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--allow-remote", action="store_true", help="允许连接非本机节点（危险）")
    a = ap.parse_args()

    rx = load_client()
    print("正在发现 UE 节点（UDP 239.0.0.1:6766）...")
    session, nodes = discover(rx, a.timeout)
    if not session:
        print("!! 没有发现本机 UE 编辑器。依次确认：")
        print("   1) 编辑器已打开并加载了工程（不是 Epic 启动器）")
        print("   2) 编辑器里 Python Editor Script Plugin 的 Remote Execution 是开的")
        print("      （Project Settings 搜 Python；或在 Output Log 输入 py 1+1 看插件是否工作）")
        print("   3) 编辑器端与工具端的 Python 插件刚被重启过时，等 10 秒或重启编辑器再试")
        print("   注：本工具只用 127.0.0.1 回环通信，不访问外网。")
        return 2

    print("发现 %d 个节点：" % len(nodes))
    local_nodes = []
    for n in nodes:
        machine = str(n.get("machine", "")).upper()
        is_local = (machine == LOCAL_MACHINE)
        tag = "  <本机>" if is_local else ""
        print("   id=%s  machine=%s  project=%s%s"
              % (n.get("node_id"), n.get("machine"), n.get("project_name"), tag))
        if is_local:
            local_nodes.append(n)

    if a.list:
        session.stop()
        return 0

    if not a.allow_remote:
        nodes = local_nodes
        if not nodes:
            print("!! 没有发现本机节点（本机名 %s）。为安全起见不会连接其他机器。" % LOCAL_MACHINE)
            session.stop()
            return 2

    target = None
    if a.node:
        for n in nodes:
            if str(n.get("node_id", "")).startswith(a.node):
                target = n
                break
    if target is None:
        target = nodes[0]
    print("连接节点 %s (%s) ..." % (target.get("node_id"), target.get("machine")))
    session.open_command_connection(target["node_id"])

    try:
        if a.file:
            if not os.path.isfile(a.file):
                print("!! 文件不存在: %s" % a.file)
                return 2
            # 被执行的脚本在编辑器里是 exec 运行的，拿不到自己的 __file__，
            # 也就不知道自己属于哪个工具目录。先把输出目录塞进 builtins，
            # 脚本（如 cbx.py）读它就知道该把 json 写到哪里。
            jobs = os.path.join(TOOL_ROOT, "runtime", "jobs").replace("\\", "/")
            inject = "import builtins; builtins.ASBX_JOBS_DIR = %r" % jobs
            try:
                session.run_command(inject, exec_mode=MODE_EVAL)
            except Exception as exc:
                print("!! 注入输出目录失败（继续执行）: %s" % exc)
            print("执行文件: %s" % a.file)
            res = session.run_command(a.file.replace("\\", "/"), exec_mode=MODE_EXEC_FILE)
        elif a.eval:
            print("求值: %s" % a.eval)
            res = session.run_command(a.eval, exec_mode=MODE_EVAL)
        else:
            print("需要 --file 或 --eval")
            return 2

        ok = res.get("success") if isinstance(res, dict) else None
        print("成功: %s" % ok)
        if isinstance(res, dict) and "result" in res:
            print("结果: %s" % json.dumps(res.get("result"), ensure_ascii=False)[:2000])
        out = (res or {}).get("output", "")
        if out:
            print("--- 输出 ---")
            print(out[:4000])
        err = (res or {}).get("error", "")
        if err:
            print("--- 错误 ---")
            print(err[:4000])
        return 0 if ok else 1
    finally:
        session.close_command_connection()
        session.stop()


if __name__ == "__main__":
    sys.exit(main())
