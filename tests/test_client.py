"""Integration tests for client.py against a local aiohttp HTTPS+WSS server."""

from __future__ import annotations

import asyncio
import base64
import copy
import logging
import ssl
import sys
import time
import types
from typing import Any

import pytest
from aiohttp import web
from custom_components.ha_atv_bridge.client import (
    MAX_ARTWORK_BYTES,
    BridgeCertMismatchError,
    BridgeConnectionError,
    BridgePairError,
    BridgeRateLimitError,
    BridgeTlsHandshakeError,
    BridgeWsClient,
    async_fetch_artwork,
    async_fetch_info,
    async_fetch_remote_artwork,
    async_pair,
    compute_artwork_hash,
    is_valid_image_bytes,
    verify_image_with_pillow,
)
from custom_components.ha_atv_bridge.const import WS_CLOSE_TOKEN_REVOKED
from custom_components.ha_atv_bridge.models import (
    HealthSnapshot,
    HelloPayload,
    StateSnapshot,
)

VALID_PIN = "482910"
RATE_LIMITED_PIN = "999999"
VALID_TOKEN = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


class MockBridgeServer:
    """Configurable local HTTPS+WSS mock implementing wire protocol v1."""

    def __init__(
        self,
        ssl_ctx: ssl.SSLContext,
        cert_fp: str,
        vectors: dict[str, Any],
    ) -> None:
        self.ssl_ctx = ssl_ctx
        self.cert_fp = cert_fp
        self.vectors = vectors

        self.respond_to_ping = True
        self.close_with_revoked = False
        self.drop_first_ws = False
        self.ws_connections = 0
        self.seen_auth_headers: list[str | None] = []
        self.seen_query_strings: list[str] = []
        self.seen_pings: list[str] = []
        self.seen_commands: list[dict[str, Any]] = []
        self.push_state_on_connect: dict[str, Any] | None = None
        self.push_health_on_connect: dict[str, Any] | None = None
        self.artwork_bytes: bytes | None = None
        self.artwork_content_type: str = "image/jpeg"
        self.artwork_chunk_size: int | None = None
        self.artwork_chunk_gate: asyncio.Event | None = None
        self.artwork_first_chunk_sent: asyncio.Event | None = None
        self.artwork_seen_hashes: list[str | None] = []
        self.artwork_force_content_length: int | None = None
        self.remote_artwork_bytes: bytes | None = None
        self.remote_artwork_content_type: str = "image/jpeg"

        self._runner: web.AppRunner | None = None
        self.host = "127.0.0.1"
        self.port = 0

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/api/v1/info", self._handle_info)
        app.router.add_post("/api/v1/pair", self._handle_pair)
        app.router.add_get("/api/v1/ws", self._handle_ws)
        app.router.add_get("/api/v1/artwork", self._handle_artwork)
        app.router.add_get("/remote/art.jpg", self._handle_remote_artwork)

        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, 0, ssl_context=self.ssl_ctx)
        await site.start()
        assert site._server is not None
        self.port = site._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def _handle_info(self, request: web.Request) -> web.Response:
        payload = copy.deepcopy(self.vectors["info"])
        payload["cert_fp"] = self.cert_fp
        return web.json_response(payload)

    async def _handle_pair(self, request: web.Request) -> web.Response:
        body = await request.json()
        pin = body.get("pin")
        if pin == RATE_LIMITED_PIN:
            return web.json_response(
                {"error": "rate_limited", "message": "Too many failed attempts"},
                status=429,
            )
        if pin != VALID_PIN:
            return web.json_response(
                {"error": "invalid_pin", "message": "PIN invalid or expired"},
                status=401,
            )
        payload = copy.deepcopy(self.vectors["pair_response"])
        payload["token"] = VALID_TOKEN
        payload["cert_fp"] = self.cert_fp
        return web.json_response(payload)

    async def _handle_artwork(self, request: web.Request) -> web.StreamResponse:
        auth_header = request.headers.get("Authorization")
        self.seen_auth_headers.append(auth_header)
        if auth_header != f"Bearer {VALID_TOKEN}":
            return web.json_response({"error": "unauthorized"}, status=401)
        if self.artwork_bytes is None:
            return web.json_response(
                {"error": "no_artwork", "message": "No active media artwork available"},
                status=404,
            )
        req_hash = request.query.get("hash")
        self.artwork_seen_hashes.append(req_hash)
        if req_hash and req_hash != compute_artwork_hash(self.artwork_bytes):
            return web.json_response(
                {"error": "artwork_hash_mismatch", "message": "Requested hash not active"},
                status=404,
            )
        if self.artwork_chunk_size is not None:
            headers = {"Content-Type": self.artwork_content_type}
            if self.artwork_force_content_length is not None:
                headers["Content-Length"] = str(self.artwork_force_content_length)
            resp = web.StreamResponse(status=200, headers=headers)
            await resp.prepare(request)
            data = self.artwork_bytes
            step = self.artwork_chunk_size
            first = True
            for offset in range(0, len(data), step):
                await resp.write(data[offset : offset + step])
                await resp.drain()
                if first and self.artwork_chunk_gate is not None:
                    first = False
                    if self.artwork_first_chunk_sent is not None:
                        self.artwork_first_chunk_sent.set()
                    await self.artwork_chunk_gate.wait()
                await asyncio.sleep(0)
            await resp.write_eof()
            return resp
        return web.Response(
            body=self.artwork_bytes,
            content_type=self.artwork_content_type,
            status=200,
        )

    async def _handle_remote_artwork(self, request: web.Request) -> web.Response:
        if self.remote_artwork_bytes is None:
            return web.Response(status=404)
        return web.Response(
            body=self.remote_artwork_bytes,
            content_type=self.remote_artwork_content_type,
            status=200,
        )

    async def _handle_ws(self, request: web.Request) -> web.StreamResponse:
        auth_header = request.headers.get("Authorization")
        self.seen_auth_headers.append(auth_header)
        self.seen_query_strings.append(request.query_string)

        if auth_header != f"Bearer {VALID_TOKEN}":
            return web.json_response({"error": "unauthorized"}, status=401)

        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.ws_connections += 1

        if self.drop_first_ws and self.ws_connections == 1:
            await ws.close()
            return ws

        if self.close_with_revoked:
            await ws.close(code=WS_CLOSE_TOKEN_REVOKED, message=b"token_revoked")
            return ws

        await ws.send_json(self.vectors["hello"])

        if self.push_state_on_connect is not None:
            await ws.send_json(self.push_state_on_connect)
        if self.push_health_on_connect is not None:
            await ws.send_json(self.push_health_on_connect)

        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                continue
            envelope = msg.json()
            msg_type = envelope.get("type")
            payload = envelope.get("payload", {})
            if msg_type == "ping":
                ping_id = payload.get("id", "")
                self.seen_pings.append(ping_id)
                if self.respond_to_ping:
                    await ws.send_json(
                        {
                            "v": 1,
                            "type": "pong",
                            "seq": 99,
                            "ts": int(time.time() * 1000),
                            "payload": {"id": ping_id},
                        }
                    )
            elif msg_type == "command":
                self.seen_commands.append(payload)
                await ws.send_json(
                    {
                        "v": 1,
                        "type": "ack",
                        "seq": 100,
                        "ts": int(time.time() * 1000),
                        "payload": {
                            "cmd_id": payload.get("cmd_id"),
                            "ok": True,
                            "error_code": None,
                            "message": None,
                        },
                    }
                )

        return ws


