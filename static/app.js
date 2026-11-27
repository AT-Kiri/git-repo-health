/* Repo Ready 前端：纯原生 JS，无构建、无 CDN 依赖（离线可用） */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const GAUGE_C = 2 * Math.PI * 86;

  const STAGE_ORDER = ["parse", "meta", "download", "extract", "inventory", "scan", "score", "done"];
  const STAGE_LABEL = {
    parse: "解析地址", meta: "获取元信息", download: "下载快照", extract: "安全解压",
    inventory: "清点文件", scan: "内容扫描", score: "计算评分", done: "生成结论",
  };
  const STAGE_ALIAS = { clone: "download", tree: "download", analyze: "inventory", advice: "done", warn: "download" };

  const GRADE_COLOR = { A: "#15803d", B: "#4d7c0f", C: "#b54708", D: "#b42318" };
  const SEV_LABEL = { critical: "严重", high: "高", medium: "中", low: "低" };
  const STATUS_LABEL = { pass: "通过", warn: "注意", fail: "风险" };

  let currentJob = null;
  let pollTimer = null;

  /* ------------------------------------------------------------ 工具 */
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function pct(x, total) { return Math.max(0, Math.min(100, (x / total) * 100)); }

  /* ------------------------------------------------------------ 阶段列表 */
  function buildStages() {
    const list = $("stage-list");
    clear(list);
    STAGE_ORDER.forEach((k) => {
      const li = el("li", "", STAGE_LABEL[k]);
      li.dataset.stage = k;
      list.appendChild(li);
    });
  }

  function markStage(stage) {
    const key = STAGE_ALIAS[stage] || stage;
    const idx = STAGE_ORDER.indexOf(key);
    if (idx < 0) return;
    $("stage-list").querySelectorAll("li").forEach((li) => {
      const i = STAGE_ORDER.indexOf(li.dataset.stage);
      li.classList.toggle("passed", i < idx);
      li.classList.toggle("active", i === idx);
    });
  }

  function finishStages() {
    $("stage-list").querySelectorAll("li").forEach((li) => {
      li.classList.remove("active");
      li.classList.add("passed");
    });
  }

  /* ------------------------------------------------------------ 提交 / 轮询 */
  async function startScan(url) {
    if (!url) return;
    $("scan-btn").disabled = true;
    $("error-card").classList.add("hidden");
    $("result").classList.add("hidden");
    $("progress-card").classList.remove("hidden");
    $("progress-bar").style.width = "2%";
    $("progress-pct").textContent = "0%";
    $("progress-title").textContent = "正在体检…";
    $("progress-detail").textContent = url;
    $("spinner").classList.remove("done");
    buildStages();

    try {
      const resp = await fetch("/api/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "请求失败");
      currentJob = data.job_id;
      poll(currentJob);
    } catch (err) {
      showError(err.message || String(err));
    } finally {
      $("scan-btn").disabled = false;
    }
  }

  function poll(jobId) {
    clearInterval(pollTimer);
    pollTimer = setInterval(async () => {
      let data;
      try {
        const resp = await fetch("/api/job/" + jobId);
        data = await resp.json();
      } catch (err) {
        return;                                    // 瞬时失败，下一轮再试
      }
      if (!data || data.error) {
        clearInterval(pollTimer);
        showError((data && data.error) || "任务查询失败");
        return;
      }
      $("progress-bar").style.width = Math.max(2, data.percent) + "%";
      $("progress-pct").textContent = data.percent + "%";
      if (data.message) $("progress-title").textContent = data.message;
      $("progress-detail").textContent = data.detail || "";
      markStage(data.stage);

      if (data.status === "done") {
        clearInterval(pollTimer);
        $("progress-bar").style.width = "100%";
        $("progress-pct").textContent = "100%";
        $("progress-title").textContent = "体检完成";
        $("spinner").classList.add("done");
        finishStages();
        setTimeout(() => {
          $("progress-card").classList.add("hidden");
          render(data.result);
        }, 320);
      } else if (data.status === "error") {
        clearInterval(pollTimer);
        showError(data.error || "未知错误");
      }
    }, 500);
  }

  function showError(msg) {
    $("progress-card").classList.add("hidden");
    $("error-card").classList.remove("hidden");
    $("error-message").textContent = msg;
    // 出错时收起能力说明，让错误卡紧贴输入框
    $("intro-grid").classList.add("hidden");
    document.querySelector(".intro-foot").classList.add("hidden");
  }

  /* ------------------------------------------------------------ 渲染 */
  function render(r, doScroll) {
    $("result").classList.remove("hidden");
    $("intro-grid").classList.add("hidden");
    $("input-card").classList.add("compact");
    document.querySelector(".intro-foot").classList.add("hidden");
    renderRepo(r);
    renderScore(r);
    renderChecks(r);
    renderRisks(r);
    renderAdvice(r);
    renderHints(r);
    renderFoot(r);
    if (doScroll !== false) $("result").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function renderRepo(r) {
    const repo = r.repo;
    $("repo-name").textContent = repo.owner + "/" + repo.name;
    $("repo-desc").textContent = repo.description || "（仓库无描述）";

    const tags = $("repo-tags");
    clear(tags);
    if (repo.language) tags.appendChild(el("span", "tag tag-brand", repo.language));
    if (repo.stars !== null && repo.stars !== undefined) tags.appendChild(el("span", "tag", "★ " + repo.stars));
    if (repo.license) tags.appendChild(el("span", "tag", repo.license));
    if (repo.branch) tags.appendChild(el("span", "tag", "branch: " + repo.branch));
    if (repo.archived) tags.appendChild(el("span", "tag tag-warn", "已归档"));
    if (r.partial) tags.appendChild(el("span", "tag tag-warn", "降级模式 · 内容级检查不可用"));
    if (repo.meta_note) tags.appendChild(el("span", "tag tag-warn", repo.meta_note));

    const modeText = { tarball: "仓库快照", clone: "git shallow clone", "api-tree": "API 文件树" }[repo.mode] || repo.mode;
    $("repo-mode").textContent = modeText;
    $("repo-commit").textContent = repo.head_commit ? repo.head_commit.slice(0, 10) : "未知";
    $("repo-commit").title = repo.head_commit || "";
    $("repo-scale").textContent = repo.file_count + " 文件 · " +
      (repo.size_kb >= 1024 ? (repo.size_kb / 1024).toFixed(1) + " MB" : repo.size_kb + " KB");
    $("repo-duration").textContent = (r.duration_ms / 1000).toFixed(1) + "s";
  }

  function renderScore(r) {
    const sc = r.readiness;
    const color = GRADE_COLOR[sc.grade] || "#667085";

    const fill = $("gauge-fill");
    fill.style.strokeDasharray = GAUGE_C.toFixed(1);
    fill.style.strokeDashoffset = GAUGE_C.toFixed(1);
    fill.style.stroke = color;
    requestAnimationFrame(() => {
      fill.style.strokeDashoffset = (GAUGE_C * (1 - sc.score / 100)).toFixed(1);
    });
    $("score-value").textContent = sc.score;
    $("score-value").style.color = color;
    $("grade-badge").textContent = sc.grade;
    $("grade-badge").style.background = color;
    $("grade-label").textContent = sc.label;
    $("score-headline").textContent = sc.headline + " " + (sc.description || "");

    const dims = $("dims");
    clear(dims);
    sc.dimensions.forEach((d) => {
      const row = el("div", "dim-row");
      row.appendChild(el("div", "dim-name", d.name));
      const track = el("div", "dim-track");
      const fillEl = el("div", "dim-fill");
      track.appendChild(fillEl);
      row.appendChild(track);
      const val = el("div", "dim-val");
      val.appendChild(document.createTextNode(Math.round(d.score)));
      val.appendChild(el("small", "", " / " + Math.round(d.max)));
      row.appendChild(val);
      dims.appendChild(row);
      requestAnimationFrame(() => {
        const ratio = d.score / d.max;
        fillEl.style.width = ratio * 100 + "%";
        fillEl.style.background = ratio >= 0.85 ? "#15803d" : ratio >= 0.7 ? "#1e3a8a" : "#b54708";
      });
    });

    const foot = $("score-foot");
    clear(foot);
    const counts = sc.counts || {};
    ["critical", "high", "medium", "low"].forEach((sev) => {
      const n = counts[sev] || 0;
      if (!n) return;
      const wrap = el("span", "sev-count");
      const dot = el("span", "sev-dot");
      dot.style.background = { critical: "#b42318", high: "#dc6803", medium: "#dc9a08", low: "#98a2b3" }[sev];
      wrap.appendChild(dot);
      wrap.appendChild(document.createTextNode(SEV_LABEL[sev] + " " + n + " 处"));
      foot.appendChild(wrap);
    });
    if (sc.hint_total) foot.appendChild(el("span", "", "另有 " + sc.hint_total + " 处提示级命中（不计分）"));
    if (!foot.children.length) foot.appendChild(el("span", "", "未发现计入评分的风险项"));
  }

  function renderChecks(r) {
    const grid = $("checks");
    clear(grid);
    const order = ["readiness", "deps", "startup", "windows_scripts", "hardcode", "secrets"];
    order.forEach((key) => {
      const c = r.checks[key];
      if (!c) return;
      const card = el("div", "check-card " + (c.status || "warn"));
      const head = el("div", "check-head");
      head.appendChild(el("div", "check-title", c.title));
      head.appendChild(el("span", "status-dot status-" + (c.status || "warn"),
        STATUS_LABEL[c.status] || "注意"));
      card.appendChild(head);
      card.appendChild(el("p", "check-headline", c.headline || ""));
      if (c.items && c.items.length) {
        const ul = el("ul", "check-items");
        c.items.slice(0, 14).forEach((it) => {
          const li = el("li", it.ok ? "ok" : "no");
          li.appendChild(el("span", "mark", it.ok ? "✓" : "✕"));
          const body = el("span");
          body.appendChild(el("code", "", it.label));
          if (it.detail) {
            body.appendChild(document.createTextNode(" "));
            body.appendChild(el("span", "item-detail", it.detail));
          }
          li.appendChild(body);
          ul.appendChild(li);
        });
        card.appendChild(ul);
      }
      grid.appendChild(card);
    });
  }

  function renderRisks(r) {
    const body = $("risk-body");
    clear(body);
    const risks = r.risks || [];
    $("risk-note").textContent = risks.length
      ? risks.length + " 条（按严重度排序，同类同文件已合并）"
      : "";
    $("risk-empty").classList.toggle("hidden", risks.length > 0);

    risks.forEach((f) => {
      const tr = el("tr");
      const tdSev = el("td");
      tdSev.appendChild(el("span", "sev sev-" + f.severity, SEV_LABEL[f.severity] || f.severity));
      tr.appendChild(tdSev);

      const tdTitle = el("td");
      tdTitle.appendChild(el("span", "risk-title", f.title));
      tdTitle.appendChild(el("span", "risk-advice", f.advice || ""));
      tr.appendChild(tdTitle);

      const tdLoc = el("td");
      tdLoc.appendChild(el("span", "loc", f.path + ":" + f.line));
      tr.appendChild(tdLoc);

      const tdEv = el("td");
      tdEv.appendChild(el("code", "ev", f.masked || f.evidence || ""));
      tr.appendChild(tdEv);
      body.appendChild(tr);
    });
  }

  function renderAdvice(r) {
    const box = $("advice-body");
    clear(box);
    const ai = r.ai || {};
    const text = (ai.text || "").trim();
    const lines = text.split(/\r?\n/).filter((l) => l.trim());
    const ul = el("ul");
    lines.forEach((line) => {
      const cleaned = line.replace(/^[-*•]\s*/, "").trim();
      if (!cleaned) return;
      ul.appendChild(el("li", "", cleaned));
    });
    box.appendChild(ul);
    $("ai-note").textContent = ai.enabled
      ? ai.note + " · " + ai.latency_ms + "ms"
      : (ai.fallback ? "规则生成 · " + ai.note : "");
  }

  function renderHints(r) {
    const hints = (r.checks.hints && r.checks.hints.items) || [];
    $("hints-title").textContent = "提示级命中 " + hints.length + " 处";
    const ul = $("hint-list");
    clear(ul);
    if (!hints.length) {
      ul.appendChild(el("li", "", "无。所有命中都在代码或配置文件里，已进入风险清单或评分。"));
      return;
    }
    hints.forEach((h) => {
      const li = el("li");
      li.appendChild(el("span", "hl", "•"));
      const body = el("span");
      body.appendChild(el("code", "", h.label));
      body.appendChild(document.createTextNode(" " + (h.detail || "")));
      li.appendChild(body);
      ul.appendChild(li);
    });
  }

  function renderFoot(r) {
    const s = r.stats || {};
    const skipped = s.skipped && Object.keys(s.skipped).length
      ? Object.keys(s.skipped).map((k) => k + " " + s.skipped[k]).join(" · ")
      : "无";
    $("foot-stats").textContent =
      "规则版本 " + r.rules_version + " · 生成于 " + r.generated_at +
      " · 扫描 " + (s.scanned_files || 0) + " 个文件 · 自动过滤疑似示例 " +
      (s.filtered_hits || 0) + " 处 · 跳过：" + skipped;
  }

  /* ------------------------------------------------------------ 事件 */
  $("scan-form").addEventListener("submit", (e) => {
    e.preventDefault();
    startScan($("repo-url").value.trim());
  });

  document.querySelectorAll(".chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("repo-url").value = btn.dataset.url;
      startScan(btn.dataset.url);
    });
  });

  $("export-md").addEventListener("click", () => {
    if (currentJob) window.location.href = "/api/export/" + currentJob + ".md";
  });
  $("export-json").addEventListener("click", () => {
    if (currentJob) window.location.href = "/api/export/" + currentJob + ".json";
  });
  $("rescan").addEventListener("click", () => {
    $("result").classList.add("hidden");
    $("progress-card").classList.add("hidden");
    $("error-card").classList.add("hidden");
    $("intro-grid").classList.remove("hidden");
    $("input-card").classList.remove("compact");
    document.querySelector(".intro-foot").classList.remove("hidden");
    $("repo-url").focus();
    $("repo-url").select();
    window.scrollTo({ top: 0, behavior: "smooth" });
  });

  // 首屏取一次规则版本，避免和 README 写死的版本号脱节
  fetch("/api/health").then((r) => r.json()).then((d) => {
    if (d.rules_version) $("rules-version").textContent = "规则 v" + d.rules_version;
  }).catch(() => {});

  // 支持 /?url=... 直接出报告：便于分享结果页，也给截图与自动化留了入口
  // 加 &sync=1 走同步接口（不轮询），适合命令行 / CI / 无头浏览器
  const params = new URLSearchParams(location.search);
  const preset = params.get("url");
  if (preset) {
    $("repo-url").value = preset;
    if (params.get("sync") === "1") {
      startScanSync(preset.trim());
    } else {
      startScan(preset.trim());
    }
  }

  async function startScanSync(url) {
    $("progress-card").classList.remove("hidden");
    $("progress-title").textContent = "同步模式：正在体检…（不轮询，直到出结果）";
    $("progress-detail").textContent = url;
    $("progress-bar").style.width = "40%";
    buildStages();
    markStage("scan");
    try {
      const resp = await fetch("/api/scan-sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "扫描失败");
      currentJob = data.job_id;
      $("progress-bar").style.width = "100%";
      $("progress-pct").textContent = "100%";
      $("spinner").classList.add("done");
      finishStages();
      $("progress-card").classList.add("hidden");
      render(data.result, false);
    } catch (err) {
      showError(err.message || String(err));
    }
  }
})();
