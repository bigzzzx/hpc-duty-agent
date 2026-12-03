"""Slurm observations visible to the service account and a local cluster simulator."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import threading
import time
from collections import deque
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Callable

from .logfiles import tail_log
from .ssh_idle import CPU_FIELDS, LOW_CPU_PERCENT, CpuWindow, SshCpuMonitor

if TYPE_CHECKING:
    from .ssh_transport import SshTransport


class ClusterError(ValueError):
    """The read failed or the operation was rejected before dispatch."""


class DispatchUncertain(ClusterError):
    """A write may have reached the scheduler; never retry automatically."""


SNAPSHOT = datetime.fromisoformat("2026-12-01T09:00:00+08:00")
DEMO_IDLE_JOB_ID = "84204"
JOB_ID = re.compile(r"[1-9][0-9]{0,11}(?:_[0-9]{1,10})?")
QUERY_JOB_ID = re.compile(r"[1-9][0-9]{0,11}(?:[_+][0-9]{1,10})?")
SLURM_JOB_NUMBER = re.compile(r"[1-9][0-9]{0,11}")
OP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}")
NAME = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,39}")
ACCOUNT_FIELDS = "JobID,User,JobName,Partition,State,ReqCPUS,ReqMem,AllocTRES,NodeList,Elapsed,Submit,Start,End"
FAILED_STATES = {"FAILED", "OUT_OF_MEMORY", "NODE_FAIL", "TIMEOUT", "BOOT_FAIL", "PREEMPTED"}
CPU_REVIEW_ADVICE = "核对应用阶段、作业输出及 GPU 或 I/O 活动，再判断是否需要处置。"
CPU_CANCEL_ADVICE = "请核对作业脚本和运行进度。确认测试作业处于空转后，建议批准取消以释放测试资源。"
ARCHIVED_JOB_SOURCE = "本地作业归档"
LOG_LABELS = {"stdout": "输出日志", "stderr": "错误日志", "combined": "输出与错误日志"}
_BATCH_COMMAND_NOT_FOUND = re.compile(
    r"^(?P<script>(?:[^:\n]*/)?slurm_script): line (?P<line>[1-9][0-9]{0,6}): "
    r"(?P<command>[A-Za-z0-9_./+@-]{1,100}): command not found[ \t]*$", re.MULTILINE,
)


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _datetime(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else None
    except ValueError:
        return None


def _evidence(job_id: str, label: str, source: str, raw: str, when: str) -> dict:
    raw = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", raw)
    raw = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", raw)
    if "PRIVATE KEY-----" in raw:
        raw = "[含私钥标记的日志片段已隐藏]"
    else:
        raw = re.sub(r"(?im)^.*(?:api[_-]?key|access[_-]?token|secret[_-]?(?:key|access[_-]key)|"
                     r"password|authorization)[\"']?\s*[:=].*$", "[敏感字段已隐藏]", raw)
    digest = hashlib.sha256(json.dumps([job_id, source, raw, when]).encode()).hexdigest()
    return dict(id="E-" + digest[:24], jobId=job_id, label=label, source=source,
                raw=raw, time=when)


def _claim(label: str, text: str, *evidence: dict, certainty: str = "已核实") -> dict:
    return dict(label=label, text=text, certainty=certainty,
                evidenceIds=list(dict.fromkeys(item["id"] for item in evidence)))


def _batch_command_error(job_id: str, logs: list[dict]) -> tuple[int, str, dict] | None:
    for item in sorted(logs, key=lambda entry: entry.get("logStream") not in {"stderr", "combined"}):
        if item.get("jobId") != job_id or not item.get("time"):
            continue
        for match in reversed(list(_BATCH_COMMAND_NOT_FOUND.finditer(item["raw"]))):
            spool_id = re.search(r"(?:^|/)job([0-9]+)/slurm_script$", match["script"])
            if spool_id and job_id.isdecimal() and spool_id[1] != job_id:
                continue
            return int(match["line"]), match["command"], item
    return None


def _rows(text: str, count: int) -> list[list[str]]:
    return [fields for line in text.splitlines()
            if len(fields := line.split("|")) == count]


class _Snapshot(str):
    """Remember the actual collection time when an RPC result is served from cache."""
    sampled_at: str


def _sampled_at(text: str) -> str:
    return getattr(text, "sampled_at", None) or _iso_now()


def _mem_gib(value: str) -> float | None:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([KMGTP]?)N?", value.upper())
    if not match:
        return None  # Per-CPU values must not be displayed as a node total.
    multiplier = {"K": 2**-20, "": 2**-10, "M": 2**-10, "G": 1, "T": 2**10, "P": 2**20}
    return float(match[1]) * multiplier[match[2]]


def _node_assessments(nodes: list[dict], events: list) -> list[dict]:
    """Correlate recent site signals without treating temporal proximity as a root cause."""
    directions = {
        "link_down": ("网络链路中断", "核对交换机端口、链路恢复时间和节点网络日志。"),
        "power_loss": ("供电异常", "核对电源事件和 BMC 日志，并检查故障开始时间。"),
        "slurmd_stop": ("slurmd 停止", "核对 slurmd 日志、服务退出状态和最近配置变更。"),
    }
    by_node: dict[str, list] = {}
    for event in events:
        if not isinstance(event, dict) or not isinstance(event.get("node"), str):
            continue
        if isinstance(event.get("kind"), str) and event["kind"] in directions:
            by_node.setdefault(event["node"], []).append(event)
    for node in nodes:
        state = node["state"]
        if state not in {"DOWN", "DRAIN", "FAIL", "FAILING", "MAINT"}:
            continue
        assessment = dict(title=f"调度器状态为 {state}，原因待查", certainty="根因待查",
                          advice="核对节点系统日志、维护窗口、网络与管理控制器记录。", signals=[])
        node["assessment"] = assessment
        if node.get("maintenance"):
            assessment.update(title="已匹配计划维护窗口", certainty="维护记录已核实",
                              advice="跟踪维护单及恢复时间，结束后重新检查节点状态。")
            continue
        observed = datetime.fromisoformat(node["sampled_at"])
        matched = set()
        for event in by_node.get(node["name"], []):
            when = _datetime(event.get("time"))
            source, message = event.get("source"), event.get("message")
            if not when or not (timedelta(0) <= observed - when <= timedelta(minutes=30)):
                continue
            if not isinstance(source, str) or not source or not isinstance(message, str) or not message:
                continue
            if len(assessment["signals"]) >= 8:
                break
            clean = _evidence(node["name"], "节点事件", source[:100], message[:500], when.isoformat())
            assessment["signals"].append({k: clean[k] for k in ("source", "time", "raw")})
            matched.add(event["kind"])
        if matched:
            hints = [directions[k] for k in sorted(matched)]
            assessment.update(title="同期事件提示可能原因：" + "、".join(label for label, _ in hints),
                              certainty="待交叉验证", advice="".join(advice for _, advice in hints))
    return nodes


class Cluster:
    test_partition = "BICP_Test"

    def __init__(self, mode: str = "demo", workdir: Path | str | None = None,
                 site_file: Path | str | None = None, state_dir: Path | str | None = None,
                 ssh: SshTransport | None = None, *, demo_owner: str = "lin",
                 ssh_test_cancel: bool = False, inspection_interval: int = 120):
        if mode not in {"demo", "live", "ssh"} or (mode == "ssh") != (ssh is not None):
            raise ClusterError("未知集群模式")
        self.mode = mode
        self._ssh = ssh
        self.ssh_test_cancel = bool(ssh and ssh_test_cancel)
        self._ssh_cpu = SshCpuMonitor(inspection_interval) if ssh else None
        self.archive_lookup: Callable[[str], dict | None] | None = None
        self.archive_accounting: Callable[[list[dict]], None] | None = None
        self.site_file = Path(site_file) if site_file and not ssh else None
        self._gate = threading.RLock()
        self._cache: dict = {}
        self._calls: deque = deque()
        self._site: dict = {}
        # 最近一次 logs() 未取得证据的原因，供调查进度和页面提示使用。
        self.log_note = ""
        self._slurm_conf = os.getenv("SLURM_CONF") if mode == "live" else None
        if ssh:
            self.owner, self.workdir = ssh.identity()
            self.template = ""
            return
        self.workdir = Path(workdir or ".").resolve(strict=True)
        if not self.workdir.is_dir():
            raise ClusterError("工作目录无效")
        self.owner = demo_owner
        if mode == "live":
            if os.name != "posix" or os.geteuid() == 0 or os.getuid() != os.geteuid():
                raise ClusterError("真实模式必须在 Linux 普通用户会话运行")
            import pwd
            self.owner = pwd.getpwuid(os.getuid()).pw_name
            self._site = self._read_site()
        else:
            self._demo = json.loads(Path(__file__).with_name("demo_cluster.json").read_text("utf-8"))
            directory = Path(state_dir or Path.home() / ".hpc-agent")
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._db = directory / "demo-slurm.sqlite3"
            with closing(sqlite3.connect(self._db)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS ops (id TEXT PRIMARY KEY, kind TEXT NOT NULL,"
                           " job TEXT NOT NULL, body TEXT NOT NULL, created TEXT NOT NULL)")
        argv = self._site.get("template_argv", ["/bin/hostname"])
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and
                a and len(a) <= 256 and not re.search(r"[\x00-\x1f]", a) for a in argv):
            raise ClusterError("template_argv 无效")
        if self.mode == "live" and not Path(argv[0]).is_absolute():
            raise ClusterError("受管程序必须采用绝对路径")
        self.template = "srun " + shlex.join(argv) if mode == "live" else "srun ./mesh-solve case.yaml"

    @property
    def read_only(self) -> bool:
        return self.mode == "ssh"

    def _read_site(self) -> dict:
        if not self.site_file:
            return {}
        if not self.site_file.is_absolute():
            raise ClusterError("站点配置需要绝对路径")
        # This file controls the approved template, executables and test-job registry.
        # Do not accept configuration from a location a submitting user can replace.
        for path in (*reversed(self.site_file.parents), self.site_file):
            try:
                info = path.lstat()
            except OSError as exc:
                raise ClusterError("无法核实站点配置路径") from exc
            if info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
                raise ClusterError("站点配置及其父目录须由 root 管理且不可由组或其他人写入")
        try:
            fd = os.open(self.site_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                st = os.fstat(stream.fileno())
                if (not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or
                        st.st_mode & 0o022 or st.st_size > 2_000_000):
                    raise ClusterError("站点配置类型或大小无效")
                value = json.loads(stream.read(2_000_001))
            if not isinstance(value, dict):
                raise ClusterError("站点配置必须是 JSON 对象")
            return value
        except (OSError, ValueError) as exc:
            raise ClusterError("站点配置不可读取或格式有误") from exc

    @property
    def partitions(self) -> list[str]:
        return sorted({n["partition"] for n in self.nodes()})

    def execution_context(self) -> dict:
        context = {"uid": os.getuid() if self.mode == "live" else None,
                "slurmBin": self._site.get("slurm_bin", "/usr/bin"), "slurmConf": self._slurm_conf}
        if self.ssh_test_cancel and self._ssh:
            context["ssh"] = self._ssh.settings.state_key
        return context

    def _command(self, args: list[str], stdin: str | None = None, *, write: bool = False) -> str:
        if self._ssh:
            if write or stdin is not None:
                raise ClusterError("SSH 模式只连接集群查询")
            return self._ssh.slurm(args)
        configured_bin = self._site.get("slurm_bin", "/usr/bin")
        if not isinstance(configured_bin, str) or not Path(configured_bin).is_absolute():
            raise ClusterError("slurm_bin 必须是绝对目录")
        search = os.pathsep.join((configured_bin, "/usr/bin", "/bin", "/usr/local/bin"))
        binary = shutil.which(args[0], path=search)
        if not binary:
            raise ClusterError(f"未安装 {args[0]}，请检查站点 Slurm 客户端")
        # SBATCH_* / SQUEUE_* overrides must not silently alter the approved operation.
        env = {"PATH": search, "HOME": str(Path.home()), "LC_ALL": "C",
               "SLURM_TIME_FORMAT": "standard"}
        if self._slurm_conf:
            env["SLURM_CONF"] = self._slurm_conf
        try:
            process = subprocess.Popen([binary, *args[1:]], cwd=self.workdir, env=env,
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise ClusterError(f"{args[0]} 未启动") from exc
        limit = 2_000_000
        output = bytearray()

        def read_output() -> None:
            assert process.stdout is not None
            with process.stdout as stream:
                output.extend(stream.read(limit + 1))
                if len(output) > limit:
                    process.kill()

        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()
        try:
            assert process.stdin is not None
            with process.stdin as pipe:
                if stdin:
                    pipe.write(stdin.encode())
            process.wait(timeout=8)
        except (OSError, subprocess.TimeoutExpired) as exc:
            process.kill()
            process.wait()
            error = DispatchUncertain if write else ClusterError
            raise error(f"{args[0]} 未取得确定回执") from exc
        finally:
            reader.join(timeout=1)
        if len(output) > limit or process.returncode != 0 or reader.is_alive():
            error = DispatchUncertain if write else ClusterError
            raise error(f"{args[0]} 未返回完整结果（退出码 {process.returncode}）")
        return output.decode("utf-8", "replace")

    def _read(self, args: list[str], fresh: bool = False) -> str:
        key = tuple(args)
        with self._gate:
            now = time.monotonic()
            saved = self._cache.get(key)
            if not fresh and saved and saved[0] > now:
                return saved[1]
            while self._calls and self._calls[0] < now - 60:
                self._calls.popleft()
            if len(self._calls) >= 48:
                raise ClusterError("集群查询已达每分钟预算，稍后再试")
            self._calls.append(now)
            output = _Snapshot(self._command(args))
            output.sampled_at = _iso_now()
            self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
            self._cache[key] = (now + 8, output)
            return output

    def _demo_jobs(self) -> list[dict]:
        rows = copy.deepcopy(self._demo["jobs"])
        for item in rows:
            item.setdefault("owner", self.owner)
            item.update(sampled_at=SNAPSHOT.isoformat(), source="演示 Slurm 快照")
        with closing(sqlite3.connect(self._db)) as db:
            for kind, job_id, body, created in db.execute("SELECT kind,job,body,created FROM ops ORDER BY rowid"):
                if kind == "submit":
                    rows.insert(0, dict(json.loads(body), id=job_id, owner=self.owner,
                                        state="PENDING", sampled_at=created, updated=created,
                                        elapsed="00:00:00", reason="Priority", gpu=0, node="",
                                        source="模拟调度器"))
                else:
                    for row in rows:
                        if row["id"] == job_id:
                            row.update(state="CANCELLED", updated=created, sampled_at=created)
        return rows

    def _accounting(self, job_id: str | None = None, *, fresh: bool = False) -> list[dict]:
        selector = ["--jobs", job_id] if job_id else ["--starttime", "now-1day"]
        raw = self._read(["sacct", "--local", "-X", "-nP", "--allusers", *selector,
                          "--format", ACCOUNT_FIELDS], fresh)
        records = []
        for id_, owner, name, part, state, cpu, mem, tres, node, elapsed, submit, start, end in _rows(raw, 13):
            if not owner or not QUERY_JOB_ID.fullmatch(id_) or not state.strip():
                continue
            gpu = re.search(r"(?:^|,)gres/gpu=(\d+)(?:,|$)", tres)
            records.append(dict(id=id_, owner=owner, name=name, partition=part, state=state.split()[0],
                                cpus=int(cpu) if cpu.isdecimal() else None, mem=_mem_gib(mem),
                                gpu=int(gpu[1]) if gpu else None, node=node, elapsed=elapsed,
                                submitted=submit, updated=next((v for v in (end, start, submit)
                                if v and v != "Unknown"), ""), sampled_at=_sampled_at(raw), source="sacct",
                                ended=end if end and end != "Unknown" else "", allocated_tres=tres))
        if self.archive_accounting:
            self.archive_accounting(records)
        return records

    def _active(self, fresh: bool = False, *, owner: str | None = None, job_id: str | None = None) -> list[dict]:
        selector = ["--user", owner] if owner else []
        if job_id:
            selector.extend(["--jobs", job_id])
        raw = self._read(["squeue", "--local", "--array", "--noheader", *selector,
                          "--format", "%i|%u|%j|%P|%T|%C|%m|%N|%r|%M|%V|%S|%A"], fresh)
        jobs = []
        for id_, user, name, part, state, cpu, mem, node, reason, elapsed, submit, start, scheduler_id in _rows(raw, 13):
            if user and (owner is None or user == owner) and QUERY_JOB_ID.fullmatch(id_):
                jobs.append(dict(id=id_, owner=user, name=name, partition=part, state=state,
                                 cpus=int(cpu) if cpu.isdecimal() else None, mem=_mem_gib(mem),
                                 node=node, reason=reason, elapsed=elapsed, submitted=submit,
                                 updated=start if state == "RUNNING" else submit, sampled_at=_sampled_at(raw),
                                 gpu=None, source="squeue", scheduler_id=scheduler_id))
        return jobs

    def jobs(self, *, job_id: str | None = None, fresh: bool = False) -> list[dict]:
        if self.mode == "demo":
            return self._demo_jobs()
        active = self._active(fresh, owner=self.owner if job_id else None, job_id=job_id)
        try:
            records = self._accounting(job_id, fresh=fresh)
        except ClusterError:
            if not active:
                raise
            records = []
            for job in active:
                job["coverage"] = "当前队列可用，历史记账不可用"
        merged = {job["id"]: job for job in records}
        for job in active:
            previous = merged.get(job["id"])
            if previous and (previous["owner"], previous["submitted"]) == (job["owner"], job["submitted"]):
                job["gpu"] = previous["gpu"]
                if (previous["state"], previous["updated"]) == ("RUNNING", job["updated"]):
                    job["allocated_tres"] = previous["allocated_tres"]
            merged[job["id"]] = job
        return sorted(merged.values(), key=lambda j: j["updated"], reverse=True)

    def _job(self, job_id: str) -> dict:
        if not isinstance(job_id, str) or not (QUERY_JOB_ID.fullmatch(job_id) or
                self.mode == "demo" and re.fullmatch(r"SIM-[0-9a-fA-F]{12}", job_id)):
            raise ClusterError("无效的作业编号")
        job = None
        source_error = None
        try:
            job = next((j for j in self.jobs() if j["id"] == job_id), None)
        except ClusterError as exc:
            source_error = exc
        if job:
            return job
        if self.mode != "demo":
            try:
                job = next((j for j in self._accounting(job_id) if j["id"] == job_id), None)
            except ClusterError as exc:
                source_error = exc
        if job:
            return job
        if self.archive_lookup and (archived := self.archive_lookup(job_id)):
            return {**archived, "source": ARCHIVED_JOB_SOURCE}
        if source_error:
            raise source_error
        raise ClusterError("服务账号可见的作业中找不到该 JobID")

    def job_snapshot(self, job_id: str) -> tuple[dict, dict]:
        job = self._job(job_id)
        raw = json.dumps({key: job.get(key) for key in (
            "id", "name", "owner", "state", "partition", "node", "reason", "elapsed", "cpus", "mem", "gpu", "submitted",
            "ended",
        )}, ensure_ascii=False)
        return job, _evidence(job_id, "调度与记账记录", job["source"], raw, job["sampled_at"])

    def job_steps(self, job: dict) -> tuple[list[list[str]], dict | None]:
        if self.mode == "demo" or job.get("source") == ARCHIVED_JOB_SOURCE:
            return [], None
        job_id = job["id"]
        records = self._read(["sacct", "--local", "-nP", "--user", job["owner"], "--jobs",
                              job_id, "--format", "JobID,State,ExitCode,MaxRSS"])
        steps = [row for row in _rows(records, 4) if row[0].startswith(job_id + ".")][:16]
        if not steps:
            return [], None
        raw = "JobID | State | ExitCode | MaxRSS\n" + "\n".join(" | ".join(row) for row in steps)
        return steps, _evidence(job_id, "作业步骤", "sacct", raw, _sampled_at(records))

    def nodes(self) -> list[dict]:
        if self.mode == "demo":
            demo = [dict(n, sampled_at=SNAPSHOT.isoformat()) for n in self._demo["nodes"]]
            return _node_assessments(demo, [])
        raw = self._read(["sinfo", "--local", "-N", "-h", "-o", "%N|%P|%T|%E"])
        rows = _rows(raw, 4)
        now = datetime.fromisoformat(_sampled_at(raw))
        site = self._read_site()
        windows = site.get("maintenance", [])
        events = site.get("node_events", [])
        if not isinstance(windows, list) or not isinstance(events, list):
            raise ClusterError("maintenance 和 node_events 必须为记录数组")
        result = []
        for name, part, state, reason in rows:
            state = state.upper().rstrip("*~#$%@!^-")
            state = {"DRAINED": "DRAIN", "DRAINING": "DRAIN"}.get(state, state)
            row = dict(name=name, partition=part.rstrip("*"), state=state, reason=reason,
                       sampled_at=now.isoformat(timespec="seconds"))
            for record in windows:
                if not isinstance(record, dict) or record.get("node") != name:
                    continue
                start, end = _datetime(record.get("start")), _datetime(record.get("end"))
                if record.get("id") and state in {"DRAIN", "DOWN", "MAINT"} and start and end and start <= now < end:
                    row.update(maintenance=record["id"], window=f"{start.isoformat()} – {end.isoformat()}")
                    break
            result.append(row)
        return _node_assessments(result, events)

    def log_names(self, job_id: str, *, legacy: bool = False) -> tuple[str, str]:
        prefix = self._ssh.settings.legacy_log_prefix if self._ssh and legacy else "slurm-"
        return f"{prefix}{job_id}.out", f"{prefix}{job_id}.err"

    def logs(self, job_id: str, *, expanded: bool = False, before: dict[str, int] | None = None,
             expected_submit: str | None = None, expected_owner: str | None = None) -> list[dict]:
        job = self._job(job_id)
        owner = job["owner"]
        submit_time = job.get("submitted")
        if ((expected_submit is not None and submit_time != expected_submit)
                or (expected_owner is not None and owner != expected_owner)):
            raise ClusterError("当前作业实例与原调查不一致")
        when = job["sampled_at"]
        self.log_note = ""
        if self.mode == "demo":
            if job_id == "84217":
                item = _evidence(job_id, LOG_LABELS["stdout"], "slurm-84217.out · 第 38 行",
                                 "slurmstepd: Detected 1 oom_kill event in StepId=84217.batch.", when)
                return [dict(item, logStream="stdout")]
            self.log_note = "演示数据没有该作业的日志样例"
            return []
        if not submit_time or submit_time == "Unknown":
            self.log_note = "记账未记录提交时间，无法核对日志归属"
            return []
        legacy_log_paths = False
        try:
            if self._ssh:
                fields = self._read(["sacct", "--helpformat"]).lower().split()
                legacy_log_paths = not {"stdout", "stderr"}.issubset(fields)
            format_ = "JobID,User,UID,Submit,WorkDir"
            if not legacy_log_paths:
                format_ += ",StdOut,StdErr"
            raw = self._read(["sacct", "--local", "-X", "-nP", "--user", owner, "--jobs", job_id,
                              "--format", format_], fresh=before is not None)
        except ClusterError as exc:
            self.log_note = f"读取记账失败：{exc}"
            return []
        array_job_id, _, array_task = job_id.partition("_")
        if array_task:
            # The task ID contains the two components of Slurm's default array filename.
            filename_tokens = {"%A": array_job_id, "%a": array_task}
        elif job_id.isdecimal():
            filename_tokens = {"%j": job_id}
        else:
            filename_tokens = {}
        allowed_names = self.log_names(job_id, legacy=legacy_log_paths)
        found = []
        seen = set()
        workflow = ""
        for id_, user, uid, submitted, wd, *paths in _rows(raw, 5 if legacy_log_paths else 7):
            if (id_, user, submitted) != (job_id, owner, submit_time) or not uid.isdecimal():
                continue
            if legacy_log_paths:
                # Older sacct clients record WorkDir but not the output path.
                paths = allowed_names[:1] if allowed_names == self.log_names(job_id) else allowed_names
            streams_by_path = {}
            for stream, pattern in zip(("stdout", "stderr"), paths):
                if not pattern:
                    continue
                expanded_path = re.sub(
                    r"%%|%[Aaj]", lambda match: filename_tokens.get(match[0], match[0]), pattern
                )
                target = PurePosixPath(wd) / expanded_path if self._ssh else Path(wd) / expanded_path
                if target.name not in allowed_names or target in seen:
                    continue
                streams_by_path[target] = "combined" if target in streams_by_path else stream
            for target, stream in streams_by_path.items():
                seen.add(target)
                item = self._log_evidence(
                    job_id, owner, target, stream, uid, submitted, legacy=legacy_log_paths,
                    before=before, expanded=expanded,
                    origin="工作目录与已配置的命名规则" if legacy_log_paths else "")
                if item:
                    found.append(item)
            if not found and legacy_log_paths and self._ssh:
                # Older accounting omits the output path and site names are not predictable:
                # match the work directory by JobID instead of relying on one prefix.
                found = self._logs_by_job_id(job_id, owner, submit_time, wd, uid, submitted,
                                             before=before, expanded=expanded)
                workflow = f"工作目录 {wd} 按作业号匹配"
        if not found and not self.log_note:
            self.log_note = workflow or "工作目录中没有找到与该作业号匹配的日志文件"
        return found

    def _log_evidence(self, job_id: str, owner: str, target, stream: str, uid: str, submitted: str,
                      *, legacy: bool, before: dict[str, int] | None, expanded: bool,
                      origin: str = "") -> dict | None:
        """Read one verified log window and turn it into evidence."""
        time_filter = {"not_before": submitted} if legacy else {}
        if before is not None:
            if target.name not in before:
                return None
            excerpt = self._tail(target, owner_uid=int(uid), limit=48 * 1024,
                                 before=before[target.name], **time_filter)
        else:
            excerpt = self._tail(target, owner_uid=int(uid), limit=65536 if expanded else 16384,
                                 **time_filter)
        if excerpt is None:
            return None
        text, offset = excerpt
        suffix = f" · {origin}" if origin else ""
        item = _evidence(job_id, LOG_LABELS[stream], f"{target.name}{suffix} · 字节 {offset} 起",
                         text, _iso_now())
        item.update(logStream=stream, logFile=target.name, logOffset=offset,
                    submitted=submitted, jobOwner=owner)
        return item

    def _logs_by_job_id(self, job_id: str, owner: str, submit_time: str, workdir: str, uid: str,
                        submitted: str, *, before: dict[str, int] | None,
                        expanded: bool) -> list[dict]:
        """Find log files whose name contains the JobID, whatever the site naming is."""
        root = PurePosixPath(self.workdir)
        directory = PurePosixPath(workdir)
        if not directory.is_absolute():
            directory = root / directory
        try:
            names = self._ssh.log_candidates(root, directory, job_id, owner_uid=int(uid),
                                             submitted=submitted)
        except ClusterError as exc:
            self.log_note = f"枚举工作目录失败：{exc}"
            return []
        if not names:
            self.log_note = f"工作目录 {workdir} 中没有文件名含 {job_id} 的日志"
            return []
        found = []
        for name in names:
            stream = "stderr" if name.endswith(".err") else "stdout"
            item = self._log_evidence(job_id, owner, directory / name, stream, uid,
                                      submitted, legacy=True, before=before, expanded=expanded,
                                      origin="工作目录按作业号匹配")
            if item:
                found.append(item)
        if not found:
            self.log_note = (f"工作目录 {workdir} 中匹配到 {len(names)} 个文件，"
                             f"但没有通过属主、修改时间或普通文件校验")
        return found

    def _tail(self, target: PurePosixPath | Path, *, owner_uid: int, limit: int = 16384,
              before: int | None = None, not_before: str | None = None) -> tuple[str, int] | None:
        if self._ssh:
            try:
                return self._ssh.log_window(PurePosixPath(self.workdir), PurePosixPath(target),
                                            owner_uid=owner_uid, limit=limit, before=before, not_before=not_before)
            except ClusterError:
                return None
        return tail_log(Path(self.workdir), Path(target), owner_uid=owner_uid, limit=limit,
                        before=before, not_before=not_before)

    def sample_ssh_cpu(self, jobs: list[dict]) -> tuple[dict[str, tuple[str, dict]], set[str], dict]:
        """Read live CPU counters in batches for the account's running allocations."""
        monitor = self._ssh_cpu
        assert monitor is not None
        running = {job["id"]: job for job in jobs if job["state"] == "RUNNING" and job["source"] == "squeue"}
        own = [job for job in running.values() if job["owner"] == self.owner]
        eligible = [
            job for job in own
            if SLURM_JOB_NUMBER.fullmatch(job["scheduler_id"]) and (job["cpus"] or 0) > 0
            and all(job[field] and job[field] not in {"Unknown", "N/A", "(null)"}
                    for field in ("submitted", "updated", "node"))
        ]
        sampled = set()
        evaluated = set()
        low = {}
        batch_size = 32
        with self._gate:
            monitor.keep_running({job["id"] for job in eligible})
            for offset in range(0, len(eligible), batch_size):
                batch = eligible[offset:offset + batch_size]
                for job_id, window in self._observe_ssh_cpu(batch).items():
                    sampled.add(job_id)
                    if window:
                        evaluated.add(job_id)
                        if window.percent <= LOW_CPU_PERCENT:
                            low[job_id] = self._ssh_cpu_evidence(job_id, window)
        counts = {"running": len(running), "sampled": len(sampled), "evaluated": len(evaluated),
                  "outsideAccount": len(running) - len(own)}
        return low, set(running) - evaluated, counts

    def _observe_ssh_cpu(self, jobs: list[dict], *, fresh: bool = False) -> dict[str, CpuWindow | None]:
        monitor = self._ssh_cpu
        assert monitor is not None
        selectors = ",".join(job["scheduler_id"] for job in jobs)
        try:
            raw = self._read(["sstat", "--allsteps", "-n", "-P", "--jobs", selectors, "--format", CPU_FIELDS], fresh)
        except ClusterError:
            if fresh:
                raise
            raw = ""
        when = datetime.fromisoformat(_sampled_at(raw))
        # Slurm may identify a step by the display ID or the allocation's numeric ID.
        by_step_id = {key: job["id"] for job in jobs for key in (job["scheduler_id"], job["id"])}
        rows = {job["id"]: [] for job in jobs}
        for line in raw.splitlines():
            step_id = line.partition("|")[0].strip()
            allocation, _, step = step_id.partition(".")
            if allocation in by_step_id and step and step != "extern":
                rows[by_step_id[allocation]].append(line)
        return {
            job["id"]: monitor.window(job, when)
            for job in jobs if monitor.observe(job, rows[job["id"]], when)
        }

    @staticmethod
    def _ssh_cpu_evidence(job_id: str, window: CpuWindow) -> tuple[str, dict]:
        summary = (f"两次 Slurm 采样相隔 {window.duration:.0f} 秒，{len(window.end.steps)} 个作业步骤的累计 "
                   f"CPU 时间由 {window.start.seconds:g} 秒增至 {window.end.seconds:g} 秒，"
                   f"区间平均用量占已分配 {window.cpus} 核的 {window.percent:.2f}%。")
        start = window.start.time.isoformat(timespec="seconds")
        end = window.end.time.isoformat(timespec="seconds")
        raw = f"{summary}\n\nJobID|AveCPU|NTasks|MaxRSS\n{start}\n{window.start.raw}\n{end}\n{window.end.raw}"
        return summary, _evidence(job_id, "作业级 CPU 采样", "sstat / AveCPU × NTasks", raw, end)

    def ssh_low_cpu(self, job: dict) -> tuple[str, dict] | None:
        """Look up the current allocation's latest low-CPU evidence without a new SSH query."""
        if not self._ssh_cpu or job["state"] != "RUNNING" or job["source"] != "squeue" or job["owner"] != self.owner:
            return None
        with self._gate:
            window = self._ssh_cpu.window(job, datetime.now(timezone.utc))
        if window and window.percent <= LOW_CPU_PERCENT:
            return self._ssh_cpu_evidence(job["id"], window)
        return None

    def ssh_cancel_eligible(self, job: dict) -> bool:
        if not self.ssh_test_cancel or (job["owner"], job["partition"], job["state"], job["cpus"], job["source"]) != (
            self.owner, self.test_partition, "RUNNING", 1, "squeue"
        ):
            return False
        if job["id"] != job.get("scheduler_id") or not SLURM_JOB_NUMBER.fullmatch(job["id"]):
            return False
        resources = dict(field.split("=", 1) for field in job.get("allocated_tres", "").split(",") if "=" in field)
        return resources.get("cpu") == "1" and all(
            value == "0" for key, value in resources.items() if key == "gres/gpu" or key.startswith("gres/gpu:")
        )

    def _ssh_idle_candidate(self, job_id: str, *, fresh: bool) -> dict | None:
        if not self.ssh_test_cancel or not SLURM_JOB_NUMBER.fullmatch(job_id):
            return None
        with self._gate:
            jobs = self.jobs(job_id=job_id, fresh=True) if fresh else self.jobs()
            job = next((job for job in jobs if job["id"] == job_id), None)
            if not job or not self.ssh_cancel_eligible(job):
                return None
            if fresh:
                self._observe_ssh_cpu([job], fresh=True)
            low = self.ssh_low_cpu(job)
            if not low:
                return None
        summary, proof = low
        identity = {"jobId": job_id, "owner": self.owner, "partition": self.test_partition, "node": job["node"],
                    "device": "1 CPU", "submitTime": job["submitted"], "startTime": job["updated"], "name": job["name"]}
        allocation = _evidence(job_id, "待处置作业", "squeue / sacct AllocTRES", json.dumps(
            {**identity, "state": job["state"], "allocatedTRES": job["allocated_tres"]}, ensure_ascii=False,
        ), job["sampled_at"])
        return {"jobId": job_id, "identity": identity, "owner": self.owner, "cpuSummary": summary,
                "recommendation": CPU_CANCEL_ADVICE, "evidence": [proof, allocation]}

    def idle_candidate(self, job_id: str, fresh: bool = False) -> dict | None:
        """Return a cancellation candidate with a recent allocation-specific sample window."""
        if not isinstance(job_id, str):
            return None
        if self.read_only:
            return self._ssh_idle_candidate(job_id, fresh=fresh)
        if not JOB_ID.fullmatch(job_id):
            return None
        threshold = 0
        window = timedelta(hours=1)
        interval = timedelta(minutes=5)
        if self.mode == "demo":
            if job_id != DEMO_IDLE_JOB_ID or self._job(job_id)["state"] != "RUNNING":
                return None
            now = SNAPSHOT
            start = now - timedelta(hours=1)
            device = "GPU-DEMO-04"
            node = "gpu-test-01"
            submitted = "2026-12-01T06:59:00"
            started = "2026-12-01T07:00:00"
            samples = [(start + timedelta(minutes=i * 5), 0.0) for i in range(13)]
        else:
            site = self._read_site()
            registered = site.get("test_jobs", {})
            record = registered.get(job_id) if isinstance(registered, dict) else None
            if not isinstance(record, dict) or record.get("owner") != self.owner:
                return None
            job = next((j for j in self._active(fresh, owner=self.owner) if j["id"] == job_id), None)
            if (not job or job["owner"] != self.owner or job["state"] != "RUNNING"
                    or job["partition"] != self.test_partition):
                return None
            node, submitted, started = job["node"], job["submitted"], job["updated"]
            device = record.get("device")
            if not isinstance(device, str) or not device or not re.fullmatch(r"[A-Za-z0-9_.:-]+", node):
                return None
            if (record.get("node"), record.get("submitTime"), record.get("startTime")) != (node, submitted, started):
                return None
            accounting = self._read(["sacct", "--local", "-X", "-nP", "--user", self.owner,
                                     "--jobs", job_id, "--format", "JobID,User,AllocTRES,Submit"], fresh)
            allocations = [tres for id_, user, tres, submit in _rows(accounting, 4)
                           if (id_, user, submit) == (job_id, self.owner, submitted)]
            if len(allocations) != 1 or "gres/gpu=1" not in allocations[0].split(","):
                return None
            policy = site.get("gpu_policy", {})
            if not isinstance(policy, dict):
                return None
            minutes = policy.get("window_minutes", 60)
            seconds = policy.get("interval_seconds", 300)
            threshold = policy.get("max_percent", 0)
            grace = policy.get("grace_minutes", 60)
            bounds = ((minutes, 10, 1440), (seconds, 10, 900),
                      (threshold, 0, 10), (grace, 0, 1440))
            if any(type(v) is not int or not low <= v <= high for v, low, high in bounds):
                return None
            window, interval = timedelta(minutes=minutes), timedelta(seconds=seconds)
            if interval * 2 > window:
                return None
            now = datetime.now(timezone.utc)
            start = now - window
            samples = []
            supplied = record.get("samples")
            if not isinstance(supplied, list):
                return None
            for point in supplied:
                if not isinstance(point, dict):
                    return None
                t, value = _datetime(point.get("time")), point.get("percent")
                if t is None or type(value) not in (int, float) or not 0 <= value <= 100:
                    return None
                if t > now:
                    return None
                if t >= start - interval * 2:
                    samples.append((t, value))
            samples.sort()
            if any(a[0] == b[0] for a, b in zip(samples, samples[1:])):
                return None
            # Require coverage of an entire hour. Duplicate points cannot fill gaps.
            if not samples or now - samples[-1][0] > interval:
                return None
            last = samples[-1][0]
            recent_start = last - window
            left = [p for p in samples if p[0] <= recent_start]
            if not left:
                return None
            samples = [left[-1]] + [p for p in samples if p[0] > recent_start]
            if any(val > threshold for _, val in samples):
                return None
            for prev, cur in zip(samples, samples[1:]):
                if not timedelta(0) < cur[0] - prev[0] <= interval:
                    return None
            try:
                actual_start = datetime.fromisoformat(started).astimezone()
                if actual_start > samples[0][0] or actual_start + timedelta(minutes=grace) > now:
                    return None
            except ValueError:
                return None
        identity = {"jobId": job_id, "owner": self.owner, "partition": self.test_partition,
                    "node": node, "device": device, "submitTime": submitted, "startTime": started}
        raw = f"JobID={job_id}  Node={node}  GPU={device}\n" + "\n".join(
            f"{t.isoformat()}  {v:g}%" for t, v in samples)
        evidence = _evidence(job_id, "作业级 GPU 采样", "登记的作业监控样本", raw, now.isoformat())
        return {"jobId": job_id, "identity": identity, "owner": self.owner,
                "partition": self.test_partition, "count": len(samples), "maxPercent": threshold,
                "start": samples[0][0].isoformat(), "end": samples[-1][0].isoformat(),
                "evidence": [evidence]}

    def diagnose(self, job_id: str, *, read_logs: Callable[..., list[dict]] | None = None,
                 observe: Callable[[str], None] | None = None) -> dict:
        read_logs = self.logs if read_logs is None else read_logs
        job, snapshot = self.job_snapshot(job_id)
        owner = job["owner"]

        def logs_for_job(*, expanded: bool = False) -> list[dict]:
            items = read_logs(job_id, expanded=True) if expanded else read_logs(job_id)
            if self.mode == "demo":
                return items
            return [e for e in items if (e.get("jobOwner"), e.get("submitted")) == (owner, job["submitted"])]

        state = job["state"]
        evidence = [snapshot]
        claims = [_claim("作业状态", f"采集时的记录显示作业 #{job_id} 处于 {state}。", snapshot)]
        if observe:
            observe(claims[0]["text"])
        if job["source"] == ARCHIVED_JOB_SOURCE:
            advice = "可核对归档状态和资源记录。进一步确认原因需要原作业日志或站点记账。"
            claims.append(_claim("取证范围", "本轮使用之前保存的作业记录。", snapshot))
            return dict(jobId=job_id, jobOwner=owner, job=job, canDraft=False,
                        title=f"归档作业状态为 {state}", explanation=claims[0]["text"],
                        advice=advice, certainty="已核实", evidence=evidence, claims=claims)
        title = f"作业状态为 {state}"
        advice = "核对作业输出和当前调度记录。"
        certainty = "已核实"
        if state == "PENDING":
            reason = (job.get("reason") or "").strip()
            if reason.casefold() in {"", "none", "(none)", "(null)", "unknown", "n/a", "未记录", "-"}:
                title, certainty = "作业在排队，等待原因待查", "等待原因待查"
                claims.append(_claim("等待原因", "本次缺少调度器报告的等待原因。", certainty="待核查"))
                advice = "重新采集该作业的 squeue Reason 字段。"
            else:
                reasons = {
                    "Priority": "等待较高优先级的作业调度",
                    "Resources": "等待申请的资源可用",
                    "Dependency": "等待前置作业满足依赖条件",
                }
                title = reasons.get(reason, "调度器报告了等待原因")
                if reason.startswith(("QOS", "Assoc")):
                    title = "调度器报告了 QoS 或账户关联约束"
                claims.append(_claim("等待原因", f"调度器本次报告的等待原因为 {reason}。", snapshot))
                if reason == "Resources":
                    certainty = "资源类型待查"
                    claims.append(_claim("受限资源", "需要核对具体受限的资源类型。", certainty="待核查"))
                next_steps = {
                    "Priority": "重查本作业的优先级及分区调度策略。",
                    "Resources": "核对 CPU、GPU、节点内存申请和分区可分配资源。",
                    "Dependency": "核对前置作业是否已达到依赖条件。",
                }
                advice = (next_steps.get(reason, "核对原因字段、QoS、账户配额或分区限制。")
                          + "严格排位和实际启动时间需要进一步确认。")
        elif state == "OUT_OF_MEMORY":
            title = "作业因内存超限而结束"
            certainty = "根因待查"
            claims.append(_claim("终止原因", "Slurm 记录了作业内存超限。", snapshot))
            claims.append(_claim("根因", "内存超限的具体来源待核查。", certainty="待核查"))
            advice = "检查输入规模和进程并发，核对作业步骤的峰值内存后调整申请。"
        elif state == "NODE_FAIL":
            title, certainty = "节点故障导致作业中止，离线根因待查", "根因待查"
            claims.append(_claim("终止原因", "Slurm 记录了分配节点故障。", snapshot))
            claims.append(_claim("根因", "需要作业结束时段的节点事件来确定故障原因。", certainty="待核查"))
            advice = "核对作业结束时段的节点系统日志、维护窗口与管理控制器事件。"
            try:
                current = next((n for n in self.nodes() if n["name"] == job.get("node")), None)
            except ClusterError:
                current = None
            if current:
                evidence.append(_evidence(job_id, "当前节点快照", "sinfo", json.dumps(current, ensure_ascii=False),
                                          current["sampled_at"]))
        elif state == "RUNNING":
            try:
                candidate = self.idle_candidate(job_id)
            except ClusterError:
                candidate = None
                advice = "当前无法读取作业级采样。可稍后重新核对。"
            if candidate and self.mode != "demo":
                identity = candidate["identity"]
                if (identity["owner"], identity["submitTime"], identity["startTime"], identity["node"]) != (
                    owner, job["submitted"], job["updated"], job["node"]
                ):
                    candidate = None
            if candidate and candidate.get("cpuSummary"):
                title, certainty = "测试作业 CPU 低利用提醒", "需人工核实"
                claims.append(_claim("CPU 采样", candidate["cpuSummary"], *candidate["evidence"]))
                advice = candidate["recommendation"]
                evidence.extend(candidate["evidence"])
            elif candidate:
                title, certainty = "测试作业 GPU 低利用提醒", "需人工核实"
                sample_summary = (f"在 {candidate['start']} 至 {candidate['end']}，该作业的单卡采样共 "
                                  f"{candidate['count']} 个，均不高于 {candidate['maxPercent']}%。")
                claims.append(_claim("GPU 采样", sample_summary, *candidate["evidence"]))
                claims.append(_claim("应用进度", "CPU 工作、I/O 和采样间的活动待核查。", certainty="待核查"))
                advice = "核对应用阶段与输出进度后，由管理员决定是否批准取消。"
                evidence.extend(candidate["evidence"])
            elif low_cpu := self.ssh_low_cpu(job):
                summary, proof = low_cpu
                title, certainty = "作业 CPU 低利用提醒", "需人工核实"
                claims.append(_claim("CPU 采样", summary, proof))
                advice = CPU_REVIEW_ADVICE
                evidence.append(proof)
        elif state in {"FAILED", "TIMEOUT", "CANCELLED", "BOOT_FAIL", "PREEMPTED"}:
            advice = "核对退出状态、运行时限及作业日志。"
            if state == "TIMEOUT":
                claims.append(_claim("终止原因", "Slurm 记录了作业达到运行时限。", snapshot))
            if state in {"FAILED", "BOOT_FAIL", "TIMEOUT"}:
                certainty = "根因待查"
            if state in {"BOOT_FAIL", "TIMEOUT"}:
                claims.append(_claim("根因", "需要作业步骤和应用日志来确定具体原因。", certainty="待核查"))
        if state not in {"PENDING", "RUNNING", "COMPLETED"}:
            logs = logs_for_job()
            if state == "OUT_OF_MEMORY":
                def oom_records(items: list[dict]) -> list[dict]:
                    return [e for e in items if any(
                        "slurmstepd:" in line and "oom_kill" in line and f"StepId={job_id}." in line
                        for line in e["raw"].splitlines()
                    )]

                matched = oom_records(logs)
                if logs and not matched and self.mode != "demo":
                    previous = logs_for_job(expanded=True)
                    if previous:
                        logs = previous
                        matched = oom_records(logs)
                if matched:
                    claims.append(_claim("日志记录", "授权日志中有该作业的 oom_kill 记录。", *matched))
            evidence.extend(logs)
            if not logs:
                claims.append(_claim("作业日志", "未取得可读取且与作业匹配的日志片段。", certainty="未取得"))
            if observe:
                labels = "、".join(dict.fromkeys(item["label"] for item in logs))
                observe(f"已读取{labels}。" if logs else "未取得可读取且与作业匹配的日志片段。")
            script_error = _batch_command_error(job_id, logs) if state == "FAILED" else None
            if script_error:
                line, command, log = script_error
                title = f"批处理脚本第 {line} 行命令未找到"
                text = f"日志显示 Shell 在批处理脚本第 {line} 行把 {command} 当作命令执行，随后报 command not found。"
                claims.append(_claim("脚本错误", text, log))
                if observe:
                    observe(text)
                if command == "EOF":
                    advice = (f"检查提交脚本第 {line} 行附近是否有多余的 EOF，或与上方的 <<EOF 开头不配对。"
                              "使用 <<EOF 时，结束标记须与开头一致、独占一行，行首和行尾都不要留空白。"
                              "同时检查脚本是否使用 LF 换行。")
                else:
                    advice = (f"核对提交脚本第 {line} 行的命令 {command}，检查计算节点上的软件模块、"
                              "可执行文件路径和 PATH。")
            try:
                steps, step_evidence = self.job_steps(job)
            except ClusterError:
                steps, step_evidence = [], None
            if step_evidence:
                evidence.append(step_evidence)
            if script_error:
                if step_evidence and any(row[0] == job_id + ".batch" and row[2] == "127:0" for row in steps):
                    certainty = "已核实"
                    claims.append(_claim("批处理退出状态", "批处理步骤退出码为 127:0，与命令未找到的报错一致。",
                                         script_error[2], step_evidence))
                else:
                    claims.append(_claim("退出原因", "需对照批处理步骤退出码确认这条脚本报错与作业失败的关系。",
                                         certainty="待核查"))
            elif state == "FAILED":
                reason = "当前日志片段没有匹配到已知的失败原因。" if logs else "需要该作业的可读日志来确认失败原因。"
                claims.append(_claim("根因", reason, certainty="待核查"))
                if not logs and owner != self.owner:
                    advice = "向作业所有者获取授权日志，并结合批处理步骤的退出码核查。"
        record = {key: job.get(key) for key in (
            "id", "name", "owner", "partition", "node", "state", "cpus", "mem",
            "gpu", "submitted", "sampled_at", "source",
        )}
        return dict(jobId=job_id, jobOwner=owner, job=record, canDraft=not self.read_only and owner == self.owner,
                    title=title, explanation=" ".join(claim["text"] for claim in claims),
                    advice=advice, certainty=certainty, evidence=evidence, claims=claims)

    def script(self, name: str, cpus: int, mem: int, minutes: int) -> str:
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ClusterError("作业名称须以字母开头，长度不超过 40")
        for val, limit in ((cpus, 32), (mem, 128), (minutes, 120)):
            if type(val) is not int or not 1 <= val <= limit:
                raise ClusterError("资源参数超出演示版测试配额")
        return (f"#!/bin/bash\n#SBATCH --job-name={name}\n#SBATCH --partition={self.test_partition}\n"
                f"#SBATCH --cpus-per-task={cpus}\n#SBATCH --mem={mem}G\n"
                f"#SBATCH --time={minutes // 60:02}:{minutes % 60:02}:00\n"
                f"#SBATCH --output=slurm-%j.out\n\n{self.template}\n")

    def _parameters(self, script: str) -> dict:
        if not isinstance(script, str) or len(script) > 8192:
            raise ClusterError("提交脚本不符合模板")
        match = re.search(r"--job-name=([\w-]+)\n[^\n]+\n#SBATCH --cpus-per-task=(\d+)\n"
                          r"#SBATCH --mem=(\d+)G\n#SBATCH --time=(\d\d):(\d\d):00\n", script)
        if not match:
            raise ClusterError("提交脚本不符合模板")
        name, cpu, mem, hours, minutes = match.groups()
        params = dict(name=name, cpus=int(cpu), mem=int(mem), minutes=int(hours)*60+int(minutes))
        if script != self.script(**params):
            raise ClusterError("提交内容与受管模板不一致")
        return params

    def submit_command(self, operation_id: str) -> list[str]:
        if not isinstance(operation_id, str) or not OP_ID.fullmatch(operation_id):
            raise ClusterError("操作编号无效")
        return ["sbatch", "--parsable", f"--comment=hpc-agent-{operation_id}"]

    def cancel_command(self, job_id: str) -> list[str]:
        job_pattern = SLURM_JOB_NUMBER if self._ssh else JOB_ID
        if not isinstance(job_id, str) or not job_pattern.fullmatch(job_id):
            raise ClusterError("取消仅支持单个明确的 JobID")
        return ["scancel", f"--user={self.owner}", f"--partition={self.test_partition}", "--state=RUNNING", job_id]

    def submit(self, script: str, operation_id: str) -> str:
        args = self.submit_command(operation_id)
        params = self._parameters(script)
        if self.mode == "demo":
            job_id = "SIM-" + hashlib.sha256(operation_id.encode()).hexdigest()[:12].upper()
            body = json.dumps(dict(params, partition=self.test_partition))
            self._demo_op(operation_id, "submit", job_id, body)
            return job_id
        output = self._command(args, script, write=True).strip()
        match = re.fullmatch(r"([1-9]\d*)(?:;[\w.-]+)?", output)
        if not match:
            raise DispatchUncertain("提交后未能解析 JobID，需要只读对账")
        with self._gate:
            self._cache.clear()
        return match[1]

    def _demo_op(self, operation_id: str, kind: str, job_id: str, body: str) -> None:
        with closing(sqlite3.connect(self._db)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT kind,job,body FROM ops WHERE id=?", (operation_id,)).fetchone()
            if row == (kind, job_id, body):
                return
            if row:
                raise ClusterError("该操作编号已经绑定其他操作")
            if kind == "cancel" and db.execute(
                    "SELECT 1 FROM ops WHERE kind='cancel' AND job=?", (job_id,)).fetchone():
                raise ClusterError("目标作业已经完成取消")
            db.execute("INSERT INTO ops VALUES (?,?,?,?,?)", (operation_id, kind, job_id, body, _iso_now()))

    def cancel(self, job_id: str, operation_id: str, expected_identity: dict) -> str:
        args = self.cancel_command(job_id)
        if not isinstance(operation_id, str) or not OP_ID.fullmatch(operation_id):
            raise ClusterError("操作编号无效")
        with self._gate:
            candidate = self.idle_candidate(job_id, fresh=True)
            if not candidate or expected_identity != candidate["identity"]:
                raise ClusterError("当前作业归属、资源、运行状态或低利用证据已发生变化")
            if self.mode == "demo":
                self._demo_op(operation_id, "cancel", job_id, "")
            elif self._ssh:
                self._ssh.cancel_idle_test(job_id)
            else:
                self._command(args, write=True)
            self._cache.clear()
        return job_id

    def reconcile(self, operation_id: str) -> str | None:
        tag = self.submit_command(operation_id)[-1].split("=", 1)[1]
        if self.mode == "demo":
            with closing(sqlite3.connect(self._db)) as db:
                row = db.execute("SELECT job FROM ops WHERE id=?", (operation_id,)).fetchone()
                return row[0] if row else None
        active = self._read(["squeue", "--local", "--noheader", "--user", self.owner,
                             "--format", "%i|%u|%k"], fresh=True)
        accounting = self._read(["sacct", "--local", "-X", "-nP", "--user", self.owner,
                                 "--starttime", "now-7days", "--format", "JobID,User,Comment"], fresh=True)
        matches = {j for j, user, comment in _rows(active + "\n" + accounting, 3)
                   if user == self.owner and comment == tag and JOB_ID.fullmatch(j)}
        return matches.pop() if len(matches) == 1 else None
