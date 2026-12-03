"""Interactive terminal client for the per-user duty service."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Iterator
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .settings import Settings


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class Client:
    def __init__(self, url: str, token_path: Path) -> None:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or parts.username or parts.password:
            raise ValueError("请提供合法的服务地址。")
        if parts.scheme == "http" and parts.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("HTTP 仅用于回环连接，远程服务请使用 SSH 隧道或 HTTPS。")
        self.base = url.rstrip("/") + "/api"
        self.token = token_path.read_text(encoding="utf-8").strip()
        self.opener = build_opener(_NoRedirect)

    def open(self, path: str, data: dict | None = None) -> Any:
        body = json.dumps(data, ensure_ascii=False).encode() if data is not None else None
        request = Request(self.base + path, data=body, headers={
            "Authorization": "Bearer " + self.token, "Content-Type": "application/json",
        })
        try:
            return self.opener.open(request, timeout=90)
        except HTTPError as exc:
            with exc:
                try:
                    detail = json.load(exc).get("detail", "")
                except ValueError:
                    detail = ""
            raise ValueError(f"请求失败（HTTP {exc.code}）{detail}") from exc

    def json(self, path: str, data: dict | None = None) -> Any:
        with self.open(path, data) as response:
            return json.load(response)

    def events(self, run_id: str) -> Iterator[dict]:
        after = 0
        path = "/runs/" + quote(run_id, safe="") + "/events"
        for attempt in range(2):
            try:
                with self.open(path + f"?after={after}") as stream:
                    for line in stream:
                        if not line.startswith(b"data:"):
                            continue
                        event = json.loads(line[5:].decode("utf-8"))
                        if event["seq"] <= after:
                            continue
                        after = event["seq"]
                        yield event
                        if event["type"] in {"final", "error"}:
                            return
            except (OSError, URLError):
                if attempt:
                    raise
        raise ValueError(f"事件流未返回最终结果。调查编号 {run_id}，可稍后查看此会话。")


def _print(value: Any) -> None:
    # Job names and log excerpts can contain terminal control characters.
    clean = re.sub(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "", str(value))
    print(clean, flush=True)


def _review(client: Client, approval_id: str) -> None:
    path = "/approvals/" + quote(approval_id, safe="")
    approval = client.json(path)
    for key, label in [
        ("id", "审批单"), ("status", "状态"), ("owner", "申请人"), ("partition", "分区"),
        ("workdir", "执行目录"), ("command", "命令"), ("script", "完整脚本"), ("digest", "摘要"),
        ("expiresAt", "有效期至"),
    ]:
        if approval.get(key):
            _print(f"{label}  {approval[key]}")
    if approval["kind"] == "cancel":
        _print(f"作业实例  {json.dumps(approval['identity'], ensure_ascii=False)}")
        for item in approval["evidence"]:
            _print(f"{item['source']}  {item['time']}\n{item['raw']}")
    if approval["status"] != "pending":
        _print(approval.get("receipt") or approval.get("detail") or approval["status"])
        return
    if client.json("/meta")["isAdmin"] != (approval["kind"] == "cancel"):
        _print("此审批单需由管理员审阅。" if approval["kind"] == "cancel" else "提交需由发起人审阅。")
        return
    if not sys.stdin.isatty():
        _print("已保留待审批单。请在交互终端输入 /review 审批单号 审阅。")
        return
    try:
        decision = input("输入 y 批准，n 拒绝，回车保留待审批单 > ").strip().lower()
    except EOFError:
        return
    if decision in {"y", "n"}:
        result = client.json(path + "/decision", {
            "decision": "approve" if decision == "y" else "reject", "digest": approval["digest"],
        })
        _print(f"{result['status']}  {result.get('receipt') or result.get('detail') or ''}")


def _show_incidents(cases: list[dict]) -> None:
    if not cases:
        _print("当前账号没有匹配的历史案例。")
        return
    for case in cases:
        target = " · ".join(filter(None, (case.get("jobId"), case.get("node"), case.get("partition"))))
        _print(f"{case['title']}  [{case['certainty']}]  {target}  {case['time']}")
        _print(case["summary"])
        if case.get("advice"):
            _print(case["advice"])
        for item in case["evidence"]:
            _print(f"  证据 [{item['id']}] {item['source']} {item['time']}")


def _show_investigation_status(value: dict) -> None:
    info = value.get("followUp")
    if not info:
        return
    _print(info["text"])
    if info["checked"]:
        _print("已查  " + "、".join(info["checked"]))
    _print("待核查  " + info["next"])
    if usage := value.get("toolUsage"):
        _print(f"工具调用  {usage['used']}/{usage['limit']}，复用 {usage['reused']} 次")
    for item in value.get("partialEvidence", []):
        _print(f"[{item['id']}] {item['source']}  {item['time']}\n{item['raw']}")
    if run_id := value.get("runId"):
        if "earlier_log" in info["actions"]:
            _print(f"补查日志  hpc-agent follow-up {run_id} log")
        if "human_review" in info["actions"]:
            _print(f"登记人工核查  hpc-agent follow-up {run_id} human")


def _show(value: dict, client: Client) -> None:
    kind = value["kind"]
    if skill := value.get("skill"):
        _print(f"技能  {skill['name']}")
        for index, step in enumerate(skill["steps"], 1):
            _print(f"{index}. {step['role']} · {step['tool']}  {step['text']}")
    if partition := value.get("queryPartition"):
        _print(f"查询分区  {partition}")
    if kind == "result":
        finding = value["finding"]
        claims = finding.get("claims", [])
        title = f"#{value['jobId']}  {finding['title']}"
        _print(title if claims else f"{title}  [{finding['certainty']}]")
        if owner := finding.get("jobOwner"):
            _print(f"作业所有者  {owner}")
        evidence = {item["id"]: item for item in finding["evidence"]}
        cited = set()
        if claims:
            for claim in claims:
                _print(f"{claim['label']}  [{claim['certainty']}]  {claim['text']}")
                for ref in claim["evidenceIds"]:
                    if item := evidence.get(ref):
                        cited.add(ref)
                        _print(f"  [{ref}] {item['source']}  {item['time']}")
        else:
            _print(finding["explanation"])
        show_raw = value.get("detail") != "brief"
        for ref, item in evidence.items():
            if ref not in cited or show_raw:
                _print(f"[{ref}] {item['source']}  {item['time']}")
                if show_raw:
                    _print(item["raw"])
        _print(finding["advice"])
        if cases := value.get("relatedCases"):
            _print("相似历史案例")
            _show_incidents(cases)
    elif kind == "incidents":
        _print("历史故障案例")
        _show_incidents(value["cases"])
    elif kind == "jobs":
        jobs = value.get("jobs", [])
        scope = "服务账号自己的" if value.get("ownJobsOnly") else "可见"
        _print(f"共 {len(jobs)} 项{scope}作业")
        if coverage := value.get("coverage"):
            _print(coverage)
        for index, job in enumerate(jobs, 1):
            _print(f"{index}. #{job['id']}  {job['name']}  {job.get('owner') or '-'}  "
                   f"{job['partition']}  {job['state']}  {job.get('reason', '')}")
    elif kind == "nodes":
        nodes = value.get("nodes", [])
        _print(f"共有 {len(nodes)} 个可见节点")
        for node in nodes:
            _print(f"{node['name']}  {node['partition']}  {node['state']}  {node.get('reason', '')} {node.get('maintenance', '')}")
            if assessment := node.get("assessment"):
                _print(f"[{assessment['certainty']}] {assessment['title']}。{assessment['advice']}")
                for signal in assessment["signals"]:
                    _print(f"{signal['source']}  {signal['time']}\n{signal['raw']}")
    elif kind in {"draft", "cancel_draft"} and value.get("approvalId"):
        _print(value.get("text", "请核对受管模板草案。"))
        _review(client, value["approvalId"])
    else:
        _print(value.get("text", "本轮没有返回可展示的结果。"))
    _show_investigation_status(value)


def _ask(client: Client, session_id: str, question: str) -> None:
    run = client.json(f"/sessions/{quote(session_id, safe='')}/runs", {"question": question})
    for event in client.events(run["id"]):
        payload = event["payload"]
        if event["type"] == "final":
            _show(payload, client)
        elif event["type"] == "error":
            raise ValueError(payload.get("message", "本轮调查失败。"))
        elif payload.get("message"):
            _print("· " + payload["message"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hpc-agent", description="HPC 集群值班员终端")
    parser.add_argument("question", nargs="*", help="单轮问题，留空进入对话")
    parser.add_argument("--session", help="继续已有会话")
    parser.add_argument("--url", default=os.getenv("HPC_AGENT_URL", "http://127.0.0.1:8765"))
    parser.add_argument("--token-file", type=Path, default=os.getenv("HPC_AGENT_TOKEN_FILE"))
    args = parser.parse_args(argv)
    try:
        client = Client(args.url, args.token_file or Settings.load().home / "token")
        meta = client.json("/meta")
        session_id = args.session or client.json("/sessions", {})["id"]
        _print(f"{meta['owner']} · {meta['mode']} · 会话 {session_id}")
        if args.question:
            _ask(client, session_id, " ".join(args.question))
            return 0
        actions = "/sessions 查看会话，/use ID 切换，/quit 退出"
        if not meta.get("readOnly") or meta.get("simulatedApprovals"):
            actions += "，/approvals 查看审批，/review ID 审阅"
        _print(actions)
        _print("/skill oom-diagnosis 排查 84217  使用技能调查作业")
        while True:
            try:
                prompt = input("hpc> ").strip()
            except EOFError:
                return 0
            if prompt in {"/quit", "/exit"}:
                return 0
            if not prompt:
                continue
            try:
                if prompt == "/sessions":
                    for session in client.json("/sessions"):
                        _print(f"{session['id']}  {session['title']}")
                elif prompt.startswith("/use "):
                    chosen = prompt[5:].strip()
                    if any(s["id"] == chosen for s in client.json("/sessions")):
                        session_id = chosen
                        _print("当前会话 " + chosen)
                    else:
                        _print("没有找到该会话。")
                elif prompt == "/approvals":
                    for approval in client.json("/approvals"):
                        _print(f"{approval['id']}  {approval['status']}  {approval['name']}")
                elif prompt.startswith("/review "):
                    _review(client, prompt[8:].strip())
                else:
                    _ask(client, session_id, prompt)
            except (ValueError, OSError, URLError) as exc:
                _print(str(exc))
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, URLError) as exc:
        _print(f"无法完成请求，请核对服务与令牌文件。{exc}")
        return 1
