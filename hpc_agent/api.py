"""Local authenticated API shared by the terminal and browser clients."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import sysconfig
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .agent import role_specs, run_turn
from .approvals import Approvals
from .cluster import DEMO_IDLE_JOB_ID, Cluster, ClusterError
from .followups import perform_followup
from .inspection import Inspection, InspectionPage
from .reports import Reports
from .settings import Settings, admin_digest, exclusive_service, model_enabled, role_for, token_file
from .skills import Skills
from .store import Problem, Store, encode

if TYPE_CHECKING:
    from .ssh_transport import SshTransport


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Question(Input):
    question: str = Field(min_length=1, max_length=2000)


class Submission(Input):
    name: str = Field(min_length=1, max_length=40)
    cpus: int = Field(ge=1, le=32)
    mem: int = Field(ge=1, le=128)
    minutes: int = Field(ge=1, le=120)
    origin: str = Field(default="", max_length=80)


class Cancel(Input):
    jobId: str = Field(min_length=1, max_length=80)


class Decision(Input):
    decision: Literal["approve", "reject"]
    digest: str = Field(min_length=64, max_length=64)


class InvestigationAction(Input):
    action: Literal["earlier_log", "human_review"]


class SkillImport(Input):
    document: str = Field(min_length=1, max_length=12288)
    workflow: dict


class SkillState(Input):
    enabled: bool


class Runtime:
    def __init__(self, settings: Settings, ssh: SshTransport | None = None):
        self.settings = settings
        self.cluster = Cluster(settings.mode, workdir=settings.workdir, state_dir=settings.home,
                               site_file=settings.site_file, ssh=ssh, ssh_test_cancel=settings.ssh_test_cancel,
                               inspection_interval=settings.inspection_interval)
        self.store = Store(settings.home)
        self.cluster.archive_lookup = lambda job_id: self.store.archived_job(self.cluster.owner, job_id)
        self.cluster.archive_accounting = lambda jobs: self.store.archive_jobs(self.cluster.owner, jobs)
        self.store.recover()
        operation_cluster = self.cluster
        if settings.simulate_ssh_operations:
            directory = settings.home / "simulation"
            directory.mkdir(mode=0o700, exist_ok=True)
            # Only approvals reach the local simulator. All observations still use SSH.
            operation_cluster = Cluster(workdir=directory, state_dir=directory, demo_owner=self.cluster.owner)
        self.approvals = Approvals(self.store, operation_cluster)
        self.inspection = Inspection(self.store, self.cluster)
        self.reports = Reports(settings, self.store, self.cluster)
        self.skills = Skills(self.store, self.cluster.owner)
        self.token = token_file(settings.home / "token")
        self.admin = admin_digest(settings, self.cluster.owner)
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="investigation")
        self.stop = threading.Event()
        self.timer = threading.Thread(target=self._schedule, name="cluster-inspection", daemon=True)

    def _schedule(self) -> None:
        next_inspection = next_review = monotonic()
        while not self.stop.is_set():
            if monotonic() >= next_inspection:
                try:
                    findings = self.inspection.collect(datetime.now(self.settings.timezone))
                except Exception as exc:
                    self.inspection.mark_stale()
                    logging.getLogger(__name__).warning("集群状态采集暂未完成 (%s)", type(exc).__name__)
                else:
                    self._suggest_idle_cancels(findings)
                next_inspection = monotonic() + self.settings.inspection_interval
            if monotonic() >= next_review:
                try:
                    self.reports.scheduled(datetime.now(self.settings.timezone))
                    for item in self.approvals.list():
                        self.approvals.sync_review(item)
                except Exception as exc:
                    logging.getLogger(__name__).warning("日报或审批同步暂未完成 (%s)", type(exc).__name__)
                next_review = monotonic() + 60
            self.stop.wait(max(0, min(next_inspection, next_review) - monotonic()))

    def _suggest_idle_cancels(self, findings: list[dict]) -> None:
        if not self.cluster.ssh_test_cancel:
            return
        for item in findings:
            if item["kind"] == "idle" and item.get("candidate"):
                try:
                    self.approvals.propose_cancel(item["jobId"], suggested_by_inspection=True)
                except (Problem, ClusterError):
                    logging.getLogger(__name__).info("作业 %s 的取消建议暂不满足申请条件", item["jobId"])
                except Exception as exc:
                    logging.getLogger(__name__).warning("作业 %s 的取消建议暂未保存 (%s)",
                                                        item["jobId"], type(exc).__name__)

    def investigate(self, rid: str, sid: str, question: str, history: list) -> None:
        owner = self.cluster.owner
        try:
            def emit(event: str, payload: dict) -> None:
                self.store.emit(rid, event, payload)
            emit("progress", {"message": "已收到消息"})
            result = run_turn(question, history, cluster=self.cluster, owner=owner,
                              session_id=sid, state_dir=self.settings.home, emit=emit, store=self.store)
            if result.get("followUp"):
                result["runId"] = rid
            if result.get("kind") == "draft":
                params = Submission(**result["params"], origin=result.get("jobId") or "")
                item = self.approvals.create(**params.model_dump(), review_thread=result.pop("reviewThread", ""))
                result["approvalId"] = item["id"]
                emit("progress", {"message": "草案已冻结，等待人工审批", "approvalId": item["id"]})
            elif result.get("kind") == "cancel_draft":
                try:
                    item = self.approvals.propose_cancel(result["jobId"])
                except Problem as exc:
                    result = {"kind": "note", "text": str(exc)}
                else:
                    result["approvalId"] = item["id"]
                    emit("progress", {"message": "取消申请已冻结，等待管理员审批", "approvalId": item["id"]})
            self.store.finish(owner, rid, sid, result)
        except Exception as exc:
            msg = str(exc) if isinstance(exc, (ClusterError, Problem)) else (
                "调查未完成，请检查模型、工具或服务配置。" if model_enabled()
                else "调查未完成，请检查服务与数据源。")
            self.store.finish(owner, rid, sid, {"message": msg}, error=True)
            logging.getLogger(__name__).warning("调查 %s 未完成 (%s)", rid, type(exc).__name__)


def create_app(settings: Settings | None = None, *, ssh_password: str | None = None) -> FastAPI:
    settings = settings or Settings.load()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings.prepare()
        if model_enabled():
            endpoint = urlsplit(os.getenv("HPC_MODEL_BASE_URL", ""))
            if endpoint.scheme not in {"http", "https"} or not endpoint.hostname or endpoint.username or endpoint.password:
                raise ValueError("启用模型时请在 HPC_MODEL_BASE_URL 设置合法的模型端点")
            if importlib.util.find_spec("deepagents") is None:
                raise RuntimeError("模型模式需要安装 .[agent] 依赖")
            role_specs()
        with exclusive_service(settings.home), ExitStack() as cleanup:
            ssh = None
            if settings.ssh:
                if importlib.util.find_spec("paramiko") is None:
                    raise RuntimeError("SSH 模式需要安装项目的 .[ssh] 依赖")
                from .ssh_transport import SshTransport

                ssh = SshTransport(settings.ssh, ssh_password)
                cleanup.callback(ssh.close)
            rt = Runtime(settings, ssh)
            app.state.runtime = rt
            if settings.mode == "demo":
                rt.reports.generate()
            rt.timer.start()
            try:
                yield
            finally:
                rt.stop.set()
                await asyncio.to_thread(rt.timer.join)
                await asyncio.to_thread(rt.pool.shutdown, wait=True)

    app = FastAPI(title="HPC 集群值班台", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def protect_response(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    @app.exception_handler(Problem)
    async def problem_handler(request: Request, exc: Problem) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.exception_handler(ClusterError)
    async def cluster_handler(request: Request, exc: ClusterError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=400)

    def runtime() -> Runtime:
        return app.state.runtime

    def role(authorization: Annotated[str | None, Header()] = None) -> str:
        rt = runtime()
        scheme, _, credential = (authorization or "").partition(" ")
        result = role_for(credential, rt.token, rt.admin) if scheme.lower() == "bearer" else None
        if result is None:
            raise Problem(401, "请提供本服务的登录令牌")
        return result

    api = APIRouter(prefix="/api", dependencies=[Depends(role)])

    @api.get("/meta")
    def meta(actor: str = Depends(role)) -> dict:
        rt = runtime()
        c = rt.cluster
        operation_cluster = rt.approvals.cluster
        return {
            "owner": c.owner, "mode": c.mode, "workdir": str(c.workdir),
            "partition": operation_cluster.test_partition, "template": operation_cluster.template,
            "approvalWorkdir": str(operation_cluster.workdir), "isAdmin": actor == "admin",
            "modelEnabled": model_enabled(), "modelName": os.getenv("HPC_MODEL", "").strip(),
            "readOnly": c.read_only,
            "sshHost": rt.settings.ssh.host if rt.settings.ssh else None,
            "simulatedApprovals": rt.settings.simulate_ssh_operations,
            "sshTestCancel": c.ssh_test_cancel,
        }

    @api.get("/jobs")
    def jobs() -> list:
        return runtime().cluster.jobs()

    @api.get("/nodes")
    def nodes() -> list:
        return runtime().cluster.nodes()

    @api.get("/job-archive")
    def job_archive(q: str = Query("", max_length=100), page: int = Query(1, ge=1)) -> dict:
        rt = runtime()
        # Slurm accounting timestamps use the site's local clock.
        cutoff = (datetime.now(rt.settings.timezone) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
        return rt.store.archived_jobs(rt.cluster.owner, q, cutoff, page)

    @api.get("/inspection/{page}")
    def inspection(page: InspectionPage) -> dict:
        return runtime().inspection.view(page)

    @api.get("/skills")
    def skills() -> list[dict]:
        return runtime().skills.list()

    @api.post("/skills", status_code=201)
    def import_skill(body: SkillImport) -> dict:
        return runtime().skills.add(body.document, body.workflow, role_specs())

    @api.get("/skills/{name}")
    def skill_details(name: str) -> dict:
        return runtime().skills.get(name)

    @api.post("/skills/{name}/enabled")
    def set_skill_enabled(name: str, body: SkillState) -> dict:
        return runtime().skills.set_enabled(name, body.enabled, role_specs())

    @api.get("/sessions")
    def sessions() -> list:
        rt = runtime()
        return rt.store.sessions(rt.cluster.owner)

    @api.post("/sessions")
    def new_session() -> dict:
        rt = runtime()
        return rt.store.create_session(rt.cluster.owner)

    @api.post("/sessions/{sid}/runs", status_code=202)
    def start(sid: str, body: Question) -> dict:
        rt = runtime()
        question = body.question.strip()
        if not question:
            raise Problem(422, "请输入调查问题")
        rid, history = rt.store.start(rt.cluster.owner, sid, question)
        rt.pool.submit(rt.investigate, rid, sid, question, history)
        return {"id": rid, "status": "running"}

    @api.get("/runs/{rid}/events")
    async def stream(rid: str, request: Request, after: int = Query(0, ge=0),
                     last_event_id: Annotated[int | None, Header()] = None) -> StreamingResponse:
        rt = runtime()
        cursor = max(after, last_event_id or 0)
        batch = await asyncio.to_thread(rt.store.events, rt.cluster.owner, rid, cursor)

        async def body():
            position = cursor
            rows, done = batch
            while True:
                for event in rows:
                    position = event["seq"]
                    yield f"id: {position}\ndata: {encode(event)}\n\n"
                if done or await request.is_disconnected():
                    break
                await asyncio.sleep(0.15)
                rows, done = await asyncio.to_thread(rt.store.events, rt.cluster.owner, rid, position)

        return StreamingResponse(body(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @api.post("/runs/{rid}/follow-up")
    def follow_up(rid: str, body: InvestigationAction) -> dict:
        rt = runtime()
        return perform_followup(rt.store, rt.cluster, rid, body.action)

    @api.get("/evidence/{eid}")
    def evidence(eid: str) -> dict:
        rt = runtime()
        with rt.store.connection() as db:
            row = db.execute("SELECT body FROM evidence WHERE id=? AND owner=?", (eid, rt.cluster.owner)).fetchone()
        if not row:
            raise Problem(404, "证据不存在")
        return json.loads(row[0])

    @api.get("/approvals")
    def approvals() -> list:
        return runtime().approvals.list()

    @api.get("/simulated-jobs")
    def simulated_jobs() -> list:
        rt = runtime()
        if not rt.settings.simulate_ssh_operations:
            raise Problem(404, "当前工作台未启用模拟操作")
        return [job for job in rt.approvals.cluster.jobs()
                if job["id"] == DEMO_IDLE_JOB_ID or job["id"].startswith("SIM-")]

    @api.post("/approvals")
    def propose(body: Submission) -> dict:
        return runtime().approvals.create(**body.model_dump())

    @api.post("/approvals/cancel")
    def cancel(body: Cancel) -> dict:
        return runtime().approvals.propose_cancel(body.jobId)

    @api.get("/approvals/{aid}")
    def approval(aid: str) -> dict:
        return runtime().approvals.get(aid)

    @api.post("/approvals/{aid}/decision")
    def decide(aid: str, body: Decision, actor: str = Depends(role)) -> dict:
        return runtime().approvals.decide(aid, body.digest, body.decision, actor)

    @api.post("/approvals/{aid}/reconcile")
    def reconcile(aid: str) -> dict:
        return runtime().approvals.reconcile(aid)

    @api.get("/reports")
    def reports() -> list:
        return runtime().reports.list()

    @api.get("/reports/dates")
    def report_dates() -> list[str]:
        return runtime().reports.dates()

    @api.get("/reports/entry")
    def report_entry(day: str = Query("", max_length=10)) -> dict | None:
        report = runtime().reports.get(day)
        if day and report is None:
            raise Problem(404, "没有该日期的日报")
        return report

    @api.post("/reports")
    def report() -> dict:
        return runtime().reports.generate()

    @api.get("/audit")
    def audit(limit: int = Query(100, ge=1, le=500)) -> list:
        rt = runtime()
        with rt.store.connection() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM audit WHERE owner=? ORDER BY seq DESC LIMIT ?", (rt.cluster.owner, limit))]

    app.include_router(api)
    web = Path(__file__).resolve().parents[1] / "web"
    if not (web / "index.html").is_file():
        web = Path(sysconfig.get_path("data")) / "share/hpc-duty-agent/web"
    app.mount("/", StaticFiles(directory=web, html=True), name="workspace")
    return app
