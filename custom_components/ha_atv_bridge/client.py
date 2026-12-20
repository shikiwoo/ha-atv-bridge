"""Pure async HTTP/WSS client with TOFU SHA-256 certificate pinning."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import json
import logging
import ssl
import time
from collections.abc import Awaitable, Callable
from io import BytesIO
from typing import Any, NoReturn
from urllib.parse import quote

import aiohttp

from .const import (
    API_ARTWORK_PATH,
    API_INFO_PATH,
    API_PAIR_PATH,
    API_WS_PATH,
    DEFAULT_PORT,
    MSG_ACK,
    MSG_COMMAND,
    MSG_ERROR,
    MSG_HEALTH_UPDATE,
    MSG_HELLO,
    MSG_PING,
    MSG_PONG,
    MSG_STATE_UPDATE,
    PROTO_VERSION,
    WS_CLOSE_TOKEN_REVOKED,
)
from .models import (
    DeviceInfoPayload,
    HealthSnapshot,
    HelloPayload,
    PairResponse,
    StateSnapshot,
    parse_health_payload,
    parse_hello_payload,
    parse_info,
    parse_pair_response,
    parse_state_payload,
)

_LOGGER = logging.getLogger(__name__)

MAX_ARTWORK_BYTES = 2 * 1024 * 1024

Callback = Callable[..., Any | Awaitable[Any]]


class BridgeError(Exception):
    """Base error for Android TV HA Bridge client operations."""


class BridgeConnectionError(BridgeError):
    """Raised when the TV bridge cannot be reached."""


class BridgeTlsHandshakeError(BridgeConnectionError):
    """Raised when TCP connects to the TV bridge but the TLS handshake fails."""


class BridgeCertMismatchError(BridgeError):
    """Raised when the peer TLS certificate SHA-256 fingerprint does not match."""


class BridgeAuthError(BridgeError):
    """Raised when bearer authentication fails or the token is revoked."""


class BridgePairError(BridgeError):
    """Raised when pairing fails due to bad request or invalid/expired PIN."""


class BridgeRateLimitError(BridgeError):
    """Raised when pairing is rate-limited (HTTP 429)."""


class BridgeProtocolError(BridgeError):
    """Raised on malformed responses or incompatible protocol versions."""


def normalize_cert_fp(fp: str) -> str:
    """Normalize a SHA-256 certificate fingerprint to 64 lowercase hex chars."""
    normalized = fp.replace(":", "").replace(" ", "").strip().lower()
    if len(normalized) != 64:
        raise ValueError(
            f"Certificate fingerprint must be 64 hex characters, got {len(normalized)}"
        )
    try:
        bytes.fromhex(normalized)
    except ValueError as err:
        raise ValueError(f"Certificate fingerprint is not valid hex: {fp!r}") from err
    return normalized


def cert_sha256_hex(der_bytes: bytes) -> str:
    """Return lowercase 64-char hex SHA-256 digest of DER certificate bytes."""
    return hashlib.sha256(der_bytes).hexdigest()


def build_tofu_ssl_context() -> ssl.SSLContext:
    """Build an SSLContext that disables CA/hostname verification for TOFU pinning.

    Callers MUST verify the peer certificate's DER SHA-256 fingerprint directly.
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _build_pinned_fingerprint(expected_fp: str) -> aiohttp.Fingerprint:
    return aiohttp.Fingerprint(bytes.fromhex(normalize_cert_fp(expected_fp)))


def _format_host(host: str) -> str:
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def _extract_peer_cert_fp(resp: aiohttp.ClientResponse) -> str | None:
    """Extract the peer TLS certificate DER SHA-256 hex digest from a response."""
    conn = resp.connection
    if conn is None or conn.transport is None:
        return None
    ssl_obj = conn.transport.get_extra_info("ssl_object")
    if ssl_obj is None:
        return None
    der_bytes = ssl_obj.getpeercert(binary_form=True)
    if not der_bytes:
        return None
    return cert_sha256_hex(der_bytes)


