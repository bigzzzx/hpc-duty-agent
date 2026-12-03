"use strict";

const ServiceApp = (() => {
  const { esc, icon, button, badge, stateBadge, evidenceLabel } = Views;
  const app = document.getElementById("app");
  const dialog = document.getElementById("dialog");
  const filters = { search: "", partition: "", category: "" };
  const findingFilters = { alerts: {}, reports: {} };
  const tokenKey = "hpc.service.token";
  const runKey = "hpc.service.currentRun";
  const cache = { jobs: [], nodes: [], alerts: [], sessions: [], reports: [], approvals: [], skills: [],
    reportDates: [], "simulated-jobs": [] };
  const inspectionPages = ["jobs", "nodes", "alerts"];
  const snapshots = {};
  let activeAlerts = 0;
  let polling = false;
  let token = "";
  let meta;
  let panel = "graph";
  let activeRun;
  let listening = false;
  let posting = false;
  let reviewed;
  let expandedJob;
  let legacyReports = false;
  let version = 0;
  let noticeTimer;

  function stored(key, value) {
    try {
      if (value === undefined) {
        return sessionStorage.getItem(key);
      }
      if (value === null) {
        sessionStorage.removeItem(key);
      } else {
        sessionStorage.setItem(key, value);
      }
    } catch {
      // Private browsing may restrict storage. The current page still works.
    }
  }

  function notify(message) {
    const notice = document.getElementById("notice");
    notice.textContent = message;
    notice.classList.add("show");
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => notice.classList.remove("show"), 6000);
  }

  function login(message = "") {
    meta = null;
    reviewed = null;
    if (dialog.open) {
      dialog.close();
    }
    app.innerHTML = `<main class="workspace" id="main"><section class="panel service-login"><h1>连接集群值班台</h1>
      <p>输入此服务为本账号生成的访问令牌。</p>
      <form id="login-form"><label>访问令牌<input name="token" type="password" required autocomplete="off"></label>
      <button class="btn primary">连接工作台</button></form><p role="alert">${esc(message)}</p></section></main>`;
  }

  async function request(path, options = {}) {
    const headers = { Authorization: "Bearer " + token, ...options.headers };
    if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    const response = await fetch("/api" + path, {
      method: options.method || "GET",
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      cache: "no-store",
      credentials: "omit",
      redirect: "error",
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      let message = error.detail || error.message || "请求失败（HTTP " + response.status + "）";
      if (Array.isArray(message)) {
        message = message.map(item => item.msg).join("，");
      }
      if (response.status === 401) {
        token = "";
        stored(tokenKey, null);
        login("令牌无效，请重新连接。");
      }
      const failure = new Error(String(message));
      failure.status = response.status;
      throw failure;
    }
    return options.stream ? response : response.json();
  }

  function route() {
    const [name, id] = location.hash.slice(1).split("/");
    const pages = [...inspectionPages, "reports", "assistant", "skills"];
    if (!meta?.readOnly || meta?.simulatedApprovals || meta?.sshTestCancel) {
      pages.push("approvals");
    }
    const page = pages.includes(name) ? name : "jobs";
    const session = page === "assistant" ? (id ? cache.sessions.find(item => item.id === id) : cache.sessions[0]) : null;
    return { page, session, id };
  }

  function assistantMode() {
    return meta.modelEnabled ? (meta.modelName || "模型模式") : "规则模式";
  }

  function renderJobResults() {
    const results = document.getElementById("job-results");
    if (results) {
      results.innerHTML = Views.jobResults(cache.jobs, filters, true, expandedJob);
    }
  }

  function renderFindingResults(page) {
    const results = document.getElementById(page + "-job-results");
    if (results) {
      const archived = page === "reports";
      const items = Views.scopeItems(archived ? cache.reports[0]?.items || [] : cache.alerts, { key: "jobs" });
      results.innerHTML = Views.findingResults(items, findingFilters[page], true, archived, meta.readOnly && !meta.sshTestCancel, page,
        archived ? "没有归档的巡检事项。" : "当前没有待关注的提醒。");
    }
  }

  async function loadJobHistory(id) {
    const details = { id, loading: true };
    expandedJob = details;
    renderJobResults();
    document.getElementById("job-name-" + id)?.focus({ preventScroll: true });
    try {
      const sessions = await loadResource("sessions");
      details.history = Investigation.jobHistory(sessions, id, cache.jobs.find(job => job.id === id));
    } catch {
      details.error = true;
    }
    details.loading = false;
    const body = document.getElementById("job-details-" + id);
    const job = cache.jobs.find(item => item.id === id);
    if (expandedJob === details && body && job) {
      body.innerHTML = Views.jobDetails(job, details);
    }
  }

  function toggleJobDetails(id) {
    if (expandedJob?.id !== id) {
      return loadJobHistory(id);
    }
    expandedJob = null;
    renderJobResults();
    document.getElementById("job-name-" + id)?.focus({ preventScroll: true });
  }

  function render() {
    if (!meta) {
      return;
    }
    const { page, session, id } = route();
    if (page !== "jobs") {
      expandedJob = null;
    }
    const partitions = [...new Set(cache.jobs.map(j => j.partition).filter(Boolean))];
    let content;
    switch (page) {
      case "jobs":
        content = Views.jobsPage(cache.jobs, filters, partitions, true, snapshots.jobs,
          meta.readOnly && !meta.simulatedApprovals, meta.simulatedApprovals ? "申请模拟提交" : "新建作业");
        break;
      case "nodes": {
        const groups = [...new Set(cache.nodes.map(n => n.partition))];
        content = Views.nodesPage(cache.nodes, groups, snapshots.nodes);
        if (!groups.length && snapshots.nodes?.status === "ready") {
          content += Views.empty("当前没有可见的节点");
        }
        break;
      }
      case "alerts":
        content = Views.alertsPage(cache.alerts, snapshots.alerts, true, meta.readOnly && !meta.sshTestCancel, findingFilters.alerts);
        break;
      case "reports":
        content = Views.reportsPage(cache.reports, id, true, meta.readOnly && !meta.sshTestCancel, cache.reportDates, findingFilters.reports);
        break;
      case "approvals":
        content = Views.approvalsPage(cache.approvals, true, meta.isAdmin,
          meta.simulatedApprovals ? cache["simulated-jobs"] : null, !meta.readOnly,
          meta.sshTestCancel ? meta.partition : "");
        break;
      case "skills":
        content = Views.skillsPage(cache.skills);
        break;
      case "assistant":
        content = id && !session ? Views.empty("未找到这次调查", "可从左侧选择已有调查或新建对话。")
          : Investigation.page(session, cache.jobs, panel, assistantMode());
        break;
    }
    const modeLabel = meta.sshTestCancel ? "真实 Slurm · 测试取消"
      : { demo: "服务端演示", live: "Slurm 集群", ssh: "真实 Slurm · SSH 只读" }[meta.mode];
    const environment = {
      user: meta.owner,
      label: meta.simulatedApprovals ? "" : modeLabel + (meta.isAdmin ? " · 管理员" : ""),
      timeLabel: meta.readOnly ? "SSH 节点" : "测试分区",
      time: meta.readOnly ? meta.sshHost : meta.partition,
      activeAlerts,
      readOnly: meta.readOnly && !meta.simulatedApprovals && !meta.sshTestCancel,
    };
    app.innerHTML = Views.shell(page, content, cache.sessions, session?.id,
      cache.approvals.filter(t => t.status === "pending").length, environment);
    if (page === "jobs") {
      renderJobResults();
    } else if (page === "assistant") {
      updateProgress();
      const chat = document.getElementById("chat-body");
      if (chat) {
        chat.scrollTop = chat.scrollHeight;
      }
    }
    document.title = (document.querySelector("h1")?.textContent || "工作台") + " · HPC 集群值班台";
  }

  async function loadResource(key) {
    const rows = await request("/" + key);
    if (!Array.isArray(rows)) {
      throw new Error("服务返回的列表格式无效");
    }
    return rows;
  }

  async function refreshInspection(page, revision, automatic) {
    const previous = snapshots[page];
    let snapshot;
    try {
      snapshot = await request("/inspection/" + page);
    } catch (error) {
      snapshot = { ...previous, items: cache[page], activeAlerts, status: "stale", error: error.message };
    }
    if (revision !== version || !meta || (automatic && dialog.open)) {
      return;
    }
    snapshots[page] = snapshot;
    cache[page] = snapshot.items;
    activeAlerts = snapshot.activeAlerts;
    if (automatic && previous && ["sampledAt", "status", "activeAlerts", "error"].every(
      key => snapshot[key] === previous[key]
    )) {
      return;
    }
    const focused = automatic && ["job-search", "alerts-job-search"].includes(document.activeElement?.id)
      ? document.activeElement : null;
    const selection = focused ? [focused.selectionStart, focused.selectionEnd] : null;
    const expandedHistory = Array.from(document.querySelectorAll(".duty-history[open]"), item => item.id);
    render();
    for (const id of expandedHistory) {
      const history = document.getElementById(id);
      if (history) {
        history.open = true;
      }
    }
    if (selection) {
      const search = document.getElementById(focused.id);
      search?.focus({ preventScroll: true });
      search?.setSelectionRange(...selection);
    }
  }

  async function loadReportSelection(day) {
    let dates;
    try {
      dates = await loadResource("reports/dates");
    } catch (error) {
      if (error.status !== 404) {
        throw error;
      }
      // Static files can be updated before the running server is restarted.
      const reports = await loadResource("reports");
      return { dates: reports.map(report => report.date),
        report: day ? reports.find(report => report.date === day) : reports[0], legacy: true };
    }
    const report = await request("/reports/entry" + (day ? "?day=" + encodeURIComponent(day) : "")).catch(error => {
      if (day && error.status === 404) {
        return null;
      }
      throw error;
    });
    return { dates, report, legacy: false };
  }

  async function refreshReports(day, revision, automatic) {
    const selection = await loadReportSelection(day);
    if (revision !== version || !meta) {
      return;
    }
    legacyReports = selection.legacy;
    const previous = cache.reports[0];
    if (automatic && previous?.time === selection.report?.time
        && cache.reportDates.length === selection.dates.length) {
      return;
    }
    if (previous?.date !== selection.report?.date) {
      findingFilters.reports = {};
    }
    cache.reports = selection.report ? [selection.report] : [];
    cache.reportDates = selection.dates;
    render();
  }

  async function refresh(automatic = false) {
    const revision = ++version;
    const { page, id } = route();
    if (inspectionPages.includes(page)) {
      await refreshInspection(page, revision, automatic);
      return;
    }
    if (page === "reports") {
      await refreshReports(id, revision, automatic).catch(error => {
        if (revision === version && meta && !automatic) {
          render();
          document.getElementById("main").innerHTML =
            Views.heading("暂时无法读取日报", error.message, button("重新读取", "refresh"));
        }
      });
      return;
    }
    const names = { approvals: ["approvals"], assistant: ["sessions"],
      skills: ["skills", "sessions"] }[page];
    if (page === "approvals" && meta.simulatedApprovals) {
      names.push("simulated-jobs");
    }
    const pending = names.map(loadResource);
    if (page === "assistant") {
      // Archived evidence may need an identity-matched row from the shared snapshot.
      pending.push(request("/inspection/jobs"));
    }
    const results = await Promise.allSettled(pending);
    if (revision !== version || !meta) {
      return;
    }
    if (automatic && page === "approvals") {
      const result = results[0];
      if (dialog.open || result.status !== "fulfilled") {
        return;
      }
      const previous = cache.approvals;
      if (result.value.length === previous.length && result.value.every((ticket, index) =>
        ticket.id === previous[index].id && ticket.status === previous[index].status
        && ticket.updatedAt === previous[index].updatedAt)) {
        return;
      }
    }
    const errors = [];
    if (page === "assistant") {
      const jobs = results.pop();
      if (jobs.status === "fulfilled" && Array.isArray(jobs.value.items)) {
        cache.jobs = jobs.value.items;
      }
    }
    results.forEach((result, index) => {
      if (result.status === "fulfilled") {
        cache[names[index]] = result.value;
      } else {
        errors.push(result.reason.message);
      }
    });
    render();
    if (errors.length) {
      const main = document.getElementById("main");
      main.innerHTML = Views.heading("暂时无法读取此页", errors.join("，"), button("重新读取", "refresh"));
    }
  }

  async function pollInspection() {
    const { page, id } = route();
    const latestReport = page === "reports" && !legacyReports && !id && document.activeElement?.id !== "reports-job-search";
    const testApprovals = page === "approvals" && meta?.sshTestCancel;
    if (!meta || polling || document.hidden || dialog.open || document.activeElement?.matches("select")
        || (!inspectionPages.includes(page) && !latestReport && !testApprovals)) {
      return;
    }
    polling = true;
    try {
      await refresh(true);
    } finally {
      polling = false;
    }
  }

  function go(path, { cached = false } = {}) {
    const hash = "#" + path;
    if (location.hash !== hash) {
      history.pushState(null, "", hash);
    }
    if (cached) {
      version++;
      render();
      return;
    }
    return refresh();
  }

  function showDialog(title, body, archive = false) {
    dialog.classList.toggle("archive-dialog", archive);
    const heading = `<h2 id="dialog-title">${esc(title)}</h2>`;
    document.getElementById("dialog-body").innerHTML = `<header class="dialog-head">${archive
      ? `<div class="archive-heading"><span class="archive-icon">${icon("layers", 20)}</span><div>${heading}
        <p>查看结束超过 24 小时的已归档作业</p></div></div>` : heading}
      <button data-act="close" class="icon-btn" aria-label="关闭">${icon("close")}</button></header><div class="dialog-content">${body}</div>`;
    if (!dialog.open) {
      dialog.showModal();
    }
    dialog.scrollTop = 0;
  }

  async function showJobArchive(query = "", page = 1) {
    if (!dialog.open || !dialog.classList.contains("archive-dialog")) {
      showDialog("历史作业", Views.jobArchive(query), true);
    }
    const results = document.getElementById("archive-results");
    results.dataset.query = query;
    results.innerHTML = Views.archiveMessage("正在读取历史作业", "", "clock");
    const loading = results.firstElementChild;
    try {
      const data = await request("/job-archive?" + new URLSearchParams({ q: query, page }));
      if (dialog.open && loading.isConnected) {
        results.innerHTML = Views.jobArchiveResults(data, query);
      }
    } catch (error) {
      if (dialog.open && loading.isConnected) {
        results.innerHTML = error.status === 404
          ? Views.archiveMessage("历史归档暂未启用", "重启值班台服务后即可查询。已知 JobID 仍可直接调查。", "clock", query)
          : Views.archiveMessage("历史作业暂时无法读取", error.message, "alert", query);
      }
    }
  }

  async function evidence(id) {
    const e = await request("/evidence/" + encodeURIComponent(id));
    showDialog("证据 · " + evidenceLabel(e), `<p>${esc(e.jobId || e.object || "")} · ${esc(e.source)} · ${esc(e.time)}</p><pre>${esc(e.raw)}</pre>`);
  }

  function importSkill() {
    showDialog("导入技能", `<form id="skill-import">
      <label>技能说明 SKILL.md<input type="file" name="document" accept=".md,text/markdown" required></label>
      <label>步骤配置 workflow.json<input type="file" name="workflow" accept=".json,application/json" required></label>
      <div class="dialog-actions">${button("返回", "close")}<button class="btn primary" type="submit">导入</button></div>
    </form>`);
  }

  async function skillDetails(name) {
    const skill = await request("/skills/" + encodeURIComponent(name));
    const steps = skill.workflow.steps.map(step => `<li>${esc(step.role)} · <code>${esc(step.tool)}</code></li>`);
    showDialog(skill.name, `<p>${esc(skill.description)}</p><h3>排查顺序</h3><ol>${steps.join("")}</ol>
      <h3>SKILL.md</h3><pre>${esc(skill.document)}</pre>`);
  }

  async function useSkill(name) {
    await go("assistant/" + (await createSession()).id);
    const question = document.getElementById("question");
    if (question) {
      question.value = "/skill " + name + " 排查 ";
      question.focus();
    }
  }

  async function audit() {
    const rows = await request("/audit?limit=100");
    const actions = {
      proposed: "生成审批单", executing: "领取单次执行权", succeeded: "执行已受理", rejected: "审批拒绝",
      unknown: "回执待核实", expired: "审批单过期", failed: "执行失败", reconciled: "完成只读对账",
      review_resumed: "恢复审批流程", run_started: "发起调查", final: "调查已完成",
      error: "调查发生异常", report_generated: "生成巡检日报", preferences_updated: "更新账号偏好",
      investigation_earlier_log: "补查作业日志", investigation_human_review: "登记人工核查",
    };
    const records = rows.map(r => `<details><summary>${esc(r.time)} · ${esc(actions[r.action] || r.action)}</summary>
      <p>账号 ${esc(r.owner)} · 对象 ${esc(r.subject)}</p>${r.detail ? `<pre>${esc(r.detail)}</pre>` : ""}</details>`);
    showDialog("最近的审计记录", records.length ? records.join("") : "<p>暂无审计记录。</p>");
  }

  async function nodeDetails(name) {
    const snapshot = await request("/inspection/nodes");
    const node = snapshot.items.find(n => n.name === name);
    if (!node) {
      throw new Error("当前采集范围内没有此节点");
    }
    const raw = ["NodeName=" + node.name, "Partition=" + node.partition, "State=" + node.state, "Reason=" + (node.reason || "—")].join("\n");
    const assessment = node.assessment;
    const signals = (assessment?.signals || []).map(signal =>
      `<details><summary>${esc(signal.source)} · ${esc(signal.time)}</summary><pre>${esc(signal.raw)}</pre></details>`
    ).join("");
    showDialog("节点 " + name, `${stateBadge(node.state)}<p>${esc(node.sampled_at)}</p><pre>${esc(raw)}</pre>
      ${node.maintenance ? `<h3>维护记录</h3><p>${esc(node.maintenance)} ${esc(node.window || "")}</p>` : ""}
      ${assessment ? `<h3>${esc(assessment.title)}</h3><p>${esc(assessment.certainty)} · ${esc(assessment.advice)}</p>${signals}` : ""}`);
  }

  function draft(job) {
    const partition = meta.partition;
    const origin = job && job.owner === meta.owner && cache.jobs.some(row => Investigation.sameJob(job, row))
      ? job.id : "";
    const cpus = job ? resourceValue(job.cpus, 32) : 2;
    const mem = job ? resourceValue(job.mem, 128) : 8;
    let source = "";
    if (job) {
      const fields = [
        ["分区", job.partition || "未取得"],
        ["CPU", Number.isFinite(job.cpus) && job.cpus > 0 ? job.cpus + " 核" : "未取得"],
        ["内存", Number.isFinite(job.mem) && job.mem > 0 ? job.mem + " GB" : "未取得"],
      ];
      source = `<section class="draft-source"><h3>原申请</h3><strong>#${esc(job.id)}</strong>
        ${job.name ? `<div>${esc(job.name)}</div>` : ""}
        <dl>${fields.map(([label, value]) => `<dt>${label}</dt><dd>${esc(value)}</dd>`).join("")}</dl></section>`;
    }
    const notes = meta.simulatedApprovals ? ["这份申请交给本机模拟调度器。"] : [];
    if (job && (!cpus || !mem)) {
      notes.push("原申请的部分资源未取得，请手动填写空项。");
    }
    if (job?.cpus > 32 || job?.mem > 128) {
      notes.push("原申请超出测试分区上限，表单已按上限预填，请核对。");
    }
    if (job && !origin) {
      notes.push("当前可见快照无法核对来源作业，本次将作为独立的测试申请。");
    }
    showDialog(meta.simulatedApprovals ? "准备模拟提交" : "准备测试作业", `<form id="service-draft" data-origin="${esc(origin)}">
      <div class="${job ? "draft-comparison" : ""}">${source}<section>
      ${job ? "<h3>本次申请</h3>" : ""}
      <label>作业名称<input name="name" pattern="[A-Za-z](?:[A-Za-z0-9_]|-){0,39}" maxlength="40" value="hpc-test" required></label>
      <div class="form-grid"><label>目标分区<code>${esc(partition)}</code></label>
      <label>CPU 核数<input name="cpus" type="number" min="1" max="32" value="${esc(cpus)}" required></label>
      <label>节点内存（GB）<input name="mem" type="number" min="1" max="128" value="${esc(mem)}" required></label>
      <label>时限（分钟）<input name="minutes" type="number" min="1" max="120" value="10" required></label></div>
      </section></div>${notes.length ? `<p class="inspection-warning">${esc(notes.join(""))}</p>` : ""}
      <label>工作目录<code>${esc(meta.approvalWorkdir || meta.workdir)}</code></label><label>受管程序<code>${esc(meta.template)}</code></label>
      <div class="dialog-actions">${button("返回", "close")}<button class="btn primary">生成待审批单</button></div></form>`);
  }

  function resourceValue(value, max) {
    return Number.isFinite(value) && value > 0 ? Math.min(max, Math.ceil(value)) : "";
  }

  async function review(id) {
    const t = await request("/approvals/" + encodeURIComponent(id));
    reviewed = t;
    const cancel = t.kind === "cancel";
    const simulated = meta.simulatedApprovals && t.mode === "demo";
    const mayDecide = (cancel ? meta.isAdmin : !meta.isAdmin) && t.status === "pending" && !!t.digest;
    const label = badge(...(Views.approvalLabels[t.status] || [t.status]));
    const actionName = cancel ? "取消" : "提交";
    const confirm = simulated ? "批准模拟" + actionName : cancel ? "批准取消此作业" : "批准提交";
    const title = "审阅" + (simulated ? "模拟" : "") + actionName + "申请";
    let hint = "";
    if (!mayDecide && t.status === "pending") {
      if (simulated) {
        hint = cancel ? "请用演示管理员令牌登录后审批。" : "请用普通 Web 令牌登录后审批。";
      } else if (cancel && meta.sshTestCancel) {
        hint = "请用测试取消管理员令牌登录后审批。";
      }
    }
    const command = Array.isArray(t.command) ? t.command.join(" ") : t.command;
    const identity = t.identity || {};
    const frozenEvidence = (t.evidence || []).map(e =>
      `<details><summary>${esc(e.label)} · ${esc(e.time)}</summary><p>${esc(e.source)}</p><pre>${esc(e.raw)}</pre></details>`
    ).join("");
    showDialog(title, `<div class="meta-pair"><b>${esc(t.id)}</b>${label}</div>
      <p>申请人 ${esc(t.owner)} · 分区 ${esc(t.partition)} · ${esc(t.createdAt)}${t.origin ? " · 来源作业 #" + esc(t.origin) : ""}</p>
      ${t.recommendation ? `<h3>处置建议</h3><p>${esc(t.recommendation)}</p>` : ""}
      <h3>工作目录</h3><pre>${esc(t.workdir)}</pre><h3>${simulated ? "模拟命令" : "完整命令"}</h3><pre>${esc(command)}</pre>
      ${t.script ? `<h3>完整脚本（标准输入）</h3><pre>${esc(t.script)}</pre>` : ""}
      ${cancel ? `<h3>待取消作业</h3><p>作业 #${esc(t.jobId)}${identity.name ? " · " + esc(identity.name) : ""} · ${esc(identity.node)} · ${esc(identity.device)}</p>
        <p>提交于 ${esc(identity.submitTime)}，启动于 ${esc(identity.startTime)}。</p><h3>随审批单保存的证据</h3>${frozenEvidence}` : ""}
      <p>操作摘要 <code>${esc(t.digest)}</code></p>${t.expiresAt ? `<p>有效期至 ${esc(t.expiresAt)}</p>` : ""}
      ${t.receipt ? `<h3>${simulated ? "模拟执行回执" : "执行回执"}</h3><pre>${esc(t.receipt)}</pre>` : ""}
      ${t.detail || t.message || t.error ? `<p role="status">${esc(t.detail || t.message || t.error)}</p>` : ""}
      ${cancel && t.status === "pending" ? "<p>需由管理员核实该作业的程序阶段、采样和归属。</p>" : ""}
      ${hint ? `<p>${hint}</p>` : ""}
      ${t.status === "unknown" ? `<p>执行结果待核实。可以只读查账。</p>${button("核查回执", "reconcile", t.id)}` : ""}
      <div class="dialog-actions">${mayDecide ? button("拒绝此单", "reject", t.id) + button(confirm, "approve", t.id, "primary") : button("关闭", "close")}</div>`);
  }

  async function decide(id, decision) {
    if (!reviewed || reviewed.id !== id || reviewed.status !== "pending") {
      return;
    }
    const digest = reviewed.digest;
    reviewed = null;
    dialog.querySelectorAll("button").forEach(b => { b.disabled = true; });
    try {
      await request("/approvals/" + encodeURIComponent(id) + "/decision", { method: "POST", body: { decision, digest } });
    } catch (error) {
      notify("请查看服务端的审批状态。" + error.message);
    }
    if (!meta) {
      return;
    }
    dialog.close();
    cache.approvals = await loadResource("approvals");
    await go("approvals");
    await review(id);
  }

  function rememberRun(run) {
    activeRun = run;
    stored(runKey, run ? JSON.stringify(run) : null);
  }

  function updateProgress() {
    const form = document.getElementById("chat-form");
    if (!form) {
      return;
    }
    form.querySelector("button").disabled = posting || !!activeRun;
    const current = document.getElementById("run-progress");
    if (!activeRun) {
      current?.remove();
      return;
    }
    if (route().session?.id !== activeRun.session) {
      if (current?.parentElement !== form.parentElement) {
        current?.remove();
        form.insertAdjacentHTML("beforebegin", `<div id="run-progress" class="run-progress">
          <a class="inline-link" href="#assistant/${esc(activeRun.session)}">查看进行中的调查</a></div>`);
      }
      return;
    }
    const chat = document.getElementById("chat-body");
    const followOutput = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 72;
    if (current?.parentElement !== chat) {
      current?.remove();
      chat.insertAdjacentHTML("beforeend", Investigation.streamingReply());
    }
    const output = document.getElementById("run-output");
    for (const text of (activeRun.observations || []).slice(output.childElementCount)) {
      const paragraph = document.createElement("p");
      paragraph.textContent = text;
      output.append(paragraph);
    }
    const status = document.getElementById("run-status");
    const label = activeRun.label || "正在处理…";
    if (status.textContent !== label) {
      status.textContent = label;
    }
    document.getElementById("run-resume").hidden = listening;
    if (followOutput) {
      chat.scrollTop = chat.scrollHeight;
    }
  }

  async function subscribe() {
    if (listening || !activeRun) {
      return;
    }
    listening = true;
    const run = activeRun;
    updateProgress();
    try {
      const response = await request("/runs/" + encodeURIComponent(run.id) + "/events", {
        stream: true,
        headers: run.seq ? { "Last-Event-ID": String(run.seq) } : {},
      });
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let finished = false;
      while (!finished) {
        const { done, value } = await reader.read();
        buffer += decoder.decode(value, { stream: !done });
        const blocks = buffer.split(/\r?\n\r?\n/);
        buffer = blocks.pop();
        if (done && buffer.trim()) {
          blocks.push(buffer);
        }
        for (const block of blocks) {
          const lines = block.split(/\r?\n/).filter(s => s.startsWith("data:"));
          if (!lines.length) {
            continue;
          }
          const event = JSON.parse(lines.map(s => s.slice(5).trimStart()).join("\n"));
          if (Number(event.seq) <= run.seq) {
            continue;
          }
          if (event.type === "final" || event.type === "error") {
            finished = true;
            rememberRun(null);
            if (event.type === "error") {
              notify(event.payload.message || "调查失败");
            }
            break;
          }
          run.seq = Number(event.seq);
          if (event.type === "observation" && event.payload?.message) {
            (run.observations ??= []).push(event.payload.message);
            run.label = "正在整理调查结果…";
          } else if (event.payload?.message) {
            run.label = event.payload.message;
          }
          rememberRun(run);
          updateProgress();
        }
        if (done && !finished) {
          throw new Error("事件连接已结束，可继续读取已开始的调查。");
        }
      }
      await reader.cancel();
      await refresh();
    } catch (error) {
      if (error.status === 404 || error.status === 401) {
        rememberRun(null);
      } else if (activeRun) {
        run.label = "进度读取中断，原任务保留。";
        rememberRun(run);
      }
      notify(error.message);
    } finally {
      listening = false;
      updateProgress();
    }
  }

  async function createSession() {
    const session = await request("/sessions", { method: "POST", body: {} });
    cache.sessions.unshift({ messages: [], title: "新建调查", ...session });
    return session;
  }

  async function investigateJob(jobId, rerun = false) {
    const source = location.hash;
    const sessions = await loadResource("sessions");
    if (!meta || source !== location.hash) {
      return;
    }
    const current = cache.jobs.find(job => job.id === jobId);
    const previous = Investigation.jobHistory(sessions, jobId, current);
    if (previous?.canContinue && !rerun) {
      panel = "graph";
      await go("assistant/" + previous.session.id);
    } else {
      await ask("调查作业 " + jobId, previous?.session || null);
    }
  }

  async function ask(text, selected = route().session) {
    const question = text.trim();
    if (!question || posting || activeRun) {
      return;
    }
    posting = true;
    updateProgress();
    try {
      const session = selected || await createSession();
      const run = await request("/sessions/" + encodeURIComponent(session.id) + "/runs", {
        method: "POST", body: { question },
      });
      rememberRun({ id: run.id, session: session.id, seq: 0, label: "正在处理…" });
      const updated = {
        ...session,
        title: session.messages.length ? session.title : [...question].slice(0, 40).join(""),
        messages: [...session.messages, { kind: "user", text: question }],
      };
      cache.sessions = [updated, ...cache.sessions.filter(item => item.id !== session.id)];
      panel = "graph";
      go("assistant/" + session.id, { cached: true });
      await subscribe();
    } finally {
      posting = false;
      updateProgress();
    }
  }

  async function connect(secret) {
    const next = secret.trim();
    if (next !== stored(tokenKey)) {
      rememberRun(null);
      Object.keys(cache).forEach(key => { cache[key] = []; });
      Object.keys(snapshots).forEach(key => { delete snapshots[key]; });
      activeAlerts = 0;
      expandedJob = null;
      legacyReports = false;
    }
    token = next;
    if (!token) {
      login();
      return;
    }
    try {
      meta = await request("/meta");
      stored(tokenKey, token);
      await refresh();
      if (activeRun) {
        await subscribe();
      }
    } catch (error) {
      login(error.message);
    }
  }

  function start() {
    const fragment = new URLSearchParams(location.hash.slice(1));
    let secret = fragment.get("token");
    if (secret !== null) {
      history.replaceState(null, "", location.pathname + location.search);
      if (stored(tokenKey) !== secret) {
        stored(runKey, null);
      }
    } else {
      secret = stored(tokenKey) || "";
    }
    try {
      activeRun = JSON.parse(stored(runKey) || "null");
    } catch {
      rememberRun(null);
    }
    document.addEventListener("input", event => {
      if (event.target.id === "job-search") {
        filters.search = event.target.value;
        filters.page = 1;
        renderJobResults();
      } else if (["alerts-job-search", "reports-job-search"].includes(event.target.id)) {
        const { page } = route();
        Object.assign(findingFilters[page], { search: event.target.value, page: 1 });
        renderFindingResults(page);
      }
    });
    document.addEventListener("change", event => {
      if (["category", "partition"].includes(event.target.id)) {
        filters[event.target.id] = event.target.value;
        filters.page = 1;
        render();
      } else if (event.target.id === "report-date") {
        go(event.target.value ? "reports/" + event.target.value : "reports").catch(error => notify(error.message));
      }
    });
    document.addEventListener("click", event => {
      if (event.target.closest(".skip")) {
        event.preventDefault();
        document.getElementById("main")?.focus();
        return;
      }
      const target = event.target.closest("[data-act]");
      if (!target || !meta || target.disabled) {
        return;
      }
      const action = target.dataset.act;
      const id = target.dataset.id;
      const actions = {
        disconnect: () => {
          stored(tokenKey, null);
          stored(runKey, null);
          history.replaceState(null, "", location.pathname + location.search);
          location.reload();
        },
        close: () => dialog.close(),
        refresh: () => refresh(),
        audit,
        review,
        draft: () => draft(),
        "investigation-draft": index => draft(Investigation.jobRecord(route().session?.messages[Number(index)], cache.jobs)),
        evidence,
        "import-skill": importSkill,
        "skill-details": skillDetails,
        "skill-use": useSkill,
        "skill-toggle": async name => {
          const skill = cache.skills.find(item => item.name === name);
          await request("/skills/" + encodeURIComponent(name) + "/enabled", {
            method: "POST", body: { enabled: !skill.enabled },
          });
          await refresh();
        },
        node: nodeDetails,
        approve: () => decide(id, "approve"),
        reject: () => decide(id, "reject"),
        ask,
        "jobs-page": value => {
          filters.page = Number(value);
          expandedJob = null;
          renderJobResults();
        },
        "alerts-job-page": value => {
          findingFilters.alerts.page = Number(value);
          renderFindingResults("alerts");
        },
        "alerts-job-group": value => {
          Object.assign(findingFilters.alerts, { group: value, page: 1 });
          renderFindingResults("alerts");
          document.querySelector('[data-act="alerts-job-group"][aria-pressed="true"]')?.focus({ preventScroll: true });
        },
        "reports-job-page": value => {
          findingFilters.reports.page = Number(value);
          renderFindingResults("reports");
        },
        "job-archive": () => showJobArchive(),
        "archive-page": value => showJobArchive(document.getElementById("archive-results").dataset.query, Number(value)),
        "archive-investigate": jobId => {
          dialog.close();
          return ask("调查作业 " + jobId, null);
        },
        "job-details": toggleJobDetails,
        "retry-job-history": loadJobHistory,
        investigate: investigateJob,
        reinvestigate: value => investigateJob(value, true),
        "investigation-follow-up": async value => {
          const [runId, action] = value.split("/");
          const result = await request("/runs/" + encodeURIComponent(runId) + "/follow-up", {
            method: "POST", body: { action },
          });
          notify(result.text);
          await refresh();
        },
        "new-session": async () => go("assistant/" + (await createSession()).id),
        "resume-run": subscribe,
        category: value => {
          filters.category = filters.category === value ? "" : value;
          filters.page = 1;
          render();
        },
        panel: value => {
          panel = value;
          Investigation.showEvidence(route().session, cache.jobs, panel, assistantMode());
        },
        "clear-filters": () => { Object.assign(filters, { category: "", partition: "", search: "", page: 1 }); render(); },
        reconcile: async () => {
          await request("/approvals/" + encodeURIComponent(id) + "/reconcile", { method: "POST", body: {} });
          await review(id);
        },
        "cancel-proposal": async jobId => {
          const ticket = await request("/approvals/cancel", { method: "POST", body: { jobId } });
          if (meta.simulatedApprovals) {
            await go("approvals");
          }
          await review(ticket.id);
        },
      };
      if (actions[action]) {
        target.disabled = true;
        Promise.resolve().then(() => actions[action](id)).catch(error => notify(error.message)).finally(() => {
          target.disabled = false;
        });
      }
    });
    document.addEventListener("submit", async event => {
      event.preventDefault();
      const form = event.target;
      const values = new FormData(form);
      const submit = form.querySelector("[type=submit], button:not([type])");
      if (submit) {
        submit.disabled = true;
      }
      try {
        if (form.id === "login-form") {
          await connect(values.get("token"));
        } else if (form.id === "chat-form") {
          await ask(values.get("question"));
        } else if (form.id === "archive-search") {
          await showJobArchive(values.get("query").trim());
        } else if (form.id === "skill-import") {
          const documentFile = values.get("document");
          const workflowFile = values.get("workflow");
          if (documentFile.size > 12288 || workflowFile.size > 8192) {
            throw new Error("SKILL.md 最大 12 KiB，workflow.json 最大 8 KiB。");
          }
          let workflow;
          try {
            workflow = JSON.parse(await workflowFile.text());
          } catch {
            throw new Error("workflow.json 须为有效的 UTF-8 JSON 文件。");
          }
          await request("/skills", { method: "POST", body: { document: await documentFile.text(), workflow } });
          dialog.close();
          await refresh();
          notify("技能已导入，可以查看步骤后启用。");
        } else if (form.id === "service-draft") {
          const body = {
            name: values.get("name"), cpus: Number(values.get("cpus")),
            mem: Number(values.get("mem")), minutes: Number(values.get("minutes")),
          };
          if (form.dataset.origin) {
            body.origin = form.dataset.origin;
          }
          const ticket = await request("/approvals", { method: "POST", body });
          if (meta.simulatedApprovals) {
            await go("approvals");
          }
          await review(ticket.id);
        }
      } catch (error) {
        notify(error.message);
      } finally {
        if (submit) {
          submit.disabled = false;
        }
      }
    });
    window.addEventListener("hashchange", () => {
      if (new URLSearchParams(location.hash.slice(1)).has("token")) {
        location.reload();
        return;
      }
      if (dialog.open) {
        dialog.close();
      }
      if (meta) {
        refresh().catch(error => notify(error.message));
      }
    });
    const refreshVisibleInspection = () => pollInspection().catch(error => notify(error.message));
    window.setInterval(refreshVisibleInspection, 30000);
    document.addEventListener("visibilitychange", refreshVisibleInspection);
    connect(secret);
  }

  return { start };
})();