@pytest.fixture
async def mock_bridge(
    tls_cert_and_fp: tuple[ssl.SSLContext, str],
    v1_vectors: dict[str, Any],
) -> Any:
    ssl_ctx, cert_fp = tls_cert_and_fp
    server = MockBridgeServer(ssl_ctx, cert_fp, v1_vectors)
    await server.start()
    try:
        yield server
    finally:
        await server.stop()


async def test_fetch_info_returns_expected_payload_and_fp(
    mock_bridge: MockBridgeServer,
) -> None:
    info = await async_fetch_info(mock_bridge.host, mock_bridge.port)
    assert info.device_id == "c8f1a2b3-4d5e-6f70-8192-a3b4c5d6e7f8"
    assert info.model == "TCL 55C6K"
    assert info.proto_min == 1
    assert info.proto_max == 1
    assert info.cert_fp == mock_bridge.cert_fp


async def test_pair_happy_path(mock_bridge: MockBridgeServer) -> None:
    resp = await async_pair(
        mock_bridge.host,
        mock_bridge.port,
        pin=VALID_PIN,
        ha_instance_id="ha-main-01",
        client_name="Home Assistant",
        expected_fp=mock_bridge.cert_fp,
    )
    assert resp.token == VALID_TOKEN
    assert resp.device_id == "c8f1a2b3-4d5e-6f70-8192-a3b4c5d6e7f8"
    assert resp.cert_fp == mock_bridge.cert_fp


