"""SQLite business records. Each operation opens its own connection."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from .memory import DETAIL_LABELS, NAME, IncidentQuery, incident_from_result, incidents_from_report, sortable_time


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Problem(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Store:
    def __init__(self, home: Path):
        self.path = home / "operations.sqlite3"
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, title TEXT NOT NULL, updated TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS messages (
                    n INTEGER PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id), body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id), status TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS busy_session ON runs(session) WHERE status='running';
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT NOT NULL REFERENCES runs(id),
                    type TEXT NOT NULL, body TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS run_events ON events(run,seq);
                CREATE TABLE IF NOT EXISTS investigation_actions (
                    run TEXT NOT NULL REFERENCES runs(id), action TEXT NOT NULL, status TEXT NOT NULL,
                    body TEXT NOT NULL, PRIMARY KEY(run, action));
                CREATE TABLE IF NOT EXISTS evidence (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, body TEXT NOT NULL, digest TEXT NOT NULL,
                    status TEXT NOT NULL, receipt TEXT, detail TEXT, updated TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS audit (
                    seq INTEGER PRIMARY KEY, time TEXT NOT NULL, owner TEXT NOT NULL,
                    subject TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS reports (
                    owner TEXT NOT NULL, day TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(owner, day));
                CREATE TABLE IF NOT EXISTS job_archive (
                    account TEXT NOT NULL, job_id TEXT NOT NULL, job_owner TEXT NOT NULL,
                    submitted TEXT NOT NULL, ended TEXT NOT NULL, name TEXT NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY(account, job_id, job_owner, submitted));
                CREATE INDEX IF NOT EXISTS job_archive_recency ON job_archive(account, ended DESC);
                CREATE TABLE IF NOT EXISTS inspection_alerts (
                    id INTEGER PRIMARY KEY, owner TEXT NOT NULL, subject TEXT NOT NULL,
                    opened TEXT NOT NULL, ended TEXT, body TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS active_inspection_alert
                    ON inspection_alerts(owner, subject) WHERE ended IS NULL;
                CREATE TABLE IF NOT EXISTS investigation_skills (
                    owner TEXT NOT NULL, name TEXT NOT NULL, body TEXT, enabled INTEGER NOT NULL,
                    PRIMARY KEY(owner, name));
                CREATE TABLE IF NOT EXISTS account_preferences (
                    owner TEXT PRIMARY KEY, body TEXT NOT NULL, updated TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS incidents (
                    owner TEXT NOT NULL, id TEXT NOT NULL, category TEXT NOT NULL,
                    job TEXT NOT NULL, node TEXT NOT NULL COLLATE NOCASE, partition TEXT NOT NULL COLLATE NOCASE,
                    observed TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(owner, id));
                CREATE INDEX IF NOT EXISTS incident_recency ON incidents(owner, observed DESC, id);
                CREATE INDEX IF NOT EXISTS incident_category ON incidents(owner, category, observed DESC);
                CREATE INDEX IF NOT EXISTS incident_job ON incidents(owner, job, observed DESC);
                CREATE INDEX IF NOT EXISTS incident_node ON incidents(owner, node, observed DESC);
            """)
        self._backfill_incidents()

    @contextmanager
    def connection(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=8, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if db.in_transaction:
                db.commit()
        finally:
            db.close()

    def archive_jobs(self, account: str, jobs: list[dict]) -> None:
        terminal = {"COMPLETED", "CANCELLED", "FAILED", "TIMEOUT", "NODE_FAIL", "PREEMPTED",
                    "BOOT_FAIL", "DEADLINE", "OUT_OF_MEMORY", "REVOKED"}
        rows = [(account, j["id"], j["owner"], j["submitted"], j["ended"], j["name"], encode(j))
                for j in jobs if j.get("source") == "sacct" and j.get("ended") and j.get("state") in terminal
                and j.get("submitted") not in (None, "", "Unknown")]
        if rows:
            with self.connection(True) as db:
                db.executemany(
                    "INSERT INTO job_archive VALUES(?,?,?,?,?,?,?) "
                    "ON CONFLICT(account,job_id,job_owner,submitted) DO UPDATE SET "
                    "ended=excluded.ended,name=excluded.name,body=excluded.body "
                    "WHERE json_extract(excluded.body,'$.sampled_at') >= json_extract(job_archive.body,'$.sampled_at') "
                    "AND json_remove(excluded.body,'$.sampled_at')<>json_remove(job_archive.body,'$.sampled_at')",
                    rows,
                )

    def archived_job(self, account: str, job_id: str) -> dict | None:
        with self.connection() as db:
            row = db.execute("SELECT body FROM job_archive WHERE account=? AND job_id=? "
                             "ORDER BY submitted DESC, ended DESC LIMIT 1", (account, job_id)).fetchone()
        return json.loads(row[0]) if row else None

    def archived_jobs(self, account: str, query: str, cutoff: str, page: int) -> dict:
        query = query.strip().removeprefix("#")
        where = ("account=? AND ended<? AND (instr(lower(job_id), lower(?)) OR "
                 "instr(lower(name), lower(?)) OR instr(lower(job_owner), lower(?)))")
        args = (account, cutoff, query, query, query)
        with self.connection() as db:
            db.execute("BEGIN")
            total = db.execute("SELECT count(*) FROM job_archive WHERE " + where, args).fetchone()[0]
            page = min(page, max(1, (total + 9) // 10))
            rows = db.execute("SELECT body FROM job_archive WHERE " + where
                              + " ORDER BY ended DESC, job_id DESC, submitted DESC LIMIT 10 OFFSET ?",
                              (*args, (page - 1) * 10)).fetchall()
        return {"items": [json.loads(row[0]) for row in rows], "total": total, "page": page}

    @staticmethod
    def audit(db: sqlite3.Connection, owner: str, subject: str, action: str, detail: str = "") -> None:
        db.execute("INSERT INTO audit(time,owner,subject,action,detail) VALUES(?,?,?,?,?)",
                   (stamp(), owner, subject, action, detail))

    def _backfill_incidents(self) -> None:
        with self.connection(True) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] >= 1:
                return
            # The existing message and report bodies contain the original evidence references.
            for row in db.execute(
                "SELECT s.owner,m.session,m.body FROM messages m JOIN sessions s ON s.id=m.session "
                "WHERE json_extract(m.body,'$.kind')='result' ORDER BY m.n"
            ):
                case = incident_from_result(json.loads(row["body"]), row["session"])
                if case:
                    self.keep_incident(db, row["owner"], case)
            for row in db.execute("SELECT owner,body FROM reports ORDER BY day"):
                for case in incidents_from_report(json.loads(row["body"])):
                    self.keep_incident(db, row["owner"], case)
            db.execute("PRAGMA user_version=1")

    @staticmethod
    def _read_preferences(db: sqlite3.Connection, owner: str) -> dict[str, str]:
        row = db.execute("SELECT body FROM account_preferences WHERE owner=?", (owner,)).fetchone()
        return json.loads(row[0]) if row else {}

    def preferences(self, owner: str) -> dict[str, str]:
        with self.connection() as db:
            return self._read_preferences(db, owner)

    def save_preferences(self, owner: str, patch: dict[str, str | None], subject: str) -> dict[str, str]:
        for field, value in patch.items():
            if value is not None and not isinstance(value, str):
                raise Problem(422, "偏好字段或取值无效")
            if ((field == "detail" and (value is None or value in DETAIL_LABELS))
                    or (field == "partition" and (value is None or re.fullmatch(NAME, value)))):
                continue
            raise Problem(422, "偏好字段或取值无效")
        with self.connection(True) as db:
            preferences = self._read_preferences(db, owner)
            updated = preferences | {field: value for field, value in patch.items() if value is not None}
            for field, value in patch.items():
                if value is None:
                    updated.pop(field, None)
            if updated != preferences:
                db.execute("INSERT INTO account_preferences VALUES(?,?,?) ON CONFLICT(owner) DO UPDATE "
                           "SET body=excluded.body,updated=excluded.updated", (owner, encode(updated), stamp()))
                self.audit(db, owner, subject, "preferences_updated", encode(sorted(patch)))
            return updated

    @staticmethod
    def keep_incident(db: sqlite3.Connection, owner: str, case: dict) -> None:
        db.execute(
            "INSERT INTO incidents VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(owner,id) DO UPDATE "
            "SET node=excluded.node,partition=excluded.partition,observed=excluded.observed,body=excluded.body "
            "WHERE excluded.observed>=incidents.observed",
            (owner, case["id"], case["category"], case["jobId"], case["node"], case["partition"],
             sortable_time(case["time"]), encode(case)),
        )

    def find_incidents(self, owner: str, query: IncidentQuery) -> list[dict]:
        clauses = ["owner=?"]
        params = [owner]
        for condition, value in (
            ("category=?", query.category), ("job=?", query.job_id), ("node=?", query.node),
            ("partition=?", query.partition), ("job<>?", query.exclude_job),
        ):
            if value:
                clauses.append(condition)
                params.append(value)
        order = "observed DESC, id"
        if query.preferred_partition:
            order = "(partition=?) DESC, " + order
            params.append(query.preferred_partition)
        with self.connection() as db:
            rows = db.execute(
                "SELECT body FROM incidents WHERE " + " AND ".join(clauses) + " ORDER BY " + order + " LIMIT 5",
                params,
            )
            return [json.loads(row[0]) for row in rows]

    def recover(self) -> None:
        with self.connection(True) as db:
            for row in db.execute("SELECT id,owner FROM approvals WHERE status='executing'").fetchall():
                db.execute("UPDATE approvals SET status='unknown',detail=?,updated=? WHERE id=?",
                           ("服务中断，须只读核对回执", stamp(), row["id"]))
                self.audit(db, row["owner"], row["id"], "unknown")
            for row in db.execute("SELECT r.id,r.session,s.owner FROM runs r JOIN sessions s ON s.id=r.session "
                                  "WHERE r.status='running'").fetchall():
                run = row["id"]
                msg = "调查在服务重启时中断，可重新发起只读调查并查看已有审批单。"
                db.execute("INSERT INTO events(run,type,body) VALUES(?,?,?)",
                           (run, "error", encode({"message": msg})))
                db.execute("UPDATE runs SET status='error' WHERE id=?", (run,))
                db.execute("INSERT INTO messages(session,body) VALUES(?,?)",
                           (row["session"], encode({"kind": "note", "text": msg})))
                self.audit(db, row["owner"], run, "error", msg)
            for row in db.execute(
                "SELECT a.run,a.action,r.session,s.owner FROM investigation_actions a "
                "JOIN runs r ON r.id=a.run JOIN sessions s ON s.id=r.session WHERE a.status='running'"
            ).fetchall():
                self._save_investigation_action(db, row["owner"], row["session"], {
                    "kind": "investigation_action", "runId": row["run"], "action": row["action"],
                    "status": "interrupted", "text": "服务重启中断了这次补查。可转人工核查。",
                })

    def create_session(self, owner: str) -> dict:
        sid = uuid4().hex
        with self.connection(True) as db:
            db.execute("INSERT INTO sessions VALUES(?,?,?,?)", (sid, owner, "新建调查", stamp()))
        return {"id": sid, "title": "新建调查", "messages": []}

    def sessions(self, owner: str) -> list[dict]:
        with self.connection() as db:
            result = []
            for row in db.execute("SELECT * FROM sessions WHERE owner=? ORDER BY updated DESC,rowid DESC", (owner,)):
                messages = db.execute("SELECT body FROM messages WHERE session=? ORDER BY n", (row["id"],))
                result.append({"id": row["id"], "title": row["title"], "updatedAt": row["updated"],
                               "messages": [json.loads(m[0]) for m in messages]})
            return result

    def start(self, owner: str, sid: str, question: str) -> tuple[str, list]:
        with self.connection(True) as db:
            if not db.execute("SELECT 1 FROM sessions WHERE id=? AND owner=?", (sid, owner)).fetchone():
                raise Problem(404, "调查会话不存在")
            if db.execute("SELECT COUNT(*) FROM runs WHERE status='running'").fetchone()[0] >= 4:
                raise Problem(429, "当前调查较多，请稍后再试")
            rid = uuid4().hex
            try:
                db.execute("INSERT INTO runs VALUES(?,?,'running')", (rid, sid))
            except sqlite3.IntegrityError as exc:
                raise Problem(409, "当前会话已有调查正在进行") from exc
            history = [json.loads(row[0]) for row in db.execute(
                "SELECT body FROM messages WHERE session=? ORDER BY n", (sid,))]
            if not history:
                db.execute("UPDATE sessions SET title=? WHERE id=?", (question[:40], sid))
            db.execute("UPDATE sessions SET updated=? WHERE id=?", (stamp(), sid))
            db.execute("INSERT INTO messages(session,body) VALUES(?,?)",
                       (sid, encode({"kind": "user", "text": question})))
            self.audit(db, owner, rid, "run_started", sid)
            return rid, history

    @staticmethod
    def keep_evidence(db: sqlite3.Connection, owner: str, items: list[dict]) -> dict[str, str]:
        stored_ids = {}
        for item in items:
            record = dict(item)
            original = record.pop("id", None)
            if original:
                record["sourceId"] = original
            eid = hashlib.sha256(encode([owner, record]).encode()).hexdigest()
            record["id"] = eid
            db.execute("INSERT OR IGNORE INTO evidence VALUES(?,?,?)", (eid, owner, encode(record)))
            item["id"] = eid
            if original:
                stored_ids[original] = eid
        return stored_ids

    def emit(self, rid: str, event: str, payload: dict) -> None:
        with self.connection(True) as db:
            db.execute("INSERT INTO events(run,type,body) VALUES(?,?,?)", (rid, event, encode(payload)))

    def finish(self, owner: str, rid: str, sid: str, result: dict, error: bool = False) -> None:
        event = "error" if error else "final"
        with self.connection(True) as db:
            finding = result.get("finding", {})
            stored_ids = self.keep_evidence(db, owner, finding.get("evidence", []))
            for claim in finding.get("claims", []):
                claim["evidenceIds"] = [stored_ids[ref] for ref in claim["evidenceIds"]]
            self.keep_evidence(db, owner, result.get("partialEvidence", []))
            if result.get("kind") == "result":
                result["investigatedAt"] = stamp()
            case = incident_from_result(result, sid, rid)
            if case and not error:
                self.keep_incident(db, owner, case)
            msg = {"kind": "note", "text": result["message"]} if error else result
            db.execute("INSERT INTO messages(session,body) VALUES(?,?)", (sid, encode(msg)))
            db.execute("UPDATE runs SET status=? WHERE id=?", (event, rid))
            db.execute("INSERT INTO events(run,type,body) VALUES(?,?,?)", (rid, event, encode(result)))
            self.audit(db, owner, rid, event, result.get("kind", ""))

    def claim_investigation_action(self, owner: str, rid: str, action: str) -> tuple[dict, dict | None]:
        with self.connection(True) as db:
            run = db.execute("SELECT r.session,r.status FROM runs r JOIN sessions s ON s.id=r.session "
                             "WHERE r.id=? AND s.owner=?", (rid, owner)).fetchone()
            if not run:
                raise Problem(404, "调查不存在")
            final = db.execute("SELECT body FROM events WHERE run=? AND type='final' "
                               "ORDER BY seq DESC LIMIT 1", (rid,)).fetchone()
            result = json.loads(final[0]) if final else {}
            if run["status"] != "final" or action not in result.get("followUp", {}).get("actions", []):
                raise Problem(409, "这次调查尚未结束，或没有这个补查选项")
            previous = db.execute("SELECT body FROM investigation_actions WHERE run=? AND action=?",
                                  (rid, action)).fetchone()
            if previous:
                return result, json.loads(previous[0])
            pending = {"kind": "investigation_action", "runId": rid, "action": action, "status": "running",
                       "text": "该操作正在记录。"}
            db.execute("INSERT INTO investigation_actions VALUES(?,?,?,?)", (rid, action, "running", encode(pending)))
            if action == "human_review":
                extra = db.execute("SELECT body FROM investigation_actions WHERE run=? AND action='earlier_log' "
                                   "AND status='complete'", (rid,)).fetchone()
                if extra:
                    result["supplementalEvidence"] = json.loads(extra[0]).get("evidence", [])
            return result, None

    def finish_investigation_action(self, owner: str, result: dict) -> dict:
        with self.connection(True) as db:
            row = db.execute("SELECT a.body,a.status,r.session FROM investigation_actions a "
                             "JOIN runs r ON a.run=r.id JOIN sessions s ON s.id=r.session "
                             "WHERE a.run=? AND a.action=? AND s.owner=?",
                             (result["runId"], result["action"], owner)).fetchone()
            if not row:
                raise Problem(404, "补查记录不存在")
            if row["status"] != "running":
                return json.loads(row["body"])
            if result["action"] == "earlier_log":
                self.keep_evidence(db, owner, result.get("evidence", []))
            self._save_investigation_action(db, owner, row["session"], result)
            return result

    def _save_investigation_action(self, db: sqlite3.Connection, owner: str, session: str, result: dict) -> None:
        packed = encode(result)
        db.execute("UPDATE investigation_actions SET status=?,body=? WHERE run=? AND action=?",
                   (result["status"], packed, result["runId"], result["action"]))
        db.execute("INSERT INTO messages(session,body) VALUES(?,?)", (session, packed))
        db.execute("UPDATE sessions SET updated=? WHERE id=?", (stamp(), session))
        self.audit(db, owner, result["runId"], "investigation_" + result["action"], result["status"])

    def events(self, owner: str, rid: str, after: int) -> tuple[list[dict], bool]:
        with self.connection() as db:
            run = db.execute("SELECT r.status FROM runs r JOIN sessions s ON s.id=r.session "
                             "WHERE r.id=? AND s.owner=?", (rid, owner)).fetchone()
            if not run:
                raise Problem(404, "调查不存在")
            rows = db.execute("SELECT seq,type,body FROM events WHERE run=? AND seq>? ORDER BY seq",
                              (rid, after))
            return ([{"seq": r[0], "type": r[1], "payload": json.loads(r[2])} for r in rows],
                    run[0] != "running")