def _is_tls_handshake_error(err: BaseException) -> bool:
    """Return True when an error indicates a TLS handshake failure rather than TCP failure."""
    if isinstance(err, (aiohttp.ClientSSLError, ssl.SSLError)):
        return True
    if isinstance(err, aiohttp.ClientConnectorError):
        os_err = getattr(err, "os_error", None)
        # Netty/Conscrypt ALPN crashes close or reset the TCP socket mid-ClientHello
        # without sending a TLS alert, which aiohttp reports as reset/broken pipe.
        if isinstance(os_err, (ssl.SSLError, ConnectionResetError, BrokenPipeError)):
            return True
        if isinstance(err.__cause__, (ssl.SSLError, ConnectionResetError, BrokenPipeError)):
            return True
    return False


def _raise_connection_error(url: str, err: BaseException) -> NoReturn:
    """Classify a transport error into TLS handshake failure vs TCP connect/timeout failure."""
    if _is_tls_handshake_error(err):
        cause = getattr(err, "os_error", None) or err.__cause__
        _LOGGER.debug(
            "TLS handshake failed connecting to %s: %s (cause=%r)",
            url,
            err,
            cause,
        )
        raise BridgeTlsHandshakeError(
            f"TLS handshake failed connecting to {url}: {err}"
        ) from err
    if isinstance(err, TimeoutError):
        _LOGGER.debug("TCP connection timed out to %s: %s", url, err)
        raise BridgeConnectionError(
            f"Connection timed out connecting to {url}: {err}"
        ) from err
    _LOGGER.debug("TCP connection failed to %s: %s", url, err)
    raise BridgeConnectionError(f"Failed to connect to {url}: {err}") from err


def _now_ms() -> int:
    return int(time.time() * 1000)


async def _invoke_callback(cb: Callback | None, *args: Any) -> None:
    if cb is None:
        return
    result = cb(*args)
    if inspect.isawaitable(result):
        await result


async def _read_json_dict(resp: aiohttp.ClientResponse) -> dict[str, Any]:
    try:
        data = await resp.json(content_type=None)
    except (aiohttp.ContentTypeError, json.JSONDecodeError, ValueError) as err:
        raise BridgeProtocolError(f"Invalid JSON response: {err}") from err
    if not isinstance(data, dict):
        raise BridgeProtocolError(f"Expected JSON object, got {type(data).__name__}")
    return data


async def async_fetch_info(
    host: str,
    port: int = DEFAULT_PORT,
    session: aiohttp.ClientSession | None = None,
    timeout: float = 10.0,
) -> DeviceInfoPayload:
    """Fetch GET /api/v1/info using TOFU TLS and validate peer cert fingerprint."""
    url = f"https://{_format_host(host)}:{port}{API_INFO_PATH}"
    client_timeout = aiohttp.ClientTimeout(total=timeout)
    ssl_ctx = build_tofu_ssl_context()

    owns_session = session is None
    active_session = session or aiohttp.ClientSession(timeout=client_timeout)
    try:
        async with active_session.get(
            url, ssl=ssl_ctx, timeout=client_timeout
        ) as resp:
            if resp.status != 200:
                raise BridgeConnectionError(
                    f"Unexpected HTTP status {resp.status} from {API_INFO_PATH}"
                )
            peer_fp = _extract_peer_cert_fp(resp)
            data = await _read_json_dict(resp)
    except aiohttp.ServerFingerprintMismatch as err:
        raise BridgeCertMismatchError(
            f"Certificate fingerprint mismatch: expected {err.expected.hex()}, "
            f"got {err.got.hex()}"
        ) from err
    except (TimeoutError, aiohttp.ClientError, OSError) as err:
        _raise_connection_error(url, err)
    finally:
        if owns_session:
            await active_session.close()

    try:
        info = parse_info(data)
    except (KeyError, TypeError, ValueError) as err:
        raise BridgeProtocolError(f"Malformed info payload: {err}") from err

    if info.proto_min > PROTO_VERSION or info.proto_max < PROTO_VERSION:
        raise BridgeProtocolError(
            f"Unsupported protocol version range {info.proto_min}..{info.proto_max}"
        )

    reported_fp = ""
    if info.cert_fp:
        try:
            reported_fp = normalize_cert_fp(info.cert_fp)
        except ValueError as err:
            raise BridgeProtocolError(f"Invalid cert_fp in info payload: {err}") from err

    if peer_fp is not None:
        if reported_fp and reported_fp != peer_fp:
            raise BridgeCertMismatchError(
                f"Info payload cert_fp {reported_fp} disagrees with TLS peer cert {peer_fp}"
            )
        info.cert_fp = peer_fp
    elif reported_fp:
        info.cert_fp = reported_fp
    else:
        raise BridgeProtocolError("Missing TLS certificate fingerprint")

    return info


