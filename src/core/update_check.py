# -*- coding: utf-8 -*-
"""检查更新：问一次 GitHub 的 releases/latest，和本地版本比大小。

设计上的取舍：
  · 不下载、不自动安装 —— 只负责「有没有新的」，剩下的交给浏览器/用户。
    自动更新要签名、要替换运行中的 exe、要处理杀软误报，收益不值这个风险。
  · 私有仓库匿名查不到（404/403），此时不假装成功，而是明确告诉用户原因，
    并允许在 settings.local.json 里放一个只存在本机的 token 供自己用。
  · 全部逻辑只用标准库，打包体积不变。
"""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from version import APP_NAME, APP_VERSION, UPDATE_REPO, UPDATE_REPO_ALIASES

API = "https://api.github.com"
TIMEOUT = 8.0


class UpdateError(Exception):
    """查不到（网络/权限/格式），消息直接可以给用户看。"""


def parse_version(text):
    """'V0.4.1' / 'v0.4' / '0.4.1.2' -> 四段元组；解析不出来给 (0, 0, 0, 0)。

    多留一段是因为补丁版可能写成 V0.4.1.2 —— 只比三段的话它和 V0.4.1 相等，
    检查更新会永远说「已是最新」。
    """
    nums = re.findall(r"\d+", str(text or ""))
    if not nums:
        return (0, 0, 0, 0)
    nums = [int(n) for n in nums[:4]]
    while len(nums) < 4:
        nums.append(0)
    return tuple(nums)


def is_newer(latest, current):
    return parse_version(latest) > parse_version(current)


def _request(url, token=None):
    req = urllib.request.Request(url)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "%s/%s" % (APP_NAME, APP_VERSION))
    if token:
        req.add_header("Authorization", "Bearer %s" % token)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError(
                "仓库里还没有已发布的 Release（或仓库不公开，匿名访问不到）。")
        if exc.code in (401, 403):
            raise UpdateError(
                "访问被拒绝（HTTP %d）。\n"
                "多半是仓库未公开，或本机匿名请求被限流。" % exc.code)
        raise UpdateError("服务器返回 HTTP %d。" % exc.code)
    except urllib.error.URLError as exc:
        raise UpdateError("网络连不上 GitHub：%s" % (exc.reason,))
    except Exception as exc:                     # noqa: BLE001
        raise UpdateError("检查更新失败：%s" % exc)


def latest_release(repo=None, token=None):
    """返回 {'version','tag','url','notes','assets'}；失败抛 UpdateError。"""
    repo = repo or UPDATE_REPO
    data = _request("%s/repos/%s/releases/latest" % (API, repo), token=token)
    tag = data.get("tag_name") or data.get("name") or ""
    if not tag:
        raise UpdateError("Release 里没有版本号，无法比较。")
    assets = []
    for item in data.get("assets") or []:
        assets.append({
            "name": item.get("name", ""),
            "size": item.get("size", 0),
            "url": item.get("browser_download_url", ""),
        })
    return {
        "version": tag,
        "tag": tag,
        "url": data.get("html_url") or ("https://github.com/%s/releases" % repo),
        "notes": (data.get("body") or "").strip(),
        "published_at": data.get("published_at") or "",
        "assets": assets,
        "via": "api",
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def web_latest(repo=None):
    """API 被限流时的兜底：读 releases/latest 的 302 跳转目标。

    公开仓库访问 github.com/<repo>/releases/latest 会 302 到 /releases/tag/V0.4.1，
    版本号就在跳转地址里。网页请求的限流比 api.github.com 宽松得多，
    所以 API 403 时这一步往往还能成。拿不到 Release 说明或附件内容，
    只够回答「有没有新版、新版号是多少」。
    """
    repo = repo or UPDATE_REPO
    url = "https://github.com/%s/releases/latest" % repo
    req = urllib.request.Request(url)
    req.add_header("User-Agent", "%s/%s" % (APP_NAME, APP_VERSION))
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=TIMEOUT) as resp:      # 理论上 302，不跟
            final = resp.geturl()
    except urllib.error.HTTPError as exc:
        if exc.code in (301, 302, 303, 307, 308):
            final = exc.headers.get("Location") or ""
        elif exc.code == 404:
            raise UpdateError("仓库里还没有已发布的 Release（或仓库不公开）。")
        else:
            raise UpdateError("服务器返回 HTTP %d。" % exc.code)
    except urllib.error.URLError as exc:
        raise UpdateError("网络连不上 GitHub：%s" % (exc.reason,))
    m = re.search(r"/releases/tag/([^/?#]+)", final or "")
    if not m:
        raise UpdateError("没能从发布页读出最新版本号。")
    tag = urllib.parse.unquote(m.group(1))
    return {
        "version": tag,
        "tag": tag,
        "url": "https://github.com/%s/releases/tag/%s" % (repo, tag),
        "notes": "",
        "published_at": "",
        "assets": [],
        "via": "web",
    }


def check_any(repo=None, token=None):
    """先走 API（能带版本说明和附件）；被限流/拒绝就退到网页跳转。

    仓库改名过渡期会依次试 UPDATE_REPO 和旧名字，第一个成功的就返回。
    """
    repos = [repo] if repo else [UPDATE_REPO] + list(UPDATE_REPO_ALIASES)
    last = None
    for one in repos:
        try:
            try:
                return latest_release(repo=one, token=token)
            except UpdateError as exc:
                if token:               # 自己填了 token 还失败，就是真失败
                    raise
                last = exc
                try:
                    return web_latest(repo=one)
                except UpdateError:
                    pass
        except UpdateError as exc:
            last = exc
    raise last or UpdateError("检查更新失败：未知原因")


def check(token=None, repo=None, current=None):
    """完整的一步：查到最新版 + 判断是否有更新。"""
    current = current or APP_VERSION
    rel = check_any(repo=repo, token=token)
    rel["current"] = current
    rel["has_update"] = is_newer(rel["version"], current)
    return rel
