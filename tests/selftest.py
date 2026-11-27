"""规则回归自检：不联网，用临时目录构造一个「典型问题仓库」，断言关键判定。

    python tests/selftest.py

覆盖三个最容易退化的行为：
  1. 真实风险必须被检出（代码里的硬编码路径、.env 入库）；
  2. 文档/测试里的同类命中必须被判为提示级，不扣分；
  3. Windows 脚本、README 缺失等结构信号要正确进入评分。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scanner import report as report_mod          # noqa: E402
from scanner import scanner as scanner_mod        # noqa: E402
from scanner.fetcher import Snapshot              # noqa: E402

FILES = {
    "README.md": "# demo-service\n\n一句话介绍。\n",
    "requirements.txt": "flask==2.0.1\nrequests\n",
    "config.py": (
        "API_KEY = \"sk-test-aaaaaaaaaaaaaaaaaaaaaaaaaaaa\"\n"
        "DATA_DIR = r\"C:\\Users\\admin\\data\\input.csv\"\n"
    ),
    ".env": "DB_PASSWORD=\"SuperSecret123!\"\n",
    "run.bat": "@echo off\r\npython app.py\r\n",
    "docs/usage.md": "示例：把文件放到 C:\\Users\\foo\\bar 或 /home/foo 下即可。\n",
    "tests/test_demo.py": "SAMPLE_KEY = \"AKIAIOSFODNN7EXAMPLE\"\n",
}

EXPECT = {
    "windows_scripts": ["run.bat"],
    "hardcode_real": 1,        # config.py 的 C:\Users\admin
    "secret_real": 3,          # config.py 的 sk-test（SEC003 + SEC008）与 .env 的 DB_PASSWORD
    "informational": 2,        # docs/usage.md 与 tests/test_demo.py
}


def build_fixture(root: str):
    for rel, content in FILES.items():
        path = os.path.join(root, rel)
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)


def main() -> int:
    workdir = tempfile.mkdtemp(prefix="repoready-selftest-")
    root = os.path.join(workdir, "demo-service")
    os.makedirs(root, exist_ok=True)
    build_fixture(root)
    info = {"host": "github.com", "owner": "demo", "repo": "demo-service",
            "branch": "main", "ref": None}
    snap = Snapshot(root, workdir, "tarball", info, {"head_commit": "0" * 40})
    try:
        result = scanner_mod.analyze(snap)
        findings = result["findings"]
        inv = result["inventory"]
        report = report_mod.build("https://github.com/demo/demo-service", snap, result, [], 12)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    checks: list[tuple[str, bool, str]] = []

    real_hard = [f for f in findings if f["category"] == "hardcode" and not f["informational"]]
    real_sec = [f for f in findings if f["category"] == "secret" and not f["informational"]]
    info_hits = [f for f in findings if f["informational"]]

    checks.append(("识别 Windows 脚本", inv["windows_scripts"] == EXPECT["windows_scripts"],
                   str(inv["windows_scripts"])))
    checks.append(("检出代码内硬编码路径", len(real_hard) == EXPECT["hardcode_real"],
                   "%d 处：%s" % (len(real_hard), ", ".join("%s:%d" % (f["path"], f["line"]) for f in real_hard))))
    checks.append(("检出真实凭据（含 .env 入库）", len(real_sec) == EXPECT["secret_real"],
                   "%d 处：%s" % (len(real_sec), [f["rule_id"] for f in real_sec])))
    checks.append(("文档/测试命中转为提示级", len(info_hits) == EXPECT["informational"],
                   f"{len(info_hits)} 处提示级"))
    def _masked_ok(value: str) -> bool:
        """脱敏结果必须：含掩码、不含引号、不含字段名、不含完整原值。"""
        v = value or ""
        return ("*" in v and '"' not in v and "'" not in v
                and "PASSWORD" not in v.upper() and "API_KEY" not in v.upper())

    checks.append(("凭据已脱敏", all(_masked_ok(f["masked"]) for f in real_sec if f["masked"]),
                   str([f["masked"] for f in real_sec])))
    checks.append(("提示级不进入风险清单", all(not f["informational"] for f in report["risks"]),
                   f"{len(report['risks'])} 条风险"))
    checks.append(("评分落入 D 级", report["readiness"]["grade"] == "D",
                   f"{report['readiness']['score']} 分 {report['readiness']['grade']} 级"))
    checks.append(("README 缺安装说明被识别", not inv["readme_detail"]["has_install"], ""))
    checks.append((".env 入库被识别", inv["env_files"] == [".env"], str(inv["env_files"])))

    failed = 0
    for name, ok, detail in checks:
        print(("  PASS  " if ok else "  FAIL  ") + name + (f"  |  {detail}" if detail else ""))
        failed += 0 if ok else 1

    print()
    print(f"{len(checks) - failed}/{len(checks)} 通过")
    if failed:
        print("\n提示级命中明细：")
        for f in info_hits:
            print(f"  - {f['rule_id']} {f['path']}:{f['line']} {f['evidence'][:60]}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
