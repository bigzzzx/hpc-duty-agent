"use strict";

const Views = (() => {
  const { states, partitions, snapshot, owner, categories } = HpcDemo;
  const marks = {
    jobs: '<rect x="3" y="5" width="18" height="15" rx="3"/><path d="M3 10h18M8 14h3m3 0h2"/>',
    nodes: '<rect x="3" y="3" width="8" height="7" rx="2"/><rect x="13" y="3" width="8" height="7" rx="2"/><rect x="8" y="15" width="8" height="6" rx="2"/><path d="M7 10v2h10v-2m-5 2v3"/>',
    report: '<path d="M6 3h8l4 4v14H6zM14 3v5h4M9 12h6m-6 4h6"/>',
    shield: '<path d="m12 2 8 3v6c0 5-4 8-8 11-4-3-8-6-8-11V5z"/><path d="m8.5 11.5 2.5 2.5 4.5-5"/>',
    chat: '<path d="M20 14a3 3 0 0 1-3 3H9l-5 4V6a3 3 0 0 1 3-3h10a3 3 0 0 1 3 3z"/><path d="M8 8h8m-8 4h5"/>',
    activity: '<path d="M2 12h4l3-7 5 14 3-8h5"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    alert: '<path d="m10 4-8 14a2 2 0 0 0 2 3h16a2 2 0 0 0 2-3L14 4a2.3 2.3 0 0 0-4 0z"/><path d="M12 9v5m0 3h.01"/>',
    check: '<circle cx="12" cy="12" r="9"/><path d="m7.5 12 3 3 6-6"/>',
    search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
    plus: '<path d="M12 5v14M5 12h14"/>', close: '<path d="m6 6 12 12M18 6 6 18"/>',
    layers: '<rect x="3" y="3" width="18" height="4" rx="1"/><rect x="3" y="10" width="18" height="4" rx="1"/><rect x="3" y="17" width="18" height="4" rx="1"/><rect x="7" y="4" width="3" height="2" rx=".5" fill="currentColor" opacity=".4"/><rect x="7" y="11" width="3" height="2" rx=".5" fill="currentColor" opacity=".4"/><rect x="7" y="18" width="3" height="2" rx=".5" fill="currentColor" opacity=".4"/>',
    terminal: '<rect x="2" y="4" width="20" height="16" rx="3"/><path d="m6 9 3 3-3 3m6 0h4"/>',
    spark: '<path d="m12 3 2.2 6.8L21 12l-6.8 2.2L12 21l-2.2-6.8L3 12l6.8-2.2zM19 2v4m-2-2h4"/>',
    list: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
    network: '<rect x="9" y="2" width="6" height="5" rx="1"/><rect x="2" y="16" width="6" height="5" rx="1"/><rect x="16" y="16" width="6" height="5" rx="1"/><path d="M12 7v4M5 16v-5h14v5"/>',
    log: '<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 7h8m-8 5h8m-8 5h5"/>',
    box: '<path d="m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5m-9 5v10"/>',
    send: '<path d="m21 3-6 18-4-8-8-4zM11 13 21 3"/>',
    filter: '<path d="M3 6h18m-4 6H7m3 6h4"/>',
    flasks: '<path d="M9 3h6m-5 0v6l-6 10a1.5 1.5 0 0 0 1.5 2h13a1.5 1.5 0 0 0 1.5-2L14 9V3M7 15h10"/>',
    cpu: '<rect x="5" y="5" width="14" height="14" rx="3"/><rect x="9" y="9" width="6" height="6" rx="1"/><path d="M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3"/>',
  };
  function icon(name, size = 18) {
    return `<svg class="icon" aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">${marks[name] || marks.box}</svg>`;
  }
  function esc(value = "") {
    return String(value).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  }
  function evidenceLabel(item) {
    if (item.label === "作业日志") {
      const file = item.logFile || (item.source || "").split(" · ", 1)[0];
      if (file.endsWith(".out")) {
        return "输出日志";
      }
      if (file.endsWith(".err")) {
        return "错误日志";
      }
    }
    return item.label;
  }
  function logo() {
    return '<svg width="34" height="36" viewBox="0 0 34 36" aria-hidden="true"><path fill="#2244bf" d="m17 1 15 8-15 8L2 9z"/><path fill="#4e72ed" d="m2 12 15 8 15-8v6l-15 8-15-8z"/><path fill="#24a4a0" d="m2 21 15 8 15-8v6l-15 8-15-8z"/></svg>';
  }
  function badge(label, tone = "neutral") {
    return `<span class="badge ${tone}"><i></i>${esc(label)}</span>`;
  }
  function stateBadge(state) { return badge(...(states[state] || [state, "neutral"])); }
  function button(label, action, id = "", kind = "secondary", symbol = "") {
    return `<button type="button" class="btn ${kind}" data-act="${action}" data-id="${esc(id)}">${symbol ? icon(symbol, 16) : ""}${esc(label)}</button>`;
  }
  const sections = {
    jobs: ["我的作业", "jobs"], nodes: ["分区与节点", "nodes"], alerts: ["巡检提醒", "alert"],
    reports: ["巡检日报", "report"], approvals: ["操作审批", "shield"], skills: ["技能", "list"],
  };
  function shell(page, content, sessions, selectedId, pending, environment) {
    const assistant = page === "assistant";
    const assistantWorkspace = assistant || page === "skills";
    const user = environment ? environment.user : owner;
    const modeLabel = environment ? environment.label : "演示环境";
    const modeFlag = modeLabel
      ? `<span class="demo-flag">${icon(environment ? "layers" : "flasks", 15)}${esc(modeLabel)}</span>` : "";
    const timeLabel = environment ? environment.timeLabel : "演示快照";
    const time = environment ? environment.time : snapshot;
    const navItem = (key, [label, symbol]) => {
      const name = key === "jobs" && environment ? "集群作业" : label;
      const count = { approvals: pending, alerts: environment ? environment.activeAlerts : HpcDemo.inspection.items.length }[key];
      return `<a href="#${key}" class="side-link ${page === key ? "selected" : ""}" ${page === key ? 'aria-current="page"' : ""}>${icon(symbol)}<span>${name}</span>${count ? `<b class="counter">${esc(count)}</b>` : ""}</a>`;
    };
    const dutyPages = environment?.readOnly ? ["alerts", "reports"] : ["alerts", "reports", "approvals"];
    const navigation = assistantWorkspace
      ? `<div class="left-new">${button("新建对话", "new-session", "", "secondary", "plus")}</div>
        ${environment ? `<div class="side-items">${navItem("skills", sections.skills)}</div>` : ""}
        <div class="side-label">我的调查</div><div class="side-items">${sessions.length ? sessions.map(s => `<a class="side-link ${assistant && selectedId === s.id ? "selected" : ""}" href="#assistant/${esc(s.id)}">${icon("chat")}<span class="session-label"><span>${esc(s.title)}</span>${s.updatedAt ? `<small>${esc(localTime(s.updatedAt))}</small>` : ""}</span></a>`).join("") : '<p class="muted side-empty">暂无调查记录</p>'}</div>`
      : `<div class="side-label">集群资源</div><div class="side-items">${["jobs","nodes"].map(k => navItem(k, sections[k])).join("")}</div><div class="side-label">值班工作</div><div class="side-items">${dutyPages.map(k => navItem(k, sections[k])).join("")}</div>`;
    return `<header class="top"><a class="brand" href="#jobs">${logo()}<span>HPC 集群值班台</span></a><nav class="global-nav" aria-label="工作台"><a class="${assistantWorkspace ? "" : "current"}" href="#jobs">集群观测</a><a class="${assistantWorkspace ? "current" : ""}" href="#assistant">智能运维助手</a></nav><div class="top-end">${modeFlag}<span class="user"><b>${esc(user.charAt(0).toUpperCase())}</b>${esc(user)}</span>${environment ? button("退出", "disconnect", "", "text") : ""}</div></header>
      <div class="layout"><aside class="sidebar"><div class="cluster-tile"><span class="cluster-icon">${icon("layers",21)}</span><div><strong>${environment ? "集群工作区" : "BICP 集群"}</strong><small>Slurm 工作区</small></div></div>${navigation}<div class="side-foot">${icon("clock",15)}<div>${esc(timeLabel)}<small class="tabular">${esc(time)}</small></div></div></aside>
      <main id="main" tabindex="-1" class="${assistant ? "assistant-main" : "workspace"}">${content}</main></div>`;
  }
  function heading(title, description, action = "") {
    return `<div class="heading"><div><h1>${esc(title)}</h1><p>${esc(description)}</p></div>${action}</div>`;
  }
  function empty(title, detail = "") { return `<div class="empty"><strong>${esc(title)}</strong><p>${esc(detail)}</p></div>`; }
  function options(entries, selected) { return entries.map(([value, label]) => `<option value="${esc(value)}" ${value === selected ? "selected" : ""}>${esc(label)}</option>`).join(""); }
  const pageSize = 10;
  function pageItems(items, page) {
    const current = Math.min(page || 1, Math.max(1, Math.ceil(items.length / pageSize)));
    return { current, items: items.slice((current - 1) * pageSize, current * pageSize) };
  }
  function pagination(page, total, action, unit = "条") {
    if (!total) {
      return "";
    }
    const pages = Math.ceil(total / pageSize);
    return `<nav class="pagination" aria-label="分页">
      <span class="muted">共 ${total} ${unit} · 第 ${page} / ${pages} 页</span>
      ${pages > 1 ? `<button type="button" class="btn secondary" data-act="${action}" data-id="${page - 1}" ${page === 1 ? "disabled" : ""}>上一页</button>
      <button type="button" class="btn secondary" data-act="${action}" data-id="${page + 1}" ${page === pages ? "disabled" : ""}>下一页</button>` : ""}</nav>`;
  }
  function inspectionTime(timestamp) {
    return (timestamp || "").slice(0, 19).replace("T", " ");
  }
  function localTime(timestamp) {
    const date = new Date(timestamp);
    return Number.isNaN(date.valueOf()) ? inspectionTime(timestamp)
      : new Intl.DateTimeFormat("sv-SE", { dateStyle: "short", timeStyle: "medium" }).format(date);
  }
  function inspectionStatus(snapshot) {
    const status = snapshot?.status || "waiting";
    const messages = { waiting: "正在等待首次采集", partial: "部分数据暂不可用", stale: "采集失败，数据已过期" };
    const parts = [messages[status]];
    if (snapshot?.sampledAt) {
      parts.push("最后采集 " + inspectionTime(snapshot.sampledAt));
    } else if (status === "stale") {
      parts[0] = "采集失败，暂无可用快照";
    }
    if (snapshot?.error) {
      parts.push(snapshot.error);
    }
    const warning = ["partial", "stale"].includes(status) ? " inspection-warning" : "";
    return `<p class="inspection-status${warning}" role="status">${esc(parts.filter(Boolean).join(" · "))}</p>`;
  }
  function card(category, all, active) {
    const count = all.filter(j => category.states.includes(j.state)).length;
    return `<button type="button" class="metric ${category.color} ${active ? "filtered" : ""}" data-act="category" data-id="${category.key}" aria-pressed="${active}">
      <span class="metric-icon">${icon(category.icon, 17)}</span><span>${category.label}</span><strong>${count}</strong></button>`;
  }
  function attentionPanel(attention) {
    if (!attention) {
      return "";
    }
    const list = attention.items.map(item => {
      const evidence = item.evidence?.[0];
      const action = evidence ? button("查看证据", "evidence", evidence.id, "text", "log")
        : item.node ? button("查看节点", "node", item.node, "text", "cpu") : "";
      return `<article class="attention-item ${item.kind === "node" ? "blue" : "amber"}">
        <span class="duty-icon">${icon(item.kind === "node" ? "nodes" : "alert", 18)}</span>
        <div class="grow"><h3>${esc(findingTitle(item))}</h3><p>${esc(item.text)}</p></div>${action}</article>`;
    });
    const message = { waiting: "正在等待首次巡检", partial: "巡检覆盖不完整，部分记录待更新",
      stale: "巡检数据待更新" }[attention.status];
    return `<section class="panel attention"><div class="panel-title"><div class="panel-heading"><h2>本班待关注</h2>
      ${message ? `<small class="inspection-warning">${message}</small>` : ""}</div>
      <a class="btn text" href="#alerts">全部巡检提醒</a></div>
      ${list.length ? `<div class="attention-grid">${list.join("")}</div>`
        : attention.status === "ready" ? '<p class="attention-empty muted">当前没有待关注的提醒。</p>' : ""}</section>`;
  }
  function jobsPage(all, filters, availablePartitions = partitions, service = false, snapshot, readOnly = false, draftLabel = "新建作业") {
    const title = service ? "集群作业" : "我的作业";
    const description = service
      ? "查看服务账号可见的当前队列和最近 24 小时的作业记账。"
      : "查看个人作业的调度状态、资源申请和运行记录。";
    const searchLabel = service ? "搜索作业名、JobID 或所有者" : "搜索作业名或 JobID";
    return heading(title, description, readOnly ? "" : button(draftLabel, "draft", "", "primary", "plus"))
      + (service ? inspectionStatus(snapshot) : "")
      + `<section class="metrics" aria-label="按状态筛选">${categories.map(c => card(c, all, filters.category === c.key)).join("")}</section>
        ${attentionPanel(service ? snapshot?.attention : HpcDemo.inspection.attention)}
        <section class="panel"><div class="panel-title"><h2>作业列表</h2>
        ${service ? `<div class="heading-actions">${button("历史作业", "job-archive")}${button("刷新", "refresh")}</div>`
          : '<span class="subtle">' + icon("clock",15) + ' 状态变更时间排序</span>'}</div>
        <div class="filters"><label class="search">${icon("search",17)}<input id="job-search" aria-label="${searchLabel}" placeholder="${searchLabel}" value="${esc(filters.search)}" autocomplete="off"></label>
        <select id="partition" aria-label="分区">${options([["", "全部分区"], ...availablePartitions.map(p => [p,p])], filters.partition)}</select>
        <select id="category" aria-label="作业状态">${options([["","全部状态"], ...categories.map(c => [c.key,c.label])], filters.category)}</select></div><div id="job-results"></div></section>`;
  }
  function jobDetails(job, details) {
    const history = details.history;
    const time = history?.investigatedAt || history?.session.updatedAt;
    const historyLabel = details.loading ? "正在读取调查记录" : details.error ? "读取失败"
      : time ? localTime(time) : history ? "有调查记录，时间未归档" : "暂无调查记录";
    const fields = [
      ["节点", job.node || (job.state === "PENDING" ? "尚未分配" : "—")],
      ["申请资源", `${job.cpus ?? "—"} 核 · ${job.mem ?? "—"} GB${job.gpu ? " · " + job.gpu + " GPU" : ""}`],
      [history?.investigatedAt || !time ? "最近调查" : "调查会话更新", historyLabel],
    ];
    const actions = history
      ? `<a class="btn soft" href="#assistant/${esc(history.session.id)}">${history.canContinue ? "继续调查" : "查看调查会话"}</a>${button("重新取证", "reinvestigate", job.id, "secondary")}`
      : details.error ? button("重新读取", "retry-job-history", job.id, "secondary")
      : details.loading ? "" : button("开始调查", "investigate", job.id, "soft", "network");
    return `<dl class="job-detail-fields">${fields.map(([name, value]) => `<div><dt>${name}</dt><dd>${esc(value)}</dd></div>`).join("")}</dl>
      <div class="finding-actions">${actions}</div>`;
  }
  function jobResults(all, filters, service = false, details) {
    const bucket = categories.find(c => c.key === filters.category);
    const query = filters.search.trim().toLowerCase().replace(/^#/, "");
    const visible = all.filter(j =>
      (!filters.partition || j.partition === filters.partition)
      && (!bucket || bucket.states.includes(j.state))
      && [j.name, j.id, j.owner || ""].some(value => value.toLowerCase().includes(query))
    );
    const coverage = all.find(j => j.coverage)?.coverage;
    const scope = coverage ? `<p class="table-foot">${esc(coverage)}</p>` : "";
    if (!visible.length) {
      return scope + empty("没有匹配的作业", "可更换分区、状态，或修改搜索词。")
        + '<div class="empty-action">' + button("清除筛选", "clear-filters") + "</div>";
    }
    const page = pageItems(visible, filters.page);
    const rows = page.items.map(j => {
      const expanded = details?.id === j.id;
      const detailId = "job-details-" + esc(j.id);
      return `<tr>
      <td><button type="button" class="job-name" id="job-name-${esc(j.id)}" data-act="job-details" data-id="${esc(j.id)}" aria-expanded="${expanded}" ${expanded ? `aria-controls="${detailId}"` : ""}><span class="job-caret" aria-hidden="true"></span>${esc(j.name)}</button><small class="tabular">#${esc(j.id)}</small></td>
      ${service ? `<td>${esc(j.owner || "—")}</td>` : ""}
      <td><span class="partition">${esc(j.partition)}</span></td>
      <td>${stateBadge(j.state)}<small>${esc(j.reason || j.node || (j.simulated ? "模拟提交" : ""))}</small></td>
      <td><span class="number">${esc(j.cpus ?? "—")} CPU · ${esc(j.mem ?? "—")} GB</span>${j.gpu ? `<small>${esc(j.gpu)} GPU</small>` : ""}</td>
      <td class="tabular">${esc(j.updated)}</td>
      <td>${button("调查", "investigate", j.id, "text", "network")}</td>
    </tr>${expanded ? `<tr class="job-detail-row"><td colspan="${service ? 7 : 6}"><div class="job-detail-body" id="${detailId}">${jobDetails(j, details)}</div></td></tr>` : ""}`;
    }).join("");
    return scope + `<div class="table-scroll"><table><thead><tr><th>作业 / JobID</th>${service ? "<th>所有者</th>" : ""}<th>分区</th><th>状态</th><th>申请资源</th><th>状态变更</th><th>操作</th></tr></thead>
      <tbody>${rows}</tbody></table></div>${pagination(page.current, visible.length, "jobs-page")}`;
  }
  function jobArchive(query) {
    return `<form id="archive-search" class="archive-search" role="search"><div class="search">
      ${icon("search", 17)}<input name="query" type="search" aria-label="搜索历史作业"
        placeholder="作业名、JobID 或所有者" maxlength="100" value="${esc(query)}" autofocus></div>
      <button type="submit" class="btn primary">搜索</button></form>
      <div id="archive-results" aria-live="polite"></div>`;
  }
  function archiveMessage(title, detail, symbol, query = "") {
    const jobId = query.replace(/^#/, "");
    const lookup = /^[1-9]\d{0,11}(?:[_+]\d{1,10})?$/.test(jobId)
      ? button("按 JobID 调查", "archive-investigate", jobId, "text", "network") : "";
    return `<div class="archive-message"><span class="archive-icon">${icon(symbol, 20)}</span>
      <div><strong>${esc(title)}</strong>${detail ? `<p>${esc(detail)}</p>` : ""}${lookup}</div></div>`;
  }
  function jobArchiveResults(results, query) {
    const rows = results.items.map(job => `<tr><td>${esc(job.name)}<small>#${esc(job.id)}</small></td>
      <td>${esc(job.owner)}</td><td>${stateBadge(job.state)}</td><td class="tabular">${esc(inspectionTime(job.ended))}</td>
      <td>${button("按作业号调查", "archive-investigate", job.id, "text", "network")}</td></tr>`).join("");
    return rows
      ? `<div class="archive-table"><div class="table-scroll"><table><thead><tr><th>作业 / JobID</th><th>所有者</th><th>状态</th><th>结束时间</th><th>操作</th></tr></thead>
        <tbody>${rows}</tbody></table></div>${pagination(results.page, results.total, "archive-page", "条作业")}</div>`
      : archiveMessage("没有匹配的历史作业", "可尝试更换关键词，或按 JobID 调查 Slurm 记账。", "search", query);
  }
  function nodesPage(list = HpcDemo.nodes, availablePartitions = partitions, snapshot) {
    return heading("分区与节点", "查看可见分区、节点分配状态、调度器原因和维护记录。",
      snapshot ? button("刷新", "refresh") : "")
      + (snapshot ? inspectionStatus(snapshot) : "")
      + `<div class="partition-grid">${availablePartitions.map(p => {
        const members = list.filter(n => n.partition === p);
        return `<section class="panel"><div class="panel-title"><h2 class="partition-title">${icon("layers")}${esc(p)}</h2><span class="muted">${members.length} 个节点</span></div><div class="node-list">${members.map(n => `<button class="node-row" data-act="node" data-id="${esc(n.name)}"><span>${icon("cpu")} <b class="tabular">${esc(n.name)}</b></span>${stateBadge(n.state)}</button>`).join("")}</div></section>`;
      }).join("")}</div>`;
  }
  function findingTitle(item) {
    return item.kind === "node" ? "节点 · " + item.title : item.title;
  }
  function findingActions(item, evidenceLabel, allowProposal, service) {
    const evidence = (item.evidence || []).map(entry =>
      button(evidenceLabel, "evidence", entry.id, "text", "log")
    );
    if (item.jobId) {
      evidence.push(button("调查作业", "investigate", item.jobId, "text", "network"));
    }
    if (item.node) {
      evidence.push(button(service ? "查看当前节点" : "查看节点记录", "node", item.node, "text", "cpu"));
    }
    if (allowProposal && item.kind === "idle" && item.candidate && item.jobId) {
      if (service && item.automaticCancel) {
        evidence.push(`<a class="btn text" href="#approvals">${icon("shield", 16)}查看操作审批</a>`);
      } else {
        evidence.push(service ? button("申请取消审核", "cancel-proposal", item.jobId, "text", "shield")
          : button("查看处置建议", "idle-proposal", "", "text", "shield"));
      }
    }
    return `<div class="finding-actions">${evidence.join("")}</div>`;
  }
  const dutyScopes = [
    { key: "cluster", title: "集群状态", icon: "nodes", description: "分区与节点", fields: [
      ["partitions", "可见分区", "blue"], ["records", "节点记录", "neutral"],
      ["abnormal", "异常记录", "red"], ["maintenance", "计划维护", "amber"],
    ] },
    { key: "jobs", title: "作业状态", icon: "jobs", description: "队列、作业记账与低利用", fields: [
      ["running", "运行中", "green"], ["pending", "排队中", "amber"],
      ["failed", "异常结束作业", "red"], ["completed", "已完成", "blue"],
    ] },
  ];
  function dutyPanel(title, symbol, description, flag, body) {
    return `<section class="panel duty-panel" aria-label="${esc(title)}"><div class="duty-head">
      <span class="duty-icon">${icon(symbol, 20)}</span><div class="grow"><h2>${esc(title)}</h2>
      <p class="muted">${esc(description)}</p></div>${flag}</div>${body}</section>`;
  }
  function scopeItems(items, scope) {
    return items.filter(item => {
      const isNode = item.kind === "node" || Boolean(item.node && !item.jobId);
      return isNode === (scope.key === "cluster");
    });
  }
  function statusCounts(scope, counts) {
    if (!counts) {
      return "";
    }
    const cells = scope.fields.map(([key, label, tone]) => `<div class="${tone}">
      <dt>${label}</dt><dd class="tabular">${esc(counts[key] ?? "—")}</dd></div>`);
    return `<dl class="duty-counts">${cells.join("")}</dl>`;
  }
  function findingCard(item, service, archived = false, readOnly = false) {
    const time = item.firstSeen ? "发现于 " + inspectionTime(item.firstSeen) : "";
    const ended = item.endedAt ? " · 结束于 " + inspectionTime(item.endedAt) : "";
    return `<article class="finding-card"><div class="finding-head"><h3>${esc(findingTitle(item))}</h3>
      ${time ? `<small class="tabular">${esc(time + ended)}</small>` : ""}</div>
      <p>${esc(item.text)}</p>
      ${findingActions(item, archived ? "巡检时证据" : "发现时证据", !readOnly && !item.endedAt, service)}</article>`;
  }
  function findingJobName(item) {
    if (item.jobName) {
      return item.jobName;
    }
    try {
      return JSON.parse(item.evidence?.[0]?.raw || "{}").name;
    } catch {
      return "";
    }
  }
  function findingResults(items, filter, service, archived, readOnly, key, emptyLabel) {
    let groups = "";
    if (key === "alerts") {
      const active = items.filter(item => !item.endedAt);
      const ended = items.filter(item => item.endedAt);
      const showEnded = filter.group === "ended";
      const toggle = (value, label, count, selected) =>
        `<button type="button" data-act="alerts-job-group" data-id="${value}" aria-pressed="${selected}">
          ${label} <span class="tabular">${count}</span></button>`;
      groups = `<div class="finding-groups" role="group" aria-label="作业提醒状态">
        ${toggle("active", "待关注", active.length, !showEnded)}
        ${toggle("ended", "已结束", ended.length, showEnded)}</div>`;
      items = showEnded ? ended : active;
      if (showEnded) {
        emptyLabel = "最近没有已结束的作业提醒。";
      }
    }
    const query = (filter.search || "").trim().toLowerCase().replace(/^#/, "");
    const visible = query ? items.filter(item => [item.jobId, item.title, item.text, findingJobName(item)]
      .some(value => String(value || "").toLowerCase().includes(query))) : items;
    const page = pageItems(visible, filter.page);
    const cards = page.items.map(item => findingCard(item, service, archived, readOnly)).join("")
      || `<p class="duty-empty">${esc(query ? "当前列表没有匹配结果。" : emptyLabel)}</p>`;
    const unit = key === "alerts" ? "条提醒" : "条";
    return groups + `<div class="finding-list">${cards}</div>${pagination(page.current, visible.length, key + "-job-page", unit)}`;
  }
  function jobFindings(items, filter, archived, readOnly, key, emptyLabel) {
    return `<div class="filters duty-search"><label class="search">${icon("search", 17)}
      <input id="${key}-job-search" aria-label="搜索作业事项" placeholder="搜索 JobID、作业名或所有者"
        value="${esc(filter.search || "")}" autocomplete="off"></label></div>
      <div id="${key}-job-results">${findingResults(items, filter, true, archived, readOnly, key, emptyLabel)}</div>`;
  }
  function cpuSamplingNote(cpu) {
    if (!cpu) {
      return "";
    }
    const waiting = cpu.sampled - cpu.evaluated;
    const missing = cpu.running - cpu.sampled - cpu.outsideAccount;
    return [
      `CPU 巡检已判定 ${cpu.evaluated}/${cpu.running} 个运行中作业，已取得 ${cpu.sampled} 个作业的采样。`,
      waiting ? `${waiting} 个作业尚未形成有效采样区间。` : "",
      missing ? `${missing} 个本账号作业暂缺有效采样。` : "",
      cpu.outsideAccount ? `当前账号无法读取其他用户 ${cpu.outsideAccount} 个作业的实时 CPU 数据。` : "",
    ].join("");
  }
  function alertsPage(alerts, snapshot, service = true, readOnly = false, filter = {}) {
    const panels = dutyScopes.map(scope => {
      const items = scopeItems(alerts, scope);
      const active = items.filter(item => !item.endedAt);
      const ended = items.filter(item => item.endedAt);
      const check = snapshot?.checks?.[scope.key];
      const status = check?.status || snapshot?.status || "waiting";
      const isJobs = scope.key === "jobs";
      const records = isJobs && check?.counts ? `${check.counts.records} 条可见作业 · ` : "";
      const flag = status === "ready" || active.length
        ? badge(active.length + " 条待关注", active.length ? "amber" : "neutral") : "";
      const coverage = check?.counts?.queueOnly ? "历史记账暂不可用，当前统计仅覆盖队列。" : "";
      const idle = cpuSamplingNote(check?.counts?.cpuSampling)
        || (isJobs && !readOnly ? "低利用检查覆盖登记且有有效采样的测试作业。" : "");
      const sourceNote = coverage || idle ? `<p class="duty-note">${esc(coverage + idle)}</p>` : "";
      const collected = check?.sampledAt ? ` · ${inspectionTime(check.sampledAt)}` : "";
      const checkLabel = { stale: "采集失败，保留上次检查", waiting: "等待首次采集" }[status] || "检查时间";
      const checkTime = `<p class="duty-note ${status === "stale" || status === "partial" ? "inspection-warning" : ""}">
        ${records}${checkLabel}${esc(collected)}</p>`;
      const noActive = status === "ready" ? "当前没有待关注的提醒。" : "暂无可显示的待关注提醒。";
      const description = isJobs && readOnly && !check?.counts?.cpuSampling ? "队列与作业记账" : scope.description;
      const cards = isJobs && service
        ? jobFindings(items, filter, false, readOnly, "alerts", noActive)
        : `<div class="finding-list">${active.map(item => findingCard(item, service, false, readOnly)).join("")
          || `<p class="duty-empty">${noActive}</p>`}</div>
          ${ended.length ? `<details id="ended-${scope.key}" class="duty-history"><summary>已结束 · ${ended.length} 条</summary>
            ${ended.map(item => findingCard(item, service)).join("")}</details>` : ""}`;
      return dutyPanel(scope.title, scope.icon, description, flag,
        statusCounts(scope, check?.counts) + checkTime + sourceNote + cards);
    });
    return heading("巡检提醒", "查看最新检查和发现时的证据。", service ? button("刷新", "refresh") : "")
      + inspectionStatus(snapshot) + `<div class="duty-grid">${panels.join("")}</div>`;
  }
  function archivedChecks(report) {
    if (report.checks) {
      return report.checks;
    }
    // Earlier reports recorded these counts in the summary text.
    const summary = report.summary || "";
    const scope = /^本次采集 (\d+) 条可见节点分区记录和 (\d+) 条可见作业记录。其中 (\d+) 条运行中、(\d+) 条排队、(\d+) 条异常。/.exec(summary);
    if (!scope) {
      return {};
    }
    const [nodes, jobs, running, pending, failed] = scope.slice(1).map(Number);
    const nodeItems = (report.items || []).filter(item => item.kind === "node");
    const maintenance = nodeItems.filter(item => item.text?.includes("已匹配计划维护窗口")).length;
    const queueOnly = summary.includes("历史记账不可用");
    const idle = /检查 (\d+)\/(\d+) 个运行中的测试作业/.exec(summary);
    const unavailable = /其中 (\d+) 个作业的采样或调度数据读取失败/.exec(summary);
    return { cluster: { records: nodes, maintenance, abnormal: nodeItems.length - maintenance },
      jobs: { records: jobs, running, pending,
      failed: queueOnly ? null : failed, queueOnly, idleChecked: idle ? Number(idle[1]) : null,
      idleMonitored: idle ? Number(idle[2]) : null, idleUnavailable: unavailable ? Number(unavailable[1]) : 0 } };
  }
  function reportsPage(reports, date, service = true, readOnly = false, history = [], filter = {}) {
    const report = reports.find(item => item.date === date) || reports[0];
    const datePicker = service && history.length
      ? `<label class="report-picker">历史日报<select id="report-date">${options([["", "最新日报"], ...history.map(day => [day, day])], date || "")}</select></label>`
      : "";
    const actions = `<div class="heading-actions">${datePicker}${service ? button("刷新", "refresh") : ""}</div>`;
    const time = inspectionTime(report?.time);
    const archivedAt = report && time.startsWith(report.date + " ") ? time.slice(11) : time;
    const header = heading("巡检日报", report ? `${report.date} · 归档时间 ${archivedAt || "未记录"}`
      : "按工作日归档巡检结果。", actions);
    if (!report) {
      return header + (date ? empty("没有该日期的日报", "可选择最新日报或其他已归档日期。")
        : empty("暂无巡检日报", "巡检任务完成后，报告将显示在这里。"));
    }
    const checks = archivedChecks(report);
    const panels = dutyScopes.map(scope => {
      const items = scopeItems(report.items || [], scope);
      const counts = checks[scope.key];
      const isJobs = scope.key === "jobs";
      const scopeText = counts && isJobs ? `${counts.records} 条可见作业记录` : scope.description;
      const note = !counts ? "此份日报未归档状态统计。"
        : isJobs ? [counts.queueOnly ? "历史记账不可用，统计仅覆盖当前队列。" : "",
          cpuSamplingNote(counts.cpuSampling) || (!readOnly && counts.idleChecked != null
            ? `已检查 ${counts.idleChecked}/${counts.idleMonitored} 个运行中的测试作业。低利用判定以有效采样为准。` : ""),
          counts.idleUnavailable ? `其中 ${counts.idleUnavailable} 个作业数据读取失败。` : ""].join("") : "";
      const noItems = "没有归档的巡检事项。";
      const cards = isJobs && service ? jobFindings(items, filter, true, readOnly, "reports", noItems)
        : `<div class="finding-list">${items.map(item => findingCard(item, service, true, readOnly)).join("")
          || `<p class="duty-empty">${noItems}</p>`}</div>`;
      return dutyPanel(scope.title, scope.icon, scopeText, badge(items.length + " 条事项"),
        statusCounts(scope, counts) + (note ? `<p class="duty-note">${esc(note)}</p>` : "")
        + cards);
    });
    const legacy = !checks.cluster && report.summary ? `<details class="archived-summary"><summary>原始归档摘要</summary>
      <p>${esc(report.summary)}</p></details>` : "";
    return header + `<div class="duty-grid">${panels.join("")}</div>` + legacy;
  }
  function skillsPage(items) {
    const groups = [["builtin", "内置技能"], ["custom", "自定义技能"]];
    return heading("技能", "选用技能后，在对话中填写要排查的 JobID。", button("导入技能", "import-skill", "", "primary", "plus"))
      + groups.map(([source, title]) => {
        const rows = items.filter(skill => skill.source === source).map(skill => `<article class="approval-row">
          <div class="grow"><strong>${esc(skill.name)}</strong><small>${esc(skill.description)}</small></div>
          ${skill.enabled ? badge("已启用", "green") : badge("已停用", "neutral")}
          ${button("查看", "skill-details", skill.name, "text")}
          ${button(skill.enabled ? "停用" : "启用", "skill-toggle", skill.name)}
          ${skill.enabled ? button("使用", "skill-use", skill.name, "soft") : ""}
        </article>`);
        return `<section class="panel secondary-panel"><div class="panel-title"><h2>${title}</h2></div>
          ${rows.join("") || empty("暂无" + title)}</section>`;
      }).join("");
  }
  const approvalLabels = {
    pending: ["待审批", "amber"], executing: ["执行中", "blue"], succeeded: ["已执行", "green"],
    rejected: ["已拒绝", "neutral"], unknown: ["回执待核实", "amber"], expired: ["已过期", "neutral"], failed: ["执行失败", "red"],
    approved: ["已模拟提交", "green"],
  };
  function approvalsPage(items, service = false, isAdmin = false, simulatedJobs = null, canSubmit = true,
    testCancelPartition = "") {
    const openStatuses = ["pending", "executing", "unknown"];
    const open = items.filter(item => openStatuses.includes(item.status));
    const closed = items.filter(item => !openStatuses.includes(item.status));
    const row = (ticket, settled) => {
      const cancel = ticket.kind === "cancel";
      const simulated = simulatedJobs !== null && ticket.mode === "demo";
      const title = cancel ? (simulated ? "模拟取消 #" : "取消测试作业 #") + ticket.jobId : ticket.name;
      const status = simulated && ticket.status === "succeeded" ? ["已模拟执行", "green"] : approvalLabels[ticket.status];
      const mayDecide = ticket.status === "pending" && cancel === isAdmin;
      const label = ticket.status === "unknown" ? "核查回执" : mayDecide ? "审阅" : "查看";
      const time = settled ? ticket.updatedAt || ticket.decidedAt : ticket.createdAt;
      return `<article class="approval-row duty-approval"><div class="grow"><h3>${esc(title)}</h3>
        <small>${esc([ticket.suggestedByInspection ? "巡检建议" : "", ticket.partition,
          time && localTime(time), ticket.receipt].filter(Boolean).join(" · "))}</small>
        <small>${esc(ticket.id)}</small></div><div class="finding-actions">
        ${badge(...(status || [ticket.status]))}${button(label, "review", ticket.id)}</div></article>`;
    };
    const openBody = open.length ? open.map(ticket => row(ticket, false)).join("")
      : `<div class="duty-empty approval-empty"><h3>暂无待处理审批</h3>
        <div class="finding-actions">${isAdmin || simulatedJobs !== null || !canSubmit ? "" : button("申请测试作业", "draft", "", "soft", "plus")}
        <a class="btn secondary" href="#alerts">查看巡检提醒</a></div></div>`;
    const closedBody = closed.length ? closed.map(ticket => row(ticket, true)).join("")
      : '<div class="duty-empty approval-empty"><h3>暂无审批历史</h3><p>已执行、拒绝或过期的记录会保存在这里。</p></div>';
    const panels = [
      dutyPanel("待处理", "clock", "待审批、执行中和回执待核实", badge(open.length + " 条", open.length ? "amber" : "neutral"), openBody),
      dutyPanel("审批历史", "shield", "已结束的申请与回执", badge(closed.length + " 条"), closedBody),
    ];
    const action = service ? button("查看审计记录", "audit") : button("查看处置建议", "idle-proposal");
    let simulation = "";
    if (simulatedJobs !== null) {
      const rows = simulatedJobs.map(job => {
        const sample = !job.id.startsWith("SIM-");
        const cancel = sample && job.state === "RUNNING" ? button("申请模拟取消", "cancel-proposal", job.id) : "";
        const source = sample ? "取消演示样例" : "模拟提交";
        return `<article class="approval-row duty-approval"><div class="grow"><h3>${esc(job.name)}</h3>
          <small>${esc(`#${job.id} · ${job.partition} · ${source}`)}</small></div>
          <div class="finding-actions">${stateBadge(job.state)}${cancel}</div></article>`;
      });
      const submit = isAdmin ? "" : button("申请模拟提交", "draft", "", "primary", "plus");
      simulation = dutyPanel("模拟调度器", "flasks", "本机示例作业与模拟提交回执", submit,
        rows.join("") || empty("正在读取模拟作业"));
    }
    const description = testCancelPartition
      ? `巡检会为本账号在 ${testCancelPartition} 的单核低利用测试作业生成取消建议，由管理员审阅。`
      : "核对申请内容、审阅记录与执行回执。";
    return heading("操作审批", description, action) + simulation
      + `<div class="duty-grid${simulation ? " secondary-panel" : ""}">${panels.join("")}</div>`;
  }
  return {
    icon, esc, evidenceLabel, badge, stateBadge, button, shell, heading, empty, options,
    jobArchive, jobArchiveResults, archiveMessage, findingResults, scopeItems,
    jobsPage, jobResults, jobDetails, nodesPage, alertsPage, reportsPage, skillsPage, approvalsPage, approvalLabels,
  };
})();
