"""评分层：把清单证据与风险命中折算成「接入就绪度」。

就绪度的定义（README 同步说明）：
    一个新接手的开发者，在陌生环境里把项目跑起来所需的**时间与试错成本**。
    它衡量「能不能接进来」，不衡量「代码写得好不好」——架构、性能、测试覆盖率一律不计分。

五个维度各 20 分，总分 100。每个信号都可回溯到具体文件或规则 id，
避免出现"给个分说不出理由"的黑箱评分。
"""
from __future__ import annotations

from .scanner import SEVERITY_ORDER

DIM_MAX = 20.0

GRADES = [
    (85, "A", "可直接接入", "文档与依赖齐全，克隆即可跑；剩余风险多为提示级。"),
    (70, "B", "小改动可接入", "主干链路清晰，补齐个别文档或配置即可上手。"),
    (55, "C", "需要准备", "存在会卡住新人的缺项，接入前需要有人带或补文档。"),
    (0, "D", "接入成本高", "关键信息缺失或存在高危问题，直接接手风险较大。"),
]

CONFIDENCE_FACTOR = {"high": 1.0, "medium": 0.6, "low": 0.3}
SEVERITY_PENALTY = {"critical": 8.0, "high": 4.0, "medium": 1.5, "low": 0.5}


def _clamp(v: float, lo: float = 0.0, hi: float = DIM_MAX) -> float:
    return max(lo, min(hi, v))


def _sig(label: str, got: float, mx: float, ok: bool | None = None, detail: str = "") -> dict:
    return {"label": label, "got": round(got, 1), "max": round(mx, 1),
            "ok": bool(got >= mx * 0.999) if ok is None else ok, "detail": detail}


# ------------------------------------------------------------------ D1 文档
def _dim_docs(inv: dict) -> dict:
    rd = inv.get("readme_detail") or {}
    sigs = []
    if not rd.get("exists"):
        sigs.append(_sig("README 存在", 0, 8, False, "仓库根目录没有 README"))
        sigs.append(_sig("安装说明", 0, 4, False, "无 README，无从判断"))
        sigs.append(_sig("运行说明", 0, 4, False, "无 README，无从判断"))
        sigs.append(_sig("配置说明", 0, 2, False, "无 README，无从判断"))
        sigs.append(_sig("示例代码块", 0, 1, False, ""))
        sigs.append(_sig("截图 / 徽章", 0, 1, False, ""))
    else:
        chars = rd.get("chars", 0)
        base = 8 if chars >= 300 else (4 if chars > 0 else 0)
        sigs.append(_sig("README 存在", base, 8, base >= 8,
                         f"{rd.get('path')}，{chars} 字符" + ("（内容过短）" if chars < 300 else "")))
        sigs.append(_sig("安装说明", 4 if rd.get("has_install") else 0, 4, None,
                         "命中 install/安装/依赖 等关键词" if rd.get("has_install") else "未找到依赖安装步骤"))
        sigs.append(_sig("运行说明", 4 if rd.get("has_run") else 0, 4, None,
                         "命中 run/启动/usage 等关键词" if rd.get("has_run") else "未找到启动命令"))
        sigs.append(_sig("配置说明", 2 if rd.get("has_config") else 0, 2, None,
                         "包含环境变量或配置项说明" if rd.get("has_config") else "未说明配置项 / 环境变量"))
        sigs.append(_sig("示例代码块", 1 if rd.get("has_code_block") else 0, 1, None, ""))
        sigs.append(_sig("截图 / 徽章", 1 if (rd.get("has_screenshot") or rd.get("has_badge")) else 0, 1, None, ""))
    got = _clamp(sum(s["got"] for s in sigs))
    return {"id": "docs", "name": "文档可读性", "score": got, "max": DIM_MAX,
            "signals": sigs, "note": "接手者第一入口：能不能看懂这是什么、怎么跑"}


