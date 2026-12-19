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
import importlib.util
import uuid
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
            if os.path.isfile(os.path.join(cand, "remote_execution.py")):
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


class _PluginJson:
    """仅为老版 remote_execution.py 兼容已移除的 encoding 参数。"""
    def __getattr__(self, name):
        return getattr(json, name)

    @staticmethod
    def loads(data, *args, **kwargs):
        kwargs.pop("encoding", None)
        return json.loads(data, *args, **kwargs)


def load_client():
    global PLUGIN_PY
    PLUGIN_PY = plugin_py_dir()
    path = os.path.join(PLUGIN_PY, "remote_execution.py")
    if not os.path.isfile(path):
        raise SystemExit("引擎未提供 remote_execution.py，请检查引擎路径或使用本地桥接。")
    spec = importlib.util.spec_from_file_location("remote_execution", path)
    rx = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rx)
    for name in ("_json", "json"):
        if getattr(rx, name, None) is json:
            setattr(rx, name, _PluginJson())
    return rx


def choose_target(nodes, prefix, project):
    if prefix:
        matches = [n for n in nodes if str(n.get("node_id", "")).startswith(prefix)]
    elif project:
        matches = [n for n in nodes if str(n.get("project_name") or "").lower() == project.lower()]
        if not matches and len(nodes) == 1 and not nodes[0].get("project_name"):
            matches = nodes
    else:
        matches = nodes
    if len(matches) != 1:
        raise ValueError("无法唯一匹配编辑器 %s，请重新自动检测 UE 或关闭同名工程。" % (prefix or project))
    return matches[0]


def local_request(entry, project):
    """仅当用户主动在本机编辑器开启了桥接时使用。没有脚本内容或任意路径参数。"""
    folder = os.path.join(TOOL_ROOT, "runtime", "bridge")
    try:
        with open(os.path.join(folder, "session.json"), encoding="utf-8") as fh:
            info = json.load(fh)
        if (not project or info["project"].lower() != project.lower()
                or abs(time.time() - info["time"]) > 8):
            return None
    except (ValueError, OSError, KeyError, AttributeError, TypeError):
        return None
    key = uuid.uuid4().hex
    path = os.path.join(folder, key)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(dict(session=info["session"], entry=entry, time=time.time()), fh)
    os.replace(path + ".tmp", path + ".request")
    try:
        start = time.monotonic()
        end = start + 210
        while time.monotonic() < end:
            if os.path.isfile(path + ".request") and time.monotonic() - start > 15:
                return {"success": False, "error": "本地桥接未响应，请重新打开桥接。"}
            if os.path.isfile(path + ".reply"):
                with open(path + ".reply", encoding="utf-8") as fh:
                    return json.load(fh)
            time.sleep(0.15)
        return {"success": False, "error": "本地桥接超时，请检查 UE 编辑器。"}
    finally:
        for suffix in (".request", ".reply"):
            try:
                os.remove(path + suffix)
            except OSError:
                pass


def discover(rx, timeout=12.0, loopback_only=True, project=""):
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
                # 同时启动多个工程时，等待本机所选工程应答。
                if not project or any(str(n.get("machine", "")).upper() == LOCAL_MACHINE
                                      and (n.get("project_name") or "").lower() == project.lower()
                                      for n in nodes):
                    return session, nodes
            time.sleep(0.5)
        if session.remote_nodes and not bind_to_loopback:
            return session, session.remote_nodes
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

    project = os.path.splitext(os.path.basename(_cfg_ue().get("project_file") or ""))[0]
    folder = os.path.join(TOOL_ROOT, "src", "adapters", "ue426")
    entry = os.path.basename(a.file or "")
    if (entry in ("cbx.py", "render_jobs.py") and not a.node and not a.allow_remote
            and os.path.normcase(os.path.abspath(a.file)) == os.path.normcase(os.path.join(folder, entry))):
        result = local_request(entry, project)
        if result is not None:
            print("成功: %s" % result.get("success"))
            if result.get("error"):
                print("!! " + result["error"])
            return 0 if result.get("success") else 1

    rx = load_client()
    print("正在发现 UE 节点（UDP 239.0.0.1:6766）...")
    session, nodes = discover(rx, a.timeout, project=project if a.file and not a.node else "")
    if not session:
        print("!! 没有发现本机 UE 编辑器。依次确认：")
        print("   1) 编辑器已打开并加载了工程（不是 Epic 启动器）")
        print("   2) 编辑器里 Python Editor Script Plugin 的 Remote Execution 是开的")
        print("      （Project Settings 搜 Python；或在 Output Log 输入 py 1+1 看插件是否工作）")
        print("   3) 编辑器端与工具端的 Python 插件刚被重启过时，等 10 秒或重启编辑器再试")
        print("   注：默认只连接本机编辑器。旧版可手动运行 src/adapters/ue426/local_bridge.py。")
        return 2

    if not a.allow_remote:
        nodes = [n for n in nodes if str(n.get("machine", "")).upper() == LOCAL_MACHINE]
    print("发现 %d 个节点：" % len(nodes))
    for n in nodes:
        machine = str(n.get("machine", "")).upper()
        is_local = (machine == LOCAL_MACHINE)
        tag = "  <本机>" if is_local else ""
        print("   id=%s  machine=%s  project=%s%s"
              % (n.get("node_id"), n.get("machine"), n.get("project_name"), tag))

    if a.list:
        session.stop()
        return 0

    if not nodes:
        print("!! 未发现本机 UE 节点，请确认已启用远程执行或本地桥接。")
        session.stop()
        return 2

    try:
        target = choose_target(nodes, a.node, project if a.file else "")
    except ValueError as exc:
        session.stop()
        print("!! %s" % exc)
        return 2
    print("连接节点 %s (%s) ..." % (target.get("node_id"), target.get("machine")))
    try:
        session.open_command_connection(target["node_id"])
        if a.file:
            if not os.path.isfile(a.file):
                print("!! 文件不存在: %s" % a.file)
                return 2
            # 引擎的 ExecuteFile 为脚本设置 __file__，无需修改编辑器 builtins。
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
        session.stop()


if __name__ == "__main__":
    sys.exit(main())
