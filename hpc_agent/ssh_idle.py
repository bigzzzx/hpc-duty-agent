"""Comparable Slurm CPU samples for SSH inspection and test cancellation."""
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime


MIN_CPU_WINDOW = 65
LOW_CPU_PERCENT = 1.0
CPU_FIELDS = "JobID%80,AveCPU,NTasks,MaxRSS"


def _cpu_counter(cpu: str, tasks: str, rss: str) -> tuple[int, float] | None:
    elapsed = re.fullmatch(r"(?:(\d+)-)?(\d+):(\d{2}):(\d{2}(?:\.\d+)?)", cpu)
    memory = re.fullmatch(r"(\d+(?:\.\d+)?)[KMGT]?", rss)
    if not tasks.isdecimal() or int(tasks) <= 0 or not elapsed or not memory or float(memory[1]) <= 0:
        return None
    average = (
        int(elapsed[1] or 0) * 86400 + int(elapsed[2]) * 3600 + int(elapsed[3]) * 60 + float(elapsed[4])
    )
    return int(tasks), average * int(tasks)


def _allocation(job: dict) -> tuple:
    return job["owner"], job["submitted"], job["updated"], job["node"], job["cpus"], job.get("scheduler_id")


@dataclass(frozen=True)
class CpuSample:
    time: datetime
    steps: dict[str, tuple[int, float]]
    raw: str

    @property
    def seconds(self) -> float:
        return sum(seconds for _, seconds in self.steps.values())


@dataclass(frozen=True)
class CpuWindow:
    start: CpuSample
    end: CpuSample
    cpus: int

    @property
    def duration(self) -> float:
        return (self.end.time - self.start.time).total_seconds()

    @property
    def percent(self) -> float:
        return (self.end.seconds - self.start.seconds) * 100 / (self.duration * self.cpus)


@dataclass
class _AllocationSamples:
    identity: tuple
    samples: deque[CpuSample] = field(default_factory=lambda: deque(maxlen=128))


class SshCpuMonitor:
    def __init__(self, inspection_interval: int):
        self.max_window = max(180, 2 * inspection_interval)
        self._jobs: dict[str, _AllocationSamples] = {}

    def keep_running(self, job_ids: set[str]) -> None:
        self._jobs = {job_id: value for job_id, value in self._jobs.items() if job_id in job_ids}

    def observe(self, job: dict, rows: list[str], when: datetime) -> bool:
        job_id = job["id"]
        steps = {}
        for row in rows:
            fields = row.split("|")
            if len(fields) != 4:
                self._jobs.pop(job_id, None)
                return False
            step_id, cpu, tasks, rss = (field.strip() for field in fields)
            step = step_id.partition(".")[2]
            counter = _cpu_counter(cpu, tasks, rss)
            if not counter or step in steps:
                self._jobs.pop(job_id, None)
                return False
            steps[step] = counter
        if not steps:
            self._jobs.pop(job_id, None)
            return False
        identity = _allocation(job)
        entry = self._jobs.get(job_id)
        if not entry or entry.identity != identity:
            entry = self._jobs[job_id] = _AllocationSamples(identity)
        if entry.samples:
            last = entry.samples[-1]
            if when == last.time:
                return True
            # A step change or counter reset breaks the comparable window.
            if (when < last.time or last.steps.keys() != steps.keys() or any(
                last.steps[step][0] != tasks or last.steps[step][1] > seconds
                for step, (tasks, seconds) in steps.items()
            )):
                entry.samples.clear()
        entry.samples.append(CpuSample(when, steps, "\n".join(rows)))
        return True

    def window(self, job: dict, now: datetime) -> CpuWindow | None:
        entry = self._jobs.get(job["id"])
        if not entry or entry.identity != _allocation(job):
            return None
        last = entry.samples[-1]
        if not 0 <= (now - last.time).total_seconds() <= self.max_window:
            return None
        for earlier in reversed(entry.samples):
            if MIN_CPU_WINDOW <= (last.time - earlier.time).total_seconds() <= self.max_window:
                return CpuWindow(earlier, last, job["cpus"])
        return None

