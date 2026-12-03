"use strict";

// Frozen, invented records for the local front end. This adapter has no network access.
const HpcDemo = (() => {
  const snapshot = "2026-12-01 09:00";
  const owner = "lin";
  const partitions = ["BICP_Top_1", "BICP_Comm_1", "BICP_Test"];
  const [top, common, test] = partitions;
  const states = {
    RUNNING: ["运行中", "green"], PENDING: ["排队中", "amber"],
    OUT_OF_MEMORY: ["内存超限", "red"], NODE_FAIL: ["节点故障", "red"],
    COMPLETED: ["已完成", "blue"], FAILED: ["执行失败", "red"], TIMEOUT: ["运行超时", "red"],
    BOOT_FAIL: ["启动失败", "red"], PREEMPTED: ["被抢占", "amber"], CANCELLED: ["已取消", "neutral"],
    IDLE: ["空闲", "green"], ALLOCATED: ["已分配", "blue"],
    MIXED: ["部分分配", "purple"], DOWN: ["离线", "red"], DRAIN: ["停止分配", "amber"],
  };
  const jobs = [
    { id: "84217", name: "mesh-solve", partition: common, state: "OUT_OF_MEMORY", cpus: 8, mem: 32, gpu: 0, node: "cpu-04", elapsed: "00:16:42", updated: "08:56", program: "./mesh-solve case.yaml", limit: 60 },
    { id: "84221", name: "matrix-train", partition: top, state: "RUNNING", cpus: 12, mem: 48, gpu: 1, node: "gpu-01", elapsed: "00:08:00", updated: "08:52" },
    { id: "84220", name: "mesh-post", partition: common, state: "PENDING", cpus: 4, mem: 16, gpu: 0, reason: "Priority", elapsed: "00:00:00", updated: "08:49" },
    { id: "84219", name: "gpu-smoke", partition: test, state: "PENDING", cpus: 4, mem: 16, gpu: 1, reason: "Resources", elapsed: "00:00:00", updated: "08:47" },
    { id: "84215", name: "fft-sweep", partition: common, state: "RUNNING", cpus: 16, mem: 64, gpu: 0, node: "cpu-02", elapsed: "00:32:00", updated: "08:28" },
    { id: "84212", name: "io-baseline", partition: test, state: "COMPLETED", cpus: 4, mem: 8, gpu: 0, node: "test-01", elapsed: "00:05:12", updated: "08:21" },
    { id: "84210", name: "grid-prep", partition: top, state: "NODE_FAIL", cpus: 8, mem: 32, gpu: 1, node: "gpu-03", elapsed: "00:03:50", updated: "08:14" },
    { id: "84208", name: "mesh-verify", partition: common, state: "COMPLETED", cpus: 4, mem: 16, gpu: 0, node: "cpu-05", elapsed: "00:06:24", updated: "08:06" },
    { id: "84204", name: "gpu-check", partition: test, state: "RUNNING", cpus: 2, mem: 8, gpu: 1, node: "gpu-test-01", elapsed: "02:00:00", updated: "07:00" },
  ];
  const idleCheck = {
    jobId: "84204", device: "GPU-DEMO-04", start: "08:00", end: "09:00",
    samples: Array.from({ length: 13 }, (_, i) => ({ time: i === 12 ? "09:00" : "08:" + String(i * 5).padStart(2, "0"), percent: 0 })),
  };
  const nodes = [
    { name: "gpu-01", partition: top, state: "ALLOCATED" }, { name: "gpu-02", partition: top, state: "IDLE" },
    { name: "gpu-03", partition: top, state: "DOWN", reason: "Not responding" },
    { name: "cpu-02", partition: common, state: "MIXED" }, { name: "cpu-04", partition: common, state: "IDLE" },
    { name: "cpu-05", partition: common, state: "IDLE" }, { name: "test-01", partition: test, state: "IDLE" },
    { name: "test-02", partition: test, state: "DRAIN", reason: "Planned maintenance", maintenance: "M-014", window: "08:00–12:00" },
    { name: "gpu-test-01", partition: test, state: "ALLOCATED" },
  ];
  const failedStates = ["OUT_OF_MEMORY", "NODE_FAIL", "FAILED", "TIMEOUT", "BOOT_FAIL", "PREEMPTED"];
  const categories = [
    { key: "active", label: "运行中", color: "green", icon: "activity", states: ["RUNNING"] },
    { key: "waiting", label: "排队中", color: "amber", icon: "clock", states: ["PENDING"] },
    { key: "failed", label: "异常结束", color: "red", icon: "alert", states: failedStates },
    { key: "done", label: "已完成", color: "blue", icon: "check", states: ["COMPLETED"] },
  ];

  function findings(job) {
    const { id, state, partition, name, node, mem, elapsed, reason } = job;
    const evidence = [];
    const claims = [];
    function add(label, source, raw) {
      const id = job.id + "/" + evidence.length;
      evidence.push({ id, label, source, raw, time: job.decidedAt || snapshot });
      return id;
    }
    function claim(label, text, evidenceIds = [], certainty = "已核实") {
      claims.push({ label, text, evidenceIds, certainty });
    }
    let title, explanation, advice, certainty = "已核实";
    if (job.simulated) {
      add("模拟回执", "浏览器演示记录", `Receipt=${id}\nName=${name}\nPartition=${partition}\nOwner=${owner}`);
      return { title: "已记录模拟提交", explanation: "这条作业来自本机的审批演示。", advice: "可以在操作审批中查看此次提交的脚本和回执。", certainty: "模拟回执", evidence };
    }
    if (state === "RUNNING" || state === "PENDING") {
      add("调度记录", "squeue", `JOBID | PARTITION | STATE | TIME | NODELIST(REASON)\n${id} | ${partition} | ${state} | ${elapsed} | ${node || "(" + (reason || "未记录") + ")"}`);
    } else {
      add("作业记账", "sacct", `JobID | State | ReqMem | Elapsed | NodeList\n${id} | ${state} | ${mem}G | ${elapsed} | ${node}`);
    }
    const stateRefs = [evidence[0].id];
    const stateText = `采集时的记录显示作业 #${id} 处于 ${state}。`;
    switch (state) {
      case "OUT_OF_MEMORY": {
        const logId = add("作业日志", `slurm-${id}.out · 第 38 行`, `slurmstepd: error: Detected 1 oom_kill event in StepId=${id}.batch. Some of the step tasks have been OOM Killed.`);
        title = "作业因内存超限而结束";
        certainty = "根因待查";
        claim("作业状态", stateText, stateRefs);
        claim("终止原因", `Slurm 记录了作业内存超限。本次内存申请为 ${mem} GB。`, stateRefs);
        claim("日志记录", "作业日志包含同一作业的 oom_kill 记录。", [logId]);
        claim("根因", "内存超限的具体来源待核查。", [], "待核查");
        advice = "先核对输入规模和并发数。若两者保持相同，可用 48 GB 做一次小规模重试，观察实际内存需求。";
        break;
      }
      case "NODE_FAIL": {
        const nodeId = add("节点快照", "sinfo", `NODE | STATE | REASON\n${node} | DOWN | Not responding`);
        title = "Slurm 记录了节点故障，离线原因待查";
        claim("作业状态", stateText, stateRefs);
        claim("终止原因", "Slurm 记录了分配节点故障。", stateRefs);
        claim("节点现状", `09:00 的快照显示 ${node} 无响应。`, [nodeId]);
        claim("根因", "需要作业结束时段的节点事件来确定故障原因。", [], "待核查");
        advice = "请值班员核对 08:14 前后的节点系统日志、维护记录与管理控制器事件。";
        certainty = "根因待查";
        break;
      }
      case "PENDING": {
        const waitReason = (reason || "").trim();
        claim("作业状态", stateText, stateRefs);
        if (["", "none", "(none)", "(null)", "unknown", "n/a", "未记录", "-"].includes(waitReason.toLowerCase())) {
          title = "作业在排队，等待原因待查";
          certainty = "等待原因待查";
          claim("等待原因", "本次缺少调度器报告的等待原因。", [], "待核查");
          advice = "重新采集该作业的 squeue Reason 字段。";
        } else {
          const titles = { Priority: "作业正在等待调度优先级", Resources: "作业正在等待可用资源" };
          title = titles[waitReason] || "调度器报告了等待原因";
          claim("等待原因", `调度器本次报告的等待原因为 ${waitReason}。`, stateRefs);
          advice = waitReason === "Priority" ? "重查作业优先级和分区策略。" : "核对作业资源申请和分区可用节点。";
        }
        break;
      }
      case "RUNNING":
        if (id === idleCheck.jobId) {
          const gpuId = add("作业级 GPU 采样", "作业监控演示样本", `JobID=${id} GPU=${idleCheck.device}\nTime | GPU utilization\n` + idleCheck.samples.map(s => s.time + " | " + s.percent + "%").join("\n"));
          title = "测试作业的 GPU 低利用提醒";
          claim("作业状态", stateText, stateRefs);
          claim("GPU 采样", "08:00 至 09:00，以 5 分钟为间隔的 13 个作业级样本均为 0%。", [gpuId]);
          claim("应用进度", "CPU 工作、I/O 和采样间的活动待核查。", [], "待核查");
          advice = "请核对程序阶段、输出进度和预期用时。确认已登记的测试作业确实空转后，可由管理员审批取消。";
          certainty = "需人工核实";
          break;
        }
        title = "作业正在运行";
        explanation = `调度器将作业分配到了 ${node}。在 09:00 采集时，运行时长为 ${elapsed}。`;
        advice = "如需判断计算是否有进展，可查看该作业的输出或作业级资源采样。";
        break;
      default:
        title = "作业已完成";
        explanation = `记账状态为 COMPLETED，运行时长为 ${elapsed}，执行节点为 ${node}。`;
        advice = "可回到作业目录，核对程序输出是否符合预期。";
    }
    return { title, explanation: claims.length ? claims.map(item => item.text).join(" ") : explanation,
      advice, certainty, evidence, claims };
  }
  function jobCounts(items) {
    return { records: items.length, running: items.filter(job => job.state === "RUNNING").length,
      pending: items.filter(job => job.state === "PENDING").length,
      failed: items.filter(job => failedStates.includes(job.state)).length,
      completed: items.filter(job => job.state === "COMPLETED").length };
  }
  const clusterCounts = {
    partitions: partitions.length, records: nodes.length,
    abnormal: nodes.filter(node => node.state === "DOWN").length,
    maintenance: nodes.filter(node => node.maintenance).length,
  };
  const clusterItems = nodes.filter(node => node.state === "DOWN" || node.maintenance).map(node => ({
    kind: "node", node: node.name, title: node.name, firstSeen: snapshot,
    maintenance: node.maintenance,
    text: node.maintenance ? `已匹配维护单 ${node.maintenance}，窗口 ${node.window}。`
      : "调度器记录为 DOWN（Not responding）。离线根因需结合节点日志核查。",
  }));
  const failures = jobs.filter(job => failedStates.includes(job.state)).map(job => ({
    kind: "job", jobId: job.id, title: "异常作业 #" + job.id, firstSeen: snapshot,
    text: "调度器记录为 " + job.state + "。可查看作业的调度与日志证据。",
    evidence: findings(job).evidence.slice(0, 1),
  }));
  const lowUseJob = jobs.find(job => job.id === idleCheck.jobId);
  const lowUse = {
    kind: "idle", jobId: lowUseJob.id, title: "测试作业低利用 #" + lowUseJob.id,
    candidate: true, firstSeen: snapshot,
    text: "08:00 至 09:00 的 13 个 GPU 采样均为 0%。请核实程序阶段。",
    evidence: findings(lowUseJob).evidence.filter(item => item.label === "作业级 GPU 采样"),
  };
  const clusterAlerts = clusterItems.filter(item => !item.maintenance);
  const inspection = {
    sampledAt: snapshot, status: "ready",
    items: [...clusterAlerts, lowUse, ...failures],
    attention: { status: "ready", items: [...clusterAlerts.slice(0, 1), lowUse] },
    checks: { cluster: { status: "ready", sampledAt: snapshot, counts: clusterCounts },
      jobs: { status: "ready", sampledAt: snapshot, counts: jobCounts(jobs) } },
  };
  const report = {
    date: snapshot.slice(0, 10), time: snapshot,
    items: [...clusterItems, ...failures, lowUse],
    checks: { cluster: clusterCounts, jobs: { ...jobCounts(jobs), idleChecked: 1, idleMonitored: 1 } },
  };
  return { snapshot, owner, partitions, states, jobs, nodes, categories, idleCheck, findings, jobCounts, inspection, report };
})();
