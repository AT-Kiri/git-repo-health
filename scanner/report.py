"""报告组装层：把扫描结果整理成前端契约 + 导出 Markdown。

前端只依赖这里的结构，规则/评分内部怎么演进都不影响展示。
报告头部固定写入 base_commit 与 rules_version —— 这是「更新题」里
"报告如何标注所基于的 commit" 的落地方式：没有 commit 的报告无法比对增量。
"""
from __future__ import annotations

import datetime as dt
import os

from . import advice as advice_mod
from . import fetcher, scanner, scoring

RULES_VERSION = "1.0.0"
SCHEMA = "repo-ready/1"


def _status_of(count: int, hard: int = 1, soft: int = 1) -> str:
    if count == 0:
        return "pass"
    return "fail" if count >= hard else "warn"


def _checks(inv: dict, findings: list[dict]) -> dict:
    rd = inv.get("readme_detail") or {}
    docs_score = sum([
        bool(rd.get("exists")), bool(rd.get("has_install")),
        bool(rd.get("has_run")), bool(rd.get("has_config")),
    ])
    docs_status = "pass" if docs_score >= 3 else ("warn" if docs_score >= 1 else "fail")

    manifests = inv.get("manifests") or []
    locks = inv.get("locks") or []
    root_manifests = [m for m in manifests if m.get("scope") == "root"]
    if root_manifests and locks:
        deps_status, deps_head = "pass", "依赖清单与锁定文件齐全"
    elif root_manifests:
        deps_status, deps_head = "warn", "有依赖清单但缺少 lock 文件"
    else:
        deps_status, deps_head = "warn", "根目录未识别到依赖清单（可能是纯脚本仓库）"

    startup_bits = []
    if inv.get("docker"):
        startup_bits.append("容器编排")
    if inv.get("task_runners"):
        startup_bits.append("任务运行器")
    if inv.get("shell_scripts") or inv.get("windows_scripts"):
        startup_bits.append("启动脚本")
    if inv.get("ci"):
        startup_bits.append("CI")
    if startup_bits:
        startup_status, startup_head = "pass", "启动路径：" + "、".join(startup_bits)
    elif inv.get("entry_hints"):
        startup_status, startup_head = "warn", "只有入口文件，无统一启动方式"
    else:
        startup_status, startup_head = "fail", "未找到任何启动入口"

    secrets = [f for f in findings if f["category"] == "secret" and not f.get("informational")]
    hard = [f for f in findings if f["category"] == "hardcode" and not f.get("informational")]
    hints = [f for f in findings if f.get("informational")]
    win = inv.get("windows_scripts") or []
    severe_secrets = [f for f in secrets if f["severity"] in ("critical", "high") and f["confidence"] != "low"]

    return {
        "readiness": {
            "status": docs_status,
            "title": "README / 依赖清单 / 启动脚本完整度",
            "headline": ("README" if rd.get("exists") else "无 README")
                        + (f" · 根级依赖清单 {len(root_manifests)} 个" if root_manifests
                           else f" · 根级无依赖清单（子模块 {len(manifests)} 个）")
                        + f" · 启动方式 {len(startup_bits)} 类",
            "items": [
                {"label": "README", "ok": bool(rd.get("exists")), "detail": rd.get("path") or "缺失"},
                {"label": "安装说明", "ok": bool(rd.get("has_install")), "detail": ""},
                {"label": "运行说明", "ok": bool(rd.get("has_run")), "detail": ""},
                {"label": "配置说明", "ok": bool(rd.get("has_config")), "detail": ""},
                {"label": "依赖清单", "ok": bool(manifests),
                 "detail": "、".join(m["path"] for m in manifests[:3]) or "缺失"},
                {"label": "版本锁定", "ok": bool(locks), "detail": "、".join(locks[:2])},
                {"label": "LICENSE", "ok": bool(inv.get("license")), "detail": inv.get("license") or "缺失"},
            ],
        },
        "deps": {
            "status": deps_status, "title": "依赖可复现性", "headline": deps_head,
            "items": [{"label": m["path"], "ok": True,
                       "detail": m["ecosystem"] + (" · 子模块" if m.get("scope") == "module" else "")}
                      for m in sorted(manifests, key=lambda x: x.get("scope") != "root")[:8]]
                     + [{"label": p, "ok": True, "detail": "lock"} for p in locks[:4]],
        },
        "startup": {
            "status": startup_status, "title": "启动可执行性", "headline": startup_head,
            "items": [{"label": p, "ok": True, "detail": "容器"} for p in inv.get("docker", [])[:3]]
                     + [{"label": p, "ok": True, "detail": "任务"} for p in inv.get("task_runners", [])[:3]]
                     + [{"label": p, "ok": True, "detail": "CI"} for p in inv.get("ci", [])[:3]]
                     + [{"label": p, "ok": True, "detail": "启动脚本"}
                        for p in (inv.get("shell_scripts", []) + inv.get("windows_scripts", []))[:3]]
                     + [{"label": p, "ok": True, "detail": "入口"} for p in inv.get("entry_hints", [])[:3]],
        },
        "windows_scripts": {
            "status": _status_of(len(win), hard=4, soft=1),
            "title": "Windows 专用脚本",
            "headline": (f"{len(win)} 个 .bat/.cmd/.ps1/.vbs，Linux 与 CI 环境需确认等价实现"
                         if win else "未发现 Windows 专属脚本"),
            "items": [{"label": p, "ok": False, "detail": "平台绑定"} for p in win[:12]],
        },
        "hardcode": {
            "status": _status_of(len(hard), hard=6, soft=1),
            "title": "硬编码路径",
            "headline": (f"{len(hard)} 处绑定具体机器 / 用户目录" if hard
                         else "未发现硬编码绝对路径"),
            "items": [{"label": f"{f['path']}:{f['line']}", "ok": False,
                       "detail": f"{f['title']} · {f['evidence']}"} for f in hard[:10]],
        },
        "secrets": {
            "status": "fail" if severe_secrets else ("warn" if secrets else "pass"),
            "title": "密钥与敏感信息",
            "headline": (f"严重 {sum(1 for f in severe_secrets if f['severity'] == 'critical')} / "
                         f"高危 {sum(1 for f in severe_secrets if f['severity'] == 'high')} / "
                         f"共 {len(secrets)} 处命中" if secrets
                         else "未发现明文凭据；未发现 ≠ 安全，建议加扫 .git 历史")
                        + (f"（另有 {len([h for h in hints if h['category'] == 'secret'])} 处文档示例，未计入）"
                           if any(h["category"] == "secret" for h in hints) else ""),
            "items": [{"label": f"{f['path']}:{f['line']}", "ok": False,
                       "detail": f"{f['title']} · {f['masked'] or f['evidence']}"} for f in secrets[:10]],
        },
        "hints": {
            "status": "pass", "title": "提示级命中（文档 / 示例 / 测试）",
            "headline": (f"{len(hints)} 处命中位于文档或示例路径，按规则不计分、不进风险清单"
                         if hints else "无提示级命中"),
            "items": [{"label": f"{h['path']}:{h['line']}", "ok": True,
                       "detail": f"{h['title']} · {h['masked'] or h['evidence']}"} for h in hints[:20]],
        },
    }


