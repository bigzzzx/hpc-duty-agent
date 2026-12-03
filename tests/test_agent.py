import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hpc_agent.agent import _Investigation, _model_turn, _review_graph, resume_review, role_specs, run_turn
from hpc_agent.cluster import Cluster


class TestInvestigation(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.cluster = Cluster(mode="demo", workdir=self.directory, state_dir=self.directory)
        self.events = []

    def emit(self, kind, payload):
        self.events.append((kind, payload))

    def turn(self, question, history=()):
        with patch.dict(os.environ, {"HPC_MODEL": ""}):
            return run_turn(question, list(history), owner=self.cluster.owner,
                            session_id="session-a", state_dir=self.directory,
                            cluster=self.cluster, emit=self.emit)

    def test_follow_up_uses_presented_order(self):
        listing = self.turn("列出我的排队作业")
        result = self.turn("那第二个作业呢？", [listing])
        self.assertEqual(result["jobId"], listing["ids"][1])
        self.assertTrue(result["finding"]["evidence"])
        self.assertEqual(self.turn("那第二个作业呢？")["kind"], "note")

    def test_recheck_uses_the_current_investigation_after_a_generic_reply(self):
        history = [self.turn("调查作业 84217"), {"kind": "note", "text": "请提供更多信息。"}]
        for question in ("查询调查一下", "重新调查一下", "请帮我再查一下！"):
            with self.subTest(question=question):
                result = self.turn(question, history)
                self.assertEqual((result["kind"], result["jobId"]), ("result", "84217"))
                self.assertTrue(result["finding"]["evidence"])
                history.extend([{"kind": "user", "text": question}, result])

        explicit = self.turn("重新调查一下作业 84210", history)
        self.assertEqual(explicit["jobId"], "84210")
        missing = self.turn("调查作业 12345", history)
        retried = self.turn("重新调查一下", [*history, missing])
        self.assertEqual(retried["followUp"]["jobId"], "12345")
        for context in ([], [*history, self.turn("列出全局排队作业")]):
            with self.subTest(has_history=bool(context)):
                result = self.turn("重新调查一下", context)
                self.assertEqual(result["kind"], "note")
                self.assertIn("提供要调查的 JobID", result["text"])

    def test_reads_cluster_state_and_heterogeneous_job_id(self):
        self.assertEqual(self.turn("查看集群状态")["kind"], "nodes")
        record = dict(self.cluster._job("84217"), id="84217+1")
        with patch.object(self.cluster, "_job", return_value=record) as job:
            result = self.turn("调查作业 84217+1")
        self.assertEqual(result["jobId"], "84217+1")
        job.assert_called_with("84217+1")

    def test_template_and_resource_range(self):
        result = self.turn("生成 8 核 48GB 90分钟的提交草案")
        self.assertEqual(result["kind"], "draft")
        self.assertEqual(result["params"]["mem"], 48)
        self.assertEqual(self.turn("提交 200GB 作业")["kind"], "note")
        self.assertEqual(self.turn("请生成提交草案，不要实际提交")["kind"], "draft")

    def test_draft_requires_a_direct_request_in_this_turn(self):
        history = [{"kind": "user", "text": "请提交作业 84217"}]
        for question in (
            "不要提交，只解释作业 84217 为什么失败",
            "提交作业 84217 为什么失败？",
            "提交作业 84217，为什么失败？",
            "请提交作业 84217，但暂缓提交",
            "Do not submit. Investigate job 84217",
        ):
            with self.subTest(question=question):
                result = self.turn(question, history)
                self.assertEqual((result["kind"], result["jobId"]), ("result", "84217"))
        self.assertEqual(self.turn("生成巡检日报草案", history)["kind"], "note")
        self.assertEqual(self.turn("请重跑作业 84217", history)["kind"], "draft")

    def test_unmatched_evidence_leaves_the_investigation_unresolved(self):
        finding = self.cluster.diagnose("84217")
        finding["claims"][0]["evidenceIds"] = ["unknown-evidence"]
        with patch.object(self.cluster, "diagnose", return_value=finding):
            result = self.turn("调查作业 84217")
        self.assertEqual(result["kind"], "note")
        self.assertEqual(result["followUp"]["reason"], "insufficient")

    def test_extra_role_config_is_limited_to_registered_read_tools(self):
        with patch.dict(os.environ, {"HPC_ROLES_FILE": ""}):
            data = role_specs()
        role = {"name": "node_status", "description": "节点查询岗", "instructions": "查询当前状态。",
                "tools": ["list_nodes"]}
        data["roles"].append(role)
        config = self.directory / "roles.json"
        with patch.dict(os.environ, {"HPC_ROLES_FILE": str(config)}):
            config.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(role_specs()["roles"][-1], role)
            role["tools"].append("prepare_template")
            config.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                role_specs()

    def test_model_conversation_can_reply_without_a_tool_result(self):
        try:
            from langchain_core.language_models.chat_models import BaseChatModel
            from langchain_core.messages import AIMessage
            from langchain_core.outputs import ChatGeneration, ChatResult
            import deepagents  # noqa: F401
        except ImportError:
            self.skipTest("model dependencies are optional")

        contexts = []

        class ConversationModel(BaseChatModel):
            response: str = "你好，我可以帮你排查集群问题。"
            inspect_first: bool = False
            complete_report: bool = False

            @property
            def _llm_type(self):
                return "conversation-test"

            def bind_tools(self, tools, **kwargs):
                if self.complete_report and kwargs.get("tool_choice") == "report_finding":
                    return self.bind(finalize=True)
                return self

            def _generate(self, messages, **kwargs):
                if messages[-1].type == "human":
                    contexts.append(json.loads(messages[-1].content))
                if kwargs.get("finalize"):
                    evidence = contexts[-1]["evidence"]
                    reply = AIMessage(content="", tool_calls=[{
                        "name": "report_finding", "id": "report-job", "args": {
                            "job_id": "84217", "title": "需要核对资源申请", "analysis": "调度状态记录了内存超限。",
                            "advice": "核对作业申请的内存。", "evidence_ids": [evidence[0]["id"]],
                        },
                    }])
                elif self.inspect_first and messages[-1].type != "tool":
                    reply = AIMessage(content="", tool_calls=[{
                        "name": "inspect_job", "args": {"job_id": "84217"}, "id": "check-job",
                    }])
                else:
                    reply = AIMessage(content=[{"type": "reasoning", "text": "internal-reasoning"},
                                               {"type": "text", "text": self.response}])
                return ChatResult(generations=[ChatGeneration(message=reply)])

        previous = self.turn("调查作业 84217")
        with patch.object(self.cluster, "_job") as read:
            investigation = _Investigation(self.cluster, self.emit, self.cluster.owner)
            hello = _model_turn("你好", [previous], investigation, "", model=ConversationModel())
            self.assertEqual(hello["text"], "你好，我可以帮你排查集群问题。")
            self.assertEqual(hello["toolUsage"]["used"], 0)
            self.assertNotIn("followUp", hello)
            self.assertEqual(contexts[-1]["lastInvestigatedJobId"], "84217")
            investigation = _Investigation(self.cluster, self.emit, self.cluster.owner)
            history = [previous, {"kind": "user", "text": "你好"}, hello]
            _model_turn("具体能帮什么？", history, investigation, "", model=ConversationModel())
            self.assertEqual(contexts[-1]["recentConversation"][-1], {"role": "assistant", "text": hello["text"]})
            read.assert_not_called()

        for target, model in (
            ("84217", ConversationModel()),
            ("", ConversationModel(inspect_first=True)),
            ("", ConversationModel(response="R-0123456789ab")),
        ):
            with self.subTest(target=target, model=model):
                investigation = _Investigation(self.cluster, self.emit, self.cluster.owner)
                result = _model_turn("查一下", [previous], investigation, target, model=model)
                self.assertEqual(result["followUp"]["reason"], "insufficient")
                self.assertNotEqual(result["text"], model.response)

        investigation = _Investigation(self.cluster, self.emit, self.cluster.owner)
        recovered = _model_turn("重新查一下", [previous], investigation, "",
                                model=ConversationModel(inspect_first=True, complete_report=True))
        self.assertEqual((recovered["kind"], recovered["jobId"], recovered["toolUsage"]["used"]), ("result", "84217", 2))
        self.assertEqual(recovered["finding"]["claims"][1]["evidenceIds"], [recovered["finding"]["evidence"][0]["id"]])

    def test_deep_agent_delegation_and_review_checkpoint(self):
        try:
            from langchain_core.language_models.chat_models import BaseChatModel
            from langchain_core.messages import AIMessage
            from langchain_core.outputs import ChatGeneration, ChatResult
            import deepagents  # noqa: F401
            import langgraph.checkpoint.sqlite  # noqa: F401
        except ImportError:
            self.skipTest("model dependencies are optional")

        bound = []

        class ToolCallingModel(BaseChatModel):
            repeat: bool = False
            role: str = "review"
            vary_description: bool = False

            @property
            def _llm_type(self):
                return "local-test"

            def bind_tools(self, tools, **kwargs):
                names = [getattr(t, "name", "") for t in tools]
                bound.append(names)
                return self.bind(names=names)

            def _generate(self, messages, **kwargs):
                names = kwargs["names"]
                last = messages[-1]
                if last.type == "tool" and not (self.repeat and "task" in names):
                    match = re.search(r"R-[a-f0-9]{12}", str(last.content))
                    content = match[0] + " 未核实的额外文本" if match else "未取得结果"
                    answer = AIMessage(content=content)
                else:
                    if "task" in names:
                        name = "task"
                        description = "检查 84217"
                        if self.vary_description:
                            description += f" 请求 {len(messages)}"
                        args = {"subagent_type": self.role, "description": description}
                    else:
                        name = names[0]
                        args = {"job_id": "84217"}
                    answer = AIMessage(content="", tool_calls=[
                        {"name": name, "args": args, "id": f"call-{len(messages)}"},
                    ])
                return ChatResult(generations=[ChatGeneration(message=answer)])

        context = _Investigation(self.cluster, self.emit, self.cluster.owner)
        result = _model_turn("检查 84217", [], context, "84217", model=ToolCallingModel())
        self.assertEqual(result["jobId"], "84217")
        self.assertNotIn("未核实的额外文本", str(result))
        self.assertTrue(any("task" in names and "inspect_log" in names for names in bound))
        self.assertIn(["verify_job"], bound)

        for target in ("", "84220"):
            with self.subTest(target=target), patch.object(self.cluster, "diagnose") as diagnose:
                context = _Investigation(self.cluster, self.emit, self.cluster.owner)
                stopped = _model_turn("调查作业", [], context, target, model=ToolCallingModel())
                self.assertEqual(stopped["followUp"]["reason"], "insufficient")
                diagnose.assert_not_called()

        context = _Investigation(self.cluster, self.emit, self.cluster.owner)
        with patch.object(self.cluster, "diagnose", wraps=self.cluster.diagnose) as diagnose:
            looped = _model_turn("检查 84217", [], context, "84217", model=ToolCallingModel(repeat=True))
        self.assertEqual(diagnose.call_count, 1)
        self.assertEqual(looped["toolUsage"]["used"], 12)
        self.assertGreater(looped["toolUsage"]["reused"], 0)
        self.assertEqual(looped["followUp"]["reason"], "step_limit")
        self.assertEqual(looped["finding"]["jobId"], "84217")

        context = _Investigation(self.cluster, self.emit, self.cluster.owner)
        with patch.object(self.cluster, "logs", wraps=self.cluster.logs) as logs:
            partial = _model_turn("查 84217 的日志", [], context, "84217",
                                  model=ToolCallingModel(repeat=True, role="logs", vary_description=True))
        self.assertEqual(logs.call_count, 1)
        self.assertEqual(partial["followUp"]["reason"], "tool_limit")
        self.assertEqual(partial["partialEvidence"][0]["jobId"], "84217")

        thread = "test-approval"
        config = {"configurable": {"thread_id": thread}}
        with _review_graph(self.directory) as graph:
            graph.invoke({"params": {"mem": 48}}, config=config)
            self.assertTrue(graph.get_state(config).next)
        resume_review(self.directory, thread, "rejected")
        resume_review(self.directory, thread, "rejected")
        with _review_graph(self.directory) as graph:
            state = graph.get_state(config)
            self.assertFalse(state.next)
            self.assertEqual(state.values["decision"], "rejected")
