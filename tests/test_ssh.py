"""Exercise the SSH transport and its optional local approval simulator."""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import threading
import unittest
from contextlib import closing
from datetime import datetime, time, timedelta, timezone
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from hpc_agent.api import Runtime, create_app
from hpc_agent.cluster import ACCOUNT_FIELDS, DEMO_IDLE_JOB_ID, Cluster, ClusterError
from hpc_agent.settings import Settings, SshSettings
from hpc_agent.store import Problem, Store


class SshSettingsTest(unittest.TestCase):
    def test_destinations_and_existing_modes_have_separate_state(self) -> None:
        env = {"HPC_CLUSTER_MODE": "ssh", "HPC_SSH_HOST": "login.example", "HPC_SSH_USER": "alice"}
        with TemporaryDirectory() as home:
            options = {"HPC_AGENT_HOME": home, "HPC_SSH_KNOWN_HOSTS": str(Path(home) / "known_hosts")}
            with patch.dict(os.environ, env | options, clear=True):
                default = Settings.load()
                os.environ["HPC_SSH_PORT"] = "2222"
                different_port = Settings.load()
                os.environ["HPC_SSH_USER"] = "bob"
                other_user = Settings.load()
                os.environ["HPC_CLUSTER_MODE"] = "live"
                live = Settings.load()
        self.assertEqual(len({default.home, different_port.home, other_user.home, live.home}), 4)
        self.assertEqual(default.home.parent.name, "ssh")
        self.assertEqual(live.home.name, "live")


