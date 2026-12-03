"""Verify the OpenAI-compatible request path using a local, scripted server."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import tempfile
import threading
import unittest
from datetime import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from hpc_agent.api import create_app
from hpc_agent.settings import Settings


@unittest.skipUnless(importlib.util.find_spec("deepagents"), "model dependencies are optional")
class ModelServiceTest(unittest.TestCase):
    def test_compatible_model_draft_waits_for_approval_and_resumes(self) -> None:
        from hpc_agent.agent import _review_graph

        secret = "test-provider-key-should-not-be-persisted"
        calls = []
        cancel_target = "84221"
        skip_skill_logs = False

        class ModelHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                names = [tool["function"]["name"] for tool in body.get("tools", [])]
                calls.append((self.path, names, self.headers.get("Authorization")))
                last = body["messages"][-1]
                if "update_user_preferences" in names:
                    message = {"role": "assistant", "content": None, "tool_calls": [{
                        "type": "function", "id": "preference",
                        "function": {"name": "update_user_preferences",
                                     "arguments": json.dumps({"detail": "brief", "partition": "BICP_Top_1"})},
                    }]}
                    stop = "tool_calls"
                elif skip_skill_logs and "inspect_log" in names:
                    message, stop = {"role": "assistant", "content": "声称已查日志"}, "stop"
                elif last["role"] == "tool" and "本轮未授权该岗位或工具" not in last.get("content", ""):
                    match = re.search(r"R-[a-f0-9]{12}", last.get("content", ""))
                    message = {"role": "assistant", "content": match[0] if match else "无结果"}
                    stop = "stop"
                else:
                    if "task" in names:
                        tool = "task"
                        if last["role"] == "tool":
                            args = {"subagent_type": "review", "description": "核对作业 84220"}
                        else:
                            args = {"subagent_type": "draft", "description": "起草现场连通性测试"}
                    elif "prepare_cancel" in names:
                        tool, args = "prepare_cancel", {"job_id": cancel_target}
                    elif "inspect_log" in names:
                        tool, args = "inspect_log", {}
                    elif "verify_job" in names:
                        properties = body["tools"][0]["function"]["parameters"].get("properties", {})
                        tool, args = "verify_job", {"job_id": "84220"} if "job_id" in properties else {}
                    else:
                        tool, args = "prepare_template", {"name": "smoke", "cpus": 2, "mem": 8, "minutes": 10}
                    message = {"role": "assistant", "content": None, "tool_calls": [{
                        "id": f"call-{len(calls)}", "type": "function",
                        "function": {"name": tool, "arguments": json.dumps(args)},
                    }]}
                    stop = "tool_calls"
                response = json.dumps({"id": "local-test", "object": "chat.completion", "created": 1,
                                       "model": "local-test", "choices": [
                                           {"finish_reason": stop, "index": 0, "message": message}],
                                       "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})
                content = response.encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler) as model:
            thread = threading.Thread(target=model.serve_forever, daemon=True)
            thread.start()
            try:
                directory = Path(tmp)
                settings = Settings("demo", directory / "state", directory, None, ZoneInfo("Asia/Shanghai"), time(9))
                with patch.dict(os.environ, {
                    "HPC_MODEL": "local-test", "HPC_ROLES_FILE": "",
                    "HPC_MODEL_BASE_URL": f"http://127.0.0.1:{model.server_port}/v1",
                    "HPC_MODEL_API_KEY": secret, "NO_PROXY": "127.0.0.1,localhost",
                }), TestClient(create_app(settings)) as client:
                    token = (settings.home / "token").read_text().strip()
                    client.headers["Authorization"] = f"Bearer {token}"
                    session = client.post("/api/sessions").json()
                    preference = client.post(f"/api/sessions/{session['id']}/runs", json={
                        "question": "以后排障回答控制在一屏以内",
                    }).json()
                    events = client.get(f"/api/runs/{preference['id']}/events").text
                    self.assertIn("已保存", events)
                    self.assertEqual(client.app.state.runtime.store.preferences("lin"), {"detail": "brief"})
                    def investigate(question: str) -> list[dict]:
                        response = client.post(f"/api/sessions/{session['id']}/runs", json={"question": question})
                        self.assertEqual(response.status_code, 202, response.text)
                        events = client.get(f"/api/runs/{response.json()['id']}/events").text
                        rows = [json.loads(line[5:]) for line in events.splitlines() if line.startswith("data:")]
                        self.assertEqual(rows[-1]["type"], "final", events)
                        return rows

                    cluster = client.app.state.runtime.cluster
                    pending = dict(cluster._job("84220"), reason=None, source="sacct")
                    before = len(calls)
                    with patch.object(cluster, "_job", return_value=pending):
                        read_only = investigate("不要提交，只解释作业 84220 为什么排队")
                    self.assertEqual(read_only[-1]["payload"]["kind"], "result")
                    finding = read_only[-1]["payload"]["finding"]
                    status, wait_reason = finding["claims"]
                    self.assertEqual((status["certainty"], wait_reason["certainty"]), ("已核实", "待核查"))
                    self.assertEqual(wait_reason["evidenceIds"], [])
                    ref, = status["evidenceIds"]
                    self.assertEqual(client.get(f"/api/evidence/{ref}").json()["time"], pending["sampled_at"])
                    self.assertTrue(all("prepare_template" not in names for _, names, _ in calls[before:]))
                    self.assertEqual([event["payload"]["role"] for event in read_only if "role" in event["payload"]],
                                     ["review"])
                    self.assertEqual(client.get("/api/approvals").json(), [])

                    wrong_target = investigate("给 #84204 申请取消")[-1]["payload"]
                    self.assertNotIn("approvalId", wrong_target)
                    self.assertEqual(client.get("/api/approvals").json(), [])
                    cancel_target = "84204"
                    before = len(calls)
                    cancellation = investigate("给 #84204 申请取消")
                    canceled_draft = cancellation[-1]["payload"]
                    self.assertEqual(canceled_draft["kind"], "cancel_draft")
                    self.assertEqual([event["payload"]["role"] for event in cancellation if "role" in event["payload"]],
                                     ["draft"])
                    self.assertIn(["prepare_cancel"], [names for _, names, _ in calls[before:]])
                    self.assertEqual(client.get(f"/api/approvals/{canceled_draft['approvalId']}").json()["status"], "pending")
                    self.assertEqual(cluster._job("84204")["state"], "RUNNING")

                    before = len(calls)
                    skill = investigate("/skill oom-diagnosis 排查 84217")[-1]["payload"]
                    self.assertEqual(skill["jobId"], "84217")
                    self.assertEqual([step["status"] for step in skill["skill"]["steps"]], ["done", "done"])
                    tool_calls = [names for _, names, _ in calls[before:] if names]
                    self.assertEqual(list(dict.fromkeys(tuple(names) for names in tool_calls)),
                                     [("inspect_log",), ("verify_job",)])
                    skip_skill_logs = True
                    stopped = investigate("/skill oom-diagnosis 排查 84217")[-1]["payload"]
                    self.assertEqual(stopped["skill"]["steps"][0]["status"], "stopped")
                    self.assertEqual(len(stopped["skill"]["steps"]), 1)
                    self.assertEqual(stopped["followUp"]["reason"], "insufficient")
                    skip_skill_logs = False

                    final = investigate("生成提交作业草案")[-1]["payload"]
                    ticket_id = final["approvalId"]
                    path = f"/api/approvals/{ticket_id}"
                    ticket = client.get(path).json()
                    self.assertEqual(ticket["status"], "pending")
                    self.assertNotIn("SIM-", str(client.get("/api/jobs").json()))
                    state_config = {"configurable": {"thread_id": ticket["reviewThread"]}}
                    with _review_graph(settings.home) as graph:
                        self.assertTrue(graph.get_state(state_config).next)
                    result = client.post(path + "/decision", json={"decision": "approve", "digest": ticket["digest"]})
                    self.assertEqual(result.json()["status"], "succeeded")
                    replay = client.post(path + "/decision", json={"decision": "approve", "digest": ticket["digest"]})
                    self.assertEqual(replay.json()["receipt"], result.json()["receipt"])
                    self.assertEqual(sum(job["id"].startswith("SIM-") for job in client.get("/api/jobs").json()), 1)
                    with _review_graph(settings.home) as graph:
                        state = graph.get_state(state_config)
                        self.assertFalse(state.next)
                        self.assertEqual(state.values["decision"], "succeeded")
                self.assertIn(["task"], [names for _, names, _ in calls])
                self.assertIn(["prepare_template"], [names for _, names, _ in calls])
                self.assertIn(["update_user_preferences"], [names for _, names, _ in calls])
                self.assertTrue(all(path == "/v1/chat/completions" and auth == f"Bearer {secret}"
                                    for path, _, auth in calls))
                for database in settings.home.glob("*.sqlite*"):
                    self.assertNotIn(secret.encode(), database.read_bytes())
            finally:
                model.shutdown()
                thread.join()
