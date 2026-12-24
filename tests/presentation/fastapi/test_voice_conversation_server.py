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
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from src.presentation.fastapi.websocket_protocol import PatientWebSocketProtocol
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


class ShortCloseProtocol(PatientWebSocketProtocol):
    """uvicorn drops a connection 10 seconds after the close. Here that is much shorter."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.close_timeout = 0.3


@pytest.fixture
def server(world):
    # The pings of the server also wait behind the sound. The program answers them late.
    config = uvicorn.Config(
        world.program, host="127.0.0.1", port=0, lifespan="off", log_level="error",
        ws=ShortCloseProtocol, ws_ping_interval=0.1, ws_ping_timeout=20,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        wait_for(lambda: server.started, timeout=10)
        yield server
    finally:
        server.should_exit = True
        thread.join(10)
        assert not thread.is_alive()


def _connect(world, server, model: str = REALTIME):
    """A program with a small network buffer, so that the sound waits in the server."""
    port = server.servers[0].sockets[0].getsockname()[1]
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8192)
    sock.connect(("127.0.0.1", port))
    sock.setblocking(False)
    url = f"ws://127.0.0.1:{port}/v1/realtime?model={model}"
    if model == CAPTIONS:
        url += "&intent=transcription"
    headers = {"Authorization": f"Bearer {world.key}"}
    return connect(url, sock=sock, additional_headers=headers, max_queue=1, ping_interval=None, close_timeout=1)


async def _read_slowly(world, server, model: str) -> list[str]:
    async with _connect(world, server, model) as ws:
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
def test_row_3_a_ping_during_a_slow_write_does_not_end_the_connection(world, server, model):
    messages = asyncio.run(_read_slowly(world, server, model))
    assert messages == [json.dumps(event) for event in EVENTS]


async def _speak(ws) -> None:
    while True:
        await ws.send(json.dumps({"type": "input_audio_buffer.append", "audio": "A" * 6400}))
        await asyncio.sleep(0.02)


async def _get_the_reason(world, server) -> tuple[int, dict, str]:
    async with _connect(world, server) as ws:
        upstream = await asyncio.to_thread(world.upstream)
        speaking = asyncio.create_task(_speak(ws))
        upstream.emit(*EVENTS, ConnectionClosedError(Close(4000, "session_expired"), None))
        await asyncio.to_thread(world.ended_rows)
        await asyncio.to_thread(wait_for, lambda: 1 in world.clock.waits())
        world.clock.advance(1)
        sounds = 0
        while True:
            event = json.loads(await asyncio.wait_for(ws.recv(), 10))
            if event["type"] == "error":
                break
            sounds += 1
            await asyncio.sleep(0.1)
        await asyncio.wait_for(ws.wait_closed(), 10)
        speaking.cancel()
        return sounds, event["error"], ws.close_reason


def test_rows_11_and_12_a_program_that_plays_and_speaks_gets_the_reason_after_the_sound(world, server):
    """The microphone matters: a server that closes with unread data makes the program lose what is on its way."""
    sounds, error, close_reason = asyncio.run(_get_the_reason(world, server))
    assert 0 < sounds < len(EVENTS)
    assert error["code"] == close_reason == "upstream_error"


def _open_connections(server) -> int:
    return len(server.server_state.connections)


async def _read_nothing(world, server) -> None:
    async with _connect(world, server) as ws:
        upstream = await asyncio.to_thread(world.upstream)
        upstream.emit(*EVENTS)
        await asyncio.to_thread(wait_for, lambda: _pings_without_answer(server))
        # Row 9: the missing pong does not end it. The rule of 3 minutes does.
        assert [row["ended_at"] for row in world.rows()] == [None]
        world.clock.advance(180)
        rows = await asyncio.to_thread(world.ended_rows)
        assert rows[0]["end_reason"] == "voice_conversation_idle"
        await asyncio.to_thread(wait_for, lambda: 120 in world.clock.waits())
        assert (world.slots_in_use(), _open_connections(server)) == (0, 1)
        # Row 15: after 2 minutes, the server drops the connection. It does not wait for the unread sound.
        world.clock.advance(120)
        await asyncio.to_thread(wait_for, lambda: _open_connections(server) == 0)
        ws.transport.abort()


def _pings_without_answer(server) -> bool:
    """The ping timeout is over: uvicorn sent its close, and the close waits behind the sound."""
    return any(connection.close_sent for connection in server.server_state.connections)


def test_rows_9_and_15_a_program_that_reads_nothing(world, server):
    server.config.ws_ping_timeout = 0.2
    asyncio.run(_read_nothing(world, server))
