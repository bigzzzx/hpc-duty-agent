"""An immutable proposal is claimed once, before crossing the Slurm boundary."""
from __future__ import annotations

import hashlib
import json
import shlex
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from .cluster import Cluster, ClusterError, DispatchUncertain
from .store import Problem, Store, encode, stamp


class Approvals:
    def __init__(self, store: Store, cluster: Cluster):
        self.store = store
        self.cluster = cluster
        self.owner = cluster.owner
        self._review_lock = threading.Lock()

    def _require_writable(self, kind: str = "submit") -> None:
        if self.cluster.read_only and not (kind == "cancel" and self.cluster.ssh_test_cancel):
            raise Problem(403, "SSH 模式只提供集群查询与日志调查")

    def create(self, *, name: str, cpus: int, mem: int, minutes: int,
               origin: str = "", review_thread: str = "") -> dict:
        self._require_writable()
        if origin and not any((j["id"], j["owner"]) == (origin, self.owner) for j in self.cluster.jobs()):
            raise Problem(404, "来源作业不属于当前执行账号或不在可见范围")
        operation = uuid4().hex
        script = self.cluster.script(name, cpus, mem, minutes)
        return self._save(operation, "submit", self.cluster.submit_command(operation), {
            "name": name, "cpus": cpus, "mem": mem, "minutes": minutes, "origin": origin,
            "script": script, "reviewThread": review_thread,
        })

    def propose_cancel(self, job_id: str, *, suggested_by_inspection: bool = False) -> dict:
        self._require_writable("cancel")
        candidate = self.cluster.idle_candidate(job_id, fresh=not suggested_by_inspection)
        if not candidate:
            if self.cluster.ssh_test_cancel:
                raise Problem(409, "当前作业未满足测试取消范围或缺少有效低利用采样")
            raise Problem(409, "当前作业缺少有效的测试登记或连续低利用证据")
        self.expire()
        fields = {
            "name": f"取消测试作业 #{job_id}", "jobId": job_id, "script": "",
            "identity": candidate["identity"], "evidence": candidate["evidence"],
        }
        if candidate.get("recommendation"):
            fields["recommendation"] = candidate["recommendation"]
        if suggested_by_inspection:
            fields["suggestedByInspection"] = True
        return self._save(uuid4().hex, "cancel", self.cluster.cancel_command(job_id), fields)

    def _save(self, operation: str, kind: str, argv: list[str], fields: dict) -> dict:
        expires = datetime.now(timezone.utc) + timedelta(minutes=30)
        body = {**fields, "id": operation, "kind": kind, "owner": self.owner,
                "mode": self.cluster.mode, "partition": self.cluster.test_partition,
                "workdir": str(self.cluster.workdir), "argv": argv, "command": shlex.join(argv),
                "execution": self.cluster.execution_context(),
                "createdAt": stamp(), "expiresAt": expires.isoformat(timespec="seconds")}
        with self.store.connection(True) as db:
            if kind == "cancel":
                existing = db.execute(
                    "SELECT id FROM approvals WHERE owner=? AND json_extract(body,'$.kind')='cancel' "
                    "AND json_extract(body,'$.identity')=? AND (? OR status IN ('pending','executing','unknown','succeeded')) "
                    "ORDER BY rowid DESC LIMIT 1",
                    (self.owner, encode(body["identity"]), fields.get("suggestedByInspection", False)),
                ).fetchone()
                if existing:
                    return self._read(db, existing[0])
                self.store.keep_evidence(db, self.owner, body["evidence"])
            packed = encode(body)
            digest = hashlib.sha256(packed.encode()).hexdigest()
            db.execute("INSERT INTO approvals VALUES(?,?,?,?, 'pending',NULL,NULL,?)",
                       (operation, self.owner, packed, digest, stamp()))
            self.store.audit(db, self.owner, operation, "proposed", digest)
        return self.get(operation)

    def _read(self, db: sqlite3.Connection, aid: str) -> dict:
        row = db.execute("SELECT * FROM approvals WHERE id=? AND owner=?", (aid, self.owner)).fetchone()
        if not row:
            raise Problem(404, "审批单不存在")
        if hashlib.sha256(row["body"].encode()).hexdigest() != row["digest"]:
            raise Problem(409, "冻结内容校验失败")
        return {**json.loads(row["body"]), "digest": row["digest"], "status": row["status"],
                "receipt": row["receipt"], "detail": row["detail"], "updatedAt": row["updated"]}

    def expire(self) -> None:
        with self.store.connection(True) as db:
            for row in db.execute("SELECT id FROM approvals WHERE owner=? AND status='pending' "
                                  "AND json_extract(body,'$.expiresAt')<=?", (self.owner, stamp())).fetchall():
                db.execute("UPDATE approvals SET status='expired',updated=? WHERE id=?", (stamp(), row[0]))
                self.store.audit(db, self.owner, row[0], "expired")

    def get(self, aid: str) -> dict:
        self.expire()
        with self.store.connection() as db:
            return self._read(db, aid)

    def list(self) -> list[dict]:
        self.expire()
        with self.store.connection() as db:
            return [self._read(db, r[0]) for r in db.execute(
                "SELECT id FROM approvals WHERE owner=? ORDER BY rowid DESC", (self.owner,))]

    def decide(self, aid: str, digest: str, decision: str, role: str) -> dict:
        self._require_writable("cancel")
        if decision not in ("approve", "reject"):
            raise Problem(422, "审批决定无效")
        self.expire()
        with self.store.connection(True) as db:
            item = self._read(db, aid)
            self._require_writable(item["kind"])
            required = "admin" if item["kind"] == "cancel" else "user"
            if role != required:
                raise Problem(403, "此操作需要管理员审批" if required == "admin" else "个人提交需由本人审批")
            if digest != item["digest"]:
                raise Problem(409, "审批版本已变化，请重新审阅")
            if item["status"] != "pending":
                return item
            if item["expiresAt"] <= stamp():
                raise Problem(409, "审批单已过期")
            if decision == "approve":
                current = self.cluster.execution_context()
                previous = item.get("execution", current if self.cluster.mode == "demo" else None)
                command = (self.cluster.submit_command(aid) if item["kind"] == "submit"
                           else self.cluster.cancel_command(item["jobId"]))
                if (item["workdir"], item["partition"], item["mode"], previous, item["argv"]) != (
                        str(self.cluster.workdir), self.cluster.test_partition, self.cluster.mode, current, command):
                    raise Problem(409, "执行环境或命令发生变化，请重新申请")
            next_state = "executing" if decision == "approve" else "rejected"
            db.execute("UPDATE approvals SET status=?,updated=? WHERE id=?", (next_state, stamp(), aid))
            self.store.audit(db, self.owner, aid, next_state, role + " " + digest)

        if decision == "approve":
            receipt = None
            try:
                if item["kind"] == "submit":
                    receipt = self.cluster.submit(item["script"], aid)
                else:
                    receipt = self.cluster.cancel(item["jobId"], aid, expected_identity=item["identity"])
                status, detail = "succeeded", "模拟执行已记录" if self.cluster.mode == "demo" else "调度器已受理"
            except DispatchUncertain as exc:
                status, detail = "unknown", str(exc)
            except ClusterError as exc:
                status, detail = "failed", str(exc)
            except Exception:
                status, detail = "unknown", "执行边界发生未确认异常，须核对回执"
            with self.store.connection(True) as db:
                db.execute("UPDATE approvals SET status=?,receipt=?,detail=?,updated=? WHERE id=?",
                           (status, receipt, detail, stamp(), aid))
                self.store.audit(db, self.owner, aid, status, receipt or detail)
        result = self.get(aid)
        self.sync_review(result)
        return result

    def sync_review(self, item: dict) -> None:
        if not item.get("reviewThread") or item["status"] in ("pending", "executing"):
            return
        from .agent import resume_review
        with self._review_lock:
            with self.store.connection() as db:
                if db.execute("SELECT 1 FROM audit WHERE subject=? AND action='review_resumed'",
                              (item["id"],)).fetchone():
                    return
            try:
                resume_review(self.store.path.parent, item["reviewThread"], item["status"])
            except Exception:
                return  # The timer retries checkpoint delivery without repeating the cluster operation.
            with self.store.connection(True) as db:
                self.store.audit(db, self.owner, item["id"], "review_resumed")

    def reconcile(self, aid: str) -> dict:
        self._require_writable("cancel")
        item = self.get(aid)
        self._require_writable(item["kind"])
        if item["status"] != "unknown":
            return item
        if item["kind"] == "cancel" and self.cluster.mode != "demo":
            # A job disappearing does not establish who cancelled it.
            return item
        if self.cluster.mode == "live" and item.get("execution") != self.cluster.execution_context():
            raise Problem(409, "须在发起时的 Slurm 环境核对回执")
        receipt = self.cluster.reconcile(aid)
        if receipt:
            with self.store.connection(True) as db:
                changed = db.execute("UPDATE approvals SET status='succeeded',receipt=?,detail=?,updated=? "
                                     "WHERE id=? AND status='unknown'",
                                     (receipt, "只读对账找到匹配记录", stamp(), aid)).rowcount
                if changed:
                    self.store.audit(db, self.owner, aid, "reconciled", receipt)
        return self.get(aid)