async def test_pair_invalid_pin_raises_pair_error(mock_bridge: MockBridgeServer) -> None:
    with pytest.raises(BridgePairError):
        await async_pair(
            mock_bridge.host,
            mock_bridge.port,
            pin="000000",
            ha_instance_id="ha-main-01",
            expected_fp=mock_bridge.cert_fp,
        )


async def test_pair_rate_limit_raises_rate_limit_error(
    mock_bridge: MockBridgeServer,
) -> None:
    with pytest.raises(BridgeRateLimitError):
        await async_pair(
            mock_bridge.host,
            mock_bridge.port,
            pin=RATE_LIMITED_PIN,
            ha_instance_id="ha-main-01",
            expected_fp=mock_bridge.cert_fp,
        )


async def test_pair_wrong_cert_fp_raises_cert_mismatch(
    mock_bridge: MockBridgeServer,
    alt_tls_cert_and_fp: tuple[ssl.SSLContext, str],
) -> None:
    _, wrong_fp = alt_tls_cert_and_fp
    assert wrong_fp != mock_bridge.cert_fp
    with pytest.raises(BridgeCertMismatchError):
        await async_pair(
            mock_bridge.host,
            mock_bridge.port,
            pin=VALID_PIN,
            ha_instance_id="ha-main-01",
            expected_fp=wrong_fp,
        )


async def test_ws_wrong_pinned_cert_fp_raises_cert_mismatch(
    mock_bridge: MockBridgeServer,
    alt_tls_cert_and_fp: tuple[ssl.SSLContext, str],
) -> None:
    _, wrong_fp = alt_tls_cert_and_fp
    client = BridgeWsClient(
        host=mock_bridge.host,
        port=mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=wrong_fp,
        on_hello=lambda _: None,
        on_state=lambda _: None,
        on_health=lambda _: None,
        on_disconnect=lambda _: None,
        on_auth_error=lambda _: None,
    )
    try:
        with pytest.raises(BridgeCertMismatchError):
            await client.async_connect_once()
    finally:
        await client.async_stop()


async def test_ws_wrong_cert_fp_invokes_callback(
    mock_bridge: MockBridgeServer,
    alt_tls_cert_and_fp: tuple[ssl.SSLContext, str],
) -> None:
    _, wrong_fp = alt_tls_cert_and_fp
    mismatches: list[BridgeCertMismatchError] = []
    client = BridgeWsClient(
        host=mock_bridge.host,
        port=mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=wrong_fp,
        on_hello=lambda _: None,
        on_state=lambda _: None,
        on_health=lambda _: None,
        on_disconnect=lambda _: None,
        on_auth_error=lambda _: None,
        on_cert_mismatch=mismatches.append,
    )
    try:
        established = await client.async_connect_once()
        assert established is False
        assert len(mismatches) == 1
        assert isinstance(mismatches[0], BridgeCertMismatchError)
    finally:
        await client.async_stop()


