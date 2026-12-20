"""ADB-backed recovery and circuit-breaker state machine."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .const import (
    ADB_CMD_REBIND_LISTENER,
    ADB_CMD_START_TRAMPOLINE,
    DEFAULT_LISTENER_GRACE_SECONDS,
    DEFAULT_RECOVERY_GRACE_SECONDS,
)

_LOGGER = logging.getLogger(__name__)

RECOVERY_IDLE = "idle"
RECOVERY_WAITING_GRACE = "waiting_grace"
RECOVERY_SOFT_REBIND = "soft_rebind"
RECOVERY_RECOVERING = "recovering"
RECOVERY_COOLDOWN = "cooldown"
RECOVERY_TRIPPED = "tripped"

AsyncCallback = Callable[[], Any | Awaitable[Any]]


async def _call_maybe_async(cb: Callable[..., Any] | None, *args: Any) -> Any:
    if cb is None:
        return None
    result = cb(*args)
    if inspect.isawaitable(result):
        return await result
    return result


class AdbRecoveryManager:
    """Manages grace timers, soft listener rebind, ADB escalation, and backoff."""

    def __init__(
        self,
        hass: Any,
        adb_entity_id: str | None,
        enabled: bool = True,
        server_grace_s: float = DEFAULT_RECOVERY_GRACE_SECONDS,
        listener_grace_s: float = DEFAULT_LISTENER_GRACE_SECONDS,
        soft_rebind_wait_s: float = 10.0,
        cooldown_schedule_s: tuple[float, ...] = (120.0, 300.0, 900.0),
        max_consecutive_failures: int = 3,
        send_rebind_command: AsyncCallback | None = None,
        on_status_change: Callable[[str], Any] | None = None,
    ) -> None:
        self._hass = hass
        self._adb_entity_id = adb_entity_id
        self._enabled = enabled
        self._server_grace_s = server_grace_s
        self._listener_grace_s = listener_grace_s
        self._soft_rebind_wait_s = soft_rebind_wait_s
        self._cooldown_schedule_s = cooldown_schedule_s or (120.0,)
        self._max_consecutive_failures = max_consecutive_failures
        self._send_rebind_command = send_rebind_command
        self._on_status_change = on_status_change

        self._state: str = RECOVERY_IDLE
        self._connected: bool = False
        self._listener_status: str | None = None

        self._consecutive_failures: int = 0
        self._server_attempts: int = 0
        self._recovery_count: int = 0
        self._last_recovery_ts: float | None = None
        self._last_recovery_action: str | None = None
        self._last_error: str | None = None

        self._active_task: asyncio.Task[None] | None = None
        self._active_kind: str | None = None  # "server" | "listener" | "cooldown"
        self._shutdown = False

    @property
    def state(self) -> str:
        """Current recovery state machine value."""
        return self._state

    @property
    def is_recovering(self) -> bool:
        """Return True while actively running recovery or soft rebind."""
        return self._state in (RECOVERY_RECOVERING, RECOVERY_SOFT_REBIND)

    def update_config(
        self,
        adb_entity_id: str | None,
        enabled: bool,
        server_grace_s: float,
    ) -> None:
        """Update runtime configuration from options flow."""
        self._adb_entity_id = adb_entity_id
        self._enabled = enabled
        self._server_grace_s = server_grace_s
        if not enabled:
            self._cancel_active_task()
            self._set_state(RECOVERY_IDLE)

    def diagnostic_dict(self) -> dict[str, Any]:
        """Return diagnostic snapshot of the recovery manager."""
        return {
            "state": self._state,
            "adb_entity_id": self._adb_entity_id,
            "enabled": self._enabled,
            "consecutive_failures": self._consecutive_failures,
            "recovery_count": self._recovery_count,
            "last_recovery_ts": self._last_recovery_ts,
            "last_recovery_action": self._last_recovery_action,
            "last_error": self._last_error,
        }

    def _set_state(self, new_state: str) -> None:
        if self._state == new_state:
            return
        self._state = new_state
        if self._on_status_change is not None:
            result = self._on_status_change(new_state)
            if inspect.isawaitable(result):
                asyncio.create_task(result)

    def _is_adb_available(self) -> bool:
        if not self._adb_entity_id:
            return False
        st = self._hass.states.get(self._adb_entity_id)
        if st is None:
            return False
        return st.state not in ("unavailable", "unknown")

    def _cancel_active_task(self) -> None:
        task = self._active_task
        self._active_task = None
        self._active_kind = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    async def async_shutdown(self) -> None:
        """Cancel pending timers and background tasks cleanly."""
        self._shutdown = True
        task = self._active_task
        self._active_task = None
        self._active_kind = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def async_on_state(
        self,
        connected: bool,
        notification_listener_status: str | None,
    ) -> None:
        """Update observed bridge health and drive recovery state machine."""
        self._connected = connected
        self._listener_status = notification_listener_status

        if self._shutdown:
            return

        # Fully healthy: cancel any pending recovery and reset backoff/circuit breaker.
        if connected and notification_listener_status == "bound":
            self._cancel_active_task()
            self._consecutive_failures = 0
            self._server_attempts = 0
            self._last_error = None
            self._set_state(RECOVERY_IDLE)
            return

        if not self._enabled:
            return

        if self._state in (RECOVERY_TRIPPED, RECOVERY_COOLDOWN):
            return

        if not connected:
            if self._active_kind == "server":
                return
            self._cancel_active_task()
            self._set_state(RECOVERY_WAITING_GRACE)
            self._active_kind = "server"
            self._active_task = asyncio.create_task(
                self._server_grace_and_recover(),
                name="ha_atv_bridge_server_recovery",
            )
            return

        # Connected, but notification listener is unbound or disabled.
        if notification_listener_status in ("enabled_unbound", "disabled"):
            if self._active_kind == "listener":
                return
            self._cancel_active_task()
            self._set_state(RECOVERY_WAITING_GRACE)
            self._active_kind = "listener"
            self._active_task = asyncio.create_task(
                self._listener_grace_and_recover(),
                name="ha_atv_bridge_listener_recovery",
            )

    async def _server_grace_and_recover(self) -> None:
        try:
            await asyncio.sleep(self._server_grace_s)
            if self._shutdown or self._connected or not self._enabled:
                return
            await self._run_server_recovery()
        except asyncio.CancelledError:
            raise
        finally:
            if self._active_task is asyncio.current_task():
                self._active_task = None
                self._active_kind = None

    async def _run_server_recovery(self) -> None:
        if not self._is_adb_available():
            _LOGGER.debug(
                "Skipping ADB server recovery: entity %s unavailable",
                self._adb_entity_id,
            )
            self._last_error = "adb_entity_unavailable"
            self._set_state(RECOVERY_IDLE)
            return

        # BridgeServerService is android:exported="false", so ADB shell (uid 2000)
        # cannot invoke `am start-foreground-service` directly on Android 14+.
        # Always start via the exported StartBridgeActivity trampoline.
        cmd = ADB_CMD_START_TRAMPOLINE
        self._server_attempts += 1
        self._set_state(RECOVERY_RECOVERING)
        await self._call_adb(cmd)
        self._record_attempt_outcome()

    async def _listener_grace_and_recover(self) -> None:
        try:
            await asyncio.sleep(self._listener_grace_s)
            if (
                self._shutdown
                or not self._enabled
                or not self._connected
                or self._listener_status == "bound"
            ):
                return

            if (
                self._listener_status == "enabled_unbound"
                and self._send_rebind_command is not None
            ):
                self._set_state(RECOVERY_SOFT_REBIND)
                try:
                    await _call_maybe_async(self._send_rebind_command)
                except Exception as err:
                    _LOGGER.warning("Soft listener rebind command failed: %s", err)
                    self._last_error = str(err)

                await asyncio.sleep(self._soft_rebind_wait_s)
                if (
                    self._shutdown
                    or not self._enabled
                    or not self._connected
                    or self._listener_status == "bound"
                ):
                    return

            if not self._is_adb_available():
                _LOGGER.debug(
                    "Skipping ADB listener rebind: entity %s unavailable",
                    self._adb_entity_id,
                )
                self._last_error = "adb_entity_unavailable"
                self._set_state(RECOVERY_IDLE)
                return

            self._set_state(RECOVERY_RECOVERING)
            await self._call_adb(ADB_CMD_REBIND_LISTENER)
            self._record_attempt_outcome()
        except asyncio.CancelledError:
            raise
        finally:
            if self._active_task is asyncio.current_task():
                self._active_task = None
                self._active_kind = None

    async def _call_adb(self, command: str) -> bool:
        self._recovery_count += 1
        self._last_recovery_ts = time.time()
        self._last_recovery_action = command
        try:
            await self._hass.services.async_call(
                "androidtv",
                "adb_command",
                {"entity_id": self._adb_entity_id, "command": command},
                blocking=True,
            )
            self._last_error = None
            return True
        except Exception as err:
            _LOGGER.warning("ADB command failed (%s): %s", command, err)
            self._last_error = str(err)
            return False

    def _record_attempt_outcome(self) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._max_consecutive_failures:
            _LOGGER.warning(
                "ADB recovery circuit breaker tripped after %d consecutive failures",
                self._consecutive_failures,
            )
            self._set_state(RECOVERY_TRIPPED)
            return

        idx = min(self._consecutive_failures - 1, len(self._cooldown_schedule_s) - 1)
        cooldown_s = self._cooldown_schedule_s[idx]
        self._set_state(RECOVERY_COOLDOWN)
        self._active_kind = "cooldown"
        self._active_task = asyncio.create_task(
            self._cooldown_wait(cooldown_s),
            name="ha_atv_bridge_recovery_cooldown",
        )

    async def _cooldown_wait(self, cooldown_s: float) -> None:
        try:
            await asyncio.sleep(cooldown_s)
            if self._shutdown or not self._enabled:
                return
            if self._connected and self._listener_status == "bound":
                self._set_state(RECOVERY_IDLE)
                return
            self._set_state(RECOVERY_IDLE)
            # Re-evaluate current unhealthy state after cooldown expires.
            if not self._connected:
                await self._run_server_recovery()
            elif self._listener_status in ("enabled_unbound", "disabled"):
                await self._listener_grace_and_recover()
        except asyncio.CancelledError:
            raise
        finally:
            if self._active_task is asyncio.current_task():
                self._active_task = None
                self._active_kind = None

    async def async_trigger_manual_recovery(self) -> bool:
        """Bypass grace/cooldown/circuit breaker and run start FGS + rebind via ADB."""
        if not self._is_adb_available():
            self._last_error = "adb_entity_unavailable"
            return False

        self._cancel_active_task()
        self._set_state(RECOVERY_RECOVERING)

        ok_start = await self._call_adb(ADB_CMD_START_TRAMPOLINE)
        ok_nls = await self._call_adb(ADB_CMD_REBIND_LISTENER)
        self._set_state(RECOVERY_IDLE)
        return ok_start and ok_nls
