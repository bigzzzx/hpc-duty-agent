"""Run the service, open the local workspace, or start the terminal client."""
from __future__ import annotations

import argparse
import json
import os
import sys
import webbrowser
from dataclasses import replace
from getpass import getpass
from pathlib import Path
from urllib.parse import quote

from . import cli
from .settings import Settings


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args or args[0] not in {"serve", "open", "report", "audit", "reconcile", "follow-up"}:
        return cli.main(args)
    command = args[0]
    parser = argparse.ArgumentParser(prog="hpc-agent " + command)
    if command == "serve":
        parser.add_argument("--port", type=int, default=8765)
        parser.add_argument("--ssh-password", action="store_true", help="在终端交互输入 SSH 登录密码")
        operations = parser.add_mutually_exclusive_group()
        operations.add_argument("--simulate-operations", action="store_true", help="在 SSH 模式演示本机模拟提交、取消和审批")
        operations.add_argument("--real-test-cancel", action="store_true", help="在 SSH 模式审批取消本账号的低利用测试作业")
        options = parser.parse_args(args[1:])
        if not 0 < options.port <= 65535:
            parser.error("端口须为 1 至 65535")
        import uvicorn
        from dotenv import load_dotenv

        from .api import create_app

        env_file = Path.cwd() / ".env"
        if env_file.is_file():
            load_dotenv(env_file)
        try:
            settings = Settings.load()
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        if options.simulate_operations or options.real_test_cancel:
            if settings.mode != "ssh":
                parser.error("模拟操作和真实测试取消需要 HPC_CLUSTER_MODE=ssh")
            settings = replace(settings, simulate_ssh_operations=options.simulate_operations,
                               ssh_test_cancel=options.real_test_cancel)
        password = None
        if options.ssh_password:
            if settings.mode != "ssh" or not sys.stdin.isatty():
                parser.error("--ssh-password 需要在 SSH 模式的交互终端使用")
            try:
                password = getpass("SSH 登录密码：")
            except (EOFError, KeyboardInterrupt):
                return 130
            if not password:
                parser.error("SSH 登录密码不能为空")
        print(
            f"在浏览器打开 http://127.0.0.1:{options.port}/\n"
            f"Web 访问令牌文件 {settings.home / 'token'}",
            flush=True,
        )
        if settings.mode == "demo" or settings.simulate_ssh_operations:
            print(f"演示管理员令牌文件 {settings.home / 'demo-admin-token'}", flush=True)
        if settings.ssh_test_cancel:
            print(f"测试取消管理员令牌文件 {settings.home / 'idle-test-admin-token'}", flush=True)
        uvicorn.run(
            create_app(settings, ssh_password=password),
            host="127.0.0.1",
            port=options.port,
            access_log=False,
        )
        return 0
    parser.add_argument("--url", default=os.getenv("HPC_AGENT_URL", "http://127.0.0.1:8765"))
    parser.add_argument("--token-file", type=Path, default=os.getenv("HPC_AGENT_TOKEN_FILE"))
    if command == "reconcile":
        parser.add_argument("id", help="结果待核实的审批单号")
    if command == "follow-up":
        parser.add_argument("id", help="调查编号")
        parser.add_argument("action", choices=["log", "human"], help="补查更早日志或登记人工核查")
    options = parser.parse_args(args[1:])
    try:
        client = cli.Client(options.url, options.token_file or Settings.load().home / "token")
        if command == "open":
            client.json("/meta")
            if not webbrowser.open(options.url.rstrip("/") + "/#token=" + quote(client.token, safe="")):
                print("请在本机浏览器打开服务地址，使用令牌文件登录。")
        elif command == "report":
            print(json.dumps(client.json("/reports", {}), ensure_ascii=False, indent=2))
        elif command == "audit":
            cli._print(json.dumps(client.json("/audit"), ensure_ascii=False, indent=2))
        elif command == "follow-up":
            action = "earlier_log" if options.action == "log" else "human_review"
            result = client.json("/runs/" + quote(options.id, safe="") + "/follow-up", {"action": action})
            cli._print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            cli._print(json.dumps(client.json("/approvals/" + quote(options.id, safe="") + "/reconcile", {}),
                                  ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError) as exc:
        cli._print(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