async def test_ws_bearer_auth_hello_state_health_command_and_ping_pong(
    mock_bridge: MockBridgeServer,
) -> None:
    mock_bridge.push_state_on_connect = mock_bridge.vectors["state_update_playing"]
    mock_bridge.push_health_on_connect = mock_bridge.vectors["health_update_healthy"]

    hellos: list[HelloPayload] = []
    states: list[StateSnapshot] = []
    healths: list[HealthSnapshot] = []
    disconnects: list[str] = []
    auth_errors: list[str] = []

    hello_event = asyncio.Event()
    state_event = asyncio.Event()
    health_event = asyncio.Event()

    async def on_hello(h: HelloPayload) -> None:
        hellos.append(h)
        hello_event.set()

    async def on_state(s: StateSnapshot) -> None:
        states.append(s)
        state_event.set()

    async def on_health(h: HealthSnapshot) -> None:
        healths.append(h)
        health_event.set()

    client = BridgeWsClient(
        host=mock_bridge.host,
        port=mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
        on_hello=on_hello,
        on_state=on_state,
        on_health=on_health,
        on_disconnect=disconnects.append,
        on_auth_error=auth_errors.append,
        ping_interval=0.1,
        pong_timeout=0.5,
    )
    client.start()
    try:
        await asyncio.wait_for(hello_event.wait(), timeout=2.0)
        await asyncio.wait_for(state_event.wait(), timeout=2.0)
        await asyncio.wait_for(health_event.wait(), timeout=2.0)

        assert mock_bridge.seen_auth_headers == [f"Bearer {VALID_TOKEN}"]
        assert mock_bridge.seen_query_strings == [""]
        assert hellos[0].model == "TCL 55C6K"
        assert states[0].media.state == "playing"
        assert healths[0].overall == "healthy"

        ack = await client.async_send_command("play_pause", cmd_id="cmd-test-1")
        assert ack is not None
        assert ack["ok"] is True
        assert ack["cmd_id"] == "cmd-test-1"
        assert mock_bridge.seen_commands == [
            {"cmd_id": "cmd-test-1", "action": "play_pause"}
        ]

        # Wait briefly to confirm at least one ping/pong cycle succeeded without disconnect.
        await asyncio.sleep(0.35)
        assert len(mock_bridge.seen_pings) >= 1
        assert disconnects == []
        assert auth_errors == []
    finally:
        await client.async_stop()


async def test_ws_unauthorized_triggers_on_auth_error(
    mock_bridge: MockBridgeServer,
) -> None:
    auth_errors: list[str] = []
    auth_event = asyncio.Event()

    def on_auth_error(reason: str) -> None:
        auth_errors.append(reason)
        auth_event.set()

    client = BridgeWsClient(
        host=mock_bridge.host,
        port=mock_bridge.port,
        token="wrong-token",
        cert_fp=mock_bridge.cert_fp,
        on_hello=lambda _: None,
        on_state=lambda _: None,
        on_health=lambda _: None,
        on_disconnect=lambda _: None,
        on_auth_error=on_auth_error,
        backoff_schedule=(0.05,),
    )
    client.start()
    try:
        await asyncio.wait_for(auth_event.wait(), timeout=2.0)
        assert auth_errors == ["unauthorized"]
        await asyncio.sleep(0.15)
        # Terminal auth error must stop reconnect attempts.
        assert len(mock_bridge.seen_auth_headers) == 1
    finally:
        await client.async_stop()


async def test_ws_token_revoked_close_code_triggers_on_auth_error(
    mock_bridge: MockBridgeServer,
) -> None:
    mock_bridge.close_with_revoked = True
    auth_errors: list[str] = []
    auth_event = asyncio.Event()

    def on_auth_error(reason: str) -> None:
        auth_errors.append(reason)
        auth_event.set()

    client = BridgeWsClient(
        host=mock_bridge.host,
        port=mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
        on_hello=lambda _: None,
        on_state=lambda _: None,
        on_health=lambda _: None,
        on_disconnect=lambda _: None,
        on_auth_error=on_auth_error,
    )
    client.start()
    try:
        await asyncio.wait_for(auth_event.wait(), timeout=2.0)
        assert auth_errors == ["token_revoked"]
    finally:
        await client.async_stop()


async def test_ws_ping_timeout_detects_dead_server(
    mock_bridge: MockBridgeServer,
) -> None:
    mock_bridge.respond_to_ping = False
    disconnects: list[str] = []
    disconnect_event = asyncio.Event()

    def on_disconnect(reason: str) -> None:
        disconnects.append(reason)
        disconnect_event.set()

    client = BridgeWsClient(
        host=mock_bridge.host,
        port=mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
        on_hello=lambda _: None,
        on_state=lambda _: None,
        on_health=lambda _: None,
        on_disconnect=on_disconnect,
        on_auth_error=lambda _: None,
        ping_interval=0.1,
        pong_timeout=0.15,
        backoff_schedule=(1.0,),
    )
    start = time.monotonic()
    client.start()
    try:
        await asyncio.wait_for(disconnect_event.wait(), timeout=2.0)
        elapsed = time.monotonic() - start
        assert len(mock_bridge.seen_pings) >= 1
        assert len(disconnects) == 1
        assert elapsed < 1.5
    finally:
        await client.async_stop()


