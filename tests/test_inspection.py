"""Check recurring inspection independently of the archived daily report."""
from __future__ import annotations

import os
import unittest
from datetime import datetime, time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from hpc_agent.api import Runtime, create_app
from hpc_agent.cluster import Cluster, ClusterError
from hpc_agent.inspection import Inspection
from hpc_agent.reports import Reports
from hpc_agent.settings import Settings
from hpc_agent.store import Store


class InspectionTest(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory()))
        zone = ZoneInfo("Asia/Shanghai")
        self.settings = Settings("demo", root / "state", root, None, zone, time(9))
        self.settings.prepare()
        self.store = Store(self.settings.home)
        self.cluster = Cluster("demo", root, state_dir=self.settings.home)
        self.inspection = Inspection(self.store, self.cluster)
        self.morning = datetime(2025, 12, 1, 9, tzinfo=zone)
        self.afternoon = self.morning.replace(hour=14)

    def test_new_alert_after_report_is_deduplicated_and_retains_its_evidence(self) -> None:
        reports = Reports(self.settings, self.store, self.cluster)
        with patch.object(self.cluster, "idle_candidate", return_value=None):
            morning_report = reports.generate(self.morning)
            self.inspection.collect(self.morning)
        self.assertFalse(any(item["kind"] == "idle" for item in morning_report["items"]))

        self.inspection.collect(self.afternoon)
        self.inspection.collect(self.afternoon.replace(minute=2))
        view = self.inspection.view("alerts")
        low_use = [item for item in view["items"] if item["kind"] == "idle"]
        self.assertEqual(len(low_use), 1)
        alert = low_use[0]
        self.assertEqual(alert["firstSeen"], self.afternoon.isoformat())
        self.assertIsNone(alert["endedAt"])
        self.assertNotIn("test-02", {item.get("node") for item in view["items"]})
        self.assertEqual(reports.generate(self.afternoon), morning_report)

        with patch.object(self.cluster, "idle_candidate", side_effect=ClusterError("采样读取失败")):
            self.inspection.collect(self.afternoon.replace(minute=4))
        self.assertEqual(self.inspection.view("alerts")["status"], "partial")
        self.assertIn(alert, self.inspection.view("alerts")["items"])

        with patch.object(self.cluster, "idle_candidate", return_value=None):
            self.inspection.collect(self.afternoon.replace(minute=6))
        restarted = Inspection(Store(self.settings.home), self.cluster)
        ended = next(item for item in restarted.view("alerts")["items"] if item["id"] == alert["id"])
        self.assertEqual(ended["endedAt"], self.afternoon.replace(minute=6).isoformat())
        self.assertEqual(ended["evidence"], alert["evidence"])

    def test_source_failures_keep_last_snapshot_and_do_not_clear_alerts(self) -> None:
        jobs = self.cluster.jobs()
        failed = [dict(job, source="sacct") for job in jobs if job["state"] == "OUT_OF_MEMORY"]
        active = [job for job in jobs if job["state"] in {"PENDING", "RUNNING"}]
        with patch.object(self.cluster, "jobs", return_value=active + failed):
            self.inspection.collect(self.morning)
        job_view = self.inspection.view("jobs")
        count = job_view["activeAlerts"]

        with patch.object(self.cluster, "jobs", side_effect=ClusterError("squeue 暂不可用")):
            self.inspection.collect(self.afternoon)
        stale = self.inspection.view("jobs")
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(stale["items"], job_view["items"])
        self.assertEqual(stale["sampledAt"], job_view["sampledAt"])
        self.assertEqual(stale["activeAlerts"], count)
        self.assertEqual(self.inspection.view("nodes")["sampledAt"], self.afternoon.isoformat())

        partial = [dict(job, coverage="历史记账不可用") for job in active]
        with patch.object(self.cluster, "jobs", return_value=partial):
            self.inspection.collect(self.afternoon.replace(minute=2))
        recovered = self.inspection.view("jobs")
        self.assertEqual(recovered["status"], "partial")
        self.assertIn(failed[0], recovered["items"])
        self.assertEqual(recovered["activeAlerts"], count)
        checks = self.inspection.view("alerts")["checks"]
        self.assertEqual(checks["cluster"]["status"], "ready")
        self.assertEqual(checks["jobs"]["status"], "partial")
        self.assertEqual(checks["jobs"]["counts"]["records"], len(active))
        self.assertIsNone(checks["jobs"]["counts"]["failed"])

    def test_web_polling_reads_shared_snapshot_and_saved_evidence(self) -> None:
        app = create_app(self.settings)
        with patch.dict(os.environ, {"HPC_MODEL": ""}), patch.object(Runtime, "_schedule"), TestClient(app) as client:
            runtime = app.state.runtime
            runtime.inspection.collect(self.afternoon)
            self.assertEqual(client.get("/api/inspection/jobs").status_code, 401)
            headers = {"Authorization": "Bearer " + runtime.token}

            with patch.object(runtime.cluster, "jobs") as jobs, patch.object(runtime.cluster, "nodes") as nodes:
                first = client.get("/api/inspection/jobs", headers=headers).json()
                self.assertEqual(client.get("/api/inspection/jobs", headers=headers).json(), first)
                self.assertEqual(client.get("/api/inspection/nodes", headers=headers).json()["status"], "ready")
                alerts = client.get("/api/inspection/alerts", headers=headers).json()
                jobs.assert_not_called()
                nodes.assert_not_called()
            low_use = next(item for item in alerts["items"] if item["kind"] == "idle")
            self.assertEqual([item["kind"] for item in first["attention"]["items"]], ["node", "idle"])
            self.assertEqual(alerts["checks"]["cluster"]["counts"]["maintenance"], 1)
            self.assertEqual(alerts["checks"]["jobs"]["counts"]["failed"], 2)
            evidence = low_use["evidence"][0]
            self.assertEqual(client.get(f"/api/evidence/{evidence['id']}", headers=headers).json()["raw"],
                             evidence["raw"])