async def async_pair(
    host: str,
    port: int,
    pin: str,
    ha_instance_id: str,
    client_name: str = "Home Assistant",
    expected_fp: str | None = None,
    session: aiohttp.ClientSession | None = None,
    timeout: float = 10.0,
) -> PairResponse:
    """Exchange a 6-digit pairing PIN for a persistent bearer token."""
    url = f"https://{_format_host(host)}:{port}{API_PAIR_PATH}"
    client_timeout = aiohttp.ClientTimeout(total=timeout)
    ssl_param: ssl.SSLContext | aiohttp.Fingerprint
    if expected_fp is not None:
        try:
            ssl_param = _build_pinned_fingerprint(expected_fp)
        except ValueError as err:
            raise BridgeCertMismatchError(str(err)) from err
    else:
        ssl_param = build_tofu_ssl_context()

    body = {
        "pin": pin,
        "ha_instance_id": ha_instance_id,
        "client_name": client_name,
    }

    owns_session = session is None
    active_session = session or aiohttp.ClientSession(timeout=client_timeout)
    try:
        async with active_session.post(
            url, json=body, ssl=ssl_param, timeout=client_timeout
        ) as resp:
            peer_fp = _extract_peer_cert_fp(resp)
            if resp.status == 429:
                detail = await _safe_error_message(resp)
                raise BridgeRateLimitError(detail or "Pairing rate-limited")
            if resp.status in (400, 401):
                detail = await _safe_error_message(resp)
                raise BridgePairError(detail or f"Pairing failed ({resp.status})")
            if resp.status != 200:
                detail = await _safe_error_message(resp)
                raise BridgeConnectionError(
                    detail or f"Unexpected HTTP status {resp.status} from {API_PAIR_PATH}"
                )
            data = await _read_json_dict(resp)
    except aiohttp.ServerFingerprintMismatch as err:
        raise BridgeCertMismatchError(
            f"Certificate fingerprint mismatch: expected {err.expected.hex()}, "
            f"got {err.got.hex()}"
        ) from err
    except (TimeoutError, aiohttp.ClientError, OSError) as err:
        _raise_connection_error(url, err)
    finally:
        if owns_session:
            await active_session.close()

    try:
        result = parse_pair_response(data)
    except (KeyError, TypeError, ValueError) as err:
        raise BridgeProtocolError(f"Malformed pair response: {err}") from err

    if expected_fp is not None:
        normalized_expected = normalize_cert_fp(expected_fp)
        if result.cert_fp and result.cert_fp != normalized_expected:
            raise BridgeCertMismatchError(
                f"Pair response cert_fp {result.cert_fp} does not match pinned "
                f"{normalized_expected}"
            )
        result.cert_fp = normalized_expected
    elif peer_fp is not None:
        if result.cert_fp and result.cert_fp != peer_fp:
            raise BridgeCertMismatchError(
                f"Pair response cert_fp {result.cert_fp} disagrees with TLS peer cert "
                f"{peer_fp}"
            )
        result.cert_fp = peer_fp

    return result


async def _safe_error_message(resp: aiohttp.ClientResponse) -> str | None:
    try:
        data = await resp.json(content_type=None)
    except (aiohttp.ContentTypeError, json.JSONDecodeError, ValueError):
        return None
    if isinstance(data, dict):
        msg = data.get("message") or data.get("error")
        if msg:
            return str(msg)
    return None


_JPEG_SOI = b"\xff\xd8"
_JPEG_EOI = b"\xff\xd9"
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PNG_IEND = b"\x00\x00\x00\x00IEND\xaeB\x60\x82"
_GIF_SIGS = (b"GIF87a", b"GIF89a")
_GIF_TRAILER = b"\x3b"


