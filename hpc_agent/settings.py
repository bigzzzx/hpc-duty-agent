"""Per-user service configuration and credential boundaries."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import time
from pathlib import Path, PurePosixPath
from typing import Iterator
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class SshSettings:
    host: str
    user: str
    port: int
    known_hosts: Path
    log_root: PurePosixPath | None = None
    slurm_bin: PurePosixPath | None = None
    key_file: Path | None = None
    legacy_log_prefix: str = "slurm-"

    @classmethod
    def load(cls) -> SshSettings:
        host = os.getenv("HPC_SSH_HOST", "").strip().lower()
        user = os.getenv("HPC_SSH_USER", "").strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9._:-]*|::[0-9a-f:]+", host) or not user:
            raise ValueError("SSH 模式需要 HPC_SSH_HOST 和 HPC_SSH_USER")
        try:
            port = int(os.getenv("HPC_SSH_PORT", "22"))
        except ValueError as exc:
            raise ValueError("HPC_SSH_PORT 须为 1 至 65535") from exc
        if not 1 <= port <= 65535:
            raise ValueError("HPC_SSH_PORT 须为 1 至 65535")

        def remote_path(var: str) -> PurePosixPath | None:
            value = os.getenv(var)
            if not value:
                return None
            path = PurePosixPath(value)
            if not path.is_absolute() or ".." in path.parts or "\0" in value:
                raise ValueError(var + " 须为远端 Linux 的绝对路径")
            return path

        known_hosts = Path(os.getenv("HPC_SSH_KNOWN_HOSTS", "~/.ssh/known_hosts")).expanduser()
        key = os.getenv("HPC_SSH_KEY_FILE")
        prefix = os.getenv("HPC_SSH_LEGACY_LOG_PREFIX", "slurm-")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", prefix):
            raise ValueError("HPC_SSH_LEGACY_LOG_PREFIX 须为文件名前缀，可包含字母、数字、点、下划线和短横线")
        return cls(host, user, port, known_hosts, remote_path("HPC_SSH_LOG_ROOT"),
                   remote_path("HPC_SSH_SLURM_BIN"), Path(key).expanduser() if key else None, prefix)

    @property
    def state_key(self) -> str:
        identity = "\0".join((self.host, str(self.port), self.user))
        return hashlib.sha256(identity.encode()).hexdigest()[:20]


@dataclass(frozen=True)
class Settings:
    mode: str
    home: Path
    workdir: Path
    site_file: Path | None
    timezone: ZoneInfo
    report_at: time
    inspection_interval: int = 120
    ssh: SshSettings | None = None
    simulate_ssh_operations: bool = False
    ssh_test_cancel: bool = False

    @classmethod
    def load(cls) -> Settings:
        mode = os.getenv("HPC_CLUSTER_MODE", "demo")
        if mode not in ("demo", "live", "ssh"):
            raise ValueError("HPC_CLUSTER_MODE 需为 demo、live 或 ssh")
        home = Path(os.getenv("HPC_AGENT_HOME", "~/.hpc-agent")).expanduser().resolve() / mode
        ssh = SshSettings.load() if mode == "ssh" else None
        if ssh:
            home /= ssh.state_key
        site = os.getenv("HPC_SITE_FILE") if mode != "ssh" else None
        report_at = time.fromisoformat(os.getenv("HPC_REPORT_AT", "09:00"))
        if report_at.tzinfo is not None:
            raise ValueError("HPC_REPORT_AT 使用本地时间，例如 09:00")
        try:
            inspection_interval = int(os.getenv("HPC_INSPECTION_INTERVAL_SECONDS", "120"))
        except ValueError as exc:
            raise ValueError("HPC_INSPECTION_INTERVAL_SECONDS 需为正整数秒数") from exc
        if inspection_interval <= 0:
            raise ValueError("HPC_INSPECTION_INTERVAL_SECONDS 需为正整数秒数")
        return cls(mode, home, Path(os.getenv("HPC_WORKDIR", ".")).resolve(),
                   Path(site).expanduser().absolute() if site else None,
                   ZoneInfo(os.getenv("HPC_TIMEZONE", "Asia/Shanghai")),
                   report_at, inspection_interval, ssh)

    def prepare(self) -> None:
        if self.simulate_ssh_operations and self.mode != "ssh":
            raise ValueError("模拟操作开关仅供 SSH 模式使用")
        if self.ssh_test_cancel and (self.mode != "ssh" or self.simulate_ssh_operations):
            raise ValueError("真实测试取消只支持 SSH 模式，须与模拟操作分开启动")
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            info = self.home.stat()
            if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise PermissionError("运行目录须归当前账号所有且权限为 0700")
            if self.mode == "live" and os.geteuid() == 0:
                raise PermissionError("请以普通 Slurm 用户启动服务")


def token_file(path: Path) -> str:
    if not path.exists():
        secret = secrets.token_urlsafe(32)
        with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
        ) as handle:
            handle.write(secret + "\n")
    value = path.read_text().strip()
    if len(value) < 32:
        raise ValueError("认证文件内容无效")
    return value


def admin_digest(settings: Settings, owner: str) -> str | None:
    if settings.ssh_test_cancel:
        return hashlib.sha256(token_file(settings.home / "idle-test-admin-token").encode()).hexdigest()
    if settings.mode == "demo" or settings.simulate_ssh_operations:
        return hashlib.sha256(token_file(settings.home / "demo-admin-token").encode()).hexdigest()
    if settings.mode == "ssh":
        return None
    path = Path("/etc/hpc-agent/admin-tokens") / (owner + ".sha256")
    if not path.exists():
        return None
    for part in (path, *path.parents):
        info = part.lstat()
        if info.st_uid or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
            raise PermissionError("管理员凭据目录与摘要文件须由 root 管理")
    if not path.is_file() or path.stat().st_size > 128:
        raise ValueError("管理员凭据文件类型或大小无效")
    value = path.read_text().strip()
    if len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value):
        raise ValueError("管理员凭据摘要无效")
    return value


def model_enabled() -> bool:
    return bool(os.getenv("HPC_MODEL", "").strip())


def role_for(value: str, user_token: str, digest: str | None) -> str | None:
    if hmac.compare_digest(value.encode(), user_token.encode()):
        return "user"
    if digest and hmac.compare_digest(hashlib.sha256(value.encode()).hexdigest(), digest):
        return "admin"
    return None


@contextmanager
def exclusive_service(home: Path) -> Iterator[None]:
    with (home / "service.lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("同一运行目录已有服务正在运行") from exc
        yield
