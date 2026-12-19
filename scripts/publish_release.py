# -*- coding: utf-8 -*-
"""把「使用版」打成 zip，并可一键发布到 GitHub Releases。

    python scripts/publish_release.py                # 只生成 zip
    python scripts/publish_release.py --upload       # 建 Release 并上传 zip
    python scripts/publish_release.py --tag v0.4.0   # 指定 tag（默认用 build_release 的版本号）
    python scripts/publish_release.py --notes notes.md

为什么需要这个脚本：
  源码仓库只放源码（能 diff、体积小），使用者要的是能双击运行的整包。
  两者靠 Release 里的附件连接：仓库永远保持几百 KB，附件是 10 MB 的 zip。
  「别人拉取的直接就是这个软件」的正确做法是让他下载附件，而不是 clone 仓库。

凭据从哪来：
  不从命令行参数读 token（会留在历史里），而是问 git 的凭据管理器要
  （Windows 上就是登录 GitHub 时存的那份）。取不到会提示你先 git push 一次。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import build_release as br   # noqa: E402  复用版本号与 EXE 名

PLATFORM = "win64"


def sh(cmd, cwd=None, check=False):
    r = subprocess.run(cmd, cwd=cwd or ROOT, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise SystemExit("命令失败: %s\n%s" % (" ".join(cmd), r.stderr.strip()))
    return r.stdout.strip()


def remote_info():
    """从 origin 的 URL 里解析 owner/repo"""
    url = sh(["git", "config", "--get", "remote.origin.url"])
    m = re.search(r"[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?$", url)
    if not m:
        raise SystemExit("解析不了 origin: %s" % url)
    return m.group(1), m.group(2)


def gh_token():
    """问 git 凭据管理器要 GitHub token（不写进任何文件）"""
    p = subprocess.run(["git", "credential", "fill"], cwd=ROOT,
                       input="protocol=https\nhost=github.com\n\n",
                       capture_output=True, text=True)
    for line in (p.stdout or "").splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1].strip()
    raise SystemExit(
        "拿不到 GitHub 凭据。先手动执行一次 `git push origin main` 并登录，\n"
        "或者在 Git Credential Manager 里登录同一个账号后再跑本脚本。")


def asset_names(version, tag):
    # v0.4.1 / v0.5.0 在 API 限流时只会猜旧名称，先尝试大写 V。
    return ("UE4toVideo_%s_%s.zip" % (version, PLATFORM),
            "UE4AStoVideo_%s_%s.zip" % (tag.upper(), PLATFORM))


def make_zip(dst_dir, version, out_dir):
    """打 zip：里面带一层目录名，别人解压不会散落一地"""
    name = asset_names(version, version)[0]
    with open(os.path.join(dst_dir, br.MANIFEST), encoding="utf-8") as fh:
        manifest = json.load(fh)
    if manifest.get("version") != version:
        raise SystemExit("使用版版本号不匹配，请重新打包")
    for exe in (br.EXE, br.LEGACY_EXE):
        if exe not in manifest["files"] or not os.path.isfile(os.path.join(dst_dir, exe)):
            raise SystemExit("使用版缺少更新入口 %s，请重新打包" % exe)
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, name)
    top = os.path.basename(dst_dir.rstrip("\\/"))

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(dst_dir):
            dirs[:] = [d for d in dirs if d not in ("runtime", "__pycache__")]
            for f in sorted(files):
                # .release.json 记着开发机路径，是本地生成标记，不该随包发出去；
                # settings.local.json 是打包机自己的引擎路径，发出去既泄路径又会盖掉用户的；
                # manifest.json 要发（新版启动靠它清理旧版本残留）
                if f == ".release.json":
                    continue
                p = os.path.join(root, f)
                if os.path.relpath(p, dst_dir).replace("\\", "/") == "config/settings.local.json":
                    continue
                arc = os.path.join(top, os.path.relpath(p, dst_dir)).replace("\\", "/")
                zf.write(p, arc)
    size = os.path.getsize(out)
    print("zip : %s (%.1f MB)" % (out, size / 1048576.0))
    return out, name


def api(path, token, method="POST", data=None, raw=None, ctype="application/json"):
    url = path if path.startswith("http") else ("https://api.github.com" + path)
    body = raw if raw is not None else (json.dumps(data).encode("utf-8") if data else None)
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "UE4toVideo-publisher")
    if body is not None:
        req.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:600]
        raise SystemExit("GitHub API %s %s -> %s\n%s" % (method, url, exc.code, detail))


def ensure_tag(tag, version):
    """本地没有就打上并推送（Release 必须对应一个真实存在的 tag）"""
    if tag not in sh(["git", "tag", "-l"]).split():
        sh(["git", "tag", "-a", tag, "-m", "UE4toVideo %s" % version], check=True)
        print("本地已打 tag %s" % tag)
    r = sh(["git", "push", "origin", tag])
    print("push tag: %s" % (r.splitlines()[-1] if r else "完成"))


def _version_meta():
    """读 src/core/version.py 的版本说明与「重大更新」大字标题（与界面弹窗同一份数据）"""
    core = os.path.join(ROOT, "src", "core")
    if core not in sys.path:
        sys.path.insert(0, core)
    try:
        import version as ver
        return getattr(ver, "RELEASE_NOTES", {}), getattr(ver, "RELEASE_BANNERS", {})
    except Exception:
        return {}, {}


def release_body(version, notes_file):
    if notes_file and os.path.isfile(notes_file):
        return open(notes_file, encoding="utf-8").read()
    notes_map, banners = _version_meta()
    items = notes_map.get(version)
    if items:
        lines = []
        banner = banners.get(version) or ""
        if banner:
            # 醒目大字报：Markdown 一级标题就是页面最大的粗体字
            lines += ["# %s" % banner, ""]
        lines += [
            "**UE4toVideo %s**　UE4 Animation Sequence / Montage → MP4 批量导出（适配 UE 4.26 / 4.27，4.20–4.25 实验适配）" % version,
            "",
        ]
        # 按重要程度分组：新增 → 修复 → 优化 → 注意（同组内保持 version.py 里的先后顺序）
        for kind in ("新增", "修复", "优化", "注意"):
            group = [text for k, text in items if k == kind]
            if not group:
                continue
            lines += ["## %s" % kind, ""]
            lines += ["- %s" % text for text in group]
            lines.append("")
        lines += [
            "---",
            "",
            "### 下载与安装",
            "",
            "两个 ZIP 内容相同。旧名称的附件和程序入口用于兼容旧版自动更新与快捷方式。",
            "",
            "1. 下载下方 `UE4toVideo_%s_%s.zip`" % (version, PLATFORM),
            "2. 解压到任意目录（比如 `D:\\Tools\\`），不要放在 UE 工程目录里",
            "3. 双击 `UE4toVideo.exe`，首次启动按提示填 `config/settings.local.json`（或点「自动检测 UE」）",
            "",
        ]
        return "\n".join(lines)
    log = sh(["git", "log", "--pretty=- %s", "-8"])
    return """## UE4toVideo %s

