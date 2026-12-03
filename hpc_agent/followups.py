"""Finish an unresolved investigation with one targeted read or a human review record."""
from __future__ import annotations

import logging

from .cluster import Cluster, ClusterError
from .store import Store


def perform_followup(store: Store, cluster: Cluster, rid: str, action: str) -> dict:
    owner = cluster.owner
    original, previous = store.claim_investigation_action(owner, rid, action)
    if previous is not None:
        return previous

    summary = original["followUp"]
    evidence = original.get("finding", {}).get("evidence", original.get("partialEvidence", []))
    result = {
        "kind": "investigation_action", "runId": rid, "action": action,
        "jobId": summary["jobId"], "next": summary["next"],
    }
    if action == "human_review":
        refs = {e["id"]: {k: e.get(k, "") for k in ("id", "label", "source", "time")}
                for e in [*evidence, *original.get("supplementalEvidence", [])]}
        finding = original.get("finding", {})
        result.update(status="pending_human", text="已登记为待人工核查。",
                      reason=summary["text"], checked=summary["checked"],
                      observation=finding.get("explanation", ""), evidence=list(refs.values()))
    else:
        earlier = _read_earlier(cluster, summary["jobId"], evidence)
        result.update(earlier)
    return store.finish_investigation_action(owner, result)


def _read_earlier(cluster: Cluster, job_id: str, evidence: list[dict]) -> dict:
    names = {*cluster.log_names(job_id), *cluster.log_names(job_id, legacy=True)}
    candidates = [row for row in evidence if row.get("jobId") == job_id
                  and row.get("submitted") not in (None, "", "Unknown")
                  and row.get("logFile") in names
                  and isinstance(row.get("logOffset"), int) and row["logOffset"] > 0]
    if not candidates:
        return {"status": "unavailable", "text": "原调查没有可用于定位的更早日志。可转人工核查。"}
    submit = candidates[0]["submitted"]
    owner = candidates[0].get("jobOwner", cluster.owner)
    before = {row["logFile"]: row["logOffset"] for row in candidates
              if (row["submitted"], row.get("jobOwner", cluster.owner)) == (submit, owner)}
    try:
        logs = cluster.logs(job_id, before=before, expected_submit=submit, expected_owner=owner)
    except ClusterError as exc:
        return {"status": "unavailable", "text": f"补查停止。{exc}。可转人工核查。"}
    except Exception as exc:
        logging.getLogger(__name__).warning("补查作业日志失败 (%s)", type(exc).__name__)
        return {"status": "unavailable", "text": "补查时无法读取更早日志。可转人工核查。"}
    if not logs:
        return {"status": "unavailable", "text": "这次补查没有取得更早的日志。可转人工核查。"}
    return {"status": "complete", "text": "已补充更早的作业日志，可结合本次证据核查。", "evidence": logs}
