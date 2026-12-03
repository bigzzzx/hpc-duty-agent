"""Daily read-only inspection, retaining the evidence as it was collected."""
from __future__ import annotations

import json
import threading
from datetime import datetime

from .cluster import Cluster
from .inspection import check_idle_jobs, job_findings, job_status_counts, node_findings, node_status_counts
from .memory import incidents_from_report
from .settings import Settings
from .store import Store, encode


REPORT_SCOPE = "visible_cluster"


class Reports:
    def __init__(self, settings: Settings, store: Store, cluster: Cluster):
        self.settings = settings
        self.store = store
        self.cluster = cluster
        self.lock = threading.Lock()

    def list(self) -> list[dict]:
        with self.store.connection() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT body FROM reports WHERE owner=? ORDER BY day DESC", (self.cluster.owner,))]

    def dates(self) -> list[str]:
        with self.store.connection() as db:
            return [row[0] for row in db.execute("SELECT day FROM reports WHERE owner=? ORDER BY day DESC",
                                                 (self.cluster.owner,))]

    def get(self, day: str = "") -> dict | None:
        with self.store.connection() as db:
            row = db.execute("SELECT body FROM reports WHERE owner=? AND (day=? OR ?='') "
                             "ORDER BY day DESC LIMIT 1", (self.cluster.owner, day, day)).fetchone()
        return json.loads(row[0]) if row else None

    def generate(self, now: datetime | None = None) -> dict:
        when = (now or datetime.now(self.settings.timezone)).astimezone(self.settings.timezone)
        day = when.date().isoformat()
        owner = self.cluster.owner
        with self.lock:
            with self.store.connection() as db:
                existing = db.execute(
                    "SELECT body FROM reports WHERE owner=? AND day=? AND json_extract(body,'$.scope')=?",
                    (owner, day, REPORT_SCOPE),
                ).fetchone()
            if existing:
                return json.loads(existing[0])
            jobs = self.cluster.jobs()
            nodes = self.cluster.nodes()
            idle, _, idle_counts = check_idle_jobs(self.cluster, jobs)
            items = node_findings(nodes) + job_findings(jobs) + idle
            counts = job_status_counts(jobs)
            summary = (f"本次采集 {len(nodes)} 条可见节点分区记录和 {len(jobs)} 条可见作业记录。"
                       f"其中 {counts['running']} 条运行中、{counts['pending']} 条排队、{counts['failed'] or 0} 条异常。")
            if cpu := idle_counts.get("cpuSampling"):
                summary += (f"自动 CPU 巡检发现 {cpu['running']} 个运行中作业，"
                            f"取得 {cpu['sampled']} 个作业的采样，完成 {cpu['evaluated']} 个作业的区间判定。")
                if cpu["outsideAccount"]:
                    summary += f"当前 SSH 账号无法采样其他用户的 {cpu['outsideAccount']} 个作业。"
            else:
                summary += (f"检查 {idle_counts['idleChecked']}/{idle_counts['idleMonitored']} 个运行中的测试作业，"
                            "低利用判断仅覆盖登记齐全且有有效采样的作业。")
                if unavailable := idle_counts["idleUnavailable"]:
                    summary += f"其中 {unavailable} 个作业的采样或调度数据读取失败。"
            if counts["queueOnly"]:
                summary += "历史记账不可用，本次作业统计仅覆盖当前队列。"
            checks = {"cluster": node_status_counts(nodes), "jobs": {**counts, **idle_counts}}
            report = {"id": day, "date": day, "time": when.isoformat(timespec="seconds"),
                      "mode": self.cluster.mode, "scope": REPORT_SCOPE, "summary": summary,
                      "items": items, "checks": checks}
            with self.store.connection(True) as db:
                existing = db.execute(
                    "SELECT body FROM reports WHERE owner=? AND day=? AND json_extract(body,'$.scope')=?",
                    (owner, day, REPORT_SCOPE),
                ).fetchone()
                if existing:
                    return json.loads(existing[0])
                for item in items:
                    self.store.keep_evidence(db, owner, item["evidence"])
                db.execute("INSERT INTO reports VALUES(?,?,?) ON CONFLICT(owner,day) DO UPDATE SET body=excluded.body",
                           (owner, day, encode(report)))
                for case in incidents_from_report(report):
                    self.store.keep_incident(db, owner, case)
                self.store.audit(db, owner, day, "report_generated")
            return report

    def scheduled(self, now: datetime) -> None:
        local = now.astimezone(self.settings.timezone)
        if local.weekday() < 5 and local.time() >= self.settings.report_at:
            self.generate(local)
