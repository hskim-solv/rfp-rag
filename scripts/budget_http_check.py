"""Run the Node response checks against temporary loopback-only budget endpoints."""

import asyncio
import os
import shutil
import socket
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn

from rfp_rag.chunking import Chunk
from rfp_rag.reliability_demo import load_index
from rfp_rag.service.budget import BudgetIndex, create_budget_app


@asynccontextmanager
async def endpoint(index: BudgetIndex):
    try:
        with socket.socket(socket.AF_INET) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            server = uvicorn.Server(
                uvicorn.Config(
                    create_budget_app(index),
                    host="127.0.0.1",
                    port=port,
                    access_log=False,
                    log_level="error",
                    lifespan="off",
                )
            )
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        if task.done():
                            await task
                            raise RuntimeError("budget server exited before startup")
                        await asyncio.sleep(0.01)
                yield str(port)
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, 10)
    finally:
        index.close()


def integer_examples():
    return BudgetIndex(
        Chunk(f"num{i}-1", f"num{i}", f"num{i}", f"사업 예산: {value}원", {})
        for i, value in enumerate(
            (9007199254740991, 9007199254740992, 9007199254740993)
        )
    )


async def main():
    node = shutil.which("node")
    if not node:
        raise SystemExit("Node.js 22 or newer is required")
    client = Path(__file__).resolve().parents[1] / "tests" / "budget_http.test.mjs"
    async with (
        endpoint(load_index()) as full,
        endpoint(load_index(limit=1)) as limited,
        endpoint(integer_examples()) as edge,
    ):
        process = await asyncio.create_subprocess_exec(
            node,
            "--test",
            "--test-reporter=spec",
            str(client),
            env={
                "PATH": os.environ["PATH"],
                "BUDGET_FULL": full,
                "BUDGET_LIMITED": limited,
                "BUDGET_EDGE": edge,
            },
        )
        try:
            return await asyncio.wait_for(process.wait(), 30)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
