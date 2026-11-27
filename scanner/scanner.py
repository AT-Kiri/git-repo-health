"""扫描层：文件清单清点（inventory）+ 内容规则匹配（findings）。

两层分离的原因：
  * inventory 决定「接入就绪度」的客观证据（有没有清单、有没有启动方式），不依赖读内容；
  * findings 才是风险项，需要上下文裁决（文档/测试/示例里的命中要降级），
    否则扫描器就会「全红」，报告失去可信度。
"""
from __future__ import annotations

import json
import math
import os
import re
from collections import Counter

from . import patterns as P

MAX_FILES = 8000
MAX_CONTENT_BYTES = 512 * 1024
MAX_TOTAL_READ = 160 * 1024 * 1024
MAX_FINDINGS = 400
MAX_FINDINGS_PER_RULE_PER_FILE = 4

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


# ------------------------------------------------------------------ 工具
def shannon_entropy(text: str) -> float:
    if not text:
        return 0.0
    freq = Counter(text)
    n = len(text)
    return -sum((c / n) * math.log2(c / n) for c in freq.values())


def mask(value: str, keep: int = 4) -> str:
    v = value.strip()
    if len(v) <= keep * 2:
        return v[:1] + "*" * max(1, len(v) - 2) + v[-1:] if len(v) > 2 else "***"
    return f"{v[:keep]}****{v[-4:]}"


def read_text(path: str, limit: int = MAX_CONTENT_BYTES) -> str | None:
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    if size == 0 or size > limit:
        return None
    try:
        with open(path, "rb") as fh:
            raw = fh.read(limit)
    except OSError:
        return None
    if b"\x00" in raw[:4096]:                       # 二进制嗅探
        return None
    for enc in ("utf-8", "utf-8-sig", "gb18030", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def is_low_weight_path(rel: str) -> bool:
    return bool(P.LOW_WEIGHT_PATH_RE.search(rel))


def is_doc(rel: str) -> bool:
    return os.path.splitext(rel)[1].lower() in P.DOC_EXT


def depth(rel: str) -> int:
    return rel.count("/")


# ------------------------------------------------------------------ 文件遍历
def walk_files(root: str) -> tuple[list[str], dict]:
    rel_paths: list[str] = []
    total_bytes = 0
    truncated = False
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in P.SKIP_DIRS)
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace("\\", "/")
            if len(rel_paths) >= MAX_FILES:
                truncated = True
                break
            rel_paths.append(rel)
            try:
                total_bytes += os.path.getsize(full)
            except OSError:
                pass
        if truncated:
            break
    stats = {"total_files": len(rel_paths), "total_bytes": total_bytes,
             "truncated": truncated, "max_files": MAX_FILES}
    return rel_paths, stats


# ------------------------------------------------------------------ 清单
def build_inventory(root: str, rel_paths: list[str]) -> dict:
    inv: dict = {
        "readme": None, "license": None,
        "manifests": [], "locks": [], "docker": [], "task_runners": [],
        "ci": [], "shell_scripts": [], "windows_scripts": [],
        "env_files": [], "entry_hints": [],
    }
    root_files = [p for p in rel_paths if "/" not in p]
    for rel in rel_paths:
        base = os.path.basename(rel).lower()
        low = rel.lower()
        d = depth(rel)

        if d == 0 and P.README_RE.match(base) and inv["readme"] is None:
            inv["readme"] = rel
        if d == 0 and P.LICENSE_RE.match(base) and inv["license"] is None:
            inv["license"] = rel
        if base in P.DEP_MANIFESTS and d <= 2:
            inv["manifests"].append({
                "path": rel,
                "ecosystem": P.DEP_MANIFESTS[base],
                # 根级清单才算"这个项目怎么装"；子目录清单是子模块/示例，单独标注
                "scope": "root" if d == 0 else "module",
            })
        if base in P.DEP_LOCKS and d <= 2:
            inv["locks"].append(rel)
        if base in P.DOCKER_FILES and d <= 1:
            inv["docker"].append(rel)
        if base in P.TASK_RUNNERS and d == 0:
            # 只认根目录：docs/Makefile 是文档构建脚本，不代表项目有统一启动入口
            inv["task_runners"].append(rel)
        if any(c in low for c in P.CI_PATHS) and d <= 3:
            if rel not in inv["ci"]:
                inv["ci"].append(rel)
        if base.endswith(P.SCRIPT_EXT):
            if P.WINDOWS_SCRIPT_RE.search(base):
                # docs/make.bat、tests/*.ps1 属于辅助脚本，不代表"这个项目只能在 Windows 上跑"
                if not is_low_weight_path(rel):
                    inv["windows_scripts"].append(rel)
            elif base.endswith((".sh", ".bash", ".zsh")):
                if not is_low_weight_path(rel):
                    inv["shell_scripts"].append(rel)
        if base.startswith(".env") and base not in (
                ".env.example", ".env.sample", ".env.template", ".env.dist", ".env.defaults"):
            if not is_low_weight_path(rel):          # tests/fixtures 下的 .env 是夹具数据
                inv["env_files"].append(rel)

    # 入口提示：常见入口文件名，用于判断"能否找到从哪启动"
    for rel in root_files:
        if os.path.splitext(rel)[1].lower() in (".py", ".js", ".ts", ".go", ".java", ".rs", ".php") \
                and os.path.basename(rel).lower() in (
                    "main.py", "app.py", "manage.py", "index.js", "server.js", "main.go",
                    "main.rs", "index.ts", "app.js", "run.py", "wsgi.py", "asgi.py"):
            inv["entry_hints"].append(rel)

    inv["readme_detail"] = analyze_readme(root, inv["readme"])
    inv["package_scripts"] = analyze_package_json(root, inv["manifests"])
    inv["windows_scripts"] = sorted(inv["windows_scripts"])[:60]
    inv["env_files"] = sorted(inv["env_files"])[:40]
    inv["_dotnet"] = any(p.lower().endswith((".sln", ".csproj", ".vbproj")) for p in rel_paths)
    inv["gitignore_has_env"] = _gitignore_covers_env(root, rel_paths)
    return inv