async def test_ws_reconnects_with_backoff(mock_bridge: MockBridgeServer) -> None:
    mock_bridge.drop_first_ws = True
    timestamps: list[float] = []
    hello_event = asyncio.Event()

    def on_disconnect(_: str) -> None:
        timestamps.append(time.monotonic())

    def on_hello(_: HelloPayload) -> None:
        timestamps.append(time.monotonic())
        hello_event.set()

    client = BridgeWsClient(
        host=mock_bridge.host,
        port=mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
        on_hello=on_hello,
        on_state=lambda _: None,
        on_health=lambda _: None,
        on_disconnect=on_disconnect,
        on_auth_error=lambda _: None,
        ping_interval=5.0,
        pong_timeout=2.0,
        backoff_schedule=(0.15, 0.3),
    )
    client.start()
    try:
        await asyncio.wait_for(hello_event.wait(), timeout=2.0)
        assert mock_bridge.ws_connections >= 2
        assert len(timestamps) >= 2
        assert timestamps[1] - timestamps[0] >= 0.12
    finally:
        await client.async_stop()


async def test_fetch_info_plaintext_server_raises_tls_handshake_error() -> None:
    async def send_plaintext(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        await reader.read(1024)
        writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(send_plaintext, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        with pytest.raises(BridgeTlsHandshakeError) as exc_info:
            await async_fetch_info("127.0.0.1", port, timeout=2.0)
        assert isinstance(exc_info.value, BridgeConnectionError)
    finally:
        server.close()
        await server.wait_closed()


async def test_fetch_info_mid_handshake_reset_raises_tls_handshake_error() -> None:
    # Simulates Netty's JdkAlpnSslEngine AssertionError on Android Conscrypt:
    # TCP connects, server reads ClientHello, then drops the socket with no TLS alert.
    async def drop_mid_handshake(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        await reader.read(1024)
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(drop_mid_handshake, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        with pytest.raises(BridgeTlsHandshakeError) as exc_info:
            await async_fetch_info("127.0.0.1", port, timeout=2.0)
        assert isinstance(exc_info.value, BridgeConnectionError)
    finally:
        server.close()
        await server.wait_closed()


async def test_fetch_info_tcp_refused_raises_connection_error_not_tls() -> None:
    # Grab an ephemeral port and close it immediately so TCP connect is refused.
    async def noop(
        _reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(noop, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()

    with pytest.raises(BridgeConnectionError) as exc_info:
        await async_fetch_info("127.0.0.1", port, timeout=2.0)
    assert not isinstance(exc_info.value, BridgeTlsHandshakeError)


async def test_fetch_info_timeout_raises_connection_error_not_tls() -> None:
    release = asyncio.Event()

    async def hang(
        _reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await release.wait()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(hang, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        with pytest.raises(BridgeConnectionError) as exc_info:
            await async_fetch_info("127.0.0.1", port, timeout=0.15)
        assert not isinstance(exc_info.value, BridgeTlsHandshakeError)
    finally:
        release.set()
        server.close()
        await server.wait_closed()


async def test_pair_tls_handshake_failure_raises_tls_handshake_error() -> None:
    async def send_plaintext(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        await reader.read(1024)
        writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(send_plaintext, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        with pytest.raises(BridgeTlsHandshakeError):
            await async_pair(
                "127.0.0.1",
                port,
                pin=VALID_PIN,
                ha_instance_id="ha-main-01",
                timeout=2.0,
            )
    finally:
        server.close()
        await server.wait_closed()


async def test_fetch_artwork_happy_path_and_ws_client(
    mock_bridge: MockBridgeServer,
) -> None:
    sample_jpeg = b"\xff\xd8\xff\xe0MOCKJPEG\xff\xd9"
    mock_bridge.artwork_bytes = sample_jpeg
    mock_bridge.artwork_content_type = "image/jpeg"

    data, content_type = await async_fetch_artwork(
        mock_bridge.host,
        mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
    )
    assert data == sample_jpeg
    assert content_type == "image/jpeg"

    client = BridgeWsClient(
        host=mock_bridge.host,
        port=mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
        on_hello=lambda _: None,
        on_state=lambda _: None,
        on_health=lambda _: None,
        on_disconnect=lambda _: None,
        on_auth_error=lambda _: None,
    )
    try:
        ws_data, ws_ct = await client.async_fetch_artwork()
        assert ws_data == sample_jpeg
        assert ws_ct == "image/jpeg"
    finally:
        await client.async_stop()


async def test_fetch_artwork_404_401_and_cert_mismatch(
    mock_bridge: MockBridgeServer,
    alt_tls_cert_and_fp: tuple[ssl.SSLContext, str],
) -> None:
    # 404 when no artwork cached
    mock_bridge.artwork_bytes = None
    assert await async_fetch_artwork(
        mock_bridge.host,
        mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
    ) == (None, None)

    # 401 with invalid bearer token
    mock_bridge.artwork_bytes = b"\xff\xd8\xff\xd9"
    assert await async_fetch_artwork(
        mock_bridge.host,
        mock_bridge.port,
        token="wrong-token",
        cert_fp=mock_bridge.cert_fp,
    ) == (None, None)

    # Cert fingerprint mismatch fails gracefully to (None, None)
    _, wrong_fp = alt_tls_cert_and_fp
    assert await async_fetch_artwork(
        mock_bridge.host,
        mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=wrong_fp,
    ) == (None, None)


_BASE_1X1_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAgAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRof"
    "Hh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwh"
    "MjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAAR"
    "CAABAAEDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAA"
    "AgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkK"
    "FhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWG"
    "h4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl"
    "5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREA"
    "AgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYk"
    "NOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOE"
    "hYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk"
    "5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDFooor7w+LP//Z"
)


def _make_jpeg_bytes(payload_size: int, *, include_internal_eoi: bool = False) -> bytes:
    """Build a genuine Pillow-decodable baseline JPEG of roughly payload_size bytes."""
    sos_idx = _BASE_1X1_JPEG.index(b"\xff\xda")
    head = _BASE_1X1_JPEG[:sos_idx]
    tail = _BASE_1X1_JPEG[sos_idx:]
    comment_budget = max(0, payload_size - len(_BASE_1X1_JPEG))
    if comment_budget == 0:
        return _BASE_1X1_JPEG
    segments = bytearray()
    first = True
    while comment_budget > 0:
        seg_overhead = 4
        data_len = min(65533, max(0, comment_budget - seg_overhead))
        if first and include_internal_eoi and data_len >= 2:
            com_data = b"\xff\xd9" + b"\x2a" * (data_len - 2)
            first = False
        else:
            com_data = b"\x2a" * data_len
        segments.extend(b"\xff\xfe" + (len(com_data) + 2).to_bytes(2, "big") + com_data)
        comment_budget -= len(com_data) + seg_overhead
        if comment_budget < seg_overhead:
            break
    return head + bytes(segments) + tail


def _make_png_bytes(payload_size: int = 128) -> bytes:
    sig = b"\x89PNG\r\n\x1a\n"
    iend = b"\x00\x00\x00\x00IEND\xaeB\x60\x82"
    filler_len = max(0, payload_size - len(sig) - len(iend))
    return sig + (b"\x12" * filler_len) + iend


async def test_fetch_artwork_full_multirecord_and_chunked_jpeg(
    mock_bridge: MockBridgeServer,
) -> None:
    # 48 KiB spans multiple 16 KiB TLS records (regresses StreamReader.read(n) truncation).
    full_jpeg = _make_jpeg_bytes(48 * 1024, include_internal_eoi=True)
    mock_bridge.artwork_bytes = full_jpeg
    mock_bridge.artwork_content_type = "image/jpeg"
    mock_bridge.artwork_chunk_size = None

    data, content_type = await async_fetch_artwork(
        mock_bridge.host,
        mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
    )
    assert content_type == "image/jpeg"
    assert data == full_jpeg
    assert data is not None and data.endswith(b"\xff\xd9")

    # Also verify chunked multi-frame streaming reads to EOF.
    mock_bridge.artwork_chunk_size = 4096
    chunked_data, chunked_ct = await async_fetch_artwork(
        mock_bridge.host,
        mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
    )
    assert chunked_ct == "image/jpeg"
    assert chunked_data == full_jpeg
    assert chunked_data is not None and chunked_data.endswith(b"\xff\xd9")


async def test_fetch_artwork_rejects_truncated_jpeg_and_png(
    mock_bridge: MockBridgeServer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 6-bytes-short truncated JPEG with an internal FF D9 before the end.
    full_jpeg = _make_jpeg_bytes(16260, include_internal_eoi=True)
    truncated_jpeg = full_jpeg[:-6]
    assert len(truncated_jpeg) == 16254
    assert not truncated_jpeg.endswith(b"\xff\xd9")

    mock_bridge.artwork_bytes = truncated_jpeg
    mock_bridge.artwork_content_type = "image/jpeg"
    mock_bridge.artwork_chunk_size = None

    with caplog.at_level(logging.DEBUG, logger="custom_components.ha_atv_bridge.client"):
        result = await async_fetch_artwork(
            mock_bridge.host,
            mock_bridge.port,
            token=VALID_TOKEN,
            cert_fp=mock_bridge.cert_fp,
        )
    assert result == (None, None)
    assert any("Rejected invalid or truncated artwork" in r.message for r in caplog.records)

    # 6-bytes-short truncated PNG
    full_png = _make_png_bytes(128)
    mock_bridge.artwork_bytes = full_png[:-6]
    mock_bridge.artwork_content_type = "image/png"
    assert await async_fetch_artwork(
        mock_bridge.host,
        mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
    ) == (None, None)


async def test_fetch_artwork_rejects_oversized_content_length_and_stream(
    mock_bridge: MockBridgeServer,
) -> None:
    oversized = _make_jpeg_bytes(MAX_ARTWORK_BYTES + 1024)
    mock_bridge.artwork_bytes = oversized
    mock_bridge.artwork_content_type = "image/jpeg"

    # Via Content-Length header
    mock_bridge.artwork_chunk_size = None
    assert await async_fetch_artwork(
        mock_bridge.host,
        mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
    ) == (None, None)

    # Via chunked streaming without Content-Length
    mock_bridge.artwork_chunk_size = 65536
    assert await async_fetch_artwork(
        mock_bridge.host,
        mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
    ) == (None, None)


def test_is_valid_image_bytes_formats() -> None:
    jpeg = _make_jpeg_bytes(64, include_internal_eoi=True)
    png = _make_png_bytes(64)
    gif = b"GIF89a\x01\x00\x01\x00\x00\x00\x00;"
    webp_payload = b"WEBP" + b"\x00" * 12
    webp = b"RIFF" + len(webp_payload).to_bytes(4, "little") + webp_payload

    assert is_valid_image_bytes(jpeg, "image/jpeg") is True
    assert is_valid_image_bytes(jpeg, "image/jpeg; charset=binary") is True
    assert is_valid_image_bytes(jpeg[:-6], "image/jpeg") is False
    assert is_valid_image_bytes(jpeg, "application/octet-stream") is True
    assert is_valid_image_bytes(jpeg[:-6], None) is False

    assert is_valid_image_bytes(png, "image/png") is True
    assert is_valid_image_bytes(png[:-6], "image/png") is False
    assert is_valid_image_bytes(png, "application/octet-stream") is True

    assert is_valid_image_bytes(gif, "image/gif") is True
    assert is_valid_image_bytes(gif[:-1], "image/gif") is False

    assert is_valid_image_bytes(webp, "image/webp") is True
    assert is_valid_image_bytes(webp[:-2], "image/webp") is False

    assert is_valid_image_bytes(b"", "image/jpeg") is False
    assert is_valid_image_bytes(b"<html>error</html>", "text/html") is False
    assert is_valid_image_bytes(b"unknownbytes", "application/octet-stream") is False
    assert is_valid_image_bytes(b"svgdata", "image/svg+xml") is True
    assert is_valid_image_bytes(jpeg, "image/pjpeg") is True
    assert is_valid_image_bytes(jpeg, "image/x-jpeg") is True
    assert is_valid_image_bytes(jpeg, "image/jpeg", expected_size=len(jpeg)) is True
    assert is_valid_image_bytes(jpeg, "image/jpeg", expected_size=len(jpeg) + 1) is False
    h = compute_artwork_hash(jpeg)
    assert is_valid_image_bytes(jpeg, "image/jpeg", expected_hash=h) is True
    assert is_valid_image_bytes(jpeg, "image/jpeg", expected_hash="0" * 16) is False


async def test_fetch_artwork_validates_hash_size_mime_and_content_length(
    mock_bridge: MockBridgeServer,
) -> None:
    full_jpeg = _make_jpeg_bytes(20000, include_internal_eoi=True)
    expected_hash = compute_artwork_hash(full_jpeg)
    mock_bridge.artwork_bytes = full_jpeg
    mock_bridge.artwork_content_type = "image/jpeg"
    mock_bridge.artwork_chunk_size = None

    # Exact match passes and sends ?hash= query param.
    data, ct = await async_fetch_artwork(
        mock_bridge.host,
        mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
        expected_hash=expected_hash,
        expected_size=len(full_jpeg),
        expected_mime="image/jpeg",
    )
    assert data == full_jpeg
    assert ct == "image/jpeg"
    assert mock_bridge.artwork_seen_hashes[-1] == expected_hash

    # Wrong hash returns 404 -> (None, None)
    assert await async_fetch_artwork(
        mock_bridge.host,
        mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
        expected_hash="deadbeefdeadbeef",
    ) == (None, None)

    # Wrong expected_size -> (None, None)
    assert await async_fetch_artwork(
        mock_bridge.host,
        mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
        expected_hash=expected_hash,
        expected_size=len(full_jpeg) + 68,
    ) == (None, None)

    # Wrong expected_mime -> (None, None)
    assert await async_fetch_artwork(
        mock_bridge.host,
        mock_bridge.port,
        token=VALID_TOKEN,
        cert_fp=mock_bridge.cert_fp,
        expected_hash=expected_hash,
        expected_mime="image/png",
    ) == (None, None)

    # Content-Length mismatch (advertises 68 bytes more than body actually delivered)
    mock_bridge.artwork_chunk_size = 8192
    mock_bridge.artwork_force_content_length = len(full_jpeg) + 68
    try:
        assert await async_fetch_artwork(
            mock_bridge.host,
            mock_bridge.port,
            token=VALID_TOKEN,
            cert_fp=mock_bridge.cert_fp,
        ) == (None, None)
    finally:
        mock_bridge.artwork_force_content_length = None
        mock_bridge.artwork_chunk_size = None


async def test_fetch_remote_artwork_and_pillow_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    full_jpeg = _make_jpeg_bytes(4096)
    truncated_68 = full_jpeg[:-68]
    served: dict[str, bytes] = {"body": full_jpeg}

    async def handle(request: web.Request) -> web.Response:
        return web.Response(body=served["body"], content_type="image/jpeg")

    app = web.Application()
    app.router.add_get("/art.jpg", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    assert site._server is not None
    port = site._server.sockets[0].getsockname()[1]
    url = f"http://127.0.0.1:{port}/art.jpg"
    try:
        assert await async_fetch_remote_artwork(url) == (full_jpeg, "image/jpeg")
        served["body"] = truncated_68
        assert await async_fetch_remote_artwork(url) == (None, None)
    finally:
        await runner.cleanup()

    # Verify Pillow rejection path (works both with real Pillow in CI and stub locally)
    class FakeImage:
        def __enter__(self) -> FakeImage:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load(self) -> None:
            raise OSError("image file is truncated (68 bytes not processed)")

    fake_image_mod = types.SimpleNamespace(open=lambda _buf: FakeImage())
    fake_pil_mod = types.ModuleType("PIL")
    fake_pil_mod.Image = fake_image_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "PIL", fake_pil_mod)
    monkeypatch.setitem(sys.modules, "PIL.Image", fake_image_mod)
    assert verify_image_with_pillow(full_jpeg) is False
