"""命令行入口：``zhijian-web`` / ``zhijian-worker``，或 ``python -m zhijian web|worker``。"""

from __future__ import annotations

import argparse

import uvicorn

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8002


def web(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> None:
    """启动 Web 服务。"""
    uvicorn.run("zhijian.app:app", host=host, port=port)


def worker() -> None:
    """启动后台翻译 worker。"""
    from .worker import main

    main()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="zhijian", description="纸间：本地论文阅读工作台")
    parser.add_argument("command", choices=("web", "worker"), help="启动 Web 或 Worker")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Web 监听地址")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Web 监听端口")
    args = parser.parse_args(argv)
    if args.command == "web":
        web(args.host, args.port)
    else:
        worker()