@unittest.skipUnless(importlib.util.find_spec("paramiko"), "SSH dependencies are optional")
class SshTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.zone = ZoneInfo("Asia/Shanghai")
        self.enterContext(patch.dict(os.environ, {"HPC_MODEL": ""}))

    def test_transport_authenticates_once_and_reconnects(self) -> None:
        import paramiko

        from hpc_agent.ssh_transport import SshTransport

        host_key = paramiko.RSAKey.generate(2048)
        accepted = []
        commands = []

        class Server(paramiko.ServerInterface):
            def check_auth_password(self, username: str, password: str) -> int:
                accepted.append(username)
                return (paramiko.AUTH_SUCCESSFUL if (username, password) == ("alice", "fixture")
                        else paramiko.AUTH_FAILED)

            def check_channel_request(self, kind: str, chanid: int) -> int:
                return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

            def check_channel_exec_request(self, channel: paramiko.Channel, command: bytes) -> bool:
                commands.append(command.decode())
                if command.endswith(b"--hang"):
                    return True
                channel.sendall(b"queue fixture\n")
                channel.send_exit_status(0)
                channel.shutdown_write()
                return True

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(5)
            port = listener.getsockname()[1]
            known_hosts = self.root / "known_hosts"
            known_hosts.write_text(f"[127.0.0.1]:{port} {host_key.get_name()} {host_key.get_base64()}\n")
            target = SshSettings("127.0.0.1", "alice", port, known_hosts)
            errors = []

            def serve() -> None:
                try:
                    for expected_channels in (3, 1):
                        with closing(paramiko.Transport(listener.accept()[0])) as connection:
                            connection.add_server_key(host_key)
                            connection.start_server(server=Server())
                            channels = [connection.accept(4) for _ in range(expected_channels)]
                            if any(channel is None for channel in channels):
                                raise RuntimeError("missing SSH channel")
                            while connection.is_active() and not all(channel.closed for channel in channels):
                                connection.join(0.02)
                except Exception as exc:
                    errors.append(exc)

            worker = threading.Thread(target=serve, daemon=True)
            worker.start()
            with closing(SshTransport(target, "fixture")) as ssh:
                self.assertEqual(ssh.slurm(["sinfo", "-s"]), "queue fixture\n")
                self.assertEqual(ssh.slurm(["squeue", "--user", "with space"]), "queue fixture\n")
                self.assertEqual(accepted, ["alice"])
                with self.assertRaises(ClusterError):
                    ssh.slurm(["sbatch", "--wrap", "hostname"])
                with patch("hpc_agent.ssh_transport.COMMAND_TIMEOUT", 0.25):
                    with self.assertRaisesRegex(ClusterError, "超时"):
                        ssh.slurm(["sinfo", "--hang"])
                self.assertEqual(ssh.slurm(["sacct", "--version"]), "queue fixture\n")
            worker.join(6)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(accepted, ["alice", "alice"])
        self.assertIn("--user 'with space'", commands[1])

    def test_unknown_host_fails_before_authentication(self) -> None:
        from hpc_agent.ssh_transport import SshTransport

        known_hosts = self.root / "known_hosts"
        known_hosts.touch()
        target = SshSettings("no-key.example", "alice", 22, known_hosts)
        with closing(SshTransport(target, "fixture")) as ssh:
            with patch("paramiko.SSHClient.connect") as connect:
                with self.assertRaisesRegex(ClusterError, "known_hosts 缺少"):
                    ssh.slurm(["sinfo"])
                connect.assert_not_called()

    def test_windows_service_uses_legacy_log_metadata_and_denies_writes(self) -> None:
        submit_time = "2026-12-01T09:00:00"
        path = PurePosixPath("/shared/alice")
        target = SshSettings("example.test", "alice", 22, self.root / "known_hosts", legacy_log_prefix="smoke_test_")
        settings = Settings("ssh", self.root / "state", self.root, None, self.zone, time(9), ssh=target)
        ssh = Mock()
        ssh.settings = target
        ssh.identity.return_value = ("alice", path)
        ssh.log_window.side_effect = [("slurmstepd: Detected 1 oom_kill event in StepId=123.batch.\n"
                                       "password=fixture-secret\n", 0), None]

        def query(args: list[str]) -> str:
            if args[0] == "sinfo":
                return "gpu-01|gpu|ALLOCATED|none\n"
            if args[0] == "squeue":
                return ""
            if args == ["sacct", "--helpformat"]:
                return "JobID User UID Submit WorkDir State"
            if args[-1] == "JobID,User,UID,Submit,WorkDir":
                return f"301|alice|1000|{submit_time}|{path}\n123|alice|1000|{submit_time}|{path}\n"
            if args[-1] == "JobID,State,ExitCode,MaxRSS":
                return "123.batch|OUT_OF_MEMORY|0:125|16G\n"
            self.assertEqual(args[-1], ACCOUNT_FIELDS)
            return f"123|alice|trial|gpu|OUT_OF_MEMORY|2|8G|gres/gpu=1|gpu-01|00:10:00|{submit_time}|{submit_time}|{submit_time}\n"

        ssh.slurm.side_effect = query
        with patch("hpc_agent.ssh_transport.SshTransport", return_value=ssh), patch.object(Runtime, "_schedule"):
            app = create_app(settings, ssh_password="fixture")
            with TestClient(app) as client:
                runtime = app.state.runtime
                runtime.inspection.collect(datetime(2026, 12, 1, 10, tzinfo=self.zone))
                client.headers["Authorization"] = "Bearer " + runtime.token
                meta = client.get("/api/meta").json()
                self.assertTrue(meta["readOnly"])
                self.assertFalse(meta["modelEnabled"])
                self.assertEqual(meta["workdir"], str(path))
                self.assertEqual(client.get("/api/inspection/jobs").json()["items"][0]["id"], "123")
                self.assertEqual(client.get("/api/inspection/nodes").json()["items"][0]["name"], "gpu-01")

                sid = client.post("/api/sessions", json={}).json()["id"]
                started = client.post(f"/api/sessions/{sid}/runs", json={"question": "调查作业 123"})
                response = client.get(f"/api/runs/{started.json()['id']}/events")
                events = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
                finding = events[-1]["payload"]["finding"]
                self.assertFalse(finding["canDraft"])
                entry = next(ev for ev in finding["evidence"] if ev.get("logStream") == "stdout")
                self.assertEqual(entry["label"], "输出日志")
                self.assertIn("工作目录与已配置的命名规则", entry["source"])
                self.assertNotIn("fixture-secret", entry["raw"])
                self.assertEqual(ssh.log_window.call_args_list, [
                    call(path, path / name, owner_uid=1000, limit=16384, before=None, not_before=submit_time)
                    for name in ("smoke_test_123.out", "smoke_test_123.err")
                ])

                for endpoint, body in (
                    ("/api/approvals", dict(name="test", cpus=1, mem=1, minutes=1)),
                    ("/api/approvals/cancel", {"jobId": "123"}),
                    ("/api/approvals/a/decision", {"decision": "approve", "digest": "0" * 64}),
                    ("/api/approvals/a/reconcile", {}),
                ):
                    self.assertEqual(client.post(endpoint, json=body).status_code, 403)
                self.assertEqual(client.get("/api/approvals").json(), [])
                self.assertEqual(client.get("/api/simulated-jobs").status_code, 404)
        ssh.close.assert_called_once()

    def test_failed_batch_explains_shell_error_and_streams_observations(self) -> None:
        submit = "2026-12-03T11:50:00"
        job_id = "709337"
        workdir = PurePosixPath("/shared/alice")
        target = SshSettings("example.test", "alice", 22, self.root / "known_hosts", legacy_log_prefix="smoke_test_")
        settings = Settings("ssh", self.root / "state", self.root, None, self.zone, time(9), ssh=target)
        ssh = Mock(settings=target)
        ssh.identity.return_value = ("alice", workdir)

        def query(args: list[str]) -> str:
            if args[0] == "squeue":
                return ""
            if args == ["sacct", "--helpformat"]:
                return "JobID User UID Submit WorkDir State"
            if args[-1] == "JobID,User,UID,Submit,WorkDir":
                return f"{job_id}|alice|1000|{submit}|{workdir}\n"
            if args[-1] == "JobID,State,ExitCode,MaxRSS":
                return f"{job_id}.batch|FAILED|127:0|8M\n"
            self.assertEqual(args[-1], ACCOUNT_FIELDS)
            return f"{job_id}|alice|smoke_test|gpu|FAILED|2|8G||gpu-01|00:01:00|{submit}|{submit}|{submit}\n"

        ssh.slurm.side_effect = query
        ssh.log_window.side_effect = [
            ("application output\n", 0),
            (f"/var/spool/slurmd/job{job_id}/slurm_script: line 15: EOF: command not found\n", 0),
        ]
        with patch("hpc_agent.ssh_transport.SshTransport", return_value=ssh), \
                patch.object(Runtime, "_schedule"), TestClient(create_app(settings)) as client:
            client.headers["Authorization"] = "Bearer " + (settings.home / "token").read_text().strip()
            sid = client.post("/api/sessions", json={}).json()["id"]
            run = client.post(f"/api/sessions/{sid}/runs", json={"question": f"调查作业 {job_id}"}).json()
            url = f"/api/runs/{run['id']}/events"
            events = [json.loads(line[5:]) for line in client.get(url).text.splitlines() if line.startswith("data:")]
            self.assertEqual(events[-1]["type"], "final")
            observations = [e for e in events if e["type"] == "observation"]
            self.assertIn("FAILED", observations[0]["payload"]["message"])
            self.assertIn("输出日志、错误日志", observations[1]["payload"]["message"])
            self.assertIn("第 15 行", observations[2]["payload"]["message"])
            replay = client.get(url, headers={"Last-Event-ID": str(observations[0]["seq"])})
            resumed = [json.loads(line[5:]) for line in replay.text.splitlines() if line.startswith("data:")]
            self.assertEqual(resumed, [e for e in events if e["seq"] > observations[0]["seq"]])

            result = events[-1]["payload"]
            finding = result["finding"]
            self.assertNotIn("followUp", result)
            self.assertEqual(finding["certainty"], "已核实")
            self.assertIn("<<EOF", finding["advice"])
            evidence = {e["label"]: e for e in finding["evidence"]}
            self.assertEqual(evidence["输出日志"]["logStream"], "stdout")
            self.assertEqual(evidence["错误日志"]["logStream"], "stderr")
            claims = {claim["label"]: claim for claim in finding["claims"]}
            error_id = evidence["错误日志"]["id"]
            self.assertEqual(claims["脚本错误"]["evidenceIds"], [error_id])
            self.assertEqual(claims["批处理退出状态"]["evidenceIds"], [error_id, evidence["作业步骤"]["id"]])
            self.assertEqual(client.get(f"/api/evidence/{error_id}").json()["label"], "错误日志")

    @unittest.skipUnless(importlib.util.find_spec("deepagents"), "model dependencies are optional")
    def test_ssh_model_uses_log_evidence_and_infers_a_natural_followup(self) -> None:
        from langchain_core.language_models.chat_models import BaseChatModel
        from langchain_core.messages import AIMessage
        from langchain_core.outputs import ChatGeneration, ChatResult

        job_id = "470821"
        submit = "2026-12-03T11:50:00"
        workdir = PurePosixPath("/shared/alice")
        target = SshSettings("example.test", "alice", 22, self.root / "known_hosts", legacy_log_prefix="fixture_")
        settings = Settings("ssh", self.root / "state", self.root, None, self.zone, time(9), ssh=target)
        ssh = Mock(settings=target)
        ssh.identity.return_value = ("alice", workdir)
        self_case = self

        def query(args: list[str]) -> str:
            if args[0] == "squeue":
                return ""
            return {
                "--helpformat": "JobID User UID Submit WorkDir State",
                "JobID,User,UID,Submit,WorkDir": f"{job_id}|alice|1000|{submit}|{workdir}\n",
                ACCOUNT_FIELDS: f"{job_id}|alice|mesh|gpu|FAILED|2|8G||gpu-01|00:01:00|{submit}|{submit}|{submit}\n",
            }[args[-1]]

        ssh.slurm.side_effect = query
        ssh.log_window.side_effect = lambda root, file, **options: (
            "grid.yaml:12: boundary_conditions expects a mapping; received integer 4.\npassword=fixture-secret\n"
            if file.suffix == ".err" else "Starting solver\n", 0,
        )

        class DiagnosticModel(BaseChatModel):
            @property
            def _llm_type(self) -> str:
                return "diagnostic-fixture"

            def bind_tools(self, tools, **kwargs):
                self_case.assertTrue({"inspect_log", "report_finding"} <= {tool.name for tool in tools})
                self_case.assertTrue({"prepare_template", "prepare_cancel"}.isdisjoint(tool.name for tool in tools))
                return self

            def _generate(self, messages, **kwargs):
                outputs = [message.content for message in messages if message.type == "tool"]
                if not outputs:
                    context = json.loads(messages[-1].content)
                    expected = job_id if context["lastInvestigatedJobId"] is None else ""
                    self_case.assertEqual(context["resolvedJobId"], expected)
                    name, args = "inspect_log", {"job_id": "999999"}
                elif len(outputs) == 1:
                    self_case.assertIn("请", outputs[0])
                    name, args = "inspect_log", {"job_id": job_id}
                elif len(outputs) in (2, 3):
                    logs = json.loads(outputs[1])
                    entry = next(item for item in logs if item["label"] == "错误日志")
                    self_case.assertIn("boundary_conditions", entry["excerpt"])
                    self_case.assertNotIn("fixture-secret", entry["excerpt"])
                    if len(outputs) == 3:
                        self_case.assertIn("本轮为这个作业取得的证据", outputs[2])
                    name, args = "report_finding", {
                        "job_id": job_id, "title": "配置字段类型错误",
                        "analysis": "grid.yaml 第 12 行的 boundary_conditions 需要映射，目前是整数。",
                        "advice": "核对求解器文档中该字段的格式。",
                        "evidence_ids": ["made-up-reference" if len(outputs) == 2 else entry["id"]],
                    }
                else:
                    message = AIMessage(content=json.loads(outputs[-1])["reference"])
                    return ChatResult(generations=[ChatGeneration(message=message)])
                message = AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call-{len(outputs)}"}])
                return ChatResult(generations=[ChatGeneration(message=message)])

        env = {"HPC_MODEL": "fixture-model", "HPC_MODEL_BASE_URL": "http://127.0.0.1:12300/v1"}
        with patch.dict(os.environ, env), patch("hpc_agent.agent._chat_model", return_value=DiagnosticModel()), \
                patch("hpc_agent.ssh_transport.SshTransport", return_value=ssh), \
                patch.object(Runtime, "_schedule"), TestClient(create_app(settings)) as client:
            client.headers["Authorization"] = "Bearer " + client.app.state.runtime.token
            meta = client.get("/api/meta").json()
            self.assertEqual((meta["mode"], meta["modelEnabled"], meta["readOnly"]), ("ssh", True, True))
            sid = client.post("/api/sessions", json={}).json()["id"]
            for question in (f"看看作业 {job_id} 为什么停了", "能把建议说到文件里的那一项吗？"):
                rid = client.post(f"/api/sessions/{sid}/runs", json={"question": question}).json()["id"]
                stream = client.get(f"/api/runs/{rid}/events").text
                final = [json.loads(line[5:]) for line in stream.splitlines() if line.startswith("data:")][-1]
                self.assertEqual(final["type"], "final", final)
                result = final["payload"]
                self.assertEqual(result["jobId"], job_id)
                finding = result["finding"]
                self.assertFalse(finding["canDraft"])
                self.assertEqual(finding["certainty"], "模型研判")
                log, = [item for item in finding["evidence"] if item["label"] == "错误日志"]
                self.assertEqual(finding["claims"][1]["evidenceIds"], [log["id"]])
            self.assertEqual(client.get("/api/approvals").json(), [])
        self.assertTrue(all("999999" not in request.args[0] for request in ssh.slurm.call_args_list))
        self.assertEqual(ssh.log_window.call_count, 4)

    def test_finished_jobs_remain_searchable_and_investigable_after_accounting_expires(self) -> None:
        target = SshSettings("example.test", "alice", 22, self.root / "known_hosts")
        settings = Settings("ssh", self.root / "state", self.root, None, self.zone, time(9), ssh=target)
        ssh = Mock(settings=target)
        ssh.identity.return_value = ("alice", PurePosixPath("/shared/alice"))
        now = datetime.now(self.zone)
        ended = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%S")
        recent = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")

        def accounting(job_id: int, state: str, end: str) -> str:
            return f"{job_id}|bob|fixture-{job_id}|gpu|{state}|2|8G||gpu-01|00:10:00|{ended}|{ended}|{end}\n"

        older = "".join(accounting(job_id, "FAILED", ended) for job_id in range(100, 112))
        current = accounting(120, "COMPLETED", recent) + accounting(121, "RUNNING", ended)

        def slurm(command: list[str]) -> str:
            if command[0] == "sacct":
                return accounting(112, "COMPLETED", ended) if "--jobs" in command else older + current
            return ""

        ssh.slurm.side_effect = slurm
        with patch("hpc_agent.ssh_transport.SshTransport", return_value=ssh), patch.object(Runtime, "_schedule"):
            with TestClient(create_app(settings)) as client:
                self.assertEqual(client.get("/api/job-archive").status_code, 401)
                rt = client.app.state.runtime
                client.headers["Authorization"] = "Bearer " + rt.token
                self.assertTrue(client.get("/api/jobs").is_success)
                rt.cluster._accounting("112")
                first = client.get("/api/job-archive").json()
                self.assertEqual((first["page"], first["total"], len(first["items"])), (1, 13, 10))
                self.assertEqual(len(client.get("/api/job-archive?page=2").json()["items"]), 3)
                self.assertEqual(client.get("/api/job-archive?q=%23103").json()["items"][0]["id"], "103")
                self.assertEqual(client.get("/api/job-archive?q=bob").json()["total"], 13)

            ssh.slurm.side_effect = ClusterError("fixture accounting expired")
            with TestClient(create_app(settings)) as client:
                rt = client.app.state.runtime
                client.headers["Authorization"] = "Bearer " + rt.token
                self.assertEqual(client.get("/api/job-archive?q=fixture-112").json()["total"], 1)
                result = rt.cluster.diagnose("103")
                self.assertEqual(result["evidence"][0]["source"], "本地作业归档")
                self.assertEqual(result["job"]["state"], "FAILED")
                self.assertFalse(result["canDraft"])

    def test_ssh_inspection_discovers_jobs_and_alerts_without_cancellation_registration(self) -> None:
        target = SshSettings("example.test", "alice", 22, self.root / "known_hosts")
        settings = Settings("ssh", self.root / "state", self.root, None, self.zone, time(9), ssh=target)
        ssh = Mock(settings=target)
        ssh.identity.return_value = ("alice", PurePosixPath("/shared/alice"))
        submitted = "2026-12-03T08:00:00"
        started = "2026-12-03T08:01:00"
        idle_started = started
        cpu = "00:00:00"
        idle_visible = False
        idle_rss = "104K"
        expected_selections = {"1251", "1260"}

        def query(args: list[str]) -> str:
            if args[0] == "squeue":
                rows = [
                    f"1250_2|alice|busy-array|compute|RUNNING|4|1G|cpu-2|None|05:00|{submitted}|{started}|1251",
                    f"1260|alice|no-sample|compute|RUNNING|1|1G|cpu-3|None|05:00|{submitted}|{started}|1260",
                    f"1299|bob|foreign|compute|RUNNING|1|1G|cpu-4|None|05:00|{submitted}|{started}|1299",
                ]
                if idle_visible:
                    rows.append(f"1234|alice|sleep|compute|RUNNING|1|1G|cpu-1|None|02:00|"
                                f"{submitted}|{idle_started}|1234")
                return "\n".join(rows)
            if args[0] == "sinfo":
                return "cpu-01|compute|ALLOCATED|none\n"
            if args[0] == "sacct":
                return (f"1290|bob|timeout|compute|TIMEOUT|2|1G||cpu-4|00:20:00|"
                        f"{submitted}|{started}|2026-12-03T08:21:00\n")
            self.assertEqual(args[0], "sstat")
            self.assertEqual(set(args[args.index("--jobs") + 1].split(",")), expected_selections)
            rows = ["1251.batch|00:00:00|1|104K", f"1250_2.0|{cpu}|4|2M", "1260.batch|00:00:00|1|0"]
            if idle_visible:
                rows.extend([f"1234.batch|00:00:00|1|{idle_rss}", "1234.extern|00:00:09|1|84K"])
            return "\n".join(rows)

        ssh.slurm.side_effect = query
        settings.prepare()
        runtime = Runtime(settings, ssh)
        now = datetime.now(timezone.utc)

        def collect(seconds_ago: int) -> dict:
            at = now - timedelta(seconds=seconds_ago)
            runtime.cluster._cache.clear()
            with patch("hpc_agent.cluster._iso_now", return_value=at.isoformat()):
                runtime.inspection.collect(at)
            return runtime.inspection.view("alerts")

        before = collect(240)
        self.assertTrue(any(item["jobId"] == "1290" for item in before["items"]))
        idle_visible = True
        expected_selections.add("1234")
        cpu = "00:01:00"
        warming = collect(180)
        self.assertFalse(any(item["kind"] == "idle" for item in warming["items"]))
        cpu = "00:02:30"
        alerted = collect(90)
        self.assertEqual(alerted["checks"]["jobs"]["counts"]["cpuSampling"], {
            "running": 4, "sampled": 2, "evaluated": 2, "outsideAccount": 1,
        })
        reminders = [item for item in alerted["items"] if item["kind"] == "idle"]
        self.assertEqual([item["jobId"] for item in reminders], ["1234"])
        reminder = reminders[0]
        self.assertFalse(reminder["candidate"])
        self.assertIn("0.00%", reminder["text"])
        proof = reminder["evidence"][0]
        self.assertEqual(proof["raw"].count("1234.batch"), 2)
        self.assertNotIn(".extern", proof["raw"])
        self.assertEqual(runtime.cluster.diagnose("1234")["evidence"][-1]["raw"], proof["raw"])
        report = runtime.reports.generate(now)
        self.assertEqual(report["checks"]["jobs"]["cpuSampling"], alerted["checks"]["jobs"]["counts"]["cpuSampling"])
        self.assertTrue(any(item["kind"] == "idle" and item["jobId"] == "1234" for item in report["items"]))
        runtime._suggest_idle_cancels(reminders)
        self.assertEqual(runtime.approvals.list(), [])
        ssh.cancel_idle_test.assert_not_called()

        idle_rss = "0"
        cpu = "00:03:00"
        missing = collect(30)
        self.assertIn(reminder, missing["items"])
        idle_started = "2026-12-03T08:30:00"
        requeued = collect(0)
        self.assertTrue(next(item for item in requeued["items"] if item["id"] == reminder["id"])["endedAt"])

    def test_ssh_drafts_eligible_cancellations_and_dispatches_only_after_current_admin_approval(self) -> None:
        from hpc_agent.ssh_transport import SshTransport

        target = SshSettings("example.test", "alice", 22, self.root / "known_hosts")
        settings = Settings("ssh", self.root / "state", self.root, None, self.zone, time(23, 59),
                            ssh=target, ssh_test_cancel=True)
        ssh = Mock(settings=target)
        ssh.identity.return_value = ("alice", PurePosixPath("/shared/alice"))
        submitted = "2026-12-03T09:00:00"
        started = "2026-12-03T09:01:00"
        job_ids = ("1234", "1235", "1236", "1237", "1238", "1239")
        states = dict.fromkeys(job_ids, "RUNNING")
        cpu = dict.fromkeys(job_ids, "00:00:00")

        def query(args: list[str]) -> str:
            selected = args[args.index("--jobs") + 1].split(",") if "--jobs" in args else job_ids
            rows = []
            for job_id in selected:
                owner = "bob" if job_id == "1239" else "alice"
                part = "compute" if job_id == "1238" else "BICP_Test"
                name = f"manual-test-{job_id}.sh"
                state = states[job_id]
                if args[0] == "squeue" and state == "RUNNING":
                    if "--user" not in args or owner == args[args.index("--user") + 1]:
                        rows.append(f"{job_id}|{owner}|{name}|{part}|{state}|1|128M|cpu-1|None|03:00|"
                                    f"{submitted}|{started}|{job_id}")
                elif args[0] == "sacct":
                    tres = "cpu=1,gres/gpu:a100=1" if job_id == "1237" else "cpu=1,mem=128M"
                    ended = "2026-12-03T09:04:00" if state == "CANCELLED" else "Unknown"
                    rows.append(f"{job_id}|{owner}|{name}|{part}|{state}|1|128M|{tres}|cpu-1|"
                                f"03:00|{submitted}|{started}|{ended}")
                elif args[0] == "sstat":
                    self.assertEqual(owner, "alice")
                    rows.append(f"{job_id}.batch|{cpu[job_id]}|1|1M")
            return "\n".join(rows)

        def dispatch(argv: list[str], description: str) -> str:
            self.assertEqual(argv, ["scancel", "--user=alice", "--partition=BICP_Test", "--state=RUNNING", "1234"])
            states["1234"] = "CANCELLED"
            return ""

        ssh.slurm.side_effect = query
        ssh._run.side_effect = dispatch
        ssh.cancel_idle_test.side_effect = lambda job_id: SshTransport.cancel_idle_test(ssh, job_id)
        schedule = Runtime._schedule
        with patch("hpc_agent.ssh_transport.SshTransport", return_value=ssh), patch.object(Runtime, "_schedule"):
            with TestClient(create_app(settings)) as client:
                runtime = client.app.state.runtime
                client.headers["Authorization"] = "Bearer " + runtime.token
                self.assertTrue(client.get("/api/meta").json()["sshTestCancel"])
                self.assertEqual(client.post("/api/approvals", json={
                    "name": "only-cancel", "cpus": 1, "mem": 128, "minutes": 5,
                }).status_code, 403)
                now = datetime.now(timezone.utc)

                def inspect(seconds_ago: int) -> None:
                    at = now - timedelta(seconds=seconds_ago)
                    runtime.cluster._cache.clear()
                    runtime.stop.clear()
                    with patch("hpc_agent.cluster._iso_now", return_value=at.isoformat()), \
                         patch.object(runtime.stop, "wait", side_effect=lambda _: runtime.stop.set()):
                        schedule(runtime)

                inspect(160)
                self.assertEqual(client.get("/api/approvals").json(), [])
                inspect(80)
                tickets = {item["jobId"]: item for item in client.get("/api/approvals").json()}
                self.assertEqual(set(tickets), {"1234", "1235", "1236"})
                alerts = client.get("/api/inspection/alerts").json()["items"]
                self.assertEqual({item["jobId"] for item in alerts if item["kind"] == "idle"}, set(job_ids[:-1]))
                self.assertTrue(tickets["1234"]["suggestedByInspection"])
                self.assertEqual(tickets["1234"]["status"], "pending")
                self.assertIn("0.00%", tickets["1234"]["evidence"][0]["raw"])
                self.assertIn("cpu=1", tickets["1234"]["evidence"][1]["raw"])

                def decide(job_id: str, decision: str):
                    ticket = tickets[job_id]
                    return client.post(f"/api/approvals/{ticket['id']}/decision",
                                       json={"decision": decision, "digest": ticket["digest"]})

                self.assertEqual(decide("1234", "approve").status_code, 403)
                ssh._run.assert_not_called()
                admin = (settings.home / "idle-test-admin-token").read_text().strip()
                client.headers["Authorization"] = "Bearer " + admin
                self.assertEqual(decide("1235", "reject").json()["status"], "rejected")
                inspect(10)
                self.assertEqual(len(client.get("/api/approvals").json()), 3)
                for job_id in ("1237", "1238", "1239"):
                    self.assertEqual(client.post("/api/approvals/cancel", json={"jobId": job_id}).status_code, 409)
                cpu["1236"] = "00:00:40"
                self.assertEqual(decide("1236", "approve").json()["status"], "failed")
                ssh._run.assert_not_called()
                for _ in range(2):
                    self.assertEqual(decide("1234", "approve").json()["status"], "succeeded")
                ssh._run.assert_called_once()
                job = next(job for job in client.get("/api/jobs").json() if job["id"] == "1234")
                self.assertEqual(job["state"], "CANCELLED")

    def test_simulated_approvals_keep_ssh_jobs_and_commands_separate(self) -> None:
        target = SshSettings("example.test", "alice", 22, self.root / "known_hosts")
        settings = Settings("ssh", self.root / "state", self.root, None, self.zone, time(9),
                            ssh=target, simulate_ssh_operations=True)
        ssh = Mock(settings=target)
        ssh.identity.return_value = ("alice", PurePosixPath("/shared/alice"))
        ssh.slurm.side_effect = [
            "123|alice|real-job|gpu|RUNNING|2|8G|gpu-01|None|00:10:00|2026-12-01T09:00:00|2026-12-01T09:00:00|123\n",
            "",
        ]
        with patch("hpc_agent.ssh_transport.SshTransport", return_value=ssh), \
                patch.object(Runtime, "_schedule"), TestClient(create_app(settings)) as client:
            user = (settings.home / "token").read_text().strip()
            admin = (settings.home / "demo-admin-token").read_text().strip()
            self.assertEqual(client.get("/api/simulated-jobs").status_code, 401)
            client.headers["Authorization"] = "Bearer " + user
            meta = client.get("/api/meta").json()
            self.assertEqual(meta["mode"], "ssh")
            self.assertTrue(meta["readOnly"])
            self.assertTrue(meta["simulatedApprovals"])
            self.assertEqual(meta["approvalWorkdir"], str(settings.home / "simulation"))
            self.assertEqual([job["id"] for job in client.get("/api/jobs").json()], ["123"])
            query_count = ssh.slurm.call_count
            self.assertEqual([(job["id"], job["state"]) for job in client.get("/api/simulated-jobs").json()],
                             [(DEMO_IDLE_JOB_ID, "RUNNING")])

            submission = client.post("/api/approvals", json=dict(name="test", cpus=1, mem=1, minutes=1))
            self.assertEqual(submission.status_code, 200)
            ticket = submission.json()
            self.assertEqual((ticket["status"], ticket["mode"]), ("pending", "demo"))
            decision = {"decision": "approve", "digest": ticket["digest"]}
            approved = client.post(f"/api/approvals/{ticket['id']}/decision", json=decision).json()
            self.assertEqual(approved["status"], "succeeded")
            self.assertTrue(approved["receipt"].startswith("SIM-"))

            self.assertEqual(client.post("/api/approvals/cancel", json={"jobId": "123"}).status_code, 409)
            cancellation = client.post("/api/approvals/cancel", json={"jobId": DEMO_IDLE_JOB_ID})
            self.assertEqual(cancellation.status_code, 200)
            ticket = cancellation.json()
            self.assertEqual((ticket["status"], ticket["mode"]), ("pending", "demo"))
            endpoint = f"/api/approvals/{ticket['id']}/decision"
            decision = {"decision": "approve", "digest": ticket["digest"]}
            self.assertEqual(client.post(endpoint, json=decision).status_code, 403)
            client.headers["Authorization"] = "Bearer " + admin
            result = client.post(endpoint, json=decision).json()
            self.assertEqual((result["status"], result["receipt"]), ("succeeded", DEMO_IDLE_JOB_ID))
            jobs = {job["id"]: job["state"] for job in client.get("/api/simulated-jobs").json()}
            self.assertEqual(jobs, {approved["receipt"]: "PENDING", DEMO_IDLE_JOB_ID: "CANCELLED"})
            self.assertEqual(ssh.slurm.call_count, query_count)
            ssh.log_window.assert_not_called()