def build(raw_url: str, snapshot, scan_result: dict, logs: list[dict], duration_ms: int) -> dict:
    inv = scan_result["inventory"]
    findings = scan_result["findings"]
    stats = scan_result["stats"]

    readiness = scoring.build(inv, findings, stats)
    risks = scoring.top_risks(findings)

    repo = {
        "input_url": raw_url,
        "host": snapshot.info["host"],
        "owner": snapshot.info["owner"],
        "name": snapshot.info["repo"],
        "branch": snapshot.info.get("branch"),
        "head_commit": snapshot.meta.get("head_commit"),
        "stars": snapshot.meta.get("stars"),
        "language": snapshot.meta.get("language"),
        "license": snapshot.meta.get("license"),
        "description": snapshot.meta.get("description"),
        "pushed_at": snapshot.meta.get("pushed_at"),
        "archived": snapshot.meta.get("archived"),
        "meta_note": snapshot.meta.get("meta_note"),
        "mode": snapshot.mode,
        "size_kb": round(stats.get("total_bytes", 0) / 1024),
        "file_count": stats.get("total_files", 0),
        "scanned_files": stats.get("scanned_files", 0),
    }

    report = {
        "schema": SCHEMA,
        "rules_version": RULES_VERSION,
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "base_commit": repo["head_commit"],
        "partial": scan_result.get("partial", False),
        "duration_ms": duration_ms,
        "repo": repo,
        "readiness": readiness,
        "checks": _checks(inv, findings),
        "inventory": {
            "manifests": inv.get("manifests", []),
            "locks": inv.get("locks", []),
            "docker": inv.get("docker", []),
            "ci": inv.get("ci", []),
            "windows_scripts": inv.get("windows_scripts", []),
            "env_files": inv.get("env_files", []),
            "README": (inv.get("readme_detail") or {}).get("path"),
        },
        "risks": risks,
        "findings_sample": findings[:80],
        "stats": {
            "total_files": stats.get("total_files", 0),
            "scanned_files": stats.get("scanned_files", 0),
            "filtered_hits": stats.get("filtered_hits", 0),
            "skipped": stats.get("skipped", {}),
            "truncated": stats.get("truncated", False),
        },
        "logs": logs,
    }
    report["ai"] = advice_mod.generate(report)
    return report