UE4 Animation Sequence → MP4 批量导出　适配 UE 4.26 / 4.27，4.20–4.25 实验适配

### 这个版本改了什么

%s

### 怎么用

1. 下载下方 `UE4toVideo_%s_%s.zip`
2. 解压到任意目录（比如 `D:\\Tools\\`），不要放在 UE 工程目录里
3. 双击 `UE4toVideo.exe`，首次启动会生成配置模板并红字提示要填的 4 个路径
4. 填好 `config/settings.local.json` 后重启 → UE 里多选 AS → 点「读取选中 AS」
""" % (version, log, version, PLATFORM)


def upload(owner, repo, version, tag, zip_path, zip_name, notes_file):
    token = gh_token()
    info = api("/repos/%s/%s" % (owner, repo), token, method="GET")
    print("仓库: %s (%s)" % (info.get("full_name"), "private" if info.get("private") else "public"))

    names = asset_names(version, tag)
    if zip_name != names[0]:
        raise SystemExit("安装包名称不匹配")
    releases = api("/repos/%s/%s/releases?per_page=100" % (owner, repo), token, method="GET")
    rel = next((r for r in releases if r["tag_name"] == tag), None)
    if rel and not rel["draft"]:
        raise SystemExit("此版本已公开。请先确认版本并将原发布撤回为草稿，再替换附件。")
    if not rel:
        rel = api("/repos/%s/%s/releases" % (owner, repo), token, data={
            "tag_name": tag,
            "name": "UE4toVideo %s" % version,
            "body": release_body(version, notes_file),
            "draft": True,
            "prerelease": False,
        })
        print("已创建 Release id=%s" % rel["id"])

    # 仅在草稿中替换同名附件。两个包都上传成功后才对外发布。
    for asset in api("/repos/%s/%s/releases/%s/assets" % (owner, repo, rel["id"]),
                     token, method="GET"):
        if asset.get("name") in names:
            api("/repos/%s/%s/releases/assets/%s" % (owner, repo, asset["id"]),
                token, method="DELETE")
            print("删掉同名旧附件 %s" % asset["name"])

    with open(zip_path, "rb") as fh:
        blob = fh.read()
    for name in names:
        url = ("https://uploads.github.com/repos/%s/%s/releases/%s/assets?name=%s"
               % (owner, repo, rel["id"], urllib.parse.quote(name)))
        asset = api(url, token, raw=blob, ctype="application/zip")
        if asset["state"] != "uploaded" or asset["size"] != len(blob):
            raise SystemExit("附件未完整上传 " + name)
        print("已上传 %s (%.1f MB)" % (name, len(blob) / 1048576.0))
    rel = api("/repos/%s/%s/releases/%s" % (owner, repo, rel["id"]), token,
              method="PATCH", data={"draft": False, "body": release_body(version, notes_file)})
    print("\n发布页: %s" % rel["html_url"])
    print("下载   : %s/releases/latest" % info.get("html_url"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=os.path.join(os.path.dirname(ROOT), "UE4toVideo"))
    ap.add_argument("--out", default=os.path.join(os.path.dirname(ROOT), "dist_release"))
    ap.add_argument("--tag", default="v" + br.VERSION.lstrip("Vv").lower())
    ap.add_argument("--upload", action="store_true", help="创建 GitHub Release 并上传")
    ap.add_argument("--notes", default="", help="Release 说明（markdown 文件）")
    a = ap.parse_args()

    src = os.path.abspath(a.src)
    marker = os.path.join(src, ".release.json")
    if not os.path.isfile(marker):
        raise SystemExit("找不到使用版目录或标记: %s\n先跑 python scripts/build_release.py" % src)
    meta = json.load(open(marker, encoding="utf-8"))
    if meta.get("version") != br.VERSION:
        print("注意：使用版是 %s，脚本版本是 %s" % (meta.get("version"), br.VERSION))

    version = br.VERSION
    zip_path, zip_name = make_zip(src, version, os.path.abspath(a.out))

    if not a.upload:
        print("\n只生成了 zip。要发布请加 --upload")
        print("手动发布：把 %s 拖到 GitHub 的 Releases 页新建的 tag %s 下" % (zip_name, a.tag))
        return 0

    owner, repo = remote_info()
    ensure_tag(a.tag, version)
    upload(owner, repo, version, a.tag, zip_path, zip_name, a.notes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
