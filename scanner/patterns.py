"""规则库：文件清单常量 + 内容扫描规则。

设计原则（对应 README「误报治理」一节）：
1. 每条规则有固定 id，报告里的每个扣分都能回指到规则；
2. 规则只负责"命中"，是否扣分、扣多少由 scoring 层根据上下文（文档/测试/注释）二次裁决；
3. 密钥类命中一律脱敏后才进入报告，原文不落盘、不回传前端。
"""
from __future__ import annotations

import re

# ---------------------------------------------------------------- 依赖清单
DEP_MANIFESTS = {
    "package.json": "Node.js",
    "requirements.txt": "Python",
    "pyproject.toml": "Python",
    "pipfile": "Python",
    "environment.yml": "Conda",
    "pom.xml": "Maven / Java",
    "build.gradle": "Gradle / Java",
    "build.gradle.kts": "Gradle / Java",
    "go.mod": "Go",
    "cargo.toml": "Rust",
    "gemfile": "Ruby",
    "composer.json": "PHP",
    "pubspec.yaml": "Dart / Flutter",
    "cmakelists.txt": "C / C++",
    "mix.exs": "Elixir",
}

DEP_LOCKS = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb",
    "poetry.lock", "pipfile.lock", "uv.lock", "pdm.lock",
    "go.sum", "cargo.lock", "gemfile.lock", "composer.lock",
    "pubspec.lock", "gradle.lockfile", "packages.lock.json",
}

# ---------------------------------------------------------------- 启动 / 部署
DOCKER_FILES = {"dockerfile", "docker-compose.yml", "docker-compose.yaml",
                "compose.yml", "compose.yaml", "containerfile"}

TASK_RUNNERS = {"makefile", "justfile", "taskfile.yml", "taskfile.yaml",
                "rakefile", "build.xml", "noxfile.py", "tox.ini"}

CI_PATHS = (".github/workflows/", ".gitlab-ci.yml", ".travis.yml", "jenkinsfile",
            "azure-pipelines.yml", ".circleci/config.yml", ".drone.yml",
            "bitbucket-pipelines.yml")

SCRIPT_EXT = (".sh", ".bash", ".zsh", ".bat", ".cmd", ".ps1", ".vbs")

# ---------------------------------------------------------------- README
README_RE = re.compile(r"^readme(\.(md|markdown|rst|txt|adoc|org))?$", re.I)
LICENSE_RE = re.compile(r"^(license|licence|copying)(\.(md|txt))?$", re.I)

README_INSTALL_RE = re.compile(
    r"(install|安装|setup|set up|getting started|quick ?start|依赖|requirements|prerequisite)", re.I)
README_RUN_RE = re.compile(
    r"(\brun\b|运行|启动|\bstart\b|usage|使用|python\s|npm\s|yarn\s|pnpm\s|mvn\s|gradle\s|docker\s|go\s+run|java\s+-jar)", re.I)
README_CONFIG_RE = re.compile(
    r"(config|配置|环境变量|environment variable|\.env|\.properties|settings|port\b)", re.I)

# ---------------------------------------------------------------- 跳过目录
SKIP_DIRS = {
    ".git", ".svn", ".hg", "node_modules", "bower_components", "vendor",
    "dist", "build", "out", "target", "bin", "obj",
    ".venv", "venv", "env", ".env.d", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", ".tox", ".gradle", ".idea", ".vscode",
    ".next", ".nuxt", ".svelte-kit", "coverage", ".nyc_output",
    "site-packages", "Pods", ".terraform",
}

BINARY_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".svg",
    ".pdf", ".zip", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar",
    ".jar", ".war", ".class", ".exe", ".dll", ".so", ".dylib", ".bin",
    ".mp3", ".mp4", ".avi", ".mov", ".wav", ".ttf", ".otf", ".woff", ".woff2",
    ".woff2", ".eot", ".psd", ".ai", ".sketch", ".db", ".sqlite", ".pkl", ".npy", ".pt", ".onnx",
}

# ---------------------------------------------------------------- 语境判定
# 命中行里出现这些词，说明大概率是示例/占位符，不是真密钥
PLACEHOLDER_RE = re.compile(
    r"(example|placeholder|your[_-]?|xxx+|\*\*\*|dummy|fake|sample|changeme|"
    r"<[^>]{1,30}>|\$\{|\{\{|os\.environ|getenv|process\.env|redacted|todo)",
    re.I)

# 这些路径下的文件，命中权重打折（文档/测试/示例里出现硬编码路径是正常的）
# testdata 是 Go / .NET 生态的标准测试数据目录，仓库里常放自签证书与示例密钥
LOW_WEIGHT_PATH_RE = re.compile(
    r"(^|/)(docs?|doc|examples?|samples?|test|tests|testdata|test_data|test-data|"
    r"__tests__|__mocks__|spec|specs|e2e|fixtures?|mocks?|"
    r"templates?|benchmarks?)/", re.I)

DOC_EXT = {".md", ".markdown", ".rst", ".txt", ".adoc"}