def compute_artwork_hash(data: bytes) -> str:
    """Return the 16-char lowercase hex SHA-256 digest of artwork bytes."""
    return hashlib.sha256(data).hexdigest()[:16]


def _normalize_mime(content_type: str | None) -> str:
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if ct in ("image/jpg", "image/pjpeg", "image/x-jpeg"):
        return "image/jpeg"
    return ct


def verify_image_with_pillow(data: bytes) -> bool:
    """Fully decode image bytes with Pillow when available (blocking; run in executor)."""
    try:
        from PIL import Image  # type: ignore[import-not-found]
    except ImportError:
        return True

    try:
        with Image.open(BytesIO(data)) as img:
            img.load()
        return True
    except Exception as err:
        _LOGGER.debug("Pillow rejected image (%d bytes): %s", len(data), err)
        return False


def is_valid_image_bytes(
    data: bytes,
    content_type: str | None = None,
    *,
    expected_size: int | None = None,
    expected_hash: str | None = None,
) -> bool:
    """Validate image framing, end markers, and optional size/hash without external deps."""
    if not data:
        return False

    if expected_size is not None and len(data) != expected_size:
        return False
    if expected_hash is not None and compute_artwork_hash(data) != expected_hash.strip().lower():
        return False

    ct = _normalize_mime(content_type)

    if ct == "image/jpeg":
        return len(data) >= 4 and data.startswith(_JPEG_SOI) and data.endswith(_JPEG_EOI)
    if ct == "image/png":
        return len(data) >= 20 and data.startswith(_PNG_SIG) and data.endswith(_PNG_IEND)
    if ct == "image/webp":
        if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
            return False
        expected_len = 8 + int.from_bytes(data[4:8], "little")
        return len(data) >= expected_len
    if ct == "image/gif":
        return len(data) >= 7 and data[:6] in _GIF_SIGS and data.endswith(_GIF_TRAILER)

    if not ct or ct in ("application/octet-stream", "binary/octet-stream"):
        if data.startswith(_JPEG_SOI):
            return len(data) >= 4 and data.endswith(_JPEG_EOI)
        if data.startswith(_PNG_SIG):
            return len(data) >= 20 and data.endswith(_PNG_IEND)
        if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            expected_len = 8 + int.from_bytes(data[4:8], "little")
            return len(data) >= expected_len
        if len(data) >= 7 and data[:6] in _GIF_SIGS:
            return data.endswith(_GIF_TRAILER)
        return False

    return ct.startswith("image/")


async def _async_read_validated_image(
    resp: aiohttp.ClientResponse,
    url: str,
    *,
    expected_size: int | None = None,
    expected_hash: str | None = None,
    expected_mime: str | None = None,
) -> tuple[bytes | None, str | None]:
    if resp.status == 404:
        return None, None
    if resp.status != 200:
        _LOGGER.debug("Artwork fetch from %s returned HTTP %s", url, resp.status)
        return None, None
    if resp.content_length is not None and resp.content_length > MAX_ARTWORK_BYTES:
        _LOGGER.warning(
            "Artwork from %s exceeded %d bytes (Content-Length=%d); ignoring",
            url,
            MAX_ARTWORK_BYTES,
            resp.content_length,
        )
        return None, None
    if expected_size is not None and expected_size > MAX_ARTWORK_BYTES:
        _LOGGER.warning(
            "Advertised artwork size %d from %s exceeded %d bytes; ignoring",
            expected_size,
            url,
            MAX_ARTWORK_BYTES,
        )
        return None, None

    chunks = bytearray()
    async for chunk in resp.content.iter_any():
        chunks.extend(chunk)
        if len(chunks) > MAX_ARTWORK_BYTES:
            _LOGGER.warning(
                "Artwork from %s exceeded %d bytes; ignoring",
                url,
                MAX_ARTWORK_BYTES,
            )
            return None, None
    data = bytes(chunks)
    if not data:
        return None, None

    if (
        resp.content_length is not None
        and "Content-Encoding" not in resp.headers
        and len(data) != resp.content_length
    ):
        _LOGGER.debug(
            "Rejected artwork from %s due to Content-Length mismatch: got %d, expected %d",
            url,
            len(data),
            resp.content_length,
        )
        return None, None

    content_type = resp.content_type or expected_mime or "image/jpeg"
    norm_ct = _normalize_mime(content_type)
    if expected_mime is not None and norm_ct != _normalize_mime(expected_mime):
        _LOGGER.debug(
            "Rejected artwork from %s due to MIME mismatch: got %s, expected %s",
            url,
            content_type,
            expected_mime,
        )
        return None, None

    tail_hex = data[-4:].hex()
    _LOGGER.debug(
        "Fetched artwork from %s: %d bytes (Content-Length=%s, content_type=%s, tail=%s)",
        url,
        len(data),
        resp.content_length,
        content_type,
        tail_hex,
    )
    if not is_valid_image_bytes(
        data,
        content_type,
        expected_size=expected_size,
        expected_hash=expected_hash,
    ):
        _LOGGER.debug(
            "Rejected invalid or truncated artwork from %s: %d bytes "
            "(Content-Length=%s, expected_size=%s, expected_hash=%s, content_type=%s, tail=%s)",
            url,
            len(data),
            resp.content_length,
            expected_size,
            expected_hash,
            content_type,
            tail_hex,
        )
        return None, None
    return data, content_type


