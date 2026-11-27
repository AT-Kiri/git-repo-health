"""仓库获取层：URL 解析 → 快照下载 → 安全解压。

主路径刻意不用 GitHub REST API 逐文件拉取，原因：
  * 未认证 API 只有 60 次/小时，遍历一个 500 文件的仓库必然 403；
  * tarball 走 codeload，一次请求拿到完整快照，不计入 API 配额。

降级链：tarball → git shallow clone → API trees（只拿路径，标记 partial）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "repo-ready-scanner/1.0 (+https://github.com)"
MAX_ARCHIVE_BYTES = 120 * 1024 * 1024      # 压缩包上限 120MB
MAX_EXTRACT_BYTES = 400 * 1024 * 1024      # 解压后上限 400MB
MAX_MEMBERS = 25000                         # 文件数上限

URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?"
    r"(?P<host>github\.com|gitlab\.com|gitee\.com|gitea\.com|codeberg\.org|[a-z0-9.\-]+\.[a-z]{2,})"
    r"/(?P<owner>[^/]+)/(?P<repo>[^/?#]+?)"
    r"(?:\.git)?"
    r"(?:/(?:tree|blob|-/tree)/?(?P<ref>[^/?#]+))?"
    r"(?:[/?#].*)?$",
    re.I,
)


class FetchError(RuntimeError):
    """对外可见的失败原因，会原样展示到前端。"""


# ------------------------------------------------------------------ URL 解析
def parse_repo_url(raw: str) -> dict:
    raw = (raw or "").strip()
    if not raw:
        raise FetchError("请输入仓库地址")
    if raw.startswith("git@"):                     # git@github.com:owner/repo.git
        raw = raw.replace(":", "/", 1).replace("git@", "https://", 1)
    if not raw.startswith("http"):
        raw = "https://" + raw
    m = URL_RE.match(raw)
    if not m:
        raise FetchError("无法解析仓库地址，示例：https://github.com/owner/repo")
    host = m.group("host").lower()
    owner = m.group("owner")
    repo = m.group("repo")
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        raise FetchError("地址里缺少 owner 或 repo")
    return {"host": host, "owner": owner, "repo": repo, "ref": m.group("ref")}


# ------------------------------------------------------------------ HTTP
def _opener() -> urllib.request.OpenerDirector:
    # 显式构建，避免环境里被注入的 ProxyHandler 缺失导致内网/代理环境行为不一致
    handlers = [urllib.request.ProxyHandler(), urllib.request.HTTPSHandler()]
    return urllib.request.build_opener(*handlers)


def _request(url: str, timeout: int = 30, headers: dict | None = None) -> urllib.request.Request:
    hdrs = {"User-Agent": UA, "Accept": "*/*"}
    token = os.environ.get("GITHUB_TOKEN")
    if token and "api.github.com" in url:
        hdrs["Authorization"] = f"Bearer {token}"
    if headers:
        hdrs.update(headers)
    return urllib.request.Request(url, headers=hdrs)


def _get_json(url: str, timeout: int = 20) -> dict:
    with _opener().open(_request(url), timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def fetch_meta(info: dict) -> dict:
    """拿仓库元信息。失败不阻断扫描，只是报告里少几个字段。"""
    meta = {
        "description": None, "stars": None, "language": None,
        "license": None, "pushed_at": None, "archived": False,
        "default_branch": None, "head_commit": None,
    }
    if info["host"] != "github.com":
        return meta
    base = f"https://api.github.com/repos/{info['owner']}/{info['repo']}"
    try:
        data = _get_json(base)
        meta.update({
            "description": data.get("description"),
            "stars": data.get("stargazers_count"),
            "language": data.get("language"),
            "license": (data.get("license") or {}).get("spdx_id"),
            "pushed_at": data.get("pushed_at"),
            "archived": bool(data.get("archived")),
            "default_branch": data.get("default_branch"),
        })
        branch = info["ref"] or meta["default_branch"] or "main"
        try:
            ref = _get_json(f"{base}/git/ref/heads/{urllib.parse.quote(branch, safe='')}")
            meta["head_commit"] = ref.get("object", {}).get("sha")
        except Exception:
            pass
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            meta["meta_note"] = "GitHub API 限流，元信息字段缺失（可设置 GITHUB_TOKEN 提升额度）"
        elif exc.code == 404:
            raise FetchError("仓库不存在或为私有仓库（公开访问返回 404）") from exc
        else:
            meta["meta_note"] = f"元信息获取失败：HTTP {exc.code}"
    except Exception as exc:                      # 网络异常不应阻断主流程
        meta["meta_note"] = f"元信息获取失败：{type(exc).__name__}"
    return meta


def _archive_url(info: dict, branch: str) -> str:
    host, owner, repo = info["host"], info["owner"], info["repo"]
    quoted = urllib.parse.quote(branch, safe="")
    if host == "github.com":
        return f"https://codeload.github.com/{owner}/{repo}/tar.gz/refs/heads/{quoted}"
    if host == "gitlab.com":
        return f"https://gitlab.com/{owner}/{repo}/-/archive/{quoted}/{repo}-{quoted}.tar.gz"
    if host == "gitee.com":
        return f"https://gitee.com/{owner}/{repo}/repository/archive/{quoted}.tar.gz"
    if host == "codeberg.org":
        return f"https://codeberg.org/{owner}/{repo}/archive/{quoted}.tar.gz"
    # Gitea / 自建
    return f"https://{host}/{owner}/{repo}/archive/{quoted}.tar.gz"


def download_archive(info: dict, branch: str, workdir: str, progress=None) -> str:
    """下载带重试：网络抖动不该直接让整次体检失败。

    404 是确定性错误（分支不存在 / 仓库私有），重试无意义，立刻上抛走降级。
    """
    last: FetchError | None = None
    for attempt in range(3):
        try:
            return _download_once(info, branch, workdir, progress)
        except FetchError as exc:
            last = exc
            if "404" in str(exc):
                raise
            if attempt < 2:
                if progress:
                    progress("download", f"下载失败，第 {attempt + 1} 次重试", str(exc))
                time.sleep(0.8 * (attempt + 1))
    assert last is not None
    raise last


def _download_once(info: dict, branch: str, workdir: str, progress=None) -> str:
    url = _archive_url(info, branch)
    if progress:
        progress("download", f"下载快照 {branch}", url)
    dest = os.path.join(workdir, "snapshot.tar.gz")
    total = 0
    try:
        with _opener().open(_request(url, headers={"Accept": "application/x-gzip, */*"}), timeout=60) as resp:
            length = resp.headers.get("Content-Length")
            if length and int(length) > MAX_ARCHIVE_BYTES:
                raise FetchError(f"仓库过大（{int(length) / 1048576:.0f}MB），超过 {MAX_ARCHIVE_BYTES // 1048576}MB 上限")
            with open(dest, "wb") as fh:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_ARCHIVE_BYTES:
                        raise FetchError(f"仓库超过 {MAX_ARCHIVE_BYTES // 1048576}MB 上限，已中止下载")
                    fh.write(chunk)
    except urllib.error.HTTPError as exc:
        raise FetchError(f"快照下载失败：HTTP {exc.code}（分支 {branch} 可能不存在）") from exc
    except FetchError:
        raise
    except Exception as exc:
        raise FetchError(f"快照下载失败：{type(exc).__name__} - {exc}") from exc
    # 用魔数判断，而不是体积——合法但很小的仓库（单文件 README）也是有效快照
    try:
        with open(dest, "rb") as fh:
            magic = fh.read(2)
    except OSError as exc:
        raise FetchError(f"快照落盘失败：{exc}") from exc
    if magic != b"\x1f\x8b":
        raise FetchError("返回内容不是 gzip 归档，可能该地址不是仓库快照")
    return dest


# ------------------------------------------------------------------ 解压
def safe_extract(archive: str, dest: str, progress=None) -> str:
    """自己实现解压：校验路径逃逸、限制体积与文件数，剥掉快照首层目录。"""
    if progress:
        progress("extract", "安全解压快照", "")
    os.makedirs(dest, exist_ok=True)
    written = 0
    count = 0
    roots: set[str] = set()
    try:
        with tarfile.open(archive, "r:gz") as tf:
            for member in tf:
                if count >= MAX_MEMBERS:
                    break
                if not member.isfile():
                    continue
                # 归一化 + 逃逸校验（防 ../ 穿越与绝对路径）
                name = member.name.replace("\\", "/").lstrip("/")
                parts = [p for p in name.split("/") if p not in ("", ".", "..")]
                if not parts:
                    continue
                roots.add(parts[0])
                rel = "/".join(parts[1:]) or parts[0]
                target = os.path.normpath(os.path.join(dest, rel))
                if os.path.commonpath([os.path.abspath(target), os.path.abspath(dest)]) != os.path.abspath(dest):
                    continue                                     # 逃逸，丢弃
                written += member.size
                if written > MAX_EXTRACT_BYTES:
                    raise FetchError(f"解压后体积超过 {MAX_EXTRACT_BYTES // 1048576}MB 上限")
                os.makedirs(os.path.dirname(target), exist_ok=True)
                src = tf.extractfile(member)
                if src is None:
                    continue
                with src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, 256 * 1024)
                count += 1
    except tarfile.TarError as exc:
        raise FetchError(f"快照格式错误：{exc}") from exc
    if count == 0:
        raise FetchError("快照为空，或压缩包结构不受支持")
    # GitHub/Gitee 的快照都有一层 repo-branch/ 目录
    if len(roots) == 1:
        only = os.path.join(dest, next(iter(roots)))
        if os.path.isdir(only):
            return only
    return dest


# ------------------------------------------------------------------ 降级：git clone
def shallow_clone(info: dict, branch: str, workdir: str, progress=None) -> str:
    if not shutil.which("git"):
        raise FetchError("未安装 git，无法使用降级方案")
    target = os.path.join(workdir, "clone")
    url = f"https://{info['host']}/{info['owner']}/{info['repo']}.git"
    cmd = ["git", "clone", "--depth", "1", "--single-branch", "--no-tags"]
    if branch:
        cmd += ["--branch", branch]
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if proxy:                                        # git 不读 HTTP(S)_PROXY，需要显式传
        cmd = cmd[:1] + ["-c", f"http.proxy={proxy}", "-c", f"https.proxy={proxy}"] + cmd[1:]
    cmd += [url, target]
    if progress:
        progress("clone", "快照下载受阻，改用 git shallow clone", "")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, env=env)
    except subprocess.TimeoutExpired as exc:
        raise FetchError("git clone 超时（180s）") from exc
    if proc.returncode != 0:
        raise FetchError("git clone 失败：" + (proc.stderr or "").strip().splitlines()[-1][:200])
    return target


# ------------------------------------------------------------------ 降级：API trees
def api_tree_paths(info: dict, branch: str, progress=None) -> list[str]:
    if info["host"] != "github.com":
        raise FetchError("该平台不支持 API 树降级")
    if progress:
        progress("tree", "降级为 GitHub API 文件树（仅路径，无内容）", "")
    base = f"https://api.github.com/repos/{info['owner']}/{info['repo']}"
    ref = _get_json(f"{base}/git/trees/{urllib.parse.quote(branch, safe='')}?recursive=1")
    if ref.get("truncated"):
        pass                                          # 大树会被截断，标记在调用方
    return [n["path"] for n in ref.get("tree", []) if n.get("type") == "blob"]


# ------------------------------------------------------------------ 编排
class Snapshot:
    def __init__(self, root: str, workdir: str, mode: str, info: dict, meta: dict, paths: list[str] | None = None):
        self.root = root
        self.workdir = workdir
        self.mode = mode            # tarball | clone | api-tree
        self.info = info
        self.meta = meta
        self.paths = paths

    def cleanup(self):
        shutil.rmtree(self.workdir, ignore_errors=True)


def acquire(raw_url: str, progress=None) -> tuple[Snapshot, list[dict]]:
    """返回 (快照, 过程日志)。失败抛 FetchError。"""
    logs: list[dict] = []

    def _log(stage: str, message: str, detail: str = ""):
        logs.append({"t": round(time.time() * 1000), "stage": stage,
                     "message": message, "detail": detail})
        if progress:
            progress(stage, message, detail)

    info = parse_repo_url(raw_url)
    meta = fetch_meta(info)
    branch = info["ref"] or meta.get("default_branch") or "main"
    info["branch"] = branch
    workdir = tempfile.mkdtemp(prefix="repoready-")

    # 1) tarball
    try:
        archive = download_archive(info, branch, workdir, _log)
        root = safe_extract(archive, os.path.join(workdir, "src"), _log)
        _log("done", f"快照就绪（tarball，{os.path.getsize(archive) // 1024}KB）")
        return Snapshot(root, workdir, "tarball", info, meta), logs
    except FetchError as exc:
        _log("warn", "tarball 路径失败，尝试降级", str(exc))

    # 2) git clone
    try:
        root = shallow_clone(info, branch, workdir, _log)
        _log("done", "快照就绪（git shallow clone）")
        return Snapshot(root, workdir, "clone", info, meta), logs
    except FetchError as exc:
        _log("warn", "clone 路径失败，尝试降级", str(exc))

    # 3) API trees
    try:
        paths = api_tree_paths(info, branch, _log)
        _log("done", f"降级完成（API 文件树，{len(paths)} 个文件，内容级扫描不可用）")
        return Snapshot("", workdir, "api-tree", info, meta, paths), logs
    except Exception as exc:
        shutil.rmtree(workdir, ignore_errors=True)
        raise FetchError(f"三种获取方式均失败：{exc}") from exc
