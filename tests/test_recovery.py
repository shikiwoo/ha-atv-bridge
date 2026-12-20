"""Unit tests for AdbRecoveryManager state machine."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from custom_components.ha_atv_bridge.const import (
    ADB_CMD_REBIND_LISTENER,
    ADB_CMD_START_TRAMPOLINE,
)
from custom_components.ha_atv_bridge.recovery import (
    RECOVERY_COOLDOWN,
    RECOVERY_IDLE,
    RECOVERY_RECOVERING,
    RECOVERY_SOFT_REBIND,
    RECOVERY_TRIPPED,
    RECOVERY_WAITING_GRACE,
    AdbRecoveryManager,
)

ADB_ENTITY_ID = "media_player.living_room_tv_adb"


class FakeStates:
    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._states: dict[str, str] = dict(initial or {})

    def set_state(self, entity_id: str, state: str | None) -> None:
        if state is None:
            self._states.pop(entity_id, None)
        else:
            self._states[entity_id] = state

    def get(self, entity_id: str) -> SimpleNamespace | None:
        val = self._states.get(entity_id)
        if val is None:
            return None
        return SimpleNamespace(state=val)


class FakeServices:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any], bool]] = []

    async def async_call(
        self,
        domain: str,
        service: str,
        service_data: dict[str, Any],
        blocking: bool = False,
    ) -> None:
        self.calls.append((domain, service, service_data, blocking))


class FakeHass:
    def __init__(self, adb_state: str | None = "idle") -> None:
        initial = {ADB_ENTITY_ID: adb_state} if adb_state is not None else {}
        self.states = FakeStates(initial)
        self.services = FakeServices()

    @property
    def adb_commands(self) -> list[str]:
        return [
            data["command"]
            for domain, service, data, _ in self.services.calls
            if domain == "androidtv" and service == "adb_command"
        ]


async def test_grace_period_cancels_when_bridge_recovers_naturally() -> None:
    hass = FakeHass()
    transitions: list[str] = []
    mgr = AdbRecoveryManager(
        hass,
        ADB_ENTITY_ID,
        server_grace_s=0.15,
        on_status_change=transitions.append,
    )
    try:
        await mgr.async_on_state(connected=False, notification_listener_status=None)
        assert mgr.state == RECOVERY_WAITING_GRACE

        await asyncio.sleep(0.05)
        await mgr.async_on_state(connected=True, notification_listener_status="bound")
        assert mgr.state == RECOVERY_IDLE

        await asyncio.sleep(0.2)
        assert hass.adb_commands == []
        assert RECOVERY_WAITING_GRACE in transitions
    finally:
        await mgr.async_shutdown()


async def test_server_down_uses_trampoline_and_retries_with_cooldown() -> None:
    hass = FakeHass()
    mgr = AdbRecoveryManager(
        hass,
        ADB_ENTITY_ID,
        server_grace_s=0.05,
        cooldown_schedule_s=(0.08,),
        max_consecutive_failures=3,
    )
    try:
        await mgr.async_on_state(connected=False, notification_listener_status=None)
        # First attempt fires trampoline after 0.05s; second retries after 0.08s cooldown.
        await asyncio.sleep(0.22)
        assert hass.adb_commands[:2] == [ADB_CMD_START_TRAMPOLINE, ADB_CMD_START_TRAMPOLINE]
        diag = mgr.diagnostic_dict()
        assert diag["recovery_count"] >= 2
        assert diag["last_recovery_action"] == ADB_CMD_START_TRAMPOLINE
    finally:
        await mgr.async_shutdown()


async def test_listener_unbound_soft_rebind_then_adb_fallback() -> None:
    hass = FakeHass()
    transitions: list[str] = []
    soft_rebinds = 0

    async def send_rebind() -> None:
        nonlocal soft_rebinds
        soft_rebinds += 1

    mgr = AdbRecoveryManager(
        hass,
        ADB_ENTITY_ID,
        listener_grace_s=0.05,
        soft_rebind_wait_s=0.06,
        cooldown_schedule_s=(1.0,),
        send_rebind_command=send_rebind,
        on_status_change=transitions.append,
    )
    try:
        await mgr.async_on_state(
            connected=True, notification_listener_status="enabled_unbound"
        )
        await asyncio.sleep(0.2)

        assert soft_rebinds == 1
        assert hass.adb_commands == [ADB_CMD_REBIND_LISTENER]
        assert RECOVERY_SOFT_REBIND in transitions
        assert RECOVERY_RECOVERING in transitions
        assert mgr.state == RECOVERY_COOLDOWN
    finally:
        await mgr.async_shutdown()


async def test_listener_unbound_soft_rebind_cancels_adb_when_bound() -> None:
    hass = FakeHass()
    soft_event = asyncio.Event()

    async def send_rebind() -> None:
        soft_event.set()

    mgr = AdbRecoveryManager(
        hass,
        ADB_ENTITY_ID,
        listener_grace_s=0.03,
        soft_rebind_wait_s=0.2,
        send_rebind_command=send_rebind,
    )
    try:
        await mgr.async_on_state(
            connected=True, notification_listener_status="enabled_unbound"
        )
        await asyncio.wait_for(soft_event.wait(), timeout=1.0)
        await mgr.async_on_state(connected=True, notification_listener_status="bound")
        await asyncio.sleep(0.25)

        assert hass.adb_commands == []
        assert mgr.state == RECOVERY_IDLE
    finally:
        await mgr.async_shutdown()


async def test_listener_disabled_skips_soft_rebind_and_runs_adb() -> None:
    hass = FakeHass()
    soft_called = False

    async def send_rebind() -> None:
        nonlocal soft_called
        soft_called = True

    mgr = AdbRecoveryManager(
        hass,
        ADB_ENTITY_ID,
        listener_grace_s=0.03,
        soft_rebind_wait_s=0.05,
        cooldown_schedule_s=(1.0,),
        send_rebind_command=send_rebind,
    )
    try:
        await mgr.async_on_state(
            connected=True, notification_listener_status="disabled"
        )
        await asyncio.sleep(0.1)
        assert soft_called is False
        assert hass.adb_commands == [ADB_CMD_REBIND_LISTENER]
    finally:
        await mgr.async_shutdown()


@pytest.mark.parametrize("adb_state", ["unavailable", "unknown", None])
async def test_skips_recovery_when_adb_entity_not_usable(
    adb_state: str | None,
) -> None:
    hass = FakeHass(adb_state=adb_state)
    mgr = AdbRecoveryManager(hass, ADB_ENTITY_ID, server_grace_s=0.03)
    try:
        await mgr.async_on_state(connected=False, notification_listener_status=None)
        await asyncio.sleep(0.1)

        assert hass.adb_commands == []
        assert mgr.state == RECOVERY_IDLE
        assert mgr.diagnostic_dict()["last_error"] == "adb_entity_unavailable"
    finally:
        await mgr.async_shutdown()


async def test_cooldown_and_circuit_breaker_limit_attempts() -> None:
    hass = FakeHass()
    mgr = AdbRecoveryManager(
        hass,
        ADB_ENTITY_ID,
        server_grace_s=0.03,
        cooldown_schedule_s=(0.04, 0.04),
        max_consecutive_failures=2,
    )
    try:
        await mgr.async_on_state(connected=False, notification_listener_status=None)
        await asyncio.sleep(0.25)

        assert mgr.state == RECOVERY_TRIPPED
        assert len(hass.adb_commands) == 2
        assert hass.adb_commands == [ADB_CMD_START_TRAMPOLINE, ADB_CMD_START_TRAMPOLINE]

        # Further unhealthy updates while tripped must not trigger more commands.
        await mgr.async_on_state(connected=False, notification_listener_status=None)
        await asyncio.sleep(0.1)
        assert len(hass.adb_commands) == 2
        assert mgr.diagnostic_dict()["consecutive_failures"] == 2
    finally:
        await mgr.async_shutdown()


async def test_manual_recovery_bypasses_cooldown_and_circuit_breaker() -> None:
    hass = FakeHass()
    mgr = AdbRecoveryManager(
        hass,
        ADB_ENTITY_ID,
        server_grace_s=0.03,
        cooldown_schedule_s=(10.0,),
        max_consecutive_failures=1,
    )
    try:
        await mgr.async_on_state(connected=False, notification_listener_status=None)
        await asyncio.sleep(0.1)
        assert mgr.state == RECOVERY_TRIPPED
        assert hass.adb_commands == [ADB_CMD_START_TRAMPOLINE]

        ok = await mgr.async_trigger_manual_recovery()
        assert ok is True
        assert hass.adb_commands == [
            ADB_CMD_START_TRAMPOLINE,
            ADB_CMD_START_TRAMPOLINE,
            ADB_CMD_REBIND_LISTENER,
        ]
        assert mgr.state == RECOVERY_IDLE
    finally:
        await mgr.async_shutdown()


async def test_healthy_state_resets_circuit_breaker() -> None:
    hass = FakeHass()
    mgr = AdbRecoveryManager(
        hass,
        ADB_ENTITY_ID,
        server_grace_s=0.03,
        cooldown_schedule_s=(10.0,),
        max_consecutive_failures=1,
    )
    try:
        await mgr.async_on_state(connected=False, notification_listener_status=None)
        await asyncio.sleep(0.08)
        assert mgr.state == RECOVERY_TRIPPED

        await mgr.async_on_state(connected=True, notification_listener_status="bound")
        assert mgr.state == RECOVERY_IDLE
        diag = mgr.diagnostic_dict()
        assert diag["consecutive_failures"] == 0
        assert diag["last_error"] is None
    finally:
        await mgr.async_shutdown()