async def async_fetch_artwork(
    host: str,
    port: int,
    token: str,
    cert_fp: str,
    *,
    expected_hash: str | None = None,
    expected_size: int | None = None,
    expected_mime: str | None = None,
    session: aiohttp.ClientSession | None = None,
    timeout: float = 10.0,
) -> tuple[bytes | None, str | None]:
    """Fetch GET /api/v1/artwork using pinned TLS and Bearer auth."""
    url = f"https://{_format_host(host)}:{port}{API_ARTWORK_PATH}"
    if expected_hash:
        url = f"{url}?hash={quote(expected_hash, safe='')}"
    try:
        fingerprint = _build_pinned_fingerprint(cert_fp)
    except ValueError as err:
        _LOGGER.warning("Invalid certificate fingerprint for artwork fetch: %s", err)
        return None, None

    client_timeout = aiohttp.ClientTimeout(total=timeout)
    headers = {"Authorization": f"Bearer {token}"}
    owns_session = session is None
    active_session = session or aiohttp.ClientSession(timeout=client_timeout)
    try:
        async with active_session.get(
            url, headers=headers, ssl=fingerprint, timeout=client_timeout
        ) as resp:
            return await _async_read_validated_image(
                resp,
                url,
                expected_size=expected_size,
                expected_hash=expected_hash,
                expected_mime=expected_mime,
            )
    except aiohttp.ServerFingerprintMismatch as err:
        _LOGGER.warning(
            "Certificate fingerprint mismatch fetching artwork from %s: expected %s, got %s",
            url,
            err.expected.hex(),
            err.got.hex(),
        )
        return None, None
    except (TimeoutError, aiohttp.ClientError, OSError) as err:
        _LOGGER.debug("Failed fetching artwork from %s: %s", url, err)
        return None, None
    finally:
        if owns_session:
            await active_session.close()


async def async_fetch_remote_artwork(
    url: str,
    *,
    session: aiohttp.ClientSession | None = None,
    timeout: float = 10.0,
) -> tuple[bytes | None, str | None]:
    """Fetch an external http(s) artwork URL and validate the full image body."""
    client_timeout = aiohttp.ClientTimeout(total=timeout)
    owns_session = session is None
    active_session = session or aiohttp.ClientSession(timeout=client_timeout)
    try:
        async with active_session.get(url, timeout=client_timeout) as resp:
            return await _async_read_validated_image(resp, url)
    except (TimeoutError, aiohttp.ClientError, OSError) as err:
        _LOGGER.debug("Failed fetching remote artwork from %s: %s", url, err)
        return None, None
    finally:
        if owns_session:
            await active_session.close()