# ------------------------------------------------------------------ D2 依赖
def _dim_deps(inv: dict, total_files: int) -> dict:
    manifests_all = inv.get("manifests") or []
    root_manifests = [m for m in manifests_all if m.get("scope") == "root"]
    manifests = root_manifests or manifests_all          # 根级优先；无根级才退回子模块
    modules = [m for m in manifests_all if m.get("scope") == "module"]
    locks = inv.get("locks") or []
    sigs = []
    if not manifests:
        if total_files < 15:
            sigs.append(_sig("依赖清单", 14, 20, None,
                             f"仓库仅 {total_files} 个文件，判定为轻量脚本仓库，已豁免（未识别到清单）"))
        else:
            sigs.append(_sig("依赖清单", 0, 12, False, "根目录未找到 package.json / requirements.txt / pom.xml 等"))
            sigs.append(_sig("锁定版本", 0, 8, False, "无清单，无法判断版本可复现性"))
    else:
        eco = sorted({m["ecosystem"] for m in manifests})
        # 单一生态单清单是正常形态，给满；多清单额外 +2 封顶 12
        base = 12 if root_manifests else 8
        if len(manifests) > 1:
            base = min(12, base + 2)
        detail = "、".join(m["path"] for m in manifests[:4]) + f"（{', '.join(eco)}）"
        if modules:
            detail += f"；另有 {len(modules)} 个子模块清单未计入（如 {modules[0]['path']}）"
        sigs.append(_sig("依赖清单", base, 12, True, detail))
        has_lock = bool(locks)
        sigs.append(_sig("锁定版本", 8 if has_lock else 0, 8, has_lock,
                         ("锁定文件：" + "、".join(locks[:3])) if has_lock
                         else "有清单但无 lock 文件，依赖版本不可复现"))
    got = _clamp(sum(s["got"] for s in sigs))
    return {"id": "deps", "name": "依赖可复现性", "score": got, "max": DIM_MAX,
            "signals": sigs, "note": "换台机器装依赖，会不会装出不同版本"}


# ------------------------------------------------------------------ D3 启动
def _dim_startup(inv: dict) -> dict:
    docker = inv.get("docker") or []
    runners = inv.get("task_runners") or []
    ci = inv.get("ci") or []
    scripts = (inv.get("shell_scripts") or []) + (inv.get("windows_scripts") or [])
    pkg = inv.get("package_scripts") or {}
    entries = inv.get("entry_hints") or []
    rd = inv.get("readme_detail") or {}
    # README 里写清了启动命令，等同于"入口可定位"——库/框架项目本来就没有 main()
    entry_ok = bool(entries or rd.get("has_run"))

    has_node = bool(pkg.get("path"))
    # package.json scripts 只对 Node 生态有意义：Python/Go/Java 项目不适用，按满分计，
    # 否则会给出一条"添加 package.json"的荒谬建议。
    node_script_ok = (not has_node) or bool(pkg.get("has_dev"))

    sigs = [
        _sig("容器化启动", 8 if docker else 0, 8, bool(docker),
             "、".join(docker[:3]) if docker else "无 Dockerfile / compose"),
        _sig("任务运行器", 5 if runners else 0, 5, bool(runners),
             "、".join(runners[:3]) if runners else "无 Makefile / justfile 等统一入口"),
        _sig("启动脚本", 3 if scripts else 0, 3, bool(scripts),
             f"{len(scripts)} 个脚本" if scripts else "无 .sh / .bat 启动脚本"),
        _sig("CI 配置", 4 if ci else 0, 4, bool(ci),
             "、".join(ci[:2]) if ci else "无 CI 配置，无法从流水线反推构建步骤"),
        _sig("包管理器脚本", 3 if node_script_ok else 0, 3, node_script_ok,
             ("scripts: " + ", ".join(pkg.get("scripts", [])[:6])) if has_node
             else "非 Node 项目，该项不适用（按满分计）"),
        _sig("入口文件可定位", 2 if entry_ok else 0, 2, entry_ok,
             "、".join(entries[:3]) if entries else
             ("README 已给出启动命令" if rd.get("has_run") else "根目录未发现入口文件，README 也未给启动命令")),
    ]
    got = _clamp(sum(s["got"] for s in sigs))
    # 库 / 框架类项目本来就没有 docker run 或 main()：README 给全了安装+运行命令，
    # 就已经构成"可执行启动路径"，给 12 分保底（低于这个数会让 flask 这类项目被误杀）。
    floored = False
    if rd.get("has_install") and rd.get("has_run") and got < 12:
        got = 12.0
        floored = True
    note = "有没有一条明确的、可复制的启动路径"
    if floored:
        note += "（README 已给出完整安装与运行步骤，按保底 12 分计）"
    return {"id": "startup", "name": "启动可执行性", "score": got, "max": DIM_MAX,
            "signals": sigs, "note": note}


