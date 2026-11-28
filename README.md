# Repo Ready · Git 仓库接入体检

输入一个公开仓库地址，输出一份「能不能直接接进来」的结论：**四类硬性检查 + 五维就绪度评分 + 可溯源的风险清单 + 接入建议**。

面向的场景很具体：**交接**。外包交付、开源选型、实习交接、接手别人的项目——在真正 clone 之前，先知道会踩什么坑。

```
python app.py            # => http://127.0.0.1:8000
```

零第三方依赖，Python 3.9+ 标准库即可运行。

---

## 一、它能查出什么

题目要求的四类检查，逐条对应：

| 检查项 | 判定方式 | 输出 |
| --- | --- | --- |
| **README / 依赖清单 / 启动脚本完整度** | 根目录 README + 关键词命中（安装/运行/配置/代码块/截图）；依赖清单按生态识别（Node/Python/Java/Go/Rust/PHP/Ruby/Flutter/C++）；启动入口识别 Dockerfile、compose、Makefile、CI、`dev/start` 脚本、入口文件 | 每项 ✓/✕ + 缺失项 |
| **Windows 专用脚本** | `.bat` `.cmd` `.ps1` `.vbs` 全仓库扫描 | 文件清单 + 数量，标注 Linux/CI 需确认 |
| **硬编码路径** | 盘符绝对路径（`C:\`）、`/home` `/Users` 用户目录、`%APPDATA%` 类环境变量、`/opt` `/var/lib` 系统路径 | 文件:行号 + 原文片段 |
| **密钥与敏感信息** | `sk-` `AKID` `AKIA` `ghp_` `xoxb-` `Bearer`、私钥块、`password/api_key/secret` 赋值、高熵字符串（Shannon ≥ 3.5）、`.env` 入库 | 规则 id + 文件:行号 + **脱敏证据** |

结果用可视化页面呈现：环形评分、五维条形、六张检查卡、风险表格，支持导出 Markdown / JSON。

![结果页](docs/ui-top.png)

---

## 二、接入就绪度评分

**定义**：一个新接手的开发者，在陌生环境里把项目跑起来所需的**时间与试错成本**。

它衡量「能不能接进来」，**不衡量「代码写得好不好」**——架构、性能、测试覆盖率、代码风格一律不计分。这是刻意的取舍：交接时最痛的是"跑不起来"，不是"写得丑"。

五个维度各 20 分，总分 100：

| 维度 | 满分构成 |
| --- | --- |
| 文档可读性 | README 存在 8（<300 字符减半）· 安装说明 4 · 运行说明 4 · 配置说明 2 · 代码块 1 · 截图或徽章 1 |
| 依赖可复现性 | 根级依赖清单 12 · lock 文件 8；无清单且仓库 <15 文件时按 14 分豁免（轻量脚本仓库） |
| 启动可执行性 | 容器化 8 · 根目录任务运行器 5 · 启动脚本 3 · CI 4 · 包管理脚本 3（非 Node 项目视为不适用）· 入口可定位 2；README 安装+运行齐全时保底 12 |
| 跨平台可移植性 | 基线 20，按命中扣：high 6/处、critical 12/处（同类上限 12）、Windows 专属脚本 2/个（上限 6，.NET 工程减半）；文档内命中不计 |
| 安全合规 | 基线 20，按命中扣：critical 8、high 4、medium 1.5、low 0.5（乘置信度 1/0.6/0.3）· `.env` 入库 5/个（上限 10）· `.gitignore` 已忽略 `.env` 加 2 |

等级：**A** ≥85 可直接接入 · **B** 70–84 小改动可接入 · **C** 55–69 需要准备 · **D** <55 接入成本高

### 为什么这个分数可信

三个约束让它不是黑箱：

1. **每个扣分都能回指到规则 id + 文件:行号**。报告里没有"综合评估扣 3 分"这种话。
2. **不适用项按满分计**，不惩罚无关项目。Python 项目不会被要求提供 `package.json`；库项目不会被要求有 `main()`。
3. **文档里的命中不扣分**。详见下一节。

---

## 三、两个关键设计决策

### 1. 取仓库用快照，不用 API 逐文件拉

这是最容易踩的坑：**未认证的 GitHub REST API 只有 60 次/小时**。一个 500 文件的仓库，用 `GET /repos/{o}/{r}/contents/{path}` 遍历，几十个文件后就 403，演示当场翻车。

所以主路径是 `codeload.github.com/{owner}/{repo}/tar.gz/refs/heads/{branch}`：**一次请求拿到完整快照，不计入 API 配额，也不需要 git 二进制**。API 只用来取元信息（星数、默认分支、commit sha），最多 2 次。

三级降级，任何一级失败都能继续：

```
tarball（主）→ git clone --depth 1（备）→ GitHub API trees（只拿路径，标记 partial）
```

`partial` 模式下内容级检查不可用，总分按 85% 折算并在页面顶部标注，不假装扫过。

解压是自己实现的：校验路径逃逸（`../` / 绝对路径）、限制压缩包 120MB / 解压后 400MB / 25000 文件，压缩包用 gzip 魔数校验而不是体积阈值（258 字节的单文件仓库也是合法快照——这个边界条件实测踩过）。

### 2. 误报治理：提示级命中与风险强制分流

扫描器最典型的失败不是漏报，是**全红**。实测 `pallets/flask` 时，第一版报告的前 6 条风险全部是：

- `docs/cli.rst:143` → `/home/david/Projects/...`（文档示例输出）
- `docs/config.rst:41` → `SECRET_KEY='192b...'`（Flask 官方文档的示例密钥）

报告读完等于没读。所以加了一层上下文裁决：

| 上下文 | 处理 |
| --- | --- |
| 文件在 `docs/` `examples/` `tests/` `fixtures/` 下 | 标为**提示级**：不扣分、不进风险清单，单独折叠展示 |
| 命中行含 `example` `placeholder` `your_` `xxx` `${` `{{` `os.environ` 等 | 直接过滤，只计数 |
| `.env` / 脚本位于辅助路径 | 不计入"`.env` 入库""平台依赖" |

修完之后同一个仓库：**风险 0 条，提示级 15 条**，评分从 84 升到 91，且报告第一次变得可读。

代价是可能漏掉文档里的真实凭据——所以提示级列表是展开可见的，README 和页面都明确写「未发现 ≠ 安全，建议对 `.git` 历史做二次确认」。

### 3. 凭据只出脱敏结果

密钥类命中在服务端就替换成 `sk-t****aaaa`，**明文不落盘、不进 JSON、不回前端**。规则正则统一用捕获组只取值本身，避免把 `PASSWORD = "xxx"` 整句带进证据。

---

## 四、更新追踪设计（题目第 5 条）

> 如果原仓库后续有代码更新，工具如何发现并重新报告？

不强制实现，**但下面每一环都留了落点**：报告头部的 `base_commit` / `rules_version` / `generated_at` 已经是增量比对的前提。

### 4.1 怎么发现更新

三级，按成本递增：

1. **Push Webhook（推荐）**：注册 `push` 事件，只处理 `ref` 命中的分支，零轮询开销。
2. **轻量轮询**：`GET /repos/{o}/{r}/git/ref/heads/{branch}`，只返回一个 sha，请求体极小；配合 `ETag` / `If-None-Match`，未变更时是 304，不计入配额消耗。
3. **无 API 兜底**：`git ls-remote https://host/o/r HEAD` 拿 sha，不占 API 配额（私有库需要凭证）。

拿到 sha 与缓存比：**相同即跳过，整条链路不产生任何扫描成本**。

### 4.2 怎么避免全量重算

按「文件内容指纹」缓存，而不是按时间：

- 首次扫描为每个文件记录 `(path → blob_sha, size, rule_version)` 形成 manifest 快照；
- 更新时只对 `changed ∪ added` 的文件重扫，`deleted` 的文件从结果里摘除；
- 评分是纯函数：`score(inventory_facts, findings)`，只要 facts 增量更新，重算成本是毫秒级；
- **`rules_version` 变化必须全量重算**——规则改了，旧结论失效。这是最容易漏的一条。

净效果：改 3 个文件的项目，二次扫描成本 ≈ 一次 `ls-remote` + 3 个文件的内容扫描。

### 4.3 报告怎么标注基准 commit

报告头部固定三个字段，缺一不可：

```json
{ "base_commit": "49943b5a9441...", "rules_version": "1.0.0", "generated_at": "2026-11-27T18:12:00+08:00" }
```

`base_commit` 为空（如 API 限流导致 sha 未取到）时，报告标记为 `unknown` 而**不允许**参与增量对比——没有基准的 diff 是无意义的。

页面上「基准 commit」一栏直接显示前 10 位，Markdown 导出同步写入。

### 4.4 失败或限流怎么兜底

| 情况 | 处理 |
| --- | --- |
| API 403 限流 | 降级到 `git ls-remote` 取 sha；配置 `GITHUB_TOKEN` 可提到 5000 次/小时 |
| 快照下载失败 | 降级 shallow clone；再失败降级 API trees（partial 模式，明示"内容级检查不可用"） |
| 仓库过大 | 压缩包 >120MB 直接拒绝并说明原因，不做静默截断 |
| 扫描超时 | 单任务 300s 上限；前端轮询有明确失败态，不留转圈 |
| 全链路失败 | 返回**上一次成功的报告**并标记 `stale: true` + 上次成功时间，不返回空报告 |

---

## 五、目录结构

```
git-repo-health/
├── app.py                 # HTTP 服务（标准库 ThreadingHTTPServer）+ 任务队列
├── scanner/
│   ├── patterns.py        # 规则库：清单常量 + 内容正则（每条带 id / 严重度 / 处置建议）
│   ├── fetcher.py         # URL 解析 → 快照下载 → 安全解压 → 三级降级
│   ├── scanner.py         # 文件遍历、清单清点、内容扫描、上下文裁决
│   ├── scoring.py         # 五维评分（纯函数，每个信号可溯源）
│   ├── advice.py          # 建议生成：确定性兜底 + 可选 LLM 增强
│   └── report.py          # 报告契约 + Markdown 导出
├── static/                # 前端：原生 HTML/CSS/JS，无构建、无 CDN
├── tests/selftest.py      # 规则回归自检（9 项断言，不联网）
└── docs/                  # 截图
```

## 六、接口

```bash
# 异步（页面用的）
curl -X POST http://127.0.0.1:8000/api/scan -H 'Content-Type: application/json' \
     -d '{"url":"https://github.com/pallets/flask"}'
# {"job_id":"..."} → GET /api/job/{job_id}

# 同步（命令行 / CI 用）
curl -s -X POST http://127.0.0.1:8000/api/scan-sync -H 'Content-Type: application/json' \
     -d '{"url":"https://github.com/pallets/flask"}' | python -c "import sys,json;r=json.load(sys.stdin)['result'];print(r['readiness']['score'],r['readiness']['grade'])"

# 报告导出
GET /api/export/{job_id}.md   GET /api/export/{job_id}.json
```

页面支持 `/?url=...` 直接出报告（可分享），加 `&sync=1` 走同步接口（无头浏览器截图用）。

## 七、自检与实测

```bash
python tests/selftest.py
# 9/9 通过
```

自检用临时目录构造一个「典型问题仓库」，断言：真实风险必须检出（代码内硬编码路径、`.env` 入库）、文档/测试内同类命中必须转为提示级、凭据必须脱敏、评分必须落入 D 级。

实测样本（本机 2026-11-27）：

| 仓库 | 规模 | 耗时 | 评分 | 结果 |
| --- | --- | --- | --- | --- |
| `pallets/flask` | 236 文件 / 1.7MB | 4.8s | 91 A | 风险 0，提示级 15（全在 docs/） |
| `gin-gonic/gin` | 130 文件 | 3.9s | 94 A | 风险 0，提示级 4（文档示例路径 + testdata 证书） |
| `vuejs/core` | 701 文件 | 9.8s | 83 B | 风险 0；README 缺安装/运行步骤，启动维度 7/20 |
| `octocat/Hello-World` | 1 文件 | 2.5s | 61 C | 无启动入口、无依赖清单（轻量仓库已豁免部分项） |
| 自造问题仓库 | 7 文件 | <0.1s | 39 D | 检出 3 处凭据、1 处硬编码路径、1 个 `.bat` |

## 八、已知局限

- **只扫当前快照**，不扫 `.git` 历史。历史里的凭据需要额外工具（`gitleaks` / `trufflehog`），本工具在报告里明确提示这一点而非假装覆盖。
- **规则是正则 + 熵 + 上下文**，不是 AST 分析。对动态拼接的路径、运行时注入的密钥无能为力。
- **只支持公开仓库**。私有库需要 token，当前未接入。
- **GitLab / Gitee 支持较轻**：快照地址做了适配，但元信息（星数/commit sha）只有 GitHub 有。
- 评分权重是**先验设定**，没有真实交接数据集做校准。维度构成写在上面第二节，便于按团队习惯调整。

## 九、AI 使用说明

见 [AI_USAGE.md](AI_USAGE.md)：怎么和 AI 分工、怎么验证它的输出、5 条「AI 答错被发现」的具体记录，以及我自己没把握的部分。
