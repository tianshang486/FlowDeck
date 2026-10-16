"""FlowDeck 命令行入口：`flowdeck` 一键启动 API + Web UI + 调度器。

注意：本命令只负责启动 Web 服务，不加载任何业务流水线。
流水线靠你的入口脚本在 import 时注册（register_pipeline），用法：

    # 方式一：代码入口（推荐，业务项目用这个）
    python my_app.py

    # 方式二：CLI 起纯控制台（无业务流水线，仅查看数据/管理规则）
    flowdeck --host 127.0.0.1 --port 8655
"""

import argparse

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="flowdeck",
        description="FlowDeck 调度控制台：一键启动 API + Web UI + 调度器",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8655, help="监听端口（默认 8655）")
    args = parser.parse_args()

    uvicorn.run(
        "flowdeck:get_app",
        host=args.host,
        port=args.port,
        factory=True,
        ws_ping_interval=10,
        ws_ping_timeout=30,
        limit_concurrency=100,
        timeout_keep_alive=60,
    )


if __name__ == "__main__":
    main()
