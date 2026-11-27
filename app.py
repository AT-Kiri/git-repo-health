"""Repo Ready · Git 仓库接入体检

零第三方依赖，标准库直接起服务：
    python app.py                 # http://127.0.0.1:8000
    python app.py --port 9000 --open

接口：
    POST /api/scan        {"url": "https://github.com/owner/repo"}  -> {"job_id": ...}
    GET  /api/job/<id>                                               -> 进度 / 结果
    GET  /api/health
    GET  /api/export/<id>.md | .json                                 -> 报告下载
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from scanner import FetchError, report as report_mod, run_scan

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
MAX_JOBS = 24
SCAN_TIMEOUT = 300

JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()

STAGE_PERCENT = {
    "parse": 4, "meta": 8, "download": 22, "extract": 42,
    "clone": 40, "tree": 40, "analyze": 52, "inventory": 58,
    "scan": 62, "score": 90, "advice": 94, "warn": 20, "done": 100,
}

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}


def _percent(stage: str, message: str) -> int:
    if stage == "scan":
        m = re.search(r"(\d+)/(\d+)", message or "")
        if m:
            done, total = int(m.group(1)), max(1, int(m.group(2)))
            return 62 + int(26 * min(1.0, done / total))
    return STAGE_PERCENT.get(stage, 30)


def _cleanup_jobs():
    if len(JOBS) <= MAX_JOBS:
        return
    ordered = sorted(JOBS.items(), key=lambda kv: kv[1]["created_at"])
    for jid, _ in ordered[: len(JOBS) - MAX_JOBS]:
        JOBS.pop(jid, None)


def _worker(job_id: str, url: str):
    job = JOBS[job_id]
    job["status"] = "running"
    job["started_at"] = time.time()

    def progress(stage: str, message: str, detail: str = ""):
        job["stage"] = stage
        job["message"] = message
        job["detail"] = detail
        job["percent"] = max(job["percent"], _percent(stage, message))
        job["updated_at"] = time.time()

    try:
        result = run_scan(url, progress)
        job["result"] = result
        job["status"] = "done"
        job["percent"] = 100
        job["stage"] = "done"
        job["message"] = "体检完成"
    except FetchError as exc:
        job["status"] = "error"
        job["error"] = str(exc)
        job["message"] = "仓库获取失败"
    except Exception as exc:                    # 兜底，避免线程静默死掉
        job["status"] = "error"
        job["error"] = f"{type(exc).__name__}: {exc}"
        job["message"] = "扫描异常"
        job["trace"] = traceback.format_exc()[-1500:]
    finally:
        job["elapsed_ms"] = int((time.time() - job["started_at"]) * 1000)


class Handler(BaseHTTPRequestHandler):
    server_version = "RepoReady/1.0"
    protocol_version = "HTTP/1.1"

    # ---------------------------------------------------------------- 基础
    def log_message(self, fmt, *args):          # 静音常规访问日志，只留错误
        if args and str(args[0]).startswith(("4", "5")):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code: int, payload: dict):
        self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _error(self, code: int, message: str):
        self._json(code, {"error": message})

    # ---------------------------------------------------------------- GET
    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        if path == "/api/health":
            return self._json(200, {"ok": True, "jobs": len(JOBS), "rules_version": report_mod.RULES_VERSION})
        if path.startswith("/api/job/"):
            job_id = path[len("/api/job/"):]
            job = JOBS.get(job_id)
            if not job:
                return self._error(404, "任务不存在或已过期")
            payload = {
                "job_id": job_id,
                "status": job["status"],
                "stage": job["stage"],
                "message": job["message"],
                "detail": job.get("detail", ""),
                "percent": job["percent"],
                "elapsed_ms": job.get("elapsed_ms"),
            }
            if job["status"] == "done":
                payload["result"] = job["result"]
            if job["status"] == "error":
                payload["error"] = job.get("error")
            return self._json(200, payload)
        if path.startswith("/api/export/"):
            return self._export(path[len("/api/export/"):])
        return self._error(404, "未找到该路径")

    # ---------------------------------------------------------------- POST
    def do_POST(self):
        path = urlparse(self.path).path
        if path not in ("/api/scan", "/api/scan-sync"):
            return self._error(404, "未找到该路径")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 4096:
            return self._error(400, "请求体为空或过大")
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return self._error(400, "请求体不是合法 JSON")
        url = (payload.get("url") or "").strip()
        if not url:
            return self._error(400, "请提供仓库地址")

        if path == "/api/scan-sync":
            # 同步接口：给命令行 / CI / 截图脚本用，省掉轮询
            try:
                result = run_scan(url)
            except FetchError as exc:
                return self._error(422, str(exc))
            except Exception as exc:
                return self._error(500, f"{type(exc).__name__}: {exc}")
            job_id = uuid.uuid4().hex[:12]
            with JOBS_LOCK:
                JOBS[job_id] = {"status": "done", "stage": "done", "message": "体检完成",
                                "detail": "", "percent": 100, "created_at": time.time(),
                                "updated_at": time.time(), "result": result, "error": None}
                _cleanup_jobs()
            return self._json(200, {"job_id": job_id, "result": result})

        job_id = uuid.uuid4().hex[:12]
        with JOBS_LOCK:
            JOBS[job_id] = {
                "status": "queued", "stage": "queued", "message": "排队中",
                "detail": "", "percent": 0, "created_at": time.time(),
                "updated_at": time.time(), "result": None, "error": None,
            }
            _cleanup_jobs()
        threading.Thread(target=_worker, args=(job_id, url), daemon=True).start()
        return self._json(202, {"job_id": job_id})

    # ---------------------------------------------------------------- 静态 / 导出
    def _static(self, rel: str):
        safe = os.path.normpath(os.path.join(STATIC_DIR, rel))
        if not safe.startswith(STATIC_DIR) or not os.path.isfile(safe):
            return self._error(404, "静态资源不存在")
        ext = os.path.splitext(safe)[1].lower()
        with open(safe, "rb") as fh:
            body = fh.read()
        return self._send(200, body, MIME.get(ext, "application/octet-stream"))

    def _export(self, filename: str):
        job_id, _, ext = filename.partition(".")
        job = JOBS.get(job_id)
        if not job or job["status"] != "done":
            return self._error(404, "报告不存在或尚未完成")
        result = job["result"]
        name = f"{result['repo']['owner']}-{result['repo']['name']}-report"
        if ext == "md":
            body = report_mod.to_markdown(result).encode("utf-8")
            return self._send(200, body, "text/markdown; charset=utf-8",
                              {"Content-Disposition": f'attachment; filename="{name}.md"'})
        body = json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8")
        return self._send(200, body, "application/json; charset=utf-8",
                          {"Content-Disposition": f'attachment; filename="{name}.json"'})


def main():
    parser = argparse.ArgumentParser(description="Repo Ready · Git 仓库接入体检")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    url = f"http://{args.host}:{args.port}"
    print(f"Repo Ready 已启动：{url}  （Ctrl+C 退出）")
    print(f"规则版本 {report_mod.RULES_VERSION} · 零第三方依赖 · Python {sys.version.split()[0]}")
    if args.open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
