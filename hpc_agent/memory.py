"""Interpret explicit preferences and describe previously recorded incidents."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone


PREFERENCE_FIELDS = {"detail": "诊断详略", "partition": "默认查询分区"}
DETAIL_LABELS = {"brief": "简洁", "detailed": "详细"}
NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}"
DETAIL = re.compile(
    r"简洁|简短|简明|简要|精简|简单一点|言简意赅|只给结论|只说结论|直奔主题|重点说|"
    r"详细|详尽|展开|逐步|具体一点|多讲一点"
)
BRIEF = re.compile(r"简|只[给说]结论|直奔主题|重点说")
ALL_PARTITIONS = re.compile(r"(?:全部|所有|全|不限)分区|不[限分]\w{0,2}分区|跨分区")
TEMPORARY = re.compile(r"这一次|这次|本次|本轮|这回|临时|仅此一次|只用一次|例如|比如|假设|如果|举个例")
PREFERENCE_START = re.compile(
    r"^(?:(?:请|麻烦|帮我|我希望|我想|我偏好)\s*)*"
    r"(?:以后|今后|往后|从现在起|从今以后|长期|默认|记住|(?:保存|设置|把)(?:我(?:的)?|以后)?(?:默认|偏好))"
)
RESET_START = re.compile(r"^(?:(?:请|帮我|麻烦)\s*)*(?:恢复|重置|清除|清空|忘掉|删除|取消)")
READ_PREFERENCE = re.compile(
    r"^(?:(?:请|帮我|我想)\s*)*(?:查看|看看|查询|告诉我|列出)|"
    r"有哪些|是什么|什么偏好|怎么设置的|记住了什么|偏好[？?]$"
)
FAILURE_CATEGORIES = {
    "OUT_OF_MEMORY": "memory",
    "NODE_FAIL": "node",
    "BOOT_FAIL": "node",
    "TIMEOUT": "timeout",
    "FAILED": "failed",
    "PREEMPTED": "preempted",
}
CASE_MARKERS = {
    "memory": re.compile(r"\b(?:oom|oom_kill|out_of_memory)\b|内存(?:超限|不足|溢出|耗尽)", re.I | re.ASCII),
    "node": re.compile(r"\b(?:node[_ -]?fail|boot_fail)\b|节点(?:故障|掉线|离线|异常|无响应)|宕机", re.I | re.ASCII),
    "timeout": re.compile(r"\btime[_ -]?out\b|超时|超过时限|时限耗尽", re.I | re.ASCII),
    "preempted": re.compile(r"\bpreempt(?:ed|ion)?\b|抢占", re.I | re.ASCII),
    "failed": re.compile(r"\bfailed\b", re.I | re.ASCII),
}
HISTORICAL = re.compile(r"历史|以前|之前|过去|上次|以往|过往|类似|相似|同类|同样|曾经|案例|有过", re.I)
JOB_REFERENCE = re.compile(
    r"\b(SIM-[a-fA-F0-9]+)\b|(?:#|JobID\s*[=:]?\s*|作业\s*)(\d+(?:[_+]\d+)?)", re.I | re.ASCII
)


def detail_in(question: str) -> str | None:
    terms = list(DETAIL.finditer(question))
    if not terms:
        return None
    term = terms[-1]
    brief = bool(BRIEF.search(term[0]))
    if re.search(r"(?:不想|不要|不用|别|不需要)\s*$", question[:term.start()]):
        brief = not brief
    return "brief" if brief else "detailed"


def partition_in(question: str) -> str | None:
    """None leaves scope unspecified. An empty string explicitly selects all partitions."""
    if ALL_PARTITIONS.search(question):
        return ""
    match = re.search(r"\bBICP_[\w-]+\b", question, re.I | re.ASCII)
    if not match:
        match = re.search(rf"分区\s*[:：=]?\s*({NAME})|({NAME})\s*分区", question, re.I)
    return next((group for group in match.groups() if group), match[0]) if match else None


@dataclass(frozen=True)
class PreferenceRequest:
    fields: frozenset[str]
    patch: dict[str, str | None]
    read: bool = False


def preference_request(question: str) -> PreferenceRequest | None:
    if TEMPORARY.search(question) or re.match(r"^(?:日志|工具|文档|有人|他说|她说)", question):
        return None
    fields = set()
    if re.search(r"回复|回答|详略|排障|诊断|结论|讲|说", question) or DETAIL.search(question):
        fields.add("detail")
    if "分区" in question or re.search(r"\bBICP_", question, re.I):
        fields.add("partition")
    if "偏好" in question and not fields:
        fields.update(PREFERENCE_FIELDS)
    if not fields:
        return None
    preference_subject = re.search(r"偏好|默认(?:查询)?分区|(?:默认|平时).{0,4}(?:回复|回答|详略)", question)
    if preference_subject and READ_PREFERENCE.search(question) and not re.search(r"分区[的下里].{0,4}作业", question):
        return PreferenceRequest(frozenset(fields), {}, read=True)
    if RESET_START.match(question) and preference_subject:
        return PreferenceRequest(frozenset(fields), dict.fromkeys(fields))
    if not PREFERENCE_START.match(question):
        return None
    # Resource parameters are part of a single approved draft and cannot be set as preferences.
    if re.search(r"默认\s*(?:提交|取消|审批|重提|重跑)|自动\s*(?:提交|取消|审批)", question):
        return None
    if question.rstrip().endswith(("？", "?")):
        return None
    if not (preference_subject or DETAIL.search(question) or "partition" in fields
            or re.search(r"回答|回复|输出", question)):
        return None
    patch: dict[str, str | None] = {}
    detail = detail_in(question)
    if detail:
        patch["detail"] = detail
    partition = partition_in(question) if "partition" in fields else None
    if partition is not None:
        patch["partition"] = partition or None
    return PreferenceRequest(frozenset(fields), patch)


def format_preferences(preferences: dict, fields: frozenset[str]) -> str:
    labels = []
    if "detail" in fields:
        labels.append("诊断详略为" + DETAIL_LABELS.get(preferences.get("detail"), "标准"))
    if "partition" in fields:
        labels.append("默认查询分区为" + (preferences.get("partition") or "全部分区"))
    return "，".join(labels) + "。"


@dataclass(frozen=True)
class IncidentQuery:
    category: str = ""
    job_id: str = ""
    node: str = ""
    partition: str = ""
    exclude_job: str = ""
    preferred_partition: str = ""


def history_query(question: str, last_case: dict | None = None) -> IncidentQuery | None:
    if not HISTORICAL.search(question):
        return None
    category = next((key for key, marker in CASE_MARKERS.items() if marker.search(question)), "")
    match = JOB_REFERENCE.search(question)
    node = re.search(rf"节点\s+({NAME})|\b((?:cpu|gpu|test)-[A-Za-z0-9-]+)\b", question, re.I)
    if not (category or match or node or re.search(r"故障|作业失败|失败记录|报错|案例|排障历史|同类问题", question)):
        return None
    similar = bool(re.search(r"类似|相似|同类|同样", question))
    case = last_case if last_case and similar else {}
    return IncidentQuery(
        category=category or case.get("category", ""),
        job_id=next((g.upper() for g in match.groups() if g), "") if match else "",
        node=next((g for g in node.groups() if g), "") if node else "",
        partition=partition_in(question) or "",
        exclude_job=case.get("jobId", "") if not match else "",
        preferred_partition=case.get("partition", ""),
    )


def _snapshot(evidence: list[dict]) -> dict:
    if not evidence:
        return {}
    try:
        value = json.loads(evidence[0].get("raw", ""))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _references(evidence: list[dict]) -> list[dict]:
    return [{k: row[k] for k in ("id", "label", "source", "time") if k in row}
            for row in evidence if row.get("id") and row.get("source")]


def incident_from_result(result: dict, session: str = "", run: str = "") -> dict | None:
    if result.get("kind") != "result":
        return None
    finding = result.get("finding", {})
    evidence = finding.get("evidence", [])
    snapshot = _snapshot(evidence)
    job_id = str(result.get("jobId") or "")
    state = snapshot.get("state", "")
    category = FAILURE_CATEGORIES.get(state)
    if not category or not job_id or str(snapshot.get("id")) != job_id:
        return None
    references = _references(evidence)
    if not references:
        return None
    return {
        "id": f"job:{job_id}:{snapshot.get('submitted') or ''}:{state}", "jobId": job_id,
        "node": snapshot.get("node") or "", "partition": snapshot.get("partition") or "",
        "state": state, "category": category, "time": references[0].get("time", ""),
        "title": finding.get("title", state), "summary": finding.get("explanation", ""),
        "advice": finding.get("advice", ""), "certainty": finding.get("certainty", ""),
        "sessionId": session, "runId": run, "evidence": references,
    }


def incidents_from_report(report: dict) -> list[dict]:
    cases = []
    for item in report.get("items", []):
        if item.get("kind") != "node":
            continue
        evidence = item.get("evidence", [])
        snapshot = _snapshot(evidence)
        state = snapshot.get("state", "")
        node = item.get("node")
        refs = _references(evidence)
        if not node or snapshot.get("maintenance") or state not in {"DOWN", "FAIL", "FAILING", "DRAIN"} or not refs:
            continue
        sample = refs[0].get("time", "") or report["time"]
        cases.append({
            "id": f"node:{node}:{state}:{sample}", "jobId": "", "node": node,
            "partition": snapshot.get("partition") or "", "state": state, "category": "node",
            "time": sample, "title": f"节点 {node} 处于 {state}",
            "summary": item["text"], "advice": "", "certainty": "巡检记录",
            "reportId": report["id"], "evidence": refs,
        })
    return cases


def sortable_time(value: str) -> str:
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return ""
    return timestamp.astimezone(timezone.utc).isoformat() if timestamp.tzinfo else ""