# ---------------------------------------------------------------- 内容规则
# category: secret | hardcode
# severity: critical | high | medium | low
CONTENT_RULES = [
    {
        "id": "SEC001",
        "category": "secret",
        "severity": "critical",
        "title": "AWS Access Key ID 明文",
        "pattern": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "advice": "在 IAM 控制台禁用该密钥并轮换；改用环境变量或 Secrets Manager，并清理 git 历史。",
    },
    {
        "id": "SEC002",
        "category": "secret",
        "severity": "critical",
        "title": "腾讯云 SecretId 明文",
        "pattern": re.compile(r"\bAKID[A-Za-z0-9]{13,32}\b"),
        "advice": "在访问管理控制台轮换密钥；改用环境变量注入，不要提交到仓库。",
    },
    {
        "id": "SEC003",
        "category": "secret",
        "severity": "critical",
        "title": "OpenAI / Anthropic 风格 API Key",
        "pattern": re.compile(r"\bsk-(?:proj-|ant-[a-z]+-)?[A-Za-z0-9_\-]{20,}"),
        "advice": "立即吊销该 key；改为服务端读取环境变量，前端不得持有。",
    },
    {
        "id": "SEC004",
        "category": "secret",
        "severity": "critical",
        "title": "GitHub Personal Access Token",
        "pattern": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
        "advice": "在 GitHub Settings → Developer settings 撤销该 token。",
    },
    {
        "id": "SEC005",
        "category": "secret",
        "severity": "high",
        "title": "Slack Token",
        "pattern": re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"),
        "advice": "撤销并重新签发；改用 OAuth 安装流程。",
    },
    {
        "id": "SEC006",
        "category": "secret",
        "severity": "critical",
        "title": "私钥文件内容入库",
        "pattern": re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"),
        "advice": "删除私钥文件、重新生成密钥对，并把该路径加入 .gitignore。",
    },
    {
        "id": "SEC007",
        "category": "secret",
        "severity": "high",
        "title": "Bearer Token 硬编码",
        "pattern": re.compile(r"Bearer\s+([A-Za-z0-9\-._~+/]{20,}={0,2})"),
        "advice": "token 改由运行时注入（环境变量 / 配置中心），不要写进源码或示例。",
    },
    {
        "id": "SEC008",
        "category": "secret",
        "severity": "medium",
        "title": "账号口令 / 密钥类字段疑似明文赋值",
        # 注意：不能写成 \bpassword\b —— DB_PASSWORD / MYSQL_PASSWORD 这类
        # 带前缀的写法是最常见的形态，下划线是 word 字符，\b 在那里不成立。
        "pattern": re.compile(
            r"(?i)(?<![A-Za-z0-9])(?:[A-Za-z0-9]+[_-])*"
            r"(?:password|passwd|pwd|secret|api[_-]?key|apikey|access[_-]?token|"
            r"auth[_-]?token|private[_-]?key)(?![A-Za-z0-9])"
            r"\s*[:=]\s*[\"']([^\"'\s]{8,})[\"']"),
        "advice": "确认是否为真实凭据；生产配置改为环境变量或配置中心，仓库内只保留 .example 模板。",
    },
    {
        "id": "SEC009",
        "category": "secret",
        "severity": "medium",
        "title": "高熵字符串（疑似密钥，需人工确认）",
        "pattern": re.compile(
            r"(?i)\b(?:key|token|secret|credential)\w*\s*[:=]\s*[\"']([A-Za-z0-9+/=_\-]{24,})[\"']"),
        "advice": "按 Shannon 熵判定为可疑随机串。人工确认后轮换；如为示例值，加入白名单。",
    },
    {
        "id": "HC001",
        "category": "hardcode",
        "severity": "high",
        "title": "Windows 盘符绝对路径",
        "pattern": re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/](?![\\/])[^\s\"'`;|<>*?]{2,}"),
        "advice": "改为相对路径或由配置注入；跨平台项目用 pathlib / os.path.join 拼接。",
    },
    {
        "id": "HC002",
        "category": "hardcode",
        "severity": "medium",
        "title": "用户主目录硬编码（/home、/Users）",
        "pattern": re.compile(r"(?<![\w.])/(?:home|Users)/[A-Za-z0-9_.\-]{2,}"),
        "advice": "改用 os.path.expanduser('~') 或环境变量，避免绑定某个具体用户。",
    },
    {
        "id": "HC003",
        "category": "hardcode",
        "severity": "low",
        "title": "Windows 环境变量占位符",
        "pattern": re.compile(r"%[A-Z][A-Z0-9_]{2,}%"),
        "advice": "确认该写法是否有 Linux 等价实现（$VAR），否则在 CI 中会失效。",
    },
    {
        "id": "HC004",
        "category": "hardcode",
        "severity": "low",
        "title": "系统级绝对路径（/opt、/var、/data 等）",
        "pattern": re.compile(r"(?<![\w.])/(?:opt|data|srv|mnt|var/lib)/[A-Za-z0-9_.\-/]{2,}"),
        "advice": "确认是否有默认值兜底；建议抽为配置项。",
    },
]

WINDOWS_SCRIPT_RE = re.compile(r"\.(bat|cmd|ps1|vbs)$", re.I)