# ------------------------------------------------------------------ Markdown 导出
GRADE_BADGE = {"A": "🟢", "B": "🟡", "C": "🟠", "D": "🔴"}
SEV_LABEL = {"critical": "严重", "high": "高", "medium": "中", "low": "低"}


def to_markdown(report: dict) -> str:
    r = report
    repo = r["repo"]
    sc = r["readiness"]
    lines = [
        f"# {repo['owner']}/{repo['name']} · 接入体检报告",
        "",
        f"- 评分：**{sc['score']} / 100**（{GRADE_BADGE.get(sc['grade'], '')} {sc['grade']} · {sc['label']}）",
        f"- 仓库：{repo['input_url']}",
        f"- 分支 / commit：`{repo['branch']}` / `{(repo['head_commit'] or 'unknown')[:12]}`",
        f"- 规模：{repo['file_count']} 个文件，{repo['size_kb']} KB；内容扫描 {repo['scanned_files']} 个",
        f"- 规则版本：{r['rules_version']}　生成时间：{r['generated_at']}",
        f"- 获取方式：{repo['mode']}" + ("（降级模式，内容级检查不可用）" if r["partial"] else ""),
        "",
        "## 五维评分",
        "",
        "| 维度 | 得分 | 主要缺口 |",
        "| --- | --- | --- |",
    ]
    for d in sc["dimensions"]:
        gaps = "、".join(s["label"] for s in d["signals"] if not s["ok"]) or "—"
        lines.append(f"| {d['name']} | {d['score']:.0f}/{d['max']:.0f} | {gaps} |")

    lines += ["", "## 主要风险", ""]
    if r["risks"]:
        lines += ["| 级别 | 问题 | 位置 | 证据（脱敏） |", "| --- | --- | --- | --- |"]
        for f in r["risks"]:
            lines.append(
                f"| {SEV_LABEL.get(f['severity'], f['severity'])} | {f['title']} | "
                f"`{f['path']}:{f['line']}` | `{f['masked'] or f['evidence'][:60]}` |")
    else:
        lines.append("未发现风险项。注意：未发现不等于安全，建议对 `.git` 历史做二次扫描。")

    lines += ["", "## 接入建议", ""]
    lines.append(r["ai"]["text"])
    if r["ai"]["fallback"]:
        lines.append("")
        lines.append(f"> 说明：{r['ai']['note']}")

    lines += ["", "## 扫描统计", "",
              f"- 跳过文件：{r['stats']['skipped']}",
              f"- 自动过滤的疑似示例命中：{r['stats']['filtered_hits']} 处",
              f"- 耗时：{r['duration_ms']} ms", ""]
    return "\n".join(lines)