# ------------------------------------------------------------------ D4 跨平台
def _dim_portability(inv: dict, findings: list[dict]) -> dict:
    windows_scripts = inv.get("windows_scripts") or []
    path_hits = [f for f in findings if f["category"] == "hardcode" and not f.get("informational")]
    hints = [f for f in findings if f["category"] == "hardcode" and f.get("informational")]

    penalty = 0.0
    detail_lines = []
    by_rule: dict[str, list[dict]] = {}
    for f in path_hits:
        by_rule.setdefault(f["rule_id"], []).append(f)

    for rule_id, hits in by_rule.items():
        raw = 0.0
        for f in hits:
            factor = CONFIDENCE_FACTOR.get(f["confidence"], 0.3)
            if f["in_doc"] or f["low_weight_path"]:
                factor *= 0.3                      # 文档/示例里的路径只算提示
            base = SEVERITY_PENALTY.get(f["severity"], 1.0) * 1.5
            raw += base * factor
        cap = 12.0 if hits[0]["severity"] in ("critical", "high") else 6.0
        applied = min(raw, cap)
        penalty += applied
        detail_lines.append(f"{hits[0]['title']} × {len(hits)}（扣 {applied:.1f}）")

    # Windows 脚本：若项目本身就是 .NET 桌面工程，属于正常形态，扣分减半
    dotnet = bool(inv.get("_dotnet"))
    win_penalty = 0.0
    if windows_scripts:
        win_penalty = min(len(windows_scripts) * 2.0, 6.0)
        if dotnet:
            win_penalty *= 0.5
        detail_lines.append(f"Windows 专属脚本 × {len(windows_scripts)}（扣 {win_penalty:.1f}）")

    got = _clamp(DIM_MAX - penalty - win_penalty)
    hint_note = f"；另有 {len(hints)} 处位于文档/示例中，仅作提示不计分" if hints else ""
    sigs = [
        _sig("硬编码路径", _clamp(DIM_MAX - penalty), DIM_MAX, penalty == 0,
             ("; ".join(detail_lines) if detail_lines else "未发现绑定具体机器/用户的路径") + hint_note),
        _sig("平台脚本依赖", _clamp(DIM_MAX - win_penalty) if windows_scripts else DIM_MAX,
             DIM_MAX, not windows_scripts,
             f"{len(windows_scripts)} 个 .bat/.cmd/.ps1/.vbs：{', '.join(windows_scripts[:3])}"
             if windows_scripts else "无平台绑定脚本"),
    ]
    return {"id": "portability", "name": "跨平台可移植性", "score": got, "max": DIM_MAX,
            "signals": sigs, "note": "换到 Linux / CI 环境，路径与脚本会不会直接失效"}