def _gitignore_covers_env(root: str, rel_paths: list[str]) -> bool:
    for rel in rel_paths:
        if rel.lower() in (".gitignore", ".dockerignore"):
            text = read_text(os.path.join(root, rel), 64 * 1024) or ""
            if re.search(r"^\s*\.env(\*|$|\.|\s)", text, re.M) or ".env" in text:
                return True
    return False


def analyze_readme(root: str, rel: str | None) -> dict:
    detail = {"path": rel, "exists": bool(rel), "chars": 0, "has_title": False,
              "has_install": False, "has_run": False, "has_config": False,
              "has_code_block": False, "has_badge": False, "has_screenshot": False}
    if not rel:
        return detail
    text = read_text(os.path.join(root, rel), 400 * 1024) or ""
    detail["chars"] = len(text)
    detail["has_title"] = bool(re.search(r"^\s*#\s+\S", text, re.M))
    detail["has_install"] = bool(P.README_INSTALL_RE.search(text))
    detail["has_run"] = bool(P.README_RUN_RE.search(text))
    detail["has_config"] = bool(P.README_CONFIG_RE.search(text))
    detail["has_code_block"] = "```" in text or bool(re.search(r"^(?: {4}|\t)\S", text, re.M))
    detail["has_badge"] = bool(re.search(r"(shields\.io|img\.shields|badge)", text, re.I))
    detail["has_screenshot"] = bool(re.search(r"!\[[^\]]*\]\([^)]+\.(png|jpg|jpeg|gif|webp)", text, re.I))
    return detail


def analyze_package_json(root: str, manifests: list[dict]) -> dict:
    for m in manifests:
        if m["path"].lower().endswith("package.json"):
            text = read_text(os.path.join(root, m["path"]), 200 * 1024)
            if not text:
                return {}
            try:
                data = json.loads(text)
            except Exception:
                return {"parse_error": True}
            scripts = data.get("scripts") or {}
            return {"path": m["path"], "scripts": list(scripts.keys()),
                    "has_dev": "dev" in scripts or "start" in scripts}
    return {}


# ------------------------------------------------------------------ 内容扫描
def scan_content(root: str, rel_paths: list[str], progress=None) -> tuple[list[dict], dict]:
    findings: list[dict] = []
    filtered = 0
    scanned = 0
    read_bytes = 0
    skipped = Counter()

    candidates = []
    for rel in rel_paths:
        base = os.path.basename(rel).lower()
        ext = os.path.splitext(base)[1]
        if ext in P.BINARY_EXT:
            skipped["binary"] += 1
            continue
        if base in P.DEP_LOCKS or base.endswith((".min.js", ".min.css", ".map", ".lock")):
            skipped["lock_or_minified"] += 1
            continue
        candidates.append(rel)

    for idx, rel in enumerate(candidates):
        if progress and idx % 200 == 0 and candidates:
            progress("scan", f"内容扫描 {idx}/{len(candidates)}", rel)
        full = os.path.join(root, rel)
        size = os.path.getsize(full) if os.path.exists(full) else 0
        text = read_text(full)
        if text is None:
            skipped["binary"] += 1
            continue
        read_bytes += size
        if read_bytes > MAX_TOTAL_READ:
            skipped["read_budget_exceeded"] += 1
            break
        scanned += 1
        low_weight = is_low_weight_path(rel)
        in_doc = is_doc(rel)
        file_hits = Counter()
        for lineno, line in enumerate(text.splitlines(), 1):
            if not line or len(line) > 4000:
                continue
            for rule in P.CONTENT_RULES:
                if file_hits[rule["id"]] >= MAX_FINDINGS_PER_RULE_PER_FILE:
                    continue
                for m in rule["pattern"].finditer(line):
                    # 有捕获组时只取「值」本身，避免把 `PASSWORD = "xxx"` 整句带进脱敏结果
                    value = m.group(1) if m.lastindex else m.group(0)
                    # 高熵规则需要二次校验
                    if rule["id"] == "SEC009":
                        secret = value
                        if shannon_entropy(secret) < 3.5:
                            filtered += 1
                            continue
                        value = secret
                    if len(value.strip()) < 6:
                        filtered += 1
                        continue
                    # 占位符/示例语境直接过滤，但计数留痕
                    if P.PLACEHOLDER_RE.search(line):
                        filtered += 1
                        continue
                    confidence = "high" if rule["severity"] in ("critical", "high") else "medium"
                    if in_doc or low_weight:
                        confidence = "low" if confidence == "medium" else "medium"
                    snippet = line.strip()
                    masked = mask(value)
                    if rule["category"] == "secret" and value.strip() and value.strip() in snippet:
                        snippet = snippet.replace(value.strip(), masked)
                    if len(snippet) > 180:
                        snippet = snippet[:177] + "..."
                    findings.append({
                        "rule_id": rule["id"],
                        "category": rule["category"],
                        "severity": rule["severity"],
                        "title": rule["title"],
                        "path": rel,
                        "line": lineno,
                        "evidence": snippet,
                        "masked": masked if rule["category"] == "secret" else None,
                        "advice": rule["advice"],
                        "confidence": confidence,
                        "in_doc": in_doc,
                        "low_weight_path": low_weight,
                        # 文档/示例/测试目录里的命中只作提示：不扣分、不进风险清单。
                        # 否则一个文档写得好的仓库反而分数最低，评分就失去意义。
                        "informational": bool(in_doc or low_weight),
                    })
                    file_hits[rule["id"]] += 1
                    if len(findings) >= MAX_FINDINGS:
                        skipped["findings_cap"] += 1
                        break
                if len(findings) >= MAX_FINDINGS:
                    break
            if len(findings) >= MAX_FINDINGS:
                break

    findings.sort(key=lambda f: (SEVERITY_ORDER.get(f["severity"], 9), f["path"], f["line"]))
    stats = {"scanned_files": scanned, "filtered_hits": filtered,
             "skipped": dict(skipped), "read_bytes": read_bytes}
    return findings, stats


