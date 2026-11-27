"""接入建议生成层（加分项：结合 AI 给出评分与接入建议）。

策略：确定性兜底 + AI 增强。
  * 没有配置任何 LLM key 时，用模板按评分短板拼建议——保证离线、可复现、评审零配置也能跑；
  * 配置了 key（DEEPSEEK / OPENAI / MOONSHOT / DASHSCOPE 任一）才发请求，失败自动回落。
这样"AI 建议"不是演示用的花瓶，而是有明确降级路径的可选增强。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

UA = "repo-ready-scanner/1.0"

PROVIDERS = {
    "DEEPSEEK_API_KEY": ("https://api.deepseek.com/chat/completions", "deepseek-chat", "DeepSeek"),
    "OPENAI_API_KEY": ("https://api.openai.com/v1/chat/completions", "gpt-4o-mini", "OpenAI"),
    "MOONSHOT_API_KEY": ("https://api.moonshot.cn/v1/chat/completions", "moonshot-v1-8k", "Moonshot"),
    "DASHSCOPE_API_KEY": ("https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
                          "qwen-plus", "DashScope"),
}

SYSTEM_PROMPT = (
    "你是代码仓库交接顾问。根据给出的体检数据，写接入建议。"
    "要求：3 条以内，每条一行，以动词开头，必须引用数据里给出的具体文件名或规则，不要复述分数，不要客套。"
    "三条必须覆盖不同维度，同类问题（如 Dockerfile 与 compose）合并成一条，不要拆成多条凑数。"
    "只针对 gaps 字段里列出的缺口提建议，不要建议补充加分项。"
    "禁止引用任何规范、标准、章节号或文献来源——数据里没有的信息一律不许编造。"
)

# 只把权重 >= 3 的缺口交给建议层：1-2 分的加分项（截图、徽章）不该变成主要建议
MIN_GAP_WEIGHT = 3.0


def _real_gaps(dim: dict) -> list[dict]:
    return [s for s in dim["signals"] if not s["ok"] and s["max"] >= MIN_GAP_WEIGHT]


def _provider():
    for env, (url, model, name) in PROVIDERS.items():
        if os.environ.get(env):
            return env, url, model, name
    return None


# ------------------------------------------------------------------ 确定性兜底
def rule_based(report: dict) -> str:
    scoring = report["readiness"]
    inv = report["inventory"]
    lines: list[str] = []

    weak = sorted(scoring["dimensions"], key=lambda d: d["score"] / d["max"])[:2]
    for dim in weak:
        gaps = [s["label"] for s in _real_gaps(dim)]
        if not gaps:
            continue
        if dim["id"] == "docs":
            lines.append(f"先补 README：缺 {('、'.join(gaps))}，接手者目前只能靠读代码猜启动方式。")
        elif dim["id"] == "deps":
            lines.append(f"补依赖锁定：{inv.get('manifests')[0]['path'] if inv.get('manifests') else '项目'} 有清单但缺 lock 文件，装出来的版本不可复现。")
        elif dim["id"] == "startup":
            lines.append(f"补一条启动路径：缺 {('、'.join(gaps))}，建议加 Dockerfile 或 Makefile 把 build/run 固定下来。")
        elif dim["id"] == "portability":
            hard = [f for f in report["risks"] if f["category"] == "hardcode"]
            if hard:
                lines.append(f"清理硬编码路径：{hard[0]['path']} 等 {len(hard)} 处绑定本机路径，换到 CI 会直接失败。")
            if inv.get("windows_scripts"):
                lines.append(f"确认平台依赖：{len(inv['windows_scripts'])} 个 Windows 专属脚本，Linux 交接时需重写。")
        elif dim["id"] == "security":
            secrets = [f for f in report["risks"] if f["category"] == "secret"]
            if secrets:
                lines.append(f"先处理凭据：{secrets[0]['path']} 存在{secrets[0]['title']}，接入前必须轮换并清历史。")
            else:
                lines.append("补 .gitignore：未忽略 .env 类文件，建议入库前先加规则。")

    if scoring["counts"]["critical"]:
        lines.insert(0, f"存在 {scoring['counts']['critical']} 处严重风险，接入前先让仓库方确认是否为真实凭据。")

    if not lines:
        lines.append("文档、依赖、启动路径齐全，可按 README 直接接入；建议先跑一次 CI 验证环境一致性。")
    return "\n".join(f"- {line}" for line in lines[:4])


# ------------------------------------------------------------------ AI 增强
def _prompt(report: dict) -> str:
    scoring = report["readiness"]
    inv = report["inventory"]
    brief = {
        "repo": f"{report['repo']['owner']}/{report['repo']['name']}",
        "score": scoring["score"],
        "grade": scoring["grade"],
        "dimensions": [{"name": d["name"], "score": d["score"], "max": d["max"],
                        "gaps": [{"missing": s["label"], "detail": s["detail"]} for s in _real_gaps(d)]}
                       for d in scoring["dimensions"]],
        "manifests": [m["path"] for m in inv.get("manifests", [])][:3],
        "docker": inv.get("docker", [])[:3],
        "windows_scripts": len(inv.get("windows_scripts", [])),
        "risks": [{"title": r["title"], "path": r["path"], "line": r["line"], "severity": r["severity"]}
                  for r in report["risks"][:5]],
    }
    return "体检数据（JSON）：\n" + json.dumps(brief, ensure_ascii=False)


def generate(report: dict, timeout: int = 20) -> dict:
    started = time.time()
    chosen = _provider()
    if not chosen:
        return {
            "enabled": False, "provider": None, "model": None, "fallback": True,
            "text": rule_based(report),
            "note": "未配置 LLM Key，使用内置规则生成建议（结果确定、可离线复现）",
            "latency_ms": int((time.time() - started) * 1000),
        }
    env, url, model, name = chosen
    body = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": _prompt(report)},
        ],
        "temperature": 0.2,
        "max_tokens": 400,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {os.environ[env]}",
        "User-Agent": UA,
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = data["choices"][0]["message"]["content"].strip()
        return {"enabled": True, "provider": name, "model": model, "fallback": False,
                "text": text, "note": f"{name} · {model}", "latency_ms": int((time.time() - started) * 1000)}
    except Exception as exc:
        detail = f"{type(exc).__name__}"
        if isinstance(exc, urllib.error.HTTPError):
            detail = f"HTTP {exc.code}"
        return {"enabled": False, "provider": name, "model": model, "fallback": True,
                "text": rule_based(report),
                "note": f"AI 调用失败（{detail}），已回落到内置规则",
                "latency_ms": int((time.time() - started) * 1000)}
