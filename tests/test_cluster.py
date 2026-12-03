"""Contract checks for the demo scheduler and Slurm text adapters."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from hpc_agent.cluster import Cluster, ClusterError, DispatchUncertain


class ClusterTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cluster = Cluster(workdir=self.root, state_dir=self.root)
        self.now = datetime.now(timezone.utc).replace(microsecond=0)

    def use_live_parser(self) -> None:
        # The scheduler data below is injected; this never selects a real binary.
        self.cluster.mode = "live"

    def test_demo_persists_one_receipt_and_isolates_candidates(self) -> None:
        c = self.cluster
        script = c.script("small-test", 2, 8, 9)
        job = c.submit(script, "request-a")
        self.assertRegex(job, r"^SIM-[A-F0-9]{12}$")
        self.assertEqual(job, c.submit(script, "request-a"))
        with self.assertRaises(ClusterError):
            c.submit(c.script("other", 2, 8, 9), "request-a")
        restarted = Cluster(workdir=self.root, state_dir=self.root)
        self.assertEqual(restarted.reconcile("request-a"), job)
        self.assertEqual(sum(j["id"] == job for j in restarted.jobs()), 1)
        candidate = restarted.idle_candidate("84204")
        self.assertEqual(candidate["count"], 13)
        self.assertIsNone(restarted.idle_candidate("84221"))
        with self.assertRaises(ClusterError):
            restarted.cancel("84204", "cancel-a", dict(candidate["identity"], node="another"))
        restarted.cancel("84204", "cancel-a", candidate["identity"])
        self.assertIsNone(c.idle_candidate("84204"))
        self.assertEqual(c.diagnose("84204")["title"], "作业状态为 CANCELLED")

    def test_demo_facts_and_missing_evidence(self) -> None:
        pending = self.cluster.diagnose("84220")
        by_label = {claim["label"]: claim for claim in pending["claims"]}
        self.assertIn("Priority", by_label["等待原因"]["text"])
        self.assertEqual(by_label["等待原因"]["evidenceIds"], [pending["evidence"][0]["id"]])
        self.assertIn("Resources", self.cluster.diagnose("84219")["explanation"])
        oom = self.cluster.diagnose("84217")
        self.assertTrue(all(e["jobId"] == "84217" for e in oom["evidence"]))
        self.assertIn("oom_kill", oom["evidence"][1]["raw"])
        by_label = {claim["label"]: claim for claim in oom["claims"]}
        self.assertEqual(by_label["终止原因"]["evidenceIds"], [oom["evidence"][0]["id"]])
        self.assertEqual(by_label["日志记录"]["evidenceIds"], [oom["evidence"][1]["id"]])
        self.assertEqual((by_label["根因"]["certainty"], by_label["根因"]["evidenceIds"]), ("待核查", []))
        self.assertEqual(self.cluster.diagnose("84210")["certainty"], "根因待查")
        self.assertEqual(self.cluster.logs("84210"), [])
        with self.assertRaises(ClusterError):
            self.cluster.diagnose("12345")

    def test_template_and_command_boundaries(self) -> None:
        c = self.cluster
        for args in [("name", True, 2, 3), ("name", 2, 200, 1), ("has space", 2, 2, 3)]:
            with self.assertRaises(ClusterError):
                c.script(*args)
        with self.assertRaises(ClusterError):
            c.submit(c.script("test", 2, 8, 4).replace("BICP_Test", "BICP_Comm_1"), "request-a")
        with self.assertRaises(ClusterError):
            c.cancel_command("100,101")
        with self.assertRaises(ClusterError):
            c.submit_command("../request")

    def test_live_queue_accounting_merge_and_visibility(self) -> None:
        self.use_live_parser()
        queue = "\n".join([
            "217_3|lin|array|BICP_Test|PENDING|4|2G||Priority|0:00|2026-12-01T08:05:00|N/A|220",
            "218|other|foreign|BICP_Test|PENDING|2|8G||Resources|0:00|2026-12-01T08:10:00|N/A|218",
            "219+0|other|heterogeneous|BICP_Comm_1|RUNNING|2|8G|cpu-02|None|0:01|08:00|08:10|219",
        ])
        hist = "\n".join([
            "217_3|lin|array|BICP_Test|PENDING|4|2G|gres/gpu=1||0:00|2026-12-01T08:05:00|Unknown|Unknown",
            "218|lin|old|BICP_Test|COMPLETED|2|8G|gres/gpu=7||0:00|2026-12-01T08:10:00|Unknown|Unknown",
            "214|other|failed|BICP_Comm_1|FAILED|4|2G||cpu-03|1:01|06:00|07:00|08:01",
            "215|lin|mesh|BICP_Comm_1|OUT_OF_MEMORY|8|32Gn||cpu-02|1:03|07:00|07:01|08:04",
            "216|lin|percpu|BICP_Comm_1|COMPLETED|4|2Gc||cpu-03|1:01|06:00|07:00|08:01",
        ])
        with patch.object(self.cluster, "_read", side_effect=[queue, hist]) as read:
            rows = {j["id"]: j for j in self.cluster.jobs()}
        self.assertNotIn("--user", read.call_args_list[0].args[0])
        self.assertIn("--allusers", read.call_args_list[1].args[0])
        self.assertEqual(set(rows), {"214", "215", "216", "217_3", "218", "219+0"})
        self.assertEqual(rows["214"]["owner"], "other")
        self.assertEqual(rows["218"]["owner"], "other")
        self.assertIsNone(rows["218"]["gpu"])
        self.assertEqual(rows["219+0"]["state"], "RUNNING")
        with self.assertRaises(ClusterError):
            self.cluster.cancel_command("219+0")
        self.assertEqual(rows["217_3"]["reason"], "Priority")
        self.assertEqual(rows["217_3"]["gpu"], 1)
        self.assertEqual(rows["215"]["mem"], 32)
        self.assertIsNone(rows["216"]["mem"])

    def test_active_queue_remains_visible_when_accounting_is_unavailable(self) -> None:
        self.use_live_parser()
        with patch.object(self.cluster, "_active", return_value=[dict(id="21", updated="now")]), \
             patch.object(self.cluster, "_accounting", side_effect=ClusterError("unavailable")):
            self.assertIn("历史记账不可用", self.cluster.jobs()[0]["coverage"])

    def test_planned_maintenance_matches_node_and_current_window(self) -> None:
        self.use_live_parser()
        before = (self.now - timedelta(hours=1)).isoformat()
        after = (self.now + timedelta(hours=1)).isoformat()
        site = {"maintenance": [dict(id="M1", node="n2", start=before, end=after),
                                dict(id="old", node="n1", start=before, end=before)],
                "node_events": [
                    dict(node="n1", kind="link_down", time=(self.now - timedelta(minutes=5)).isoformat(),
                         source="switch", message="test port down"),
                    dict(node="n1", kind="power_loss", time=before, source="bmc", message="old event"),
                ]}
        raw = "n1|BICP_Test*|down*|Not responding\nn2|BICP_Test*|drained|maintenance"
        with patch.object(self.cluster, "_read", return_value=raw), \
             patch.object(self.cluster, "_read_site", return_value=site):
            one, two = self.cluster.nodes()
        self.assertEqual(one["state"], "DOWN")
        self.assertNotIn("maintenance", one)
        self.assertEqual(one["assessment"]["certainty"], "待交叉验证")
        self.assertIn("网络链路", one["assessment"]["title"])
        self.assertEqual([s["source"] for s in one["assessment"]["signals"]], ["switch"])
        self.assertEqual(two["maintenance"], "M1")
        self.assertEqual(two["partition"], "BICP_Test")
        self.assertEqual(two["assessment"]["certainty"], "维护记录已核实")

    def test_logs_require_matching_allocation_and_bounded_names(self) -> None:
        self.use_live_parser()
        path = str(self.root)
        raw = "\n".join([
            f"123|other|1003|stale|{path}|slurm-123.err|",
            f"123|lin|1002|new|{path}|slurm-123.err|",
            f"123|other|Unknown|new|{path}|slurm-123.err|",
            f"123|other|1003|new|{self.root / 'slurm-123.err'}||",
            f"123|other|1003|new|{path}|slurm-%j.out|other.log",
        ])
        job = dict(owner="other", submitted="new", sampled_at="now")
        with patch.object(self.cluster, "_job", return_value=job), \
             patch.object(self.cluster, "_read", return_value=raw) as account, \
             patch.object(self.cluster, "_tail", return_value=("password=secret-example\nokay", 44)) as read:
            evidence = self.cluster.logs("123")
            with self.assertRaises(ClusterError):
                self.cluster.logs("123", expected_submit="new", expected_owner="lin")
        args = account.call_args.args[0]
        self.assertEqual(args[args.index("--user") + 1], "other")
        read.assert_called_once_with(self.root / "slurm-123.out", owner_uid=1003, limit=16384)
        self.assertEqual(evidence[0]["jobOwner"], "other")
        self.assertIn("44", evidence[0]["source"])
        self.assertIn("okay", evidence[0]["raw"])
        self.assertNotIn("secret-example", evidence[0]["raw"])

    def test_job_log_labels_follow_accounting_fields_and_combine_a_shared_file(self) -> None:
        self.use_live_parser()
        job = dict(owner="lin", submitted="new", sampled_at="now")
        for paths, expected in (
            ("slurm-123.err|slurm-123.out", [("slurm-123.err", "输出日志"), ("slurm-123.out", "错误日志")]),
            ("slurm-123.out|slurm-123.out", [("slurm-123.out", "输出与错误日志")]),
        ):
            with self.subTest(paths=paths), patch.object(self.cluster, "_job", return_value=job), \
                    patch.object(self.cluster, "_read", return_value=f"123|lin|1000|new|{self.root}|{paths}"), \
                    patch.object(self.cluster, "_tail", return_value=("record", 0)) as read:
                evidence = self.cluster.logs("123")
                self.assertEqual([(row["logFile"], row["label"]) for row in evidence], expected)
                self.assertEqual(read.call_count, len(expected))

    @unittest.skipUnless(os.name == "posix", "dir_fd, O_NOFOLLOW and pread require POSIX")
    def test_log_reader_bounds_regular_file_and_rejects_links(self) -> None:
        c = self.cluster
        uid = os.getuid()
        target = self.root / "slurm-123.out"
        target.write_bytes(b"a" * 3616 + b"b" * 16384)
        text, start = c._tail(target, owner_uid=uid)
        self.assertEqual((text, start), ("b" * 16384, 3616))
        self.assertEqual(c._tail(target, owner_uid=uid, limit=48 * 1024, before=start), ("a" * 3616, 0))
        self.assertIsNone(c._tail(target, owner_uid=uid, limit=48 * 1024, before=20001))
        self.assertIsNone(c._tail(target, owner_uid=uid + 1))
        with patch.object(os, "open", side_effect=PermissionError):
            self.assertIsNone(c._tail(target, owner_uid=uid))
        symlink = self.root / "symlink"
        symlink.symlink_to(target)
        self.assertIsNone(c._tail(symlink, owner_uid=uid))
        os.link(target, self.root / "duplicate")
        self.assertIsNone(c._tail(target, owner_uid=uid))
        self.assertIsNone(c._tail(self.root.parent / "outside", owner_uid=uid))

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() != 0,
                         "requires a Linux service account subject to file permissions")
    def test_live_array_task_diagnosis_respects_log_permissions(self) -> None:
        cluster = Cluster(mode="live", workdir=self.root)
        job_id, owner, uid = "123_4", cluster.owner, os.getuid()
        submitted = "2026-12-01T08:00:00"
        stdout = self.root / f"slurm-{job_id}.out"
        stdout.write_bytes(b"a" * 1024 + b"b" * 16384)
        stderr = self.root / f"slurm-{job_id}.err"
        stderr.write_text("private error output", encoding="utf-8")
        stderr.chmod(0o000)
        self.assertFalse(os.access(stderr, os.R_OK))

        def slurm_output(args: list[str]) -> str:
            if args[0] == "squeue":
                return ""
            self.assertEqual(args[0], "sacct")
            if args[-1] == "JobID,User,UID,Submit,WorkDir,StdOut,StdErr":
                return f"{job_id}|{owner}|{uid}|{submitted}|{self.root}|slurm-%A_%a.out|{stderr}"
            if args[-1] == "JobID,State,ExitCode,MaxRSS":
                return f"{job_id}.batch|FAILED|1:0|8M"
            return f"{job_id}|{owner}|array|BICP_Test|FAILED|1|1G||n1|00:01|{submitted}|08:01|08:02"

        with patch.object(cluster, "_command", side_effect=slurm_output):
            result = cluster.diagnose(job_id)
            logs = [item for item in result["evidence"] if item.get("logFile")]
            locations = [(item["logFile"], item["logOffset"]) for item in logs]
            self.assertEqual(locations, [(stdout.name, 1024)])
            self.assertEqual(logs[0]["raw"], "b" * 16384)
            stdout.chmod(0o000)
            result = cluster.diagnose(job_id)
            self.assertIn("未取得可读取且与作业匹配的日志片段", result["explanation"])
            labels = [item["label"] for item in result["evidence"]]
            self.assertEqual(labels, ["调度与记账记录", "作业步骤"])

    def test_live_gpu_window_requires_current_unique_attribution(self) -> None:
        self.use_live_parser()
        start = (self.now - timedelta(hours=2)).isoformat()
        submit = (self.now - timedelta(hours=3)).isoformat()
        samples = [{"time": (self.now - timedelta(minutes=n)).isoformat(), "percent": 0}
                   for n in range(60, -1, -5)]
        r = dict(owner="lin", node="gpu-7", device="GPU-A", submitTime=submit,
                 startTime=start, samples=samples)
        site = {"test_jobs": {"321": r}}
        current = dict(id="321", owner="lin", partition="BICP_Test", state="RUNNING", node="gpu-7", submitted=submit,
                       updated=start, source="squeue", sampled_at=self.now.isoformat())
        acct = f"321|lin|cpu=2,gres/gpu=1|{submit}"
        with patch.object(self.cluster, "_active", return_value=[current]), \
             patch.object(self.cluster, "_read", return_value=acct), \
             patch.object(self.cluster, "_read_site", return_value=site):
            self.assertEqual(self.cluster.idle_candidate("321")["count"], 13)
            with patch.object(self.cluster, "_job", return_value=current):
                self.assertIn("GPU 采样", [claim["label"] for claim in self.cluster.diagnose("321")["claims"]])
                r["samples"] = []
                claims = self.cluster.diagnose("321")["claims"]
                self.assertEqual([claim["label"] for claim in claims], ["作业状态"])
                r["samples"] = samples
            with patch.object(self.cluster, "_job", return_value=dict(current, updated=submit)):
                claims = self.cluster.diagnose("321")["claims"]
                self.assertEqual([claim["label"] for claim in claims], ["作业状态"])
            current["owner"] = "other"
            self.assertIsNone(self.cluster.idle_candidate("321"))
            current["owner"] = "lin"
            for invalid in [samples[1:], samples[:4] + samples[5:], samples + samples[-1:],
                            samples[:-1] + [dict(samples[-1], percent=20)]]:
                r["samples"] = invalid
                self.assertIsNone(self.cluster.idle_candidate("321"))
            r.update(samples=samples, startTime="wrong")
            self.assertIsNone(self.cluster.idle_candidate("321"))

    def test_uncertain_submission_and_reconciliation(self) -> None:
        self.use_live_parser()
        c = self.cluster
        script = c.script("trial", 2, 8, 5)
        with patch.object(c, "_command", return_value="unexpected response") as send:
            with self.assertRaises(DispatchUncertain):
                c.submit(script, "123abc")
            self.assertEqual(send.call_count, 1)
        with patch.object(c, "_read", side_effect=["123|lin|hpc-agent-abc", "123|lin|hpc-agent-abc"]):
            self.assertEqual(c.reconcile("abc"), "123")
        with patch.object(c, "_read", side_effect=["123|lin|hpc-agent-abc", "124|lin|hpc-agent-abc"]):
            self.assertIsNone(c.reconcile("abc"))

    def test_command_runner_read_and_unconfirmed_write(self) -> None:
        self.cluster._site["slurm_bin"] = str(Path(sys.executable).parent)
        with patch("shutil.which", return_value=sys.executable):
            self.assertEqual(self.cluster._command(["squeue", "-c", "print(123)"]).strip(), "123")
            with self.assertRaises(DispatchUncertain):
                self.cluster._command(["sbatch", "-c", "raise SystemExit(2)"], write=True)
        with patch("shutil.which", return_value=None):
            with self.assertRaises(ClusterError) as err:
                self.cluster._command(["sbatch"], write=True)
            self.assertNotIsInstance(err.exception, DispatchUncertain)

    def test_query_budget_and_cache_timestamp(self) -> None:
        with patch.object(self.cluster, "_command", return_value="one") as runner:
            saved = self.cluster._read(["sinfo"])
            self.assertEqual(self.cluster._read(["sinfo"]).sampled_at, saved.sampled_at)
            runner.assert_called_once()
            for _ in range(47):
                self.cluster._read(["sinfo"], fresh=True)
            with self.assertRaises(ClusterError):
                self.cluster._read(["sinfo"], fresh=True)
