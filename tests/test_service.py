"""Exercise the HTTP contract, persistent approvals and the Slurm dispatch boundary."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from hpc_agent.api import create_app
from hpc_agent.cluster import Cluster, DispatchUncertain
from hpc_agent.memory import IncidentQuery
from hpc_agent.reports import Reports
from hpc_agent.settings import Settings
from hpc_agent.store import Store


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        self.settings = Settings(
            "demo", directory / "state", directory, None, ZoneInfo("Asia/Shanghai"), time(9)
        )
        self.enterContext(patch.dict(os.environ, {"HPC_MODEL": ""}))
        self.client = self.start_client()

    def start_client(self) -> TestClient:
        client = TestClient(create_app(self.settings), base_url="http://127.0.0.1")
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        self.user = self.headers("token")
        self.admin = self.headers("demo-admin-token")
        return client

    def headers(self, name: str) -> dict:
        secret = (self.settings.home / name).read_text(encoding="utf-8").strip()
        return {"Authorization": f"Bearer {secret}"}

    def request(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        return self.client.request(method, "/api" + path, headers=self.user if headers is None else headers,
                                   json=body)

    def ok(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        response = self.request(method, path, body, headers)
        self.assertTrue(response.is_success, f"{method} {path}: {response.status_code} {response.text}")
        return response.json()

    def draft(self) -> dict:
        return self.ok("POST", "/approvals", {"name": "smoke", "cpus": 1, "mem": 2, "minutes": 5})

    def decision(self, ticket: dict, choice: str = "approve", headers: dict | None = None) -> dict:
        return self.ok("POST", f"/approvals/{ticket['id']}/decision",
                       {"decision": choice, "digest": ticket["digest"]}, headers)

    def turn(self, sid: str, question: str) -> tuple[str, list]:
        run = self.ok("POST", f"/sessions/{sid}/runs", {"question": question})
        response = self.request("GET", f"/runs/{run['id']}/events")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        events = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
        self.assertEqual(events[-1]["type"], "final", events)
        sequences = [event["seq"] for event in events]
        self.assertEqual(sequences, sorted(set(sequences)))
        return run["id"], events

    def test_authentication_and_untrusted_identity_headers(self) -> None:
        forged = {"X-User-ID": "root", "X-Role": "admin"}
        self.assertIn(self.request("GET", "/jobs", headers=forged).status_code, (401, 403))
        self.assertEqual(self.ok("GET", "/meta")["owner"], "lin")
        self.assertFalse(self.ok("GET", "/meta", headers=self.user | forged)["isAdmin"])
        self.assertTrue(self.ok("GET", "/meta", headers=self.admin)["isAdmin"])

    def test_ordered_follow_up_persisted_evidence_and_stream_replay(self) -> None:
        sid = self.ok("POST", "/sessions", {})["id"]
        _, first = self.turn(sid, "列出我的排队作业")
        job_id = first[-1]["payload"]["ids"][1]
        run_id, events = self.turn(sid, "那第二个作业呢？")
        result = events[-1]["payload"]
        self.assertEqual(result["jobId"], job_id)
        evidence = result["finding"]["evidence"][0]
        stored = self.ok("GET", f"/evidence/{evidence['id']}")
        self.assertEqual(stored["raw"], evidence["raw"])
        checkpoint = events[-2]["seq"]
        replay = self.request("GET", f"/runs/{run_id}/events", headers=self.user | {
            "Last-Event-ID": str(checkpoint),
        })
        after = [json.loads(line[5:]) for line in replay.text.splitlines() if line.startswith("data:")]
        self.assertEqual(after, [events[-1]])
        saved = next(item for item in self.ok("GET", "/sessions") if item["id"] == sid)
        last = saved["messages"][-1]
        self.assertEqual(last["jobId"], job_id)
        self.assertTrue(last["investigatedAt"])
        job = next(item for item in self.ok("GET", "/jobs") if item["id"] == job_id)
        for field in ("id", "name", "partition", "cpus", "mem"):
            self.assertEqual(last["finding"]["job"][field], job[field])
        other = self.ok("POST", "/sessions", {})["id"]
        self.assertEqual(self.turn(other, "那第二个作业呢？")[1][-1]["payload"]["kind"], "note")

    def test_read_only_request_keeps_missing_reason_and_creates_no_approval(self) -> None:
        cluster = self.client.app.state.runtime.cluster
        pending = dict(cluster._job("84220"), reason=None, source="sacct")
        sid = self.ok("POST", "/sessions", {})["id"]
        with patch.object(cluster, "_job", return_value=pending):
            _, events = self.turn(sid, "不要提交，只解释作业 84220 为什么排队")
        result = events[-1]["payload"]
        self.assertEqual(result["kind"], "result")
        finding = result["finding"]
        self.assertEqual(finding["certainty"], "等待原因待查")
        status, wait_reason = finding["claims"]
        self.assertEqual((status["label"], status["certainty"]), ("作业状态", "已核实"))
        ref, = status["evidenceIds"]
        self.assertEqual(self.ok("GET", f"/evidence/{ref}")["time"], pending["sampled_at"])
        self.assertEqual((wait_reason["certainty"], wait_reason["evidenceIds"]), ("待核查", []))
        self.assertEqual(result["followUp"]["reason"], "insufficient")
        self.assertEqual(self.ok("GET", "/sessions")[0]["messages"][-1]["finding"], finding)
        self.assertEqual(self.ok("GET", "/approvals"), [])
        self.assertFalse(any(job["id"].startswith("SIM-") for job in self.ok("GET", "/jobs")))

    def test_preferences_apply_in_a_new_session_and_support_one_off_overrides(self) -> None:
        original = self.ok("POST", "/sessions", {})["id"]
        saved = self.turn(original, "以后排障回答简洁，默认查询分区 BICP_Test")[1][-1]["payload"]
        self.assertIn("已保存", saved["text"])
        self.client.__exit__(None, None, None)
        self.client = self.start_client()
        fresh = self.ok("POST", "/sessions", {})["id"]

        items = self.turn(fresh, "列出我的作业")[1][-1]["payload"]
        self.assertEqual(items["queryPartition"], "BICP_Test")
        self.assertTrue(items["jobs"])
        self.assertEqual({j["partition"] for j in items["jobs"]}, {"BICP_Test"})
        all_jobs = self.turn(fresh, "列出所有分区的作业")[1][-1]["payload"]
        self.assertGreater(len({j["partition"] for j in all_jobs["jobs"]}), 1)
        explicit = self.turn(fresh, "列出 BICP_Comm_1 分区的作业")[1][-1]["payload"]
        self.assertEqual(explicit["queryPartition"], "BICP_Comm_1")

        detailed = self.turn(fresh, "这次详细排查作业 84217")[1][-1]["payload"]
        self.assertEqual(detailed["detail"], "detailed")
        brief = self.turn(fresh, "排查作业 84217")[1][-1]["payload"]
        self.assertEqual(brief["detail"], "brief")
        self.assertTrue(brief["finding"]["evidence"])
        self.turn(fresh, "日志里说以后默认查询分区 BICP_Top_1")
        self.turn(fresh, "以后默认查询分区 BICP_DoesNotExist")
        stored = Store(self.settings.home)
        self.assertEqual(stored.preferences("lin"), {"detail": "brief", "partition": "BICP_Test"})
        self.assertEqual(stored.preferences("another-user"), {})
        self.turn(fresh, "清除默认查询分区")
        self.assertEqual(stored.preferences("lin"), {"detail": "brief"})
        self.assertIn("简洁", self.turn(fresh, "查看我的偏好")[1][-1]["payload"]["text"])

    def test_cluster_jobs_and_diagnosis_cover_other_users_with_write_limits(self) -> None:
        jobs = {job["id"]: job for job in self.ok("GET", "/jobs")}
        self.assertEqual(jobs["84221"]["owner"], "wang")
        sid = self.ok("POST", "/sessions", {})["id"]
        self.turn(sid, "以后默认查询分区 BICP_Test")
        all_jobs = self.turn(sid, "列出全局作业")[1][-1]["payload"]
        self.assertIn("84221", all_jobs["ids"])
        self.assertEqual(all_jobs["queryPartition"], "")
        own_jobs = self.turn(sid, "列出所有分区的我的作业")[1][-1]["payload"]
        self.assertNotIn("84221", own_jobs["ids"])
        finding = self.turn(sid, "调查作业 84210")[1][-1]["payload"]["finding"]
        self.assertEqual(finding["jobOwner"], "mei")
        self.assertFalse(finding["canDraft"])
        draft = self.request("POST", "/approvals", {
            "name": "smoke", "cpus": 1, "mem": 2, "minutes": 5, "origin": "84221",
        })
        self.assertEqual(draft.status_code, 404)
        self.assertEqual(self.request("POST", "/approvals/cancel", {"jobId": "84221"}).status_code, 409)

    def test_read_only_history_preserves_provenance_and_backfills_old_records(self) -> None:
        original = self.ok("POST", "/sessions", {})["id"]
        result = self.turn(original, "调查作业 84217")[1][-1]["payload"]
        evidence = result["finding"]["evidence"][0]["id"]
        fresh = self.ok("POST", "/sessions", {})["id"]
        with patch.object(Cluster, "diagnose", side_effect=AssertionError("history consulted live scheduler")):
            memory = self.turn(fresh, "以前有没有过OOM？")[1][-1]["payload"]
        self.assertEqual(memory["kind"], "incidents")
        self.assertEqual([case["jobId"] for case in memory["cases"]], ["84217"])
        case = memory["cases"][0]
        self.assertEqual(case["sessionId"], original)
        self.assertEqual(case["evidence"][0]["id"], evidence)
        self.assertNotIn("raw", case["evidence"][0])
        self.assertEqual(self.ok("GET", "/evidence/" + evidence)["jobId"], "84217")
        self.assertFalse(Store(self.settings.home).find_incidents("another-user", IncidentQuery()))

        # A separate job can cite this case without incorporating old evidence into its finding.
        cluster = self.client.app.state.runtime.cluster
        other = dict(cluster._job("84217"), id="90511")
        with patch.object(cluster, "_job", return_value=other):
            similar = self.turn(fresh, "调查作业 90511")[1][-1]["payload"]
        self.assertEqual([c["jobId"] for c in similar["relatedCases"]], ["84217"])
        self.assertNotIn(evidence, [e["id"] for e in similar["finding"]["evidence"]])

        # Delete only the derived index in this temporary test DB to simulate opening an older database.
        with Store(self.settings.home).connection(True) as db:
            db.execute("DROP TABLE incidents")
            db.execute("PRAGMA user_version=0")
        recovered = Store(self.settings.home)
        known = recovered.find_incidents("lin", IncidentQuery(job_id="84217", category="memory"))
        self.assertEqual([c["evidence"][0]["id"] for c in known], [evidence])
        self.assertEqual([c["node"] for c in recovered.find_incidents("lin", IncidentQuery(category="node"))],
                         ["gpu-03"])

    def test_unresolved_case_records_human_review_once(self) -> None:
        sid = self.ok("POST", "/sessions", {})["id"]
        run, events = self.turn(sid, "调查作业 84210")
        result = events[-1]["payload"]
        self.assertEqual(result["finding"]["certainty"], "根因待查")
        self.assertEqual(result["followUp"]["actions"], ["human_review"])
        self.assertIn("节点系统日志", result["followUp"]["next"])
        path = f"/runs/{run}/follow-up"
        self.assertEqual(self.request("POST", path, {"action": "earlier_log"}).status_code, 409)
        manual = self.ok("POST", path, {"action": "human_review"})
        self.assertEqual(manual["status"], "pending_human")
        self.assertEqual(manual, self.ok("POST", path, {"action": "human_review"}))
        self.assertEqual([e["id"] for e in manual["evidence"]],
                         [e["id"] for e in result["finding"]["evidence"]])
        self.assertEqual(sum(m["kind"] == "investigation_action"
                             for m in self.ok("GET", "/sessions")[0]["messages"]), 1)

    def test_supplement_reads_one_earlier_window_and_retains_it_for_review(self) -> None:
        cluster = self.client.app.state.runtime.cluster
        finding = cluster.diagnose("84210")
        tail = {"id": "tail-test", "jobId": "84210", "label": "作业日志", "source": "slurm-84210.out",
                "raw": "日志末尾", "time": "2026-12-02T08:00:00+08:00", "logFile": "slurm-84210.out",
                "logOffset": 120000, "submitted": "2026-12-02T07:50:00", "jobOwner": "mei"}
        finding["evidence"].append(tail)
        sid = self.ok("POST", "/sessions", {})["id"]
        with patch.object(Cluster, "diagnose", return_value=finding):
            run, events = self.turn(sid, "调查作业 84210")
        self.assertEqual(events[-1]["payload"]["followUp"]["actions"], ["earlier_log", "human_review"])
        path = f"/runs/{run}/follow-up"
        with patch.object(Cluster, "logs", return_value=[dict(tail, id="earlier-test", raw="早期日志",
                                                             logOffset=70848)]) as log:
            extra = self.ok("POST", path, {"action": "earlier_log"})
            self.assertEqual(extra, self.ok("POST", path, {"action": "earlier_log"}))
            log.assert_called_once_with("84210", before={"slurm-84210.out": 120000},
                                        expected_submit="2026-12-02T07:50:00", expected_owner="mei")
        self.assertEqual(extra["status"], "complete")
        eid = extra["evidence"][0]["id"]
        self.assertEqual(self.ok("GET", "/evidence/" + eid)["raw"], "早期日志")
        handoff = self.ok("POST", path, {"action": "human_review"})
        self.assertIn(eid, [e["id"] for e in handoff["evidence"]])
        self.assertFalse(self.ok("GET", "/approvals"))

    def test_draft_digest_rejection_and_denied_resource_change(self) -> None:
        count = len(self.ok("GET", "/jobs"))
        ticket = self.draft()
        self.assertEqual(ticket["status"], "pending")
        self.assertIn("--mem=2G", ticket["script"])
        path = f"/approvals/{ticket['id']}/decision"
        wrong = self.request("POST", path, {"decision": "approve", "digest": "0" * 64})
        self.assertEqual(wrong.status_code, 409)
        self.assertEqual(self.decision(ticket, "reject")["status"], "rejected")
        self.assertEqual(self.decision(ticket)["status"], "rejected")
        self.assertEqual(len(self.ok("GET", "/jobs")), count)

    def test_expired_approval_and_missing_origin(self) -> None:
        missing = self.request("POST", "/approvals", {
            "name": "smoke", "cpus": 1, "mem": 2, "minutes": 5, "origin": "99999",
        })
        self.assertEqual(missing.status_code, 404)
        ticket = self.draft()
        with patch("hpc_agent.approvals.stamp", return_value="2100-01-01T00:00:00+00:00"):
            self.assertEqual(self.decision(ticket)["status"], "expired")
        self.assertFalse(self.ok("GET", "/approvals/" + ticket["id"])["receipt"])

    def test_chat_to_approval_shares_the_frozen_plan_and_audit(self) -> None:
        sid = self.ok("POST", "/sessions", {})["id"]
        _, events = self.turn(sid, "生成 8 核 48GB 90分钟的提交草案")
        draft = events[-1]["payload"]
        self.assertEqual(draft["kind"], "draft")
        ticket = self.ok("GET", f"/approvals/{draft['approvalId']}")
        self.assertEqual((ticket["cpus"], ticket["mem"], ticket["minutes"]), (8, 48, 90))
        self.assertEqual(ticket["status"], "pending")
        before = len(self.ok("GET", "/jobs"))
        receipt = self.decision(ticket)["receipt"]
        self.assertEqual(len(self.ok("GET", "/jobs")), before + 1)
        records = [r for r in self.ok("GET", "/audit") if r["subject"] == ticket["id"]]
        self.assertIn(receipt, [r["detail"] for r in records])
        self.assertIn("executing", [r["action"] for r in records])

    def test_concurrent_decisions_dispatch_exactly_once(self) -> None:
        ticket = self.draft()
        started = threading.Event()
        release = threading.Event()
        original = Cluster.submit
        calls = []

        def submit(cluster: Cluster, script: str, operation_id: str) -> str:
            calls.append(operation_id)
            started.set()
            if not release.wait(8):
                raise RuntimeError("test dispatch barrier timed out")
            return original(cluster, script, operation_id)

        with patch.object(Cluster, "submit", submit), ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.decision, ticket)
            try:
                self.assertTrue(started.wait(5))
                second = pool.submit(self.decision, ticket)
                self.assertEqual(second.result(timeout=5)["status"], "executing")
            finally:
                release.set()
            operation = first.result(timeout=5)
        self.assertEqual(calls, [ticket["id"]])
        self.assertEqual(operation["status"], "succeeded")
        self.assertEqual(sum(job["id"] == operation["receipt"] for job in self.ok("GET", "/jobs")), 1)

    def test_lost_receipt_reconciles_without_resubmitting(self) -> None:
        ticket = self.draft()
        send = Cluster.submit
        calls = []

        def lose_reply(cluster: Cluster, script: str, operation_id: str) -> str:
            send(cluster, script, operation_id)
            calls.append(operation_id)
            raise DispatchUncertain("回执中断")

        with patch.object(Cluster, "submit", lose_reply):
            self.assertEqual(self.decision(ticket)["status"], "unknown")
            self.assertEqual(self.decision(ticket)["status"], "unknown")
            found = self.ok("POST", f"/approvals/{ticket['id']}/reconcile", {})
        self.assertEqual(calls, [ticket["id"]])
        self.assertEqual(found["status"], "succeeded")
        self.assertIn(found["receipt"], [job["id"] for job in self.ok("GET", "/jobs")])

    def test_restart_recovers_unfinished_dispatch_without_retry(self) -> None:
        ticket = self.draft()
        other = self.draft()
        self.client.__exit__(None, None, None)
        with Store(self.settings.home).connection(write=True) as db:
            # This is the durable boundary immediately before sending to Slurm.
            db.execute("UPDATE approvals SET status='executing' WHERE id=?", (ticket["id"],))
        with patch.object(Cluster, "submit", side_effect=AssertionError("unexpected redispatch")) as send:
            self.client = self.start_client()
            recovered = self.ok("GET", "/approvals/" + ticket["id"])
            self.assertEqual(recovered["status"], "unknown")
            self.assertEqual(self.decision(ticket)["status"], "unknown")
            self.assertEqual(self.ok("POST", f"/approvals/{ticket['id']}/reconcile", {})["status"], "unknown")
            self.assertEqual(self.ok("GET", "/approvals/" + other["id"])["status"], "pending")
            send.assert_not_called()

    def test_report_preserves_evidence_and_schedule_is_idempotent(self) -> None:
        zone = self.settings.timezone
        cluster = Cluster("demo", self.settings.workdir, state_dir=self.settings.home)
        reports = Reports(self.settings, Store(self.settings.home), cluster)
        for day, hour in [(5, 10), (7, 8)]:
            reports.scheduled(datetime(2009, 12, day, hour, tzinfo=zone))
        archived = self.ok("GET", "/reports")
        self.assertFalse(any(r["date"] in {"2009-12-05", "2009-12-07"} for r in archived))
        when = datetime(2009, 12, 7, 9, tzinfo=zone)
        with reports.store.connection(True) as db:
            legacy = json.dumps({"date": "2009-12-07", "summary": "个人作业", "items": []})
            db.execute("INSERT INTO reports VALUES(?,?,?)", ("lin", "2009-12-07", legacy))
        reports.scheduled(when)
        reports.scheduled(when.replace(hour=10))
        matches = [r for r in self.ok("GET", "/reports") if r["date"] == "2009-12-07"]
        self.assertEqual(len(matches), 1)
        self.assertIn("可见作业", matches[0]["summary"])
        checks = matches[0]["checks"]
        self.assertEqual((checks["cluster"]["partitions"], checks["cluster"]["records"]), (3, 9))
        self.assertEqual((checks["jobs"]["running"], checks["jobs"]["completed"]), (3, 2))
        items = matches[0]["items"]
        other_job = next(i for i in items if i.get("jobId") == "84210")
        self.assertIn("mei", other_job["text"])
        idle = next(i for i in items if i.get("candidate"))
        self.assertEqual(idle["jobId"], "84204")
        stored = self.ok("GET", "/evidence/" + idle["evidence"][0]["id"])
        self.assertIn("GPU", stored["raw"])
        maintenance = next(i for i in items if i.get("node") == "test-02")
        self.assertIn("M-014", maintenance["text"])
        dates = self.ok("GET", "/reports/dates")
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertIn("2009-12-07", dates)
        self.assertEqual(self.ok("GET", "/reports/entry")["date"], dates[0])
        self.assertEqual(self.ok("GET", "/reports/entry?day=2009-12-07"), matches[0])
        self.assertEqual(self.request("GET", "/reports/entry?day=2009-12-05").status_code, 404)
        self.assertEqual(self.ok("GET", "/approvals"), [])
        manual = self.ok("POST", "/reports", {})
        self.assertEqual(self.ok("POST", "/reports", {}), manual)

    def test_cancel_requires_registered_candidate_and_admin(self) -> None:
        denied = self.request("POST", "/approvals/cancel", {"jobId": "84217"})
        self.assertEqual(denied.status_code, 409)
        ticket = self.ok("POST", "/approvals/cancel", {"jobId": "84204"})
        duplicate = self.ok("POST", "/approvals/cancel", {"jobId": "84204"})
        self.assertEqual(duplicate["id"], ticket["id"])
        self.assertTrue(ticket["evidence"])
        path = f"/approvals/{ticket['id']}/decision"
        user = self.request("POST", path, {"decision": "approve", "digest": ticket["digest"]})
        self.assertEqual(user.status_code, 403)
        self.assertEqual(self.decision(ticket, headers=self.admin)["status"], "succeeded")
        job = next(job for job in self.ok("GET", "/jobs") if job["id"] == "84204")
        self.assertEqual(job["state"], "CANCELLED")

    def test_cancel_stops_when_low_utilization_evidence_changes_before_approval(self) -> None:
        ticket = self.ok("POST", "/approvals/cancel", {"jobId": "84204"})
        cluster = self.client.app.state.runtime.cluster
        with patch.object(cluster, "idle_candidate", return_value=None), \
             patch.object(cluster, "_demo_op", wraps=cluster._demo_op) as dispatch:
            result = self.decision(ticket, headers=self.admin)
            self.assertEqual(result["status"], "failed")
            self.assertIn("低利用证据已发生变化", result["detail"])
            dispatch.assert_not_called()
        job = next(job for job in self.ok("GET", "/jobs") if job["id"] == "84204")
        self.assertEqual(job["state"], "RUNNING")


    def test_chat_cancel_prepares_one_approval_and_rechecks_before_dispatch(self) -> None:
        sid = self.ok("POST", "/sessions", {})["id"]
        for question in ("不要给 #84204 申请取消", "申请取消", "给 #84204 和 #84221 申请取消",
                         "给 #84221 申请取消", "slurm scancel 84204"):
            self.assertNotIn("approvalId", self.turn(sid, question)[1][-1]["payload"])
        self.assertEqual(self.ok("GET", "/approvals"), [])

        proposal = self.turn(sid, "给 #84204 申请取消")[1][-1]["payload"]
        self.assertEqual(proposal["kind"], "cancel_draft")
        ticket = self.ok("GET", "/approvals/" + proposal["approvalId"])
        self.assertTrue(ticket["evidence"])
        self.assertEqual(ticket["status"], "pending")
        self.assertEqual(self.turn(sid, "申请取消作业 84204")[1][-1]["payload"]["approvalId"], ticket["id"])
        cluster = self.client.app.state.runtime.cluster
        self.assertEqual(cluster._job("84204")["state"], "RUNNING")
        denied = self.request("POST", f"/approvals/{ticket['id']}/decision",
                              {"decision": "approve", "digest": ticket["digest"]})
        self.assertEqual(denied.status_code, 403)

        with patch.object(cluster, "idle_candidate", return_value=None), patch.object(cluster, "_demo_op") as send:
            stopped = self.decision(ticket, headers=self.admin)
            self.assertEqual(stopped["status"], "failed")
            self.assertIn("证据已发生变化", stopped["detail"])
            send.assert_not_called()
        aid = self.turn(sid, "给 #84204 申请取消")[1][-1]["payload"]["approvalId"]
        ticket = self.ok("GET", "/approvals/" + aid)
        with patch.object(cluster, "cancel", wraps=cluster.cancel) as cancel:
            self.assertEqual(self.decision(ticket, headers=self.admin)["status"], "succeeded")
            self.assertEqual(self.decision(ticket, headers=self.admin)["status"], "succeeded")
            cancel.assert_called_once()
        self.assertEqual(cluster._job("84204")["state"], "CANCELLED")

    def test_skill_import_switch_and_order_in_rules_mode(self) -> None:
        sid = self.ok("POST", "/sessions", {})["id"]
        steps = [{"role": "query", "tool": "list_nodes"}, {"role": "logs", "tool": "inspect_log"},
                 {"role": "review", "tool": "verify_job"}]
        document = "---\nname: site-job-review\ndescription: 站点作业检查\n---\n\n检查作业和节点。"
        self.assertEqual(self.request("GET", "/skills", headers={}).status_code, 401)
        self.assertIn("oom-diagnosis", {entry["name"] for entry in self.ok("GET", "/skills")})
        for bad in ({"role": "draft", "tool": "prepare_cancel"}, {"role": "logs", "tool": "list_nodes"}):
            rejected = self.request("POST", "/skills", {"document": document, "workflow": {"steps": [bad, steps[-1]]}})
            self.assertEqual(rejected.status_code, 422)
        payload = {"document": document, "workflow": {"steps": steps}}
        skill = self.ok("POST", "/skills", payload)
        self.assertFalse(skill["enabled"])
        self.assertEqual(self.request("POST", "/skills", payload).status_code, 409)
        path = "/skills/" + skill["name"]
        self.assertEqual(self.ok("GET", path)["workflow"]["steps"], steps)
        command = "/skill site-job-review 排查 84217"
        self.assertIn("已停用", self.turn(sid, command)[1][-1]["payload"]["text"])

        self.ok("POST", path + "/enabled", {"enabled": True})
        with patch.object(Cluster, "logs", return_value=[]):
            events = self.turn(sid, command)[1]
        final = events[-1]["payload"]
        self.assertEqual(final["jobId"], "84217")
        self.assertEqual([step["tool"] for step in final["skill"]["steps"]], [step["tool"] for step in steps])
        self.assertEqual([step["status"] for step in final["skill"]["steps"]], ["done", "missing", "done"])
        self.assertEqual([event["payload"]["step"]["tool"] for event in events
                          if event["payload"].get("step", {}).get("status") == "running"],
                         [step["tool"] for step in steps])
        self.assertNotIn("approvalId", self.turn(sid, "/skill site-job-review 给 #84204 申请取消")[1][-1]["payload"])
        self.assertEqual(self.ok("GET", "/approvals"), [])
        self.ok("POST", path + "/enabled", {"enabled": False})
        self.assertIn("已停用", self.turn(sid, command)[1][-1]["payload"]["text"])


if __name__ == "__main__":
    unittest.main()
