import asyncio
from pathlib import Path

import pytest_asyncio

from voice_agent.config import Config
from voice_agent.controller import Controller


@pytest_asyncio.fixture
async def controller(tmp_path):
    c = Controller(Config(mode="demo", data_dir=tmp_path, workspace=Path.cwd()))
    await c.start()
    assert c.error is None
    await c.select("demo-reader")
    try:
        yield c
    finally:
        await c.close()


async def until(predicate, timeout=7):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)