class BridgeWsClient:
    """Persistent pinned WSS client with ping/pong liveness and reconnect backoff."""

    def __init__(
        self,
        host: str,
        port: int,
        token: str,
        cert_fp: str,
        on_hello: Callback,
        on_state: Callback,
        on_health: Callback,
        on_disconnect: Callback,
        on_auth_error: Callback,
        on_cert_mismatch: Callback | None = None,
        ping_interval: float = 15.0,
        pong_timeout: float = 10.0,
        backoff_schedule: tuple[float, ...] = (2.0, 4.0, 8.0, 16.0, 30.0),
    ) -> None:
        self._host = host
        self._port = port
        self._token = token
        self._cert_fp = normalize_cert_fp(cert_fp)
        self._on_hello = on_hello
        self._on_state = on_state
        self._on_health = on_health
        self._on_disconnect = on_disconnect
        self._on_auth_error = on_auth_error
        self._on_cert_mismatch = on_cert_mismatch
        self._ping_interval = ping_interval
        self._pong_timeout = pong_timeout
        self._backoff_schedule = backoff_schedule or (2.0,)

        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._loop_task: asyncio.Task[None] | None = None
        self._ping_task: asyncio.Task[None] | None = None

        self._stopped = False
        self._terminal_error = False
        self._connected = False
        self._seq = 0
        self._ping_counter = 0
        self._cmd_counter = 0
        self._pending_pongs: dict[str, asyncio.Future[None]] = {}
        self._pending_acks: dict[str, asyncio.Future[dict[str, Any]]] = {}

    @property
    def connected(self) -> bool:
        """Return True while the WebSocket connection is active."""
        return self._connected and self._ws is not None and not self._ws.closed

    @property
    def ws_url(self) -> str:
        """Return the WSS endpoint URL (token is never placed in the query string)."""
        return f"wss://{_format_host(self._host)}:{self._port}{API_WS_PATH}"

    def start(self) -> None:
        """Start the background reconnect loop if not already running."""
        if self._loop_task is not None and not self._loop_task.done():
            return
        self._stopped = False
        self._terminal_error = False
        self._loop_task = asyncio.create_task(
            self._run_loop(), name="ha_atv_bridge_ws_loop"
        )

    async def async_stop(self) -> None:
        """Stop the reconnect loop, close active socket and session cleanly."""
        self._stopped = True
        self._cancel_pending_futures()

        if self._ping_task is not None:
            self._ping_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._ping_task
            self._ping_task = None

        if self._ws is not None and not self._ws.closed:
            with contextlib.suppress(Exception):
                await self._ws.close()
        self._ws = None

        if self._loop_task is not None:
            self._loop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._loop_task
            self._loop_task = None

        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None
        self._connected = False

    async def _run_loop(self) -> None:
        attempt = 0
        while not self._stopped and not self._terminal_error:
            was_connected = False
            try:
                was_connected = await self.async_connect_once()
            except asyncio.CancelledError:
                raise
            except BridgeCertMismatchError:
                self._terminal_error = True
                break
            except Exception as err:  # pragma: no cover - defensive guard
                _LOGGER.exception("Unexpected error in bridge WS loop: %s", err)

            if self._stopped or self._terminal_error:
                break

            if was_connected:
                attempt = 0

            delay = self._backoff_schedule[min(attempt, len(self._backoff_schedule) - 1)]
            attempt += 1
            _LOGGER.debug("Reconnecting to %s in %.1fs", self.ws_url, delay)
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                raise

    async def async_connect_once(self) -> bool:
        """Establish one WSS connection and process messages until closed.

        Returns True if the connection was successfully established before closing.
        """
        fingerprint = _build_pinned_fingerprint(self._cert_fp)
        headers = {"Authorization": f"Bearer {self._token}"}
        self._seq = 0
        established = False
        disconnect_reason: str | None = None
        suppress_disconnect_cb = False

        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()

        ws_timeout: Any = (
            aiohttp.ClientWSTimeout(ws_close=10.0)
            if hasattr(aiohttp, "ClientWSTimeout")
            else 10.0
        )

        try:
            async with self._session.ws_connect(
                self.ws_url,
                headers=headers,
                ssl=fingerprint,
                heartbeat=None,
                timeout=ws_timeout,
            ) as ws:
                self._ws = ws
                self._connected = True
                established = True
                self._ping_task = asyncio.create_task(
                    self._ping_loop(ws), name="ha_atv_bridge_ws_ping"
                )
                disconnect_reason = await self._read_messages(ws)
                if ws.close_code == WS_CLOSE_TOKEN_REVOKED:
                    self._terminal_error = True
                    suppress_disconnect_cb = True
                    await _invoke_callback(self._on_auth_error, "token_revoked")
        except aiohttp.ServerFingerprintMismatch as err:
            self._terminal_error = True
            suppress_disconnect_cb = True
            mismatch_err = BridgeCertMismatchError(
                f"Certificate fingerprint mismatch: expected {err.expected.hex()}, "
                f"got {err.got.hex()}"
            )
            if self._on_cert_mismatch is not None:
                await _invoke_callback(self._on_cert_mismatch, mismatch_err)
            else:
                raise mismatch_err from err
        except aiohttp.WSServerHandshakeError as err:
            if err.status == 401:
                self._terminal_error = True
                suppress_disconnect_cb = True
                await _invoke_callback(self._on_auth_error, "unauthorized")
            else:
                disconnect_reason = f"handshake_error_{err.status}"
                _LOGGER.debug("WS handshake error to %s: %s", self.ws_url, err)
        except asyncio.CancelledError:
            suppress_disconnect_cb = True
            raise
        except (TimeoutError, aiohttp.ClientError, OSError) as err:
            if _is_tls_handshake_error(err):
                disconnect_reason = f"tls_handshake_failed:{err or type(err).__name__}"
                _LOGGER.debug("WSS TLS handshake failed to %s: %s", self.ws_url, err)
            else:
                disconnect_reason = str(err) or type(err).__name__
                _LOGGER.debug("WSS TCP connection error to %s: %s", self.ws_url, err)
        finally:
            self._connected = False
            self._ws = None
            self._cancel_pending_futures()
            if self._ping_task is not None:
                self._ping_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._ping_task
                self._ping_task = None

        if not self._stopped and not suppress_disconnect_cb:
            await _invoke_callback(self._on_disconnect, disconnect_reason or "closed")

        return established

    async def _read_messages(self, ws: aiohttp.ClientWebSocketResponse) -> str:
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                await self._handle_text_message(msg.data)
            elif msg.type == aiohttp.WSMsgType.ERROR:
                return f"ws_error:{ws.exception()}"
            elif msg.type in (
                aiohttp.WSMsgType.CLOSE,
                aiohttp.WSMsgType.CLOSING,
                aiohttp.WSMsgType.CLOSED,
            ):
                return f"closed:{ws.close_code}"
        return f"closed:{ws.close_code}"

    async def _handle_text_message(self, raw: str) -> None:
        try:
            envelope = json.loads(raw)
        except json.JSONDecodeError:
            _LOGGER.warning("Ignoring invalid JSON frame from bridge")
            return

        if not isinstance(envelope, dict):
            _LOGGER.warning("Ignoring non-object frame from bridge")
            return

        msg_type = envelope.get("type")
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            payload = {}

        if msg_type == MSG_HELLO:
            await self._handle_hello(payload)
        elif msg_type == MSG_STATE_UPDATE:
            state: StateSnapshot = parse_state_payload(payload)
            await _invoke_callback(self._on_state, state)
        elif msg_type == MSG_HEALTH_UPDATE:
            health: HealthSnapshot = parse_health_payload(payload)
            await _invoke_callback(self._on_health, health)
        elif msg_type == MSG_PONG:
            ping_id = payload.get("id")
            if isinstance(ping_id, str):
                fut = self._pending_pongs.pop(ping_id, None)
                if fut is not None and not fut.done():
                    fut.set_result(None)
        elif msg_type in (MSG_ACK, MSG_ERROR):
            cmd_id = payload.get("cmd_id")
            if isinstance(cmd_id, str):
                fut = self._pending_acks.pop(cmd_id, None)
                if fut is not None and not fut.done():
                    fut.set_result(payload)
        else:
            _LOGGER.debug("Ignoring unknown bridge message type: %s", msg_type)

    async def _handle_hello(self, payload: dict[str, Any]) -> None:
        try:
            hello: HelloPayload = parse_hello_payload(payload)
        except (KeyError, TypeError, ValueError) as err:
            _LOGGER.warning("Malformed hello payload: %s", err)
            return

        if hello.proto_min > PROTO_VERSION or hello.proto_max < PROTO_VERSION:
            _LOGGER.error(
                "Incompatible bridge protocol range %s..%s (expected %s)",
                hello.proto_min,
                hello.proto_max,
                PROTO_VERSION,
            )
            if self._ws is not None and not self._ws.closed:
                await self._ws.close()
            return

        await _invoke_callback(self._on_hello, hello)

    async def _ping_loop(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        try:
            while not self._stopped and not ws.closed:
                await asyncio.sleep(self._ping_interval)
                if self._stopped or ws.closed:
                    break
                self._ping_counter += 1
                ping_id = f"ping-{self._ping_counter}"
                loop = asyncio.get_running_loop()
                fut: asyncio.Future[None] = loop.create_future()
                self._pending_pongs[ping_id] = fut
                try:
                    await self._send_envelope(ws, MSG_PING, {"id": ping_id})
                    await asyncio.wait_for(fut, timeout=self._pong_timeout)
                except TimeoutError:
                    _LOGGER.warning(
                        "Ping %s timed out after %.1fs; closing socket",
                        ping_id,
                        self._pong_timeout,
                    )
                    self._pending_pongs.pop(ping_id, None)
                    await ws.close()
                    return
                except (aiohttp.ClientError, ConnectionResetError, OSError):
                    self._pending_pongs.pop(ping_id, None)
                    return
                finally:
                    self._pending_pongs.pop(ping_id, None)
        except asyncio.CancelledError:
            raise

    async def _send_envelope(
        self,
        ws: aiohttp.ClientWebSocketResponse,
        msg_type: str,
        payload: dict[str, Any],
    ) -> None:
        self._seq += 1
        frame = {
            "v": PROTO_VERSION,
            "type": msg_type,
            "seq": self._seq,
            "ts": _now_ms(),
            "payload": payload,
        }
        await ws.send_json(frame)

    async def async_fetch_artwork(
        self,
        *,
        expected_hash: str | None = None,
        expected_size: int | None = None,
        expected_mime: str | None = None,
        timeout: float = 10.0,
    ) -> tuple[bytes | None, str | None]:
        """Fetch active media artwork bytes from the TV bridge."""
        reusable_session = (
            self._session
            if self._session is not None and not self._session.closed
            else None
        )
        return await async_fetch_artwork(
            host=self._host,
            port=self._port,
            token=self._token,
            cert_fp=self._cert_fp,
            expected_hash=expected_hash,
            expected_size=expected_size,
            expected_mime=expected_mime,
            session=reusable_session,
            timeout=timeout,
        )

    async def async_send_command(
        self,
        action: str,
        cmd_id: str | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any] | None:
        """Send a command envelope over the active WS and wait for its ack/error."""
        ws = self._ws
        if ws is None or ws.closed or not self._connected:
            return None

        if cmd_id is None:
            self._cmd_counter += 1
            cmd_id = f"cmd-{self._cmd_counter}"

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_acks[cmd_id] = fut

        try:
            await self._send_envelope(
                ws, MSG_COMMAND, {"cmd_id": cmd_id, "action": action}
            )
            return await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError:
            _LOGGER.warning("Command %s (%s) timed out", cmd_id, action)
            return None
        except (aiohttp.ClientError, ConnectionResetError, OSError) as err:
            _LOGGER.debug("Failed to send command %s (%s): %s", cmd_id, action, err)
            return None
        finally:
            self._pending_acks.pop(cmd_id, None)

    def _cancel_pending_futures(self) -> None:
        for fut in self._pending_pongs.values():
            if not fut.done():
                fut.cancel()
        self._pending_pongs.clear()

        for fut in self._pending_acks.values():
            if not fut.done():
                fut.cancel()
        self._pending_acks.clear()
