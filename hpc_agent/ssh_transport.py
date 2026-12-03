"""Keep a verified SSH connection for read-only Slurm and Linux log requests."""
from __future__ import annotations

import json
import re
import shlex
import threading
import time
from pathlib import Path, PurePosixPath

import paramiko

from .cluster import ClusterError, DispatchUncertain
from .settings import SshSettings


COMMAND_TIMEOUT = 12
OUTPUT_LIMIT = 2_000_000
SLURM_READS = {"sinfo", "squeue", "sacct", "sstat"}
_LOG_HELPER = Path(__file__).with_name("logfiles.py").read_bytes()


class SshTransport:
    def __init__(self, settings: SshSettings, password: str | None = None):
        self.settings = settings
        self._password = password
        self._client: paramiko.SSHClient | None = None
        self._lock = threading.RLock()

    def close(self) -> None:
        with self._lock:
            if self._client:
                self._client.close()
                self._client = None

    def _connect(self) -> paramiko.Transport:
        if self._client:
            active = self._client.get_transport()
            if active and active.is_active() and active.is_authenticated():
                return active
            self.close()
        cfg = self.settings
        client = paramiko.SSHClient()
        try:
            client.load_host_keys(str(cfg.known_hosts))
        except (OSError, paramiko.SSHException):
            raise ClusterError("无法读取 SSH known_hosts，请先核对并保存节点主机密钥") from None
        host_key_name = cfg.host if cfg.port == 22 else f"[{cfg.host}]:{cfg.port}"
        if not client.get_host_keys().lookup(host_key_name):
            raise ClusterError("known_hosts 缺少该节点，请先用 OpenSSH 核对并保存主机密钥")
        use_keys = self._password is None
        try:
            client.connect(
                cfg.host, port=cfg.port, username=cfg.user, password=self._password,
                key_filename=str(cfg.key_file) if use_keys and cfg.key_file else None,
                allow_agent=use_keys, look_for_keys=use_keys, timeout=5,
                banner_timeout=5, auth_timeout=5, channel_timeout=5,
            )
        except paramiko.BadHostKeyException:
            client.close()
            raise ClusterError("SSH 主机密钥与 known_hosts 不一致，请向站点核对指纹") from None
        except paramiko.AuthenticationException:
            client.close()
            raise ClusterError("SSH 身份认证失败，请核对账号、密钥或启动时输入的密码") from None
        except (OSError, EOFError, paramiko.SSHException):
            client.close()
            raise ClusterError("SSH 连接未建立，请检查节点地址、端口及登录方式") from None
        transport = client.get_transport()
        assert transport is not None
        transport.set_keepalive(30)
        self._client = client
        return transport

    def identity(self) -> tuple[str, PurePosixPath]:
        owner = self._run(["id", "-un"], "远端账号").strip()
        if owner != self.settings.user or owner == "root":
            raise ClusterError("SSH 会话必须以配置中的普通 Unix 账号运行")
        root = self.settings.log_root
        if root is None:
            remote_home = self._run(["printenv", "HOME"], "远端主目录").strip()
            root = PurePosixPath(remote_home)
            if not root.is_absolute() or "\n" in remote_home or ".." in root.parts:
                raise ClusterError("无法确定远端主目录，请设置 HPC_SSH_LOG_ROOT")
        return owner, root

    def slurm(self, args: list[str]) -> str:
        if not args or args[0] not in SLURM_READS:
            raise ClusterError("SSH 模式只允许 Slurm 查询命令")
        name = args[0]
        binary = str(self.settings.slurm_bin / name) if self.settings.slurm_bin else name
        argv = ["env", "LC_ALL=C", "SLURM_TIME_FORMAT=standard", binary, *args[1:]]
        return self._run(argv, name)

    def cancel_idle_test(self, job_id: str) -> None:
        if not re.fullmatch(r"[1-9][0-9]{0,11}", job_id):
            raise ClusterError("取消仅支持一个测试作业号")
        binary = str(self.settings.slurm_bin / "scancel") if self.settings.slurm_bin else "scancel"
        try:
            self._run([binary, f"--user={self.settings.user}", "--partition=BICP_Test",
                       "--state=RUNNING", job_id], "取消测试作业")
        except ClusterError as exc:
            raise DispatchUncertain(str(exc)) from exc

    def log_window(self, root: PurePosixPath, target: PurePosixPath, *,
                   owner_uid: int, limit: int, before: int | None,
                   not_before: str | None) -> tuple[str, int] | None:
        before_arg = "" if before is None else str(before)
        argv = ["python3", "-", str(root), str(target), str(owner_uid),
                str(limit), before_arg, not_before or ""]
        raw = self._run(argv, "远端日志读取", stdin=_LOG_HELPER)
        try:
            result = json.loads(raw)
        except ValueError:
            raise ClusterError("远端日志读取未返回有效结果") from None
        if result is None:
            return None
        if (not isinstance(result, list) or len(result) != 2
                or not isinstance(result[0], str) or len(result[0]) > limit
                or type(result[1]) is not int or result[1] < 0):
            raise ClusterError("远端日志读取未返回有效结果")
        return result[0], result[1]

    def log_candidates(self, root: PurePosixPath, directory: PurePosixPath, job_id: str, *,
                       owner_uid: int, submitted: str | None, limit: int = 20) -> list[str]:
        """List files in the job work directory whose name contains the JobID."""
        argv = ["python3", "-", "list", str(root), str(directory), job_id, str(owner_uid),
                submitted or "", str(limit)]
        raw = self._run(argv, "远端日志文件枚举", stdin=_LOG_HELPER)
        try:
            result = json.loads(raw)
        except ValueError:
            raise ClusterError("远端日志枚举未返回有效结果") from None
        if not isinstance(result, list) or not all(
                isinstance(name, str) and name and "/" not in name and name not in (".", "..")
                for name in result):
            raise ClusterError("远端日志枚举未返回有效结果")
        return result[:limit]

    def _run(self, argv: list[str], subject: str, *, stdin: bytes = b"") -> str:
        with self._lock:
            transport = self._connect()
            expired = threading.Event()

            def abort() -> None:
                expired.set()
                transport.close()

            # A server can stall before acknowledging its exec request.
            watchdog = threading.Timer(COMMAND_TIMEOUT, abort)
            watchdog.daemon = True
            watchdog.start()
            try:
                with transport.open_session(timeout=COMMAND_TIMEOUT) as channel:
                    channel.settimeout(COMMAND_TIMEOUT)
                    channel.exec_command(shlex.join(argv))
                    if stdin:
                        channel.sendall(stdin)
                    channel.shutdown_write()
                    output = self._read_channel(channel, expired, subject)
                    status = channel.recv_exit_status()
                if expired.is_set():
                    raise TimeoutError
                if status == -1:
                    raise EOFError
                if status != 0:
                    raise ClusterError(f"远端 {subject} 未成功完成（退出码 {status}）")
                return output.decode("utf-8", "replace")
            except (OSError, EOFError, paramiko.SSHException):
                self.close()
                detail = "超时" if expired.is_set() else "连接或命令通道中断"
                raise ClusterError(f"SSH {subject} 未取得结果（{detail}）") from None
            finally:
                watchdog.cancel()

    @staticmethod
    def _read_channel(channel: paramiko.Channel, expired: threading.Event, subject: str) -> bytes:
        stdout = bytearray()
        stderr_size = 0
        while not expired.is_set():
            output = channel.recv(32768) if channel.recv_ready() else b""
            errors = channel.recv_stderr(32768) if channel.recv_stderr_ready() else b""
            stdout.extend(output)
            stderr_size += len(errors)
            if len(stdout) + stderr_size > OUTPUT_LIMIT:
                raise ClusterError(f"远端 {subject} 返回的数据超过限制")
            if output or errors:
                continue
            if channel.exit_status_ready() and (channel.eof_received or channel.closed):
                return bytes(stdout)
            time.sleep(0.02)
        raise TimeoutError
