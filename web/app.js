"use strict";

(() => {
  if (location.protocol !== "file:") {
    ServiceApp.start();
    return;
  }
  const { esc, icon, badge, stateBadge, button, options } = Views;
  const { owner, snapshot, jobs, nodes, findings, inspection, report } = HpcDemo;
  const key = "hpc-duty-demo-v1";
  const app = document.getElementById("app");
  const dialog = document.getElementById("dialog");
  const dialogBody = document.getElementById("dialog-body");
  const filters = { search: "", partition: "", category: "" };
  let data = readData();
  let panel = "graph";
  let expandedJob;
  let noticeTimer;

  function readData() {
    try {
      const saved = JSON.parse(localStorage.getItem(key) || "null");
      if (saved && Array.isArray(saved.sessions) && Array.isArray(saved.tickets)) return saved;
    } catch { /* Browser policy or an obsolete local demo record. */ }
    return { sessions: [], tickets: [] };
  }
  function save() {
    try { localStorage.setItem(key, JSON.stringify(data)); }
    catch { notify("当前浏览器仅在本页保留演示记录。"); }
  }
  function notify(message) {
    const el = document.getElementById("notice");
    el.textContent = message;
    el.classList.add("show");
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => el.classList.remove("show"), 2800);
  }
  function uuid() { return crypto.randomUUID().replace(/-/g, "").slice(0, 12).toUpperCase(); }
  function now() {
    return new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "medium" }).format(new Date());
  }
  function allJobs() {
    const extra = data.tickets.filter(t => t.status === "approved").map(t => ({
      id: t.receipt, name: t.name, partition: t.partition, cpus: t.cpus, mem: t.mem, gpu: 0,
      state: "PENDING", elapsed: "00:00:00", updated: t.decidedAt.slice(-8, -3), simulated: true, decidedAt: t.decidedAt,
    })).sort((a,b) => b.decidedAt.localeCompare(a.decidedAt));
    return [...extra, ...jobs];
  }
  function route() {
    const [raw, id] = location.hash.slice(1).split("/");
    const page = ["jobs", "nodes", "alerts", "reports", "approvals", "assistant"].includes(raw) ? raw : "jobs";
    const session = page === "assistant" ? (id ? data.sessions.find(s => s.id === id) : data.sessions[0]) : null;
    return { page, session };
  }
  function go(path) {
    if (location.hash.slice(1) === path) render();
    else location.hash = path;
  }
  function renderJobs() {
    const results = document.getElementById("job-results");
    if (results) {
      const details = expandedJob ? { id: expandedJob,
        history: Investigation.jobHistory(data.sessions, expandedJob) } : null;
      results.innerHTML = Views.jobResults(allJobs(), filters, false, details);
    }
  }
  function render() {
    const { page, session } = route();
    const all = allJobs();
    const jobCheck = { ...inspection.checks.jobs, counts: HpcDemo.jobCounts(all) };
    const latest = { ...inspection, checks: { ...inspection.checks, jobs: jobCheck } };
    const pages = {
      jobs: () => Views.jobsPage(all, filters), nodes: Views.nodesPage,
      alerts: () => Views.alertsPage(inspection.items, latest, false),
      reports: () => Views.reportsPage([report], null, false),
      approvals: () => Views.approvalsPage(data.tickets), assistant: () => Investigation.page(session, all, panel),
    };
    app.innerHTML = Views.shell(page, pages[page](), data.sessions, session?.id, data.tickets.filter(t => t.status === "pending").length);
    if (page === "jobs") renderJobs();
    if (page === "assistant") {
      const stream = document.getElementById("chat-body");
      stream.scrollTop = stream.scrollHeight;
    }
    document.title = (document.querySelector("h1")?.textContent || "我的作业") + " · HPC 集群值班台";
  }
  function makeSession() {
    const session = { id: "S-" + uuid(), title: "新建调查", messages: [] };
    data.sessions.unshift(session);
    return session;
  }
  function investigateJob(jobId, rerun = false) {
    const previous = Investigation.jobHistory(data.sessions, jobId);
    if (previous?.canContinue && !rerun) {
      go("assistant/" + previous.session.id);
    } else {
      ask("请调查作业 " + jobId, previous?.session || null);
    }
  }
  function ask(question, selected = route().session) {
    const input = question.trim().slice(0, 900);
    if (!input) return;
    const session = selected || makeSession();
    const firstTurn = session.messages.length === 0;
    const result = Investigation.respond(input, session, allJobs());
    session.updatedAt = now();
    if (result.kind === "result") {
      result.investigatedAt = session.updatedAt;
    }
    session.messages.push({ kind: "user", text: input }, result);
    if (firstTurn) session.title = result.kind === "result" ? "作业 #" + result.jobId + " 调查" : input.slice(0, 26);
    data.sessions = [session, ...data.sessions.filter(s => s.id !== session.id)];
    save();
    panel = "graph";
    go("assistant/" + session.id);
  }
  function showDialog(title, body) {
    dialogBody.innerHTML = `<header class="dialog-head"><h2 id="dialog-title">${esc(title)}</h2><button type="button" data-act="close" class="icon-btn" aria-label="关闭">${icon("close")}</button></header>${body}`;
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
  }
  function nodeDetails(name) {
    const n = nodes.find(node => node.name === name);
    if (!n) return;
    showDialog("节点 " + n.name, `<div class="dialog-content">${stateBadge(n.state)}<p>${esc(n.partition)} · ${snapshot}</p>
      <h3>调度器记录</h3><pre>${esc(`NodeName=${n.name}\nState=${n.state}\nReason=${n.reason || "None"}`)}</pre>
      ${n.maintenance ? `<h3>维护记录</h3><pre>${esc(`${n.maintenance} | ${n.name} | 2026-12-01 ${n.window} | 已计划`)}</pre>` : ""}
      ${n.state === "DOWN" ? '<p>当前快照仅确认无响应。判定根因还需要节点系统日志和维护记录。</p>' : ""}</div>`);
  }
  function idleProposal() {
    const j = jobs.find(job => job.id === HpcDemo.idleCheck.jobId);
    showDialog("测试作业处置建议", `<div class="dialog-content">${badge("待管理员核实","amber")}<p>登记的测试作业 #${j.id} · ${esc(j.name)} · ${esc(j.partition)} · 所有人 ${owner}</p>
      <h3>巡检依据</h3><p>${esc(findings(j).explanation)}</p><h3>建议动作</h3><p>管理员核实应用进度、作业归属和当前状态后，可审批针对本作业的取消请求。当前普通用户可查看依据。</p>
      <div class="dialog-actions">${button("查看采样记录", "evidence", j.id + "/1", "soft", "log")}${button("关闭", "close")}</div></div>`);
  }
  function evidenceDetails(ref) {
    const [jobId, index] = ref.split("/");
    const job = allJobs().find(j => j.id === jobId);
    const e = job && findings(job).evidence[Number(index)];
    if (!e) return;
    showDialog("证据 · " + Views.evidenceLabel(e), `<div class="dialog-content"><div class="meta-pair"><b>作业 #${esc(jobId)}</b>${badge("演示数据","blue")}</div>
      <p>${esc(e.source)} · ${esc(job.simulated ? job.decidedAt : e.time)}</p><pre>${esc(e.raw)}</pre></div>`);
  }
  function openDraft(id) {
    const origin = id ? jobs.find(j => j.id === id && j.program) : null;
    if (id && !origin) return;
    const original = origin ? `<section class="draft-source"><h3>原申请</h3><strong>#${esc(origin.id)}</strong>
      <div>${esc(origin.name)} · ${esc(origin.partition)}</div><div>${esc(origin.cpus)} 核 · ${esc(origin.mem)} GB</div></section>` : "";
    showDialog(origin ? "重提作业草案" : "新建作业草案", `<form id="draft-form" class="dialog-content" data-origin="${esc(id)}">
      <div class="${origin ? "draft-comparison" : ""}">${original}<section>
      ${origin ? "<h3>本次申请</h3>" : ""}
      <label>作业名称<input name="name" required maxlength="40" pattern="[A-Za-z](?:[A-Za-z0-9_]|-){0,39}" value="${esc(origin ? origin.name + "-retry" : "mesh-test")}" title="以字母开头，可包含字母、数字、下划线和短横线"></label>
      <div class="form-grid"><label>目标分区<select name="partition">${options([["BICP_Test","BICP_Test"]], "BICP_Test")}</select></label>
      <label>CPU 核数<input name="cpus" type="number" min="1" max="32" required value="${origin?.cpus || 2}"></label>
      <label>节点内存（GB）<input name="mem" type="number" min="1" max="128" required value="${origin ? 48 : 8}"></label>
      <label>时限（分钟）<input name="minutes" type="number" min="1" max="120" required value="${origin?.limit || 10}"></label></div></section></div>
      <label>演示程序<code class="command">srun ./mesh-solve case.yaml</code></label>
      <div class="dialog-actions">${button("返回", "close")}<button class="btn primary" type="submit">生成待审批单</button></div></form>`);
  }
  function makeTicket(form) {
    const fields = new FormData(form);
    const name = String(fields.get("name") || "").trim();
    const partition = fields.get("partition");
    const cpus = Number(fields.get("cpus")), mem = Number(fields.get("mem")), minutes = Number(fields.get("minutes"));
    const inRange = (n, max) => Number.isInteger(n) && n >= 1 && n <= max;
    if (!/^[A-Za-z][A-Za-z0-9_-]{0,39}$/.test(name) || partition !== "BICP_Test" || !inRange(cpus, 32) || !inRange(mem, 128) || !inRange(minutes, 120)) {
      notify("请核对作业名和资源参数。"); return;
    }
    const hh = String(Math.floor(minutes / 60)).padStart(2, "0"), mm = String(minutes % 60).padStart(2, "0");
    const script = ["#!/bin/bash", `#SBATCH --job-name=${name}`, `#SBATCH --partition=${partition}`, `#SBATCH --cpus-per-task=${cpus}`,
      `#SBATCH --mem=${mem}G`, `#SBATCH --time=${hh}:${mm}:00`, "#SBATCH --output=slurm-%j.out", "", "srun ./mesh-solve case.yaml"].join("\n");
    const ticket = { id: "A-" + uuid(), name, owner, partition, cpus, mem, minutes, script, command: "sbatch --parsable",
      origin: form.dataset.origin, status: "pending", createdAt: now() };
    data.tickets.unshift(ticket);
    save();
    render();
    review(ticket.id);
  }
  function review(id) {
    const t = data.tickets.find(item => item.id === id);
    if (!t) return;
    const pending = t.status === "pending";
    const label = pending ? badge("待审批","amber") : t.status === "approved" ? badge("已模拟提交","green") : badge("已拒绝");
    const status = pending ? "确认后将在本机生成模拟回执。" : (t.receipt ? "模拟回执 " + t.receipt : "申请已拒绝。") + "　" + t.decidedAt;
    showDialog("审阅提交申请", `<div class="dialog-content"><div class="meta-pair"><b class="tabular">${esc(t.id)}</b>${label}</div>
      <p>申请人 ${esc(t.owner)} · 目标分区 ${esc(t.partition)}${t.origin ? " · 原作业 #" + esc(t.origin) : ""}</p><h3>提交命令</h3><pre>${esc(t.command)}</pre>
      <h3>完整脚本（通过标准输入提交）</h3><pre>${esc(t.script)}</pre><p class="approval-note">${icon("shield",16)}${esc(status)}</p>
      <div class="dialog-actions">${pending ? button("拒绝此单", "reject", t.id) + button("批准模拟提交", "approve", t.id, "primary", "check") : button("关闭", "close")}</div></div>`);
  }
  function decide(id, approve) {
    const ticket = data.tickets.find(t => t.id === id);
    if (!ticket || ticket.status !== "pending") return;
    ticket.status = approve ? "approved" : "rejected";
    ticket.decidedAt = now();
    if (approve) ticket.receipt = "SIM-" + ticket.id.slice(2);
    save();
    dialog.close();
    go("approvals");
    notify(approve ? "已生成模拟回执 " + ticket.receipt : "已拒绝此单");
  }
  const actions = {
    close: () => dialog.close(),
    category: id => {
      filters.category = filters.category === id ? "" : id;
      filters.page = 1;
      render();
    },
    "clear-filters": () => { Object.assign(filters, { search: "", partition: "", category: "", page: 1 }); render(); },
    "jobs-page": value => {
      filters.page = Number(value);
      expandedJob = null;
      renderJobs();
    },
    "job-details": id => {
      expandedJob = expandedJob === id ? null : id;
      renderJobs();
      document.getElementById("job-name-" + id)?.focus({ preventScroll: true });
    },
    investigate: investigateJob, reinvestigate: id => investigateJob(id, true), ask,
    "new-session": () => { const s = data.sessions.find(s => !s.messages.length) || makeSession(); save(); panel = "graph"; go("assistant/" + s.id); },
    panel: value => {
      panel = value;
      Investigation.showEvidence(route().session, allJobs(), panel);
    },
    draft: openDraft, review, node: nodeDetails, evidence: evidenceDetails, "idle-proposal": idleProposal,
    approve: id => decide(id,true), reject: id => decide(id,false),
  };
  document.addEventListener("click", event => {
    if (event.target.closest(".skip")) { event.preventDefault(); document.getElementById("main").focus(); return; }
    const node = event.target.closest("[data-act]");
    if (node) actions[node.dataset.act]?.(node.dataset.id);
  });
  document.addEventListener("input", event => {
    if (event.target.id === "job-search") {
      filters.search = event.target.value;
      filters.page = 1;
      renderJobs();
    }
  });
  document.addEventListener("change", event => {
    if (["category", "partition"].includes(event.target.id)) {
      filters[event.target.id] = event.target.value;
      filters.page = 1;
      render();
    }
  });
  document.addEventListener("submit", event => {
    if (event.target.id === "chat-form") { event.preventDefault(); ask(event.target.elements.question.value); }
    if (event.target.id === "draft-form") { event.preventDefault(); makeTicket(event.target); }
  });
  window.addEventListener("hashchange", () => { if (dialog.open) dialog.close(); render(); });
  window.addEventListener("storage", event => {
    if (event.key !== key) return;
    data = readData();
    if (dialog.open) dialog.close();
    render();
  });
  render();
})();