# ------------------------------------------------------------------ 对外
def analyze(snapshot, progress=None) -> dict:
    from .fetcher import FetchError

    if snapshot.mode == "api-tree":                  # 只拿到路径，内容级规则无法执行
        rel_paths = sorted(snapshot.paths or [])
        inv = _inventory_from_paths(rel_paths)
        return {"inventory": inv, "findings": [], "stats": {
            "scanned_files": 0, "filtered_hits": 0,
            "skipped": {"partial_mode": 1}, "read_bytes": 0},
            "partial": True}

    rel_paths, fstats = walk_files(snapshot.root)
    if progress:
        progress("inventory", f"清点 {len(rel_paths)} 个文件", "")
    inv = build_inventory(snapshot.root, rel_paths)
    findings, cstats = scan_content(snapshot.root, rel_paths, progress)
    stats = {**fstats, **cstats}
    return {"inventory": inv, "findings": findings, "stats": stats, "partial": False}


def _inventory_from_paths(rel_paths: list[str]) -> dict:
    """降级模式：没有文件内容，只能按文件名/路径做清单判断。"""
    inv: dict = {"readme": None, "license": None, "manifests": [], "locks": [],
                 "docker": [], "task_runners": [], "ci": [], "shell_scripts": [],
                 "windows_scripts": [], "env_files": [], "entry_hints": []}
    for rel in rel_paths:
        base = os.path.basename(rel).lower()
        low = rel.lower()
        d = depth(rel)
        if d == 0 and P.README_RE.match(base):
            inv["readme"] = rel
        if d == 0 and P.LICENSE_RE.match(base):
            inv["license"] = rel
        if base in P.DEP_MANIFESTS and d <= 2:
            inv["manifests"].append({"path": rel, "ecosystem": P.DEP_MANIFESTS[base],
                                     "scope": "root" if d == 0 else "module"})
        if base in P.DEP_LOCKS and d <= 2:
            inv["locks"].append(rel)
        if base in P.DOCKER_FILES and d <= 1:
            inv["docker"].append(rel)
        if base in P.TASK_RUNNERS and d == 0:
            # 只认根目录：docs/Makefile 是文档构建脚本，不代表项目有统一启动入口
            inv["task_runners"].append(rel)
        if any(c in low for c in P.CI_PATHS) and d <= 3:
            inv["ci"].append(rel)
        if P.WINDOWS_SCRIPT_RE.search(base):
            inv["windows_scripts"].append(rel)
        if base.startswith(".env") and base not in (
                ".env.example", ".env.sample", ".env.template", ".env.dist"):
            inv["env_files"].append(rel)
    inv["readme_detail"] = {"path": inv["readme"], "exists": bool(inv["readme"]),
                            "chars": 0, "has_title": False, "has_install": False,
                            "has_run": False, "has_config": False, "has_code_block": False,
                            "has_badge": False, "has_screenshot": False,
                            "note": "降级模式：内容未读取，仅按文件名判定"}
    inv["package_scripts"] = {}
    inv["_dotnet"] = any(p.lower().endswith((".sln", ".csproj", ".vbproj")) for p in rel_paths)
    inv["gitignore_has_env"] = False
    return inv