# ------------------------------------------------------------------ D5 安全
def _dim_security(inv: dict, findings: list[dict]) -> dict:
    secrets = [f for f in findings if f["category"] == "secret" and not f.get("informational")]
    secret_hints = [f for f in findings if f["category"] == "secret" and f.get("informational")]
    env_files = inv.get("env_files") or []
    penalty = 0.0
    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for f in secrets:
        factor = CONFIDENCE_FACTOR.get(f["confidence"], 0.3)
        if f["in_doc"]:
            factor *= 0.5
        penalty += SEVERITY_PENALTY.get(f["severity"], 0.5) * factor
        counts[f["severity"]] = counts.get(f["severity"], 0) + 1

    env_penalty = min(len(env_files) * 5.0, 10.0)
    penalty += env_penalty

    gitignore_bonus = 0.0
    if inv.get("gitignore_has_env"):
        gitignore_bonus = 2.0

    got = _clamp(DIM_MAX - min(penalty, DIM_MAX) + gitignore_bonus)
    hint_note = f"；另有 {len(secret_hints)} 处位于文档/示例中，仅作提示" if secret_hints else ""
    sigs = [
        _sig("硬编码凭据", _clamp(DIM_MAX - min(penalty - env_penalty, DIM_MAX)), DIM_MAX,
             not secrets,
             ((f"严重 {counts['critical']} / 高 {counts['high']} / 中 {counts['medium']} / 低 {counts['low']}")
              if secrets else "未发现明文凭据（未发现不等于安全，需结合 .git 历史二次确认）") + hint_note),
        _sig(".env 入库", _clamp(DIM_MAX - env_penalty), DIM_MAX, not env_files,
             f"{len(env_files)} 个环境文件被提交：{', '.join(env_files[:3])}" if env_files
             else "未发现 .env 类文件入库"),
        _sig(".gitignore 防护", gitignore_bonus, 2.0,
             bool(gitignore_bonus) or not env_files,
             ".gitignore 已包含 .env 规则" if gitignore_bonus
             else ("仓库内没有 .env 文件，该防护非必需" if not env_files
                   else "存在 .env 入库，但 .gitignore 未忽略")),
    ]
    return {"id": "security", "name": "安全合规", "score": got, "max": DIM_MAX,
            "signals": sigs, "note": "凭据是否随代码一起交出去"}


# ------------------------------------------------------------------ 汇总
def grade_of(total: float) -> tuple[str, str, str]:
    for threshold, letter, label, desc in GRADES:
        if total >= threshold:
            return letter, label, desc
    return "D", "接入成本高", ""


def build(inventory: dict, findings: list[dict], stats: dict) -> dict:
    total_files = stats.get("total_files", 0)
    dims = [
        _dim_docs(inventory),
        _dim_deps(inventory, total_files),
        _dim_startup(inventory),
        _dim_portability(inventory, findings),
        _dim_security(inventory, findings),
    ]
    raw_total = sum(d["score"] for d in dims)
    # 降级模式（只拿到路径）不给满分幻觉：按 0.85 折算并标注
    partial = stats.get("skipped", {}).get("partial_mode")
    if partial:
        raw_total *= 0.85
    total = round(max(0.0, min(100.0, raw_total)))
    letter, label, desc = grade_of(total)

    weak = sorted(dims, key=lambda d: d["score"])[:2]
    headline = f"{letter} 级 · {label}。"
    if weak:
        weakest = weak[0]
        missed = [s["label"] for s in weakest["signals"] if not s["ok"] and s["max"] >= 3]
        if not missed:
            missed = [s["label"] for s in weakest["signals"] if not s["ok"]]
        headline += f"最薄弱环节是{weakest['name']}"
        if missed:
            headline += f"（{('、'.join(missed[:2]))}）"
        headline += "。"

    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    hint_total = 0
    for f in findings:
        if f.get("informational"):
            hint_total += 1
            continue
        counts[f["severity"]] = counts.get(f["severity"], 0) + 1

    return {
        "score": total,
        "grade": letter,
        "label": label,
        "description": desc,
        "headline": headline,
        "dimensions": dims,
        "counts": counts,
        "finding_total": sum(counts.values()),
        "hint_total": hint_total,
        "partial": bool(partial),
    }


def top_risks(findings: list[dict], limit: int = 6) -> list[dict]:
    ordered = sorted(
        (f for f in findings if not f.get("informational")),
        key=lambda f: (SEVERITY_ORDER.get(f["severity"], 9),
                       {"high": 0, "medium": 1, "low": 2}.get(f["confidence"], 3),
                       f["path"]),
    )
    seen: set[tuple[str, str]] = set()
    out = []
    for f in ordered:
        key = (f["rule_id"], f["path"])
        if key in seen:
            continue
        seen.add(key)
        out.append(f)
        if len(out) >= limit:
            break
    return out
