"""scanner 包：仓库获取 → 扫描 → 评分 → 建议。

对外只暴露 run_scan 一个入口，app.py 不关心内部阶段。
"""
from __future__ import annotations

import time

from . import report, scanner
from .fetcher import FetchError, acquire


def run_scan(url: str, progress=None) -> dict:
    started = time.time()
    snapshot, logs = acquire(url, progress)
    try:
        if progress:
            progress("analyze", "执行清点与规则扫描", "")
        scan_result = scanner.analyze(snapshot, progress)
        if progress:
            progress("score", "计算接入就绪度", "")
        result = report.build(url, snapshot, scan_result, logs,
                              duration_ms=int((time.time() - started) * 1000))
        if progress:
            progress("done", f"完成，用时 {result['duration_ms']}ms", "")
        return result
    finally:
        snapshot.cleanup()


__all__ = ["run_scan", "FetchError"]
