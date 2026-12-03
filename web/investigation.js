"use strict";

const Investigation = (() => {
  const { esc, icon, button, badge, evidenceLabel } = Views;
  const { findings, nodes, states, snapshot } = HpcDemo;
  function lastOf(session, kind) {
    return session?.messages.slice().reverse().find(m => m.kind === kind);
  }
  function latestReply(session) {
    return session?.messages.findLast(message => !["user", "note"].includes(message.kind));
  }
  function wantsDraft(text) {
    const normalized = text.normalize("NFKC").replaceAll("’", "'");
    const action = normalized.split(/[,，。;；!！?？\r\n]/, 1)[0].trim().replace(
      /^(?:(?:请(?:你)?|麻烦(?:你)?|帮我|帮忙|给我|我想|我要|能否|可以|只|仅|先|再|please\b|(?:can|could|would) you\b)\s*)+/i, ""
    ).replace(/[ 吗吧]+$/, "");
    if (/为什么|怎么|如何|是否|什么时候|是什么|失败了|报错了|(?:只|仅)(?:解释|查询|排查|查看)|\b(?:why|how|whether|when)\b/i.test(normalized) ||
        /取消|撤销|删除|清空|\b(?:cancel|kill|delete)\b/i.test(action)) {
      return false;
    }
    const hold = String.raw`(?:不要|不用|无需|不必|不需要|别|暂缓|暂不|暂停|禁止|取消|不准|不)\s*(?:(?:先|再|直接|实际|自动|帮我|现在|立即)\s*)*`;
    const englishHold = String.raw`\b(?:do not|don't|never|no need to|hold off on)\s+(?:(?:actually|automatically|immediately)\s+)*`;
    if (new RegExp(hold + "(?:生成|起草|准备|创建|新建|拟定|出草案|写草案)" +
        "|" + englishHold + String.raw`(?:prepare|draft|generate|create)\b`, "i").test(normalized)) {
      return false;
    }
    const prepare = "(?:生成|起草|准备|创建|新建|拟定)";
    const jobRef = String.raw`(?:#?\d+(?:[_+]\d+)?|SIM-[0-9a-f]+)`;
    if (new RegExp("^(?:" + prepare + String.raw`\s*(?:一个|一份)?\s*(?:草案|测试作业|测试提交)` +
        "|" + prepare + String.raw`.*(?:(?:提交(?:作业)?|作业(?:提交|重提)?|重提|重跑)(?:的)?草案|提交申请)` +
        String.raw`(?:\s*` + jobRef + ")?" +
        String.raw`|(?:prepare|generate|create)\s+(?:(?:a|the)\s+)?(?:draft|test job|submission(?: draft)?)` +
        String.raw`|draft\s+(?:(?:a|the)\s+)?(?:test job|job submission|submission))$`, "i").test(action)) {
      return true;
    }
    if (new RegExp(hold + "(?:重新提交|提交|重提|重跑|执行)" +
        "|" + englishHold + String.raw`(?:submit|resubmit|rerun|run)\b`, "i").test(normalized)) {
      return false;
    }
    return new RegExp(String.raw`^(?:(?:重新提交|提交|重提|重跑)\s*(?:.*(?:作业|任务|测试))?\s*(?:` +
      jobRef + String.raw`|它|这个|上一个|第[一二两三四五六七八九十\d]+个)?` +
      String.raw`|(?:submit|resubmit|rerun)(?:\s+(?:.*\b(?:job|test|it)\b\s*)?(?:` + jobRef + ")?)?)$", "i").test(action);
  }
  function historicalCases(cases) {
    if (!cases.length) {
      return "<p>当前账号没有匹配的历史案例。</p>";
    }
    return cases.map(item => {
      const target = [item.jobId ? "#" + item.jobId : "", item.node, item.partition].filter(Boolean).join(" · ");
      const source = item.reportId ? "巡检日报 " + item.reportId : "作业调查";
      const references = evidenceButtons(item.evidence);
      return `<div class="recommend"><b>${esc(item.title)}</b>
        <p class="muted">${esc([target, item.time, source, item.certainty].filter(Boolean).join(" · "))}</p>
        <p>${esc(item.summary)}</p>${item.advice ? `<p>${esc(item.advice)}</p>` : ""}
        <div class="source-chips">${references}</div></div>`;
    }).join("");
  }
  function respond(input, session, jobs) {
    const text = input.trim();
    if (/删除|清空|取消作业|scancel|sudo/i.test(text)) return { kind: "note", text: "此演示只提供个人作业查询和审批后模拟提交。取消异常测试作业需要作业级证据与管理员审批。" };
    const direct = text.match(/SIM-[a-f0-9]+|\d{5,}/i)?.[0]?.toUpperCase();
    const ordinal = text.match(/第\s*([一二两三四五六七八九十\d]+)\s*(?:个|项|条)/);
    const currentId = lastOf(session, "result")?.jobId;
    let targetId = direct;
    if (!direct && ordinal) {
      const words = { 一:1,二:2,两:2,三:3,四:4,五:5,六:6,七:7,八:8,九:9,十:10 };
      const pos = words[ordinal[1]] || Number(ordinal[1]);
      targetId = lastOf(session, "jobs")?.ids[pos - 1];
      if (!targetId) return { kind: "note", text: "本次对话里没有对应位置的作业。先问“列出我的作业”，或直接给出 JobID。" };
    }
    const recheck = /^(?:(?:请(?:你)?|帮我|麻烦(?:你)?|重新|再|继续|接着)\s*)*(?:查询调查|查询|调查|排查|复查|重查|查)\s*(?:一下|一遍|一次|下)?\s*[吗吧]?$/;
    if (!targetId && recheck.test(text.normalize("NFKC").replace(/[。!?]+$/, "").trimEnd())) {
      targetId = latestReply(session)?.jobId;
      if (!targetId) {
        return { kind: "note", text: "请提供要调查的 JobID，或从作业列表打开一条调查。" };
      }
    }
    if (targetId && !jobs.some(j => j.id === targetId)) return { kind: "note", text: "在本次演示的个人作业里没有找到该 JobID。" };
    if (wantsDraft(text)) {
      const job = jobs.find(j => j.id === (targetId || currentId));
      if (job && /重提|重跑/.test(text) && !job.program) return { kind: "note", text: "该作业缺少可供核对的原始启动脚本，无法还原重提草案。" };
      return { kind: "draft", jobId: job?.program ? job.id : "" };
    }
    if (targetId) return { kind: "result", jobId: targetId };
    if (/节点|分区/.test(text) && !/我的作业|这个作业/.test(text)) {
      const partition = HpcDemo.partitions.find(p => text.toLowerCase().includes(p.toLowerCase()));
      let selected = nodes.filter(n => !partition || n.partition === partition);
      if (/空闲/.test(text)) selected = selected.filter(n => n.state === "IDLE");
      else if (/维护/.test(text)) selected = selected.filter(n => n.maintenance);
      else if (/故障|离线/.test(text)) selected = selected.filter(n => n.state === "DOWN");
      return { kind: "nodes", names: selected.map(n => n.name) };
    }
    if (currentId && /它|这个|该作业|上一个|原因|为什么|证据|建议/.test(text) && !/哪些|列出|所有/.test(text)) return { kind: "result", jobId: currentId };
    if (/作业|排队|运行中/.test(text) && /列出|列表|所有|哪些|几个|有多少|查看我的|我的作业/.test(text)) {
      let selected = jobs;
      if (/排队/.test(text)) selected = jobs.filter(j => j.state === "PENDING");
      else if (/运行中|正在运行/.test(text)) selected = jobs.filter(j => j.state === "RUNNING");
      else if (/失败|异常/.test(text)) selected = jobs.filter(j => ["NODE_FAIL","OUT_OF_MEMORY"].includes(j.state));
      return { kind: "jobs", ids: selected.map(j => j.id) };
    }
    return { kind: "note", text: "这是固定数据演示。可以输入“列出我的作业”“排查 84217”“哪些节点空闲”，或在作业列表后问“那第二个作业呢？”。" };
  }
  function evidenceButtons(evidence) {
    return (evidence || []).map(e => button(evidenceLabel(e), "evidence", e.id, "chip", "log")).join("");
  }
  function claimsView(finding) {
    const evidenceById = new Map(finding.evidence.map(e => [e.id, e]));
    const cited = new Set();
    const claims = finding.claims.map(claim => {
      const references = claim.evidenceIds.map(id => evidenceById.get(id)).filter(Boolean);
      const sources = references.map(e => {
        cited.add(e.id);
        return `<div class="claim-source">${button(evidenceLabel(e), "evidence", e.id, "chip", "log")}
          <small class="muted">${esc(e.time)}</small></div>`;
      }).join("");
      const tone = { "已核实": "green", "模型研判": "blue" }[claim.certainty] || "amber";
      return `<section class="diagnosis-claim"><b>${esc(claim.label)}</b> ${badge(claim.certainty, tone)}
        <p>${esc(claim.text)}</p>${sources}</section>`;
    }).join("");
    const extra = finding.evidence.filter(e => !cited.has(e.id));
    return claims + (extra.length ? `<div class="source-chips">${evidenceButtons(extra)}</div>` : "");
  }
  function followUpPanel(message, completed) {
    const followUp = message.followUp;
    if (!followUp) {
      return "";
    }
    const usage = message.toolUsage;
    const actions = followUp.actions
      .filter(action => !completed.has(message.runId + "/" + action))
      .map(action => button(action === "earlier_log" ? "补查更早日志" : "登记人工核查",
        "investigation-follow-up", message.runId + "/" + action, "soft")).join("");
    return `<section class="recommend"><b>调查进展</b><p>${esc(followUp.text)}</p>
      ${followUp.checked.length ? `<p>已查 ${esc(followUp.checked.join("、"))}</p>` : ""}
      <p>待核查 ${esc(followUp.next)}</p>
      ${usage ? `<p class="muted">工具调用 ${usage.used}/${usage.limit} · 复用 ${usage.reused} 次</p>` : ""}
      <div class="source-chips">${evidenceButtons(message.partialEvidence)}${actions}</div></section>`;
  }
  function skillProgress(skill) {
    if (!skill) {
      return "";
    }
    const labels = { done: "已完成", missing: "证据待查", stopped: "已停止" };
    const steps = skill.steps.map(step => `<li><strong>${esc(step.role)} · ${esc(step.tool)}</strong>
      <span class="muted">${esc(labels[step.status])} · ${esc(step.text)}</span></li>`);
    return `<details class="recommend" open><summary>技能步骤 · ${esc(skill.name)}</summary><ol>${steps.join("")}</ol></details>`;
  }

  function sameJob(first, second) {
    if (!first || !second || first.id !== second.id || first.owner !== second.owner) {
      return false;
    }
    if (["演示 Slurm 快照", "模拟调度器"].includes(first.source)) {
      return first.source === second.source;
    }
    return Boolean(first.submitted && first.submitted !== "Unknown" && first.submitted === second.submitted);
  }
  function jobRecord(message, jobs) {
    const id = message?.jobId;
    if (!id) {
      return;
    }
    const current = jobs.find(job => job.id === id);
    const finding = message.finding;
    if (!finding) {
      return current || { id };
    }
    if (finding.job?.id === id) {
      return finding.job;
    }
    // Older investigations saved only the JSON scheduler evidence.
    const evidence = finding.evidence?.find(item => item.label === "调度与记账记录");
    if (evidence) {
      try {
        const record = JSON.parse(evidence.raw);
        if (record?.id === id) {
          record.source = evidence.source;
          return sameJob(record, current) ? { ...current, ...record } : record;
        }
      } catch {
        // The investigation can still be opened when the old evidence cannot be decoded.
      }
    }
    return { id, owner: finding.jobOwner };
  }
  function jobHistory(sessions, jobId, current) {
    const matches = [];
    for (const session of sessions) {
      const last = session.messages.findLast(message => message.kind === "result");
      const match = session.messages.findLast(message => message.kind === "result" && message.jobId === jobId
        && (!current || !message.finding || sameJob(jobRecord(message, []), current)));
      if (match) {
        matches.push({ session, investigatedAt: match.investigatedAt, canContinue: match === last });
      }
    }
    const time = match => match.investigatedAt || match.session.updatedAt || "";
    return matches.sort((first, second) => time(second).localeCompare(time(first)))[0];
  }
  function assistantMessage(body, id = "") {
    return `<article class="agent-message"${id ? ` id="${id}"` : ""}>
      <div class="speaker"><span>${icon("spark", 15)}</span>集群值班员</div>${body}</article>`;
  }
  function streamingReply() {
    return assistantMessage(`<div id="run-output" aria-live="polite" aria-relevant="additions"></div>
      <div class="run-progress"><span id="run-status" role="status"></span>
      <div id="run-resume" hidden>${button("继续读取进度", "resume-run")}</div></div>`, "run-progress");
  }
  function messageView(message, jobs, service, completed, index) {
    const { kind } = message;
    if (kind === "user") return `<div class="user-message">${esc(message.text)}</div>`;
    let body;
    if (kind === "result") {
      const j = jobs.find(x => x.id === message.jobId);
      const f = service ? message.finding : j && findings(j);
      if (!f) return `<p>此条调查尚无可展示的结论。</p>`;
      const observations = f.claims?.length ? claimsView(f)
        : `<p>${esc(f.explanation)}</p><div class="source-chips">${f.evidence.map((e, i) =>
          button(evidenceLabel(e), "evidence", service ? e.id : j.id + "/" + i, "chip", "log")).join("")}</div>`;
      let draft = "";
      if (service && f.canDraft !== false) {
        draft = button("准备测试作业", "investigation-draft", index, "soft", "terminal");
      } else if (!service && j?.program) {
        draft = button("生成重提草案", "draft", j.id, "soft", "terminal");
      }
      const jobOwner = f.jobOwner ? `<p class="muted">作业所有者 ${esc(f.jobOwner)}</p>` : "";
      const advice = `<p class="investigation-advice">${esc(f.advice)}</p>${draft}`;
      const adviceBox = message.detail === "brief"
        ? `<details class="recommend"><summary>处理建议</summary>${advice}</details>`
        : `<div class="recommend"><b>处理建议</b>${advice}</div>`;
      const inlineEvidence = message.detail === "detailed"
        ? `<details class="recommend" open><summary>本次证据原文</summary>${f.evidence.map(e =>
            `<p>${esc(evidenceLabel(e))} · ${esc(e.source)} · ${esc(e.time)}</p><pre>${esc(e.raw)}</pre>`
          ).join("")}</details>` : "";
      const related = message.relatedCases?.length
        ? `<details class="recommend"><summary>相似历史案例（${message.relatedCases.length}）</summary>${historicalCases(message.relatedCases)}</details>`
        : "";
      body = `<h3>${esc(f.title)}</h3>${jobOwner}${observations}
        ${adviceBox}${inlineEvidence}${related}`;
    } else if (kind === "jobs") {
      const scope = message.queryPartition ? `<p class="muted">查询分区 ${esc(message.queryPartition)}</p>` : "";
      const coverage = message.coverage ? `<p class="muted">${esc(message.coverage)}</p>` : "";
      const label = message.ownJobsOnly || !service ? "个人作业" : "可见作业";
      const jobsById = new Map((message.jobs || jobs).map(j => [j.id, j]));
      body = `<h3>查询到 ${message.ids.length} 个${label}</h3>${scope}${coverage}<ol class="chat-results">${message.ids.map(id => {
        const j = jobsById.get(id);
        const state = j ? states[j.state]?.[0] || j.state : "";
        const jobInfo = [j?.owner, state].filter(Boolean).join(" · ");
        return `<li><button class="inline-link" data-act="ask" data-id="查询 ${esc(id)}">${esc(j?.name || "")} #${esc(id)}</button><span>${esc(jobInfo)}</span></li>`;
      }).join("")}</ol>`;
    } else if (kind === "nodes") {
      const time = service ? message.nodes?.[0]?.sampled_at || "" : snapshot;
      const scope = message.queryPartition ? " · " + message.queryPartition : "";
      body = `<h3>匹配 ${message.names.length} 个节点</h3><p class="muted">sinfo ${esc(time + scope)}</p><div class="source-chips">${message.names.map(name => button(name, "node", name, "chip", "cpu")).join("")}</div>`;
    } else if (kind === "incidents") {
      body = `<h3>历史故障案例</h3>${historicalCases(message.cases)}`;
    } else if (kind === "investigation_action") {
      body = `<h3>${message.action === "earlier_log" ? "日志补查" : "人工核查记录"}</h3>
        <p>${esc(message.text)}</p>
        ${message.reason ? `<p>${esc(message.reason)}</p>` : ""}
        ${message.observation ? `<p>${esc(message.observation)}</p>` : ""}
        ${message.checked?.length ? `<p>已查 ${esc(message.checked.join("、"))}</p>` : ""}
        ${message.next ? `<p>待核查 ${esc(message.next)}</p>` : ""}
        <div class="source-chips">${evidenceButtons(message.evidence)}</div>`;
    } else if (kind === "cancel_draft") {
      body = `<p>${esc(message.text)}</p>${button("审阅审批单", "review", message.approvalId, "soft", "shield")}`;
    } else if (kind === "draft") {
      body = message.approvalId
        ? `<p>草案已保存，审阅完整脚本后可批准或拒绝。</p>${button("审阅审批单", "review", message.approvalId, "soft", "shield")}`
        : `<p>请核对资源和脚本，生成待审批单后可审阅并确认。</p>${button("填写提交草案", service ? "investigation-draft" : "draft", service ? index : message.jobId, "soft", "terminal")}`;
    } else body = `<p class="conversation-note">${esc(message.text)}</p>`;
    return assistantMessage(body + skillProgress(message.skill) + followUpPanel(message, completed));
  }
  function topology(job, f, service) {
    const tone = ["已核实", "模拟回执"].includes(f.certainty) ? "green" : "amber";
    const summary = f.certainty === "模型研判" ? badge(f.certainty, "blue") : f.claims?.length ? "" : badge(f.certainty, tone);
    const identity = [job.name, job.partition].filter(Boolean).join(" · ");
    return `<div class="topology"><div class="diagram-card root"><div class="diagram-label">${icon("box",16)} 调查对象</div><b class="tabular">#${esc(job.id)}</b>${identity ? `<span>${esc(identity)}</span>` : ""}</div>
      <div class="stem"></div><div class="branches ${f.evidence.length === 1 ? "single" : ""}">${f.evidence.map((e,i) => `<button class="e-card" data-act="evidence" data-id="${esc(service ? e.id : job.id + "/" + i)}">${icon("log",17)}<b>${esc(evidenceLabel(e))}</b><span>${esc(e.source)}</span></button>`).join("")}</div><div class="stem"></div>
      <div class="diagram-card conclusion"><div class="diagram-label">${icon("shield",16)} 调查结论 ${summary}</div><strong>${esc(f.title)}</strong></div><div class="stem"></div><div class="diagram-card"><div class="diagram-label">${icon("list",16)} 处理建议</div><p class="investigation-advice">${esc(f.advice)}</p></div></div>`;
  }
  function evidenceView(session, jobs, panel, service) {
    const messages = session?.messages || [];
    const latest = latestReply(session);
    const reply = latest?.kind === "investigation_action"
      ? messages.find(m => m.runId === latest.runId && m.kind === "result") : latest;
    const job = jobRecord(reply, jobs);
    const f = service ? reply?.finding : job?.name && findings(job);
    if (!f || !job) {
      return '<div class="no-context">' + icon("network",34) + '<p>选择一个作业后，在这里查看调查依据。</p></div>';
    }
    if (panel === "graph") {
      return topology(job, f, service);
    }
    return `<div class="evidence-list">${f.evidence.map((e,i) => `<section class="raw"><div class="diagram-label">${icon("log",16)} E${i+1} · ${esc(evidenceLabel(e))}</div><p>${esc(e.source)}</p><small>#${esc(job.id)} · ${esc(e.time)}</small><pre>${esc(e.raw)}</pre></section>`).join("")}</div>`;
  }
  function showEvidence(session, jobs, panel, service) {
    const body = document.getElementById("evidence-body");
    if (!body) {
      return;
    }
    const aside = body.parentElement;
    for (const control of aside.querySelectorAll('[data-act="panel"]')) {
      const active = control.dataset.id === panel;
      control.classList.toggle("on", active);
      control.setAttribute("aria-pressed", active);
    }
    body.innerHTML = evidenceView(session, jobs, panel, service);
    aside.scrollTop = 0;
  }
  function page(session, jobs, panel, service) {
    const messages = session?.messages || [];
    const completed = new Set(messages.filter(m => m.kind === "investigation_action")
      .map(m => m.runId + "/" + m.action));
    const suggestions = service
      ? ["列出集群作业", "列出全局排队作业", "哪些节点空闲？"]
      : ["排查作业 84217", "列出我的排队作业", "哪些节点空闲？"];
    if (service) {
      suggestions.push("查看历史故障案例");
    }
    const blank = `<section class="chat-welcome"><div class="welcome-symbol">${icon("spark",30)}</div><h2>调查哪个作业？</h2><p>输入 JobID、排队问题或节点状态。</p><div class="suggestions">${suggestions.map(s => button(s, "ask", s, "secondary")).join("")}</div></section>`;
    const left = `<section class="conversation"><header class="chat-head"><div><div class="overline">智能运维助手</div><h1>${esc(session?.title || "新建调查")}</h1></div>${badge(service || "本地演示", "blue")}</header>
      <div class="chat-body" id="chat-body">${messages.length ? messages.map((m, index) => messageView(m, jobs, service, completed, index)).join("") : blank}</div>
      <form id="chat-form" class="composer"><label class="visually-hidden" for="question">向运维助手提问</label><input name="question" id="question" placeholder="输入问题，或继续追问这个作业…" autocomplete="off" maxlength="900" required><button class="btn primary send" aria-label="发送问题">${icon("send",18)}</button></form></section>`;
    const tabs = [["graph", "调查拓扑", "network"], ["evidence", "原始证据", "log"]];
    const right = `<aside class="investigation"><div class="evidence-nav" aria-label="调查视图">
      ${tabs.map(([id, label, symbol]) => `<button type="button" class="${panel === id ? "on" : ""}" data-act="panel" data-id="${id}" aria-pressed="${panel === id}" aria-controls="evidence-body">${icon(symbol,16)}${label}</button>`).join("")}</div>
      <div class="evidence-body" id="evidence-body">${evidenceView(session, jobs, panel, service)}</div></aside>`;
    return `<div class="assistant-grid">${left}${right}</div>`;
  }
  return { respond, page, streamingReply, showEvidence, jobRecord, jobHistory, sameJob };
})();
