"""Periodic cluster snapshots and independently tracked inspection alerts."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from typing import Callable, Literal

from .cluster import CPU_CANCEL_ADVICE, CPU_REVIEW_ADVICE, FAILED_STATES, Cluster, ClusterError
from .store import Store, encode


IDLE_JOB_LIMIT = 8
InspectionPage = Literal["jobs", "nodes", "alerts"]


def _evidence_snapshot(row: dict, source: str, target: str) -> dict:
    return {"label": source, "source": source, "object": target, "raw": encode(row),
            "time": row.get("sampled_at") or row.get("updated", "")}


def node_findings(nodes: list[dict]) -> list[dict]:
    findings = []
    for node in nodes:
        assessment = node.get("assessment")
        if not assessment:
            continue
        name, state = node["name"], node["state"]
        context = f"调度状态 {state}，原因字段 {node.get('reason') or '缺失'}。"
        if node.get("maintenance"):
            context += f"维护单 {node['maintenance']}，窗口 {node.get('window', '')}。"
        snapshot = {key: value for key, value in node.items() if key != "assessment"}
        evidence = [_evidence_snapshot(snapshot, "sinfo / 站点维护记录", name)]
        evidence.extend({**event, "label": "节点事件", "object": name} for event in assessment["signals"])
        findings.append({"kind": "node", "node": name, "title": name,
                         "text": context + assessment["title"] + "。" + assessment["advice"],
                         "evidence": evidence})
    return findings


def job_findings(jobs: list[dict]) -> list[dict]:
    return [
        {"kind": "job", "jobId": job["id"], "jobName": job["name"], "title": "异常作业 #" + job["id"],
         "text": f"作业所有者 {job['owner']}，状态 {job['state']}。可调查作业步骤与授权日志。",
         "evidence": [_evidence_snapshot(job, job["source"], job["id"])]}
        for job in jobs if job["state"] in FAILED_STATES
    ]


def node_status_counts(nodes: list[dict]) -> dict:
    return {
        "partitions": len({node["partition"] for node in nodes}),
        "records": len(nodes),
        "abnormal": sum(bool(node.get("assessment")) and not node.get("maintenance") for node in nodes),
        "maintenance": sum(bool(node.get("maintenance")) for node in nodes),
    }


def job_status_counts(jobs: list[dict]) -> dict:
    states = Counter(job["state"] for job in jobs)
    queue_only = any(job.get("coverage") for job in jobs)
    return {
        "records": len(jobs),
        "running": states["RUNNING"],
        "pending": states["PENDING"],
        "failed": None if queue_only else sum(states[state] for state in FAILED_STATES),
        "completed": None if queue_only else states["COMPLETED"],
        "queueOnly": queue_only,
    }


def _idle_candidates(cluster: Cluster, jobs: list[dict]) -> tuple[list[dict], set[str]]:
    findings = []
    unavailable = set()
    for job in jobs:
        job_id = job["id"]
        try:
            candidate = cluster.idle_candidate(job_id)
        except ClusterError:
            unavailable.add(job_id)
            continue
        if candidate:
            description = (
                f"{candidate['start']} 至 {candidate['end']} 的 {candidate['count']} 个样本均未超过 "
                f"{candidate['maxPercent']}%。")
            findings.append({"kind": "idle", "candidate": True, "jobId": job_id, "jobName": job["name"],
                             "title": "测试作业低利用 #" + job_id,
                             "text": description + "请核实应用阶段后决定是否申请取消。",
                             "evidence": candidate["evidence"]})
    return findings, unavailable


def check_idle_jobs(cluster: Cluster, jobs: list[dict]) -> tuple[list[dict], set[str], dict]:
    if cluster.read_only:
        low, unverified, counts = cluster.sample_ssh_cpu(jobs)
        findings = []
        for job in jobs:
            job_id = job["id"]
            if job_id not in low:
                continue
            summary, evidence = low[job_id]
            candidate = cluster.ssh_cancel_eligible(job)
            findings.append({
                "kind": "idle", "candidate": candidate, "automaticCancel": candidate, "jobId": job_id,
                "jobName": job["name"],
                "title": "作业 CPU 低利用 #" + job_id,
                "text": summary + (CPU_CANCEL_ADVICE if candidate else CPU_REVIEW_ADVICE), "evidence": [evidence],
            })
        return findings, unverified, {"cpuSampling": counts}

    monitored = [job for job in jobs if job["owner"] == cluster.owner and job["state"] == "RUNNING"
                 and job["partition"] == cluster.test_partition]
    selected = monitored[:IDLE_JOB_LIMIT]
    findings, unavailable = _idle_candidates(cluster, selected)
    counts = {"idleChecked": len(selected), "idleMonitored": len(monitored), "idleUnavailable": len(unavailable)}
    return findings, unavailable | {job["id"] for job in monitored[IDLE_JOB_LIMIT:]}, counts


class Inspection:
    def __init__(self, store: Store, cluster: Cluster):
        self.store = store
        self.cluster = cluster
        self._snapshots = {page: {"items": [], "sampledAt": None, "status": "waiting"}
                           for page in ("jobs", "nodes", "alerts")}

    def view(self, page: InspectionPage) -> dict:
        snapshots = self._snapshots
        snapshot = snapshots[page]
        owner = self.cluster.owner
        with self.store.connection() as db:
            if page != "alerts":
                db.execute("BEGIN")
                count = db.execute("SELECT count(*) FROM inspection_alerts WHERE owner=? AND ended IS NULL",
                                   (owner,)).fetchone()[0]
                view = {**snapshot, "activeAlerts": count}
                if page == "jobs":
                    attention = []
                    for is_node in (True, False):
                        row = db.execute(
                            "SELECT body FROM inspection_alerts WHERE owner=? AND ended IS NULL "
                            "AND (json_extract(body,'$.kind')='node')=? ORDER BY id DESC LIMIT 1",
                            (owner, is_node),
                        ).fetchone()
                        if row:
                            attention.append(json.loads(row["body"]))
                    view["attention"] = {"status": snapshots["alerts"]["status"], "items": attention}
                return view
            db.execute("BEGIN")
            active = db.execute("SELECT * FROM inspection_alerts WHERE owner=? AND ended IS NULL ORDER BY id DESC",
                                (owner,)).fetchall()
            ended = db.execute("SELECT * FROM inspection_alerts WHERE owner=? AND ended IS NOT NULL "
                               "ORDER BY ended DESC, id DESC LIMIT 30", (owner,)).fetchall()
        checks = {
            kind: {key: snapshots[source].get(key) for key in ("status", "sampledAt", "counts")}
            for kind, source in (("cluster", "nodes"), ("jobs", "jobs"))
        }
        return {**snapshot, "checks": checks, "activeAlerts": len(active), "items": [
            {**json.loads(row["body"]), "id": row["id"], "firstSeen": row["opened"], "endedAt": row["ended"]}
            for row in active + ended
        ]}

    def mark_stale(self) -> None:
        self._snapshots = {page: {**snapshot, "status": "stale"} for page, snapshot in self._snapshots.items()}

    def _collect_source(self, page: InspectionPage, load: Callable[[], list[dict]], sampled_at: str,
                        count: Callable[[list[dict]], dict]) -> dict:
        try:
            items = load()
        except ClusterError as exc:
            return {**self._snapshots[page], "status": "stale", "error": str(exc)}
        return {"items": items, "sampledAt": sampled_at, "status": "ready", "counts": count(items)}

    def collect(self, now: datetime) -> list[dict]:
        sampled_at = now.isoformat(timespec="seconds")
        job_view = self._collect_source("jobs", self.cluster.jobs, sampled_at, job_status_counts)
        node_view = self._collect_source("nodes", self.cluster.nodes, sampled_at, node_status_counts)
        jobs = job_view["items"]
        checked_kinds = set()
        findings = []
        unverified_idle = set()
        if node_view["status"] == "ready":
            checked_kinds.add("node")
            findings.extend(node_findings([node for node in node_view["items"] if not node.get("maintenance")]))
        if job_view["status"] == "ready":
            if job_view["counts"]["queueOnly"]:
                active_ids = {job["id"] for job in jobs}
                history = [job for job in self._snapshots["jobs"]["items"]
                           if job["source"] == "sacct" and job["id"] not in active_ids]
                job_view["items"] = sorted(jobs + history, key=lambda job: job["updated"], reverse=True)
                job_view["status"] = "partial"
                if history:
                    job_view["error"] = "历史记账显示的是上次成功采集的数据"
            else:
                checked_kinds.add("job")
                findings.extend(job_findings(jobs))
            idle, unverified_idle, idle_counts = check_idle_jobs(self.cluster, jobs)
            checked_kinds.add("idle")
            findings.extend(idle)
            job_view["counts"].update(idle_counts)

        self._record_alerts(findings, jobs, checked_kinds, unverified_idle, sampled_at)
        status = "ready"
        if not checked_kinds:
            status = "stale"
        elif len(checked_kinds) < 3 or unverified_idle:
            status = "partial"
        alerts = {"status": status, "items": [],
                  "sampledAt": sampled_at if checked_kinds else self._snapshots["alerts"]["sampledAt"]}
        self._snapshots = {"jobs": job_view, "nodes": node_view, "alerts": alerts}
        return findings

    def _record_alerts(self, findings: list[dict], jobs: list[dict], checked_kinds: set[str],
                       unverified_idle: set[str], sampled_at: str) -> None:
        if not checked_kinds:
            return
        jobs_by_id = {job["id"]: job for job in jobs}
        detected = {}
        for item in findings:
            kind = item["kind"]
            if kind == "node":
                subject = [kind, item["node"]]
            else:
                job = jobs_by_id[item["jobId"]]
                subject = [kind, job["id"], job["owner"], job.get("submitted", "")]
                if kind == "idle":
                    subject.append(job["updated"])
            detected.setdefault(encode(subject), item)

        owner = self.cluster.owner
        with self.store.connection(True) as db:
            active = {row["subject"]: row for row in db.execute(
                "SELECT id, subject, body FROM inspection_alerts WHERE owner=? AND ended IS NULL", (owner,))}
            for subject, item in detected.items():
                if subject in active:
                    if self.cluster.read_only and item["kind"] == "idle":
                        row = active[subject]
                        body = json.loads(row["body"])
                        if bool(body.get("automaticCancel")) != item["automaticCancel"]:
                            body.update(candidate=item["candidate"], automaticCancel=item["automaticCancel"])
                            db.execute("UPDATE inspection_alerts SET body=? WHERE id=?", (encode(body), row["id"]))
                    continue
                self.store.keep_evidence(db, owner, item["evidence"])
                db.execute("INSERT INTO inspection_alerts(owner,subject,opened,body) VALUES(?,?,?,?)",
                           (owner, subject, sampled_at, encode(item)))
            for subject, row in active.items():
                if subject in detected:
                    continue
                kind, target, *identity = json.loads(subject)
                if kind not in checked_kinds:
                    continue
                if kind == "idle" and target in unverified_idle:
                    job = jobs_by_id[target]
                    if identity == [job["owner"], job.get("submitted", ""), job["updated"]]:
                        continue
                db.execute("UPDATE inspection_alerts SET ended=? WHERE id=?", (sampled_at, row["id"]))
