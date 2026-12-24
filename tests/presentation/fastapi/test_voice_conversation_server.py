"""The WebSocket implementation of the web server, with real sockets and a program that reads slowly."""

from __future__ import annotations

import asyncio
import base64
import json
import random
import socket
import threading

import pytest
import uvicorn
from websockets.asyncio.client import connect

from voice_conversation_fakes import CAPTIONS, GREETING, REALTIME, VoiceWorld, wait_for

# Together more than the network buffers of both sides hold, and less than the limit of the router.
# Random, because the connection compresses its messages.
EVENTS = [
    {"type": "response.output_audio.delta", "delta": base64.b64encode(random.Random(number).randbytes(75_000)).decode()}
    for number in range(70)
]


@pytest.fixture
def world(tmp_path):
    world = VoiceWorld(tmp_path)
    world.check(realtime=(REALTIME,), captions=(CAPTIONS,), choice="picked")
    return world


@pytest.fixture
def port(world):
    server = uvicorn.Server(uvicorn.Config(world.program, host="127.0.0.1", port=0, lifespan="off", log_level="error"))
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        wait_for(lambda: server.started, timeout=10)
        yield server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        thread.join(10)


async def _read_slowly(world, port: int, model: str) -> list[str]:
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8192)
    sock.connect(("127.0.0.1", port))
    sock.setblocking(False)
    url = f"ws://127.0.0.1:{port}/v1/realtime?model={model}"
    headers = {"Authorization": f"Bearer {world.key}"}
    async with connect(url, sock=sock, additional_headers=headers, max_queue=1, ping_interval=None) as ws:
        upstream = await asyncio.to_thread(world.upstream)
        upstream.emit(*EVENTS)
        # The program reads nothing now, so a write of the server waits. The server must answer each ping.
        pongs = []
        for _ in range(5):
            await asyncio.sleep(0.1)
            pongs.append(await ws.ping())
        messages = []
        while len(messages) < len(EVENTS):
            message = await asyncio.wait_for(ws.recv(), 10)
            if message != GREETING:
                messages.append(message)
        await asyncio.wait_for(asyncio.gather(*pongs), 10)
    return messages


@pytest.mark.parametrize("model", [REALTIME, CAPTIONS])
def test_a_ping_during_a_slow_write_does_not_end_the_connection(world, port, model):
    messages = asyncio.run(_read_slowly(world, port, model))
    assert messages == [json.dumps(event) for event in EVENTS]
