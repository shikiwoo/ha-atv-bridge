"""Regression tests for manifest metadata, config flow, and coordinator HA 2026 compatibility."""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = REPO_ROOT / "custom_components" / "ha_atv_bridge"


def test_manifest_and_hacs_json() -> None:
    """Validate manifest.json and hacs.json metadata and key ordering."""
    manifest = json.loads((INTEGRATION_DIR / "manifest.json").read_text(encoding="utf-8"))
    hacs = json.loads((REPO_ROOT / "hacs.json").read_text(encoding="utf-8"))

    assert manifest["domain"] == "ha_atv_bridge"
    assert manifest["config_flow"] is True
    assert manifest["zeroconf"] == ["_ha-atv-bridge._tcp.local."]
    assert manifest["dependencies"] == []
    assert list(manifest.keys())[:2] == ["domain", "name"]
    assert list(manifest.keys())[2:] == sorted(list(manifest.keys())[2:])

    assert hacs["homeassistant"] == "2024.11.0"


def _make_module(name: str, **attrs: Any) -> types.ModuleType:
    mod = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    return mod


def test_config_flow_and_coordinator_ha_2026_compat(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify config_flow and coordinator work with HA 2026.2+/2026.8+ APIs."""
    target_modules = (
        "custom_components.ha_atv_bridge.config_flow",
        "custom_components.ha_atv_bridge.coordinator",
    )

    class FakeConfigEntry:
        def __init__(
            self,
            entry_id: str = "entry-1",
            data: dict[str, Any] | None = None,
            options: dict[str, Any] | None = None,
        ) -> None:
            self.entry_id = entry_id
            self.data = data or {}
            self.options = options or {}

    class FakeConfigFlow:
        def __init_subclass__(cls, domain: str | None = None, **kwargs: Any) -> None:
            super().__init_subclass__(**kwargs)
            cls.domain = domain

    class FakeOptionsFlow:
        def __init__(self) -> None:
            self._fake_entry: FakeConfigEntry | None = None

        @property
        def config_entry(self) -> FakeConfigEntry:
            assert self._fake_entry is not None
            return self._fake_entry

    class FakeDataUpdateCoordinator:
        def __class_getitem__(cls, _item: Any) -> type[FakeDataUpdateCoordinator]:
            return cls

        def __init__(
            self,
            hass: Any,
            logger: Any,
            *,
            name: str,
            update_interval: Any = None,
            **kwargs: Any,
        ) -> None:
            if "config_entry" not in kwargs:
                raise RuntimeError(
                    "Detected that integration relies on ContextVar, "
                    "but should pass the config entry explicitly."
                )
            self.hass = hass
            self.logger = logger
            self.name = name
            self.update_interval = update_interval
            self.config_entry = kwargs["config_entry"]

    class FakeZeroconfServiceInfo:
        pass

    async def fake_async_get_instance_id(_hass: Any) -> str:
        return "ha-instance-id"

    class _Dummy:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

    def _dummy_fn(*args: Any, **kwargs: Any) -> Any:
        return args[0] if args else None

    fake_modules: dict[str, types.ModuleType] = {
        "homeassistant": _make_module("homeassistant"),
        "homeassistant.components": _make_module("homeassistant.components"),
        # HA 2026.2+: ZeroconfServiceInfo removed from homeassistant.components.zeroconf
        "homeassistant.components.zeroconf": _make_module("homeassistant.components.zeroconf"),
        "homeassistant.config_entries": _make_module(
            "homeassistant.config_entries",
            ConfigEntry=FakeConfigEntry,
            ConfigFlow=FakeConfigFlow,
            ConfigFlowResult=dict[str, Any],
            OptionsFlow=FakeOptionsFlow,
        ),
        "homeassistant.core": _make_module(
            "homeassistant.core",
            HomeAssistant=object,
            callback=_dummy_fn,
        ),
        "homeassistant.helpers": _make_module("homeassistant.helpers"),
        "homeassistant.helpers.instance_id": _make_module(
            "homeassistant.helpers.instance_id",
            async_get=fake_async_get_instance_id,
        ),
        "homeassistant.helpers.selector": _make_module(
            "homeassistant.helpers.selector",
            EntitySelector=_Dummy,
            EntitySelectorConfig=_Dummy,
            NumberSelector=_Dummy,
            NumberSelectorConfig=_Dummy,
            NumberSelectorMode=types.SimpleNamespace(BOX="box"),
            SelectSelector=_Dummy,
            SelectSelectorConfig=_Dummy,
            SelectSelectorMode=types.SimpleNamespace(DROPDOWN="dropdown"),
        ),
        "homeassistant.helpers.service_info": _make_module("homeassistant.helpers.service_info"),
        "homeassistant.helpers.service_info.zeroconf": _make_module(
            "homeassistant.helpers.service_info.zeroconf",
            ZeroconfServiceInfo=FakeZeroconfServiceInfo,
        ),
        "homeassistant.helpers.update_coordinator": _make_module(
            "homeassistant.helpers.update_coordinator",
            DataUpdateCoordinator=FakeDataUpdateCoordinator,
        ),
    }

    if importlib.util.find_spec("voluptuous") is None:
        fake_modules["voluptuous"] = _make_module(
            "voluptuous",
            Schema=_Dummy,
            Required=_dummy_fn,
            Optional=_dummy_fn,
        )

    for mod_name in target_modules:
        monkeypatch.delitem(sys.modules, mod_name, raising=False)
    for mod_name, mod in fake_modules.items():
        monkeypatch.setitem(sys.modules, mod_name, mod)

    try:
        config_flow = importlib.import_module(target_modules[0])
        coordinator_mod = importlib.import_module(target_modules[1])

        assert config_flow.HaAtvBridgeConfigFlow.domain == "ha_atv_bridge"
        assert config_flow.ZeroconfServiceInfo is FakeZeroconfServiceInfo

        fake_entry = FakeConfigEntry(
            entry_id="entry-123",
            data={
                "host": "127.0.0.1",
                "port": 8765,
                "device_id": "dev-123",
                "model": "Test TV",
                "app_version": "0.1.0",
                "cert_fp": "a" * 64,
                "token": "secret-token",
            },
            options={},
        )

        options_flow = config_flow.HaAtvBridgeConfigFlow.async_get_options_flow(fake_entry)
        assert isinstance(options_flow, config_flow.HaAtvBridgeOptionsFlow)
        with pytest.raises(AttributeError):
            options_flow.config_entry = fake_entry  # type: ignore[misc]

        fake_hass = types.SimpleNamespace(states=types.SimpleNamespace(get=lambda _eid: None))
        coordinator = coordinator_mod.BridgeCoordinator(fake_hass, fake_entry)
        assert coordinator.config_entry is fake_entry
    finally:
        for mod_name in target_modules:
            sys.modules.pop(mod_name, None)


def test_strings_and_translations_include_tls_handshake_failed() -> None:
    """Ensure strings.json and translations/en.json match and expose tls_handshake_failed."""
    strings = json.loads((INTEGRATION_DIR / "strings.json").read_text(encoding="utf-8"))
    en = json.loads(
        (INTEGRATION_DIR / "translations" / "en.json").read_text(encoding="utf-8")
    )
    assert strings == en
    assert "tls_handshake_failed" in strings["config"]["error"]
    assert "tls_handshake_failed" in strings["config"]["abort"]
    assert "cannot_connect" in strings["config"]["error"]
    assert "cannot_connect" in strings["config"]["abort"]


async def test_config_flow_distinguishes_tls_handshake_from_tcp_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify user and zeroconf steps map TLS handshake vs TCP errors separately."""
    from custom_components.ha_atv_bridge.client import (
        BridgeConnectionError,
        BridgeTlsHandshakeError,
    )

    target_module = "custom_components.ha_atv_bridge.config_flow"

    class FakeConfigFlow:
        def __init_subclass__(cls, domain: str | None = None, **kwargs: Any) -> None:
            super().__init_subclass__(**kwargs)
            cls.domain = domain

        def async_show_form(self, **kwargs: Any) -> dict[str, Any]:
            return {"type": "form", **kwargs}

        def async_abort(self, *, reason: str) -> dict[str, Any]:
            return {"type": "abort", "reason": reason}

    class _Dummy:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

    def _dummy_fn(*args: Any, **kwargs: Any) -> Any:
        return args[0] if args else None

    fake_modules: dict[str, types.ModuleType] = {
        "homeassistant": _make_module("homeassistant"),
        "homeassistant.components": _make_module("homeassistant.components"),
        "homeassistant.components.zeroconf": _make_module("homeassistant.components.zeroconf"),
        "homeassistant.config_entries": _make_module(
            "homeassistant.config_entries",
            ConfigEntry=object,
            ConfigFlow=FakeConfigFlow,
            ConfigFlowResult=dict[str, Any],
            OptionsFlow=object,
        ),
        "homeassistant.core": _make_module(
            "homeassistant.core",
            HomeAssistant=object,
            callback=_dummy_fn,
        ),
        "homeassistant.helpers": _make_module("homeassistant.helpers"),
        "homeassistant.helpers.instance_id": _make_module(
            "homeassistant.helpers.instance_id",
            async_get=_dummy_fn,
        ),
        "homeassistant.helpers.selector": _make_module(
            "homeassistant.helpers.selector",
            EntitySelector=_Dummy,
            EntitySelectorConfig=_Dummy,
            NumberSelector=_Dummy,
            NumberSelectorConfig=_Dummy,
            NumberSelectorMode=types.SimpleNamespace(BOX="box"),
            SelectSelector=_Dummy,
            SelectSelectorConfig=_Dummy,
            SelectSelectorMode=types.SimpleNamespace(DROPDOWN="dropdown"),
        ),
        "homeassistant.helpers.service_info": _make_module("homeassistant.helpers.service_info"),
        "homeassistant.helpers.service_info.zeroconf": _make_module(
            "homeassistant.helpers.service_info.zeroconf",
            ZeroconfServiceInfo=object,
        ),
    }

    if importlib.util.find_spec("voluptuous") is None:
        fake_modules["voluptuous"] = _make_module(
            "voluptuous",
            Schema=_Dummy,
            Required=_dummy_fn,
            Optional=_dummy_fn,
        )

    monkeypatch.delitem(sys.modules, target_module, raising=False)
    for mod_name, mod in fake_modules.items():
        monkeypatch.setitem(sys.modules, mod_name, mod)

    try:
        config_flow = importlib.import_module(target_module)
        flow = config_flow.HaAtvBridgeConfigFlow()

        async def raise_tls(*_args: Any, **_kwargs: Any) -> None:
            raise BridgeTlsHandshakeError("TLS handshake failed")

        async def raise_tcp(*_args: Any, **_kwargs: Any) -> None:
            raise BridgeConnectionError("TCP refused")

        discovery_info = types.SimpleNamespace(host="10.90.20.202", port=8765, properties={})

        monkeypatch.setattr(config_flow, "async_fetch_info", raise_tls)
        user_tls = await flow.async_step_user({"host": "10.90.20.202", "port": 8765})
        assert user_tls["errors"]["base"] == "tls_handshake_failed"
        zc_tls = await flow.async_step_zeroconf(discovery_info)
        assert zc_tls == {"type": "abort", "reason": "tls_handshake_failed"}

        monkeypatch.setattr(config_flow, "async_fetch_info", raise_tcp)
        user_tcp = await flow.async_step_user({"host": "10.90.20.202", "port": 8765})
        assert user_tcp["errors"]["base"] == "cannot_connect"
        zc_tcp = await flow.async_step_zeroconf(discovery_info)
        assert zc_tcp == {"type": "abort", "reason": "cannot_connect"}
    finally:
        sys.modules.pop(target_module, None)


def test_media_player_ha_2026_8_no_standby_enum(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify media_player imports and maps screen_off cleanly without MediaPlayerState.STANDBY."""
    import enum

    from custom_components.ha_atv_bridge.models import BridgeState, MediaSnapshot, StateSnapshot

    class FakeMediaPlayerState(enum.StrEnum):
        OFF = "off"
        ON = "on"
        IDLE = "idle"
        PLAYING = "playing"
        PAUSED = "paused"
        BUFFERING = "buffering"

    class FakeMediaPlayerEntityFeature(enum.IntFlag):
        PAUSE = 1
        STOP = 4096
        PREVIOUS_TRACK = 16
        NEXT_TRACK = 32
        PLAY = 16384

    class FakeMediaPlayerDeviceClass(enum.StrEnum):
        TV = "tv"

    class FakeMediaType(enum.StrEnum):
        VIDEO = "video"
        MUSIC = "music"
        GAME = "game"

    class FakeCoordinatorEntity:
        def __class_getitem__(cls, _item: Any) -> type[FakeCoordinatorEntity]:
            return cls

        def __init__(self, coordinator: Any) -> None:
            self.coordinator = coordinator

    class FakeDataUpdateCoordinator:
        def __class_getitem__(cls, _item: Any) -> type[FakeDataUpdateCoordinator]:
            return cls

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

    target_modules = (
        "custom_components.ha_atv_bridge.coordinator",
        "custom_components.ha_atv_bridge.entity",
        "custom_components.ha_atv_bridge.media_player",
    )

    fake_modules: dict[str, types.ModuleType] = {
        "homeassistant": _make_module("homeassistant"),
        "homeassistant.components": _make_module("homeassistant.components"),
        "homeassistant.components.media_player": _make_module(
            "homeassistant.components.media_player",
            MediaPlayerDeviceClass=FakeMediaPlayerDeviceClass,
            MediaPlayerEntity=object,
            MediaPlayerEntityFeature=FakeMediaPlayerEntityFeature,
            MediaPlayerState=FakeMediaPlayerState,
            MediaType=FakeMediaType,
        ),
        "homeassistant.config_entries": _make_module(
            "homeassistant.config_entries",
            ConfigEntry=object,
        ),
        "homeassistant.core": _make_module(
            "homeassistant.core",
            HomeAssistant=object,
        ),
        "homeassistant.helpers": _make_module("homeassistant.helpers"),
        "homeassistant.helpers.device_registry": _make_module(
            "homeassistant.helpers.device_registry",
            DeviceInfo=dict,
        ),
        "homeassistant.helpers.entity_platform": _make_module(
            "homeassistant.helpers.entity_platform",
            AddEntitiesCallback=object,
        ),
        "homeassistant.helpers.update_coordinator": _make_module(
            "homeassistant.helpers.update_coordinator",
            CoordinatorEntity=FakeCoordinatorEntity,
            DataUpdateCoordinator=FakeDataUpdateCoordinator,
        ),
    }

    for mod_name in target_modules:
        monkeypatch.delitem(sys.modules, mod_name, raising=False)
    for mod_name, mod in fake_modules.items():
        monkeypatch.setitem(sys.modules, mod_name, mod)

    try:
        assert not hasattr(FakeMediaPlayerState, "STANDBY")
        media_player_mod = importlib.import_module(target_modules[2])

        data = BridgeState(
            connected=True,
            device_id="dev-123",
            state=StateSnapshot(screen_on=False, media=MediaSnapshot(state="stopped")),
        )
        for option_value, expected in (
            ("off", FakeMediaPlayerState.OFF),
            ("standby", FakeMediaPlayerState.OFF),
            ("idle", FakeMediaPlayerState.IDLE),
        ):
            coord = types.SimpleNamespace(
                data=data,
                entry=types.SimpleNamespace(entry_id="entry-1", data={}),
                standby_state=option_value,
            )
            entity = media_player_mod.BridgeMediaPlayer(coord)
            assert entity.state == expected
    finally:
        for mod_name in target_modules:
            sys.modules.pop(mod_name, None)


async def test_media_player_artwork_fallback_and_caching_with_stubs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify BridgeMediaPlayer artwork properties, remote->TV fallback, cache, and clearing."""
    import enum

    from custom_components.ha_atv_bridge.models import (
        BridgeState,
        HealthSnapshot,
        MediaSnapshot,
        StateSnapshot,
        SubsystemStatus,
    )

    class FakeMediaPlayerState(enum.StrEnum):
        OFF = "off"
        ON = "on"
        IDLE = "idle"
        PLAYING = "playing"
        PAUSED = "paused"
        BUFFERING = "buffering"

    class FakeMediaPlayerEntityFeature(enum.IntFlag):
        PAUSE = 1
        STOP = 4096
        PREVIOUS_TRACK = 16
        NEXT_TRACK = 32
        PLAY = 16384

    class FakeMediaPlayerDeviceClass(enum.StrEnum):
        TV = "tv"

    class FakeMediaType(enum.StrEnum):
        VIDEO = "video"
        MUSIC = "music"
        GAME = "game"

    remote_results: list[tuple[bytes | None, str | None]] = []
    remote_calls: list[str] = []

    class FakeMediaPlayerEntity:
        _attr_media_image_remotely_accessible = False

        @property
        def media_image_remotely_accessible(self) -> bool:
            return self._attr_media_image_remotely_accessible

        async def async_get_media_image(self) -> tuple[bytes | None, str | None]:
            remote_calls.append(getattr(self, "media_image_url", "") or "")
            if remote_results:
                return remote_results.pop(0)
            return None, None

    class FakeCoordinatorEntity:
        def __class_getitem__(cls, _item: Any) -> type[FakeCoordinatorEntity]:
            return cls

        def __init__(self, coordinator: Any) -> None:
            self.coordinator = coordinator

    class FakeDataUpdateCoordinator:
        def __class_getitem__(cls, _item: Any) -> type[FakeDataUpdateCoordinator]:
            return cls

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

    target_modules = (
        "custom_components.ha_atv_bridge.coordinator",
        "custom_components.ha_atv_bridge.entity",
        "custom_components.ha_atv_bridge.media_player",
    )

    fake_modules: dict[str, types.ModuleType] = {
        "homeassistant": _make_module("homeassistant"),
        "homeassistant.components": _make_module("homeassistant.components"),
        "homeassistant.components.media_player": _make_module(
            "homeassistant.components.media_player",
            MediaPlayerDeviceClass=FakeMediaPlayerDeviceClass,
            MediaPlayerEntity=FakeMediaPlayerEntity,
            MediaPlayerEntityFeature=FakeMediaPlayerEntityFeature,
            MediaPlayerState=FakeMediaPlayerState,
            MediaType=FakeMediaType,
        ),
        "homeassistant.config_entries": _make_module(
            "homeassistant.config_entries",
            ConfigEntry=object,
        ),
        "homeassistant.core": _make_module(
            "homeassistant.core",
            HomeAssistant=object,
        ),
        "homeassistant.helpers": _make_module("homeassistant.helpers"),
        "homeassistant.helpers.device_registry": _make_module(
            "homeassistant.helpers.device_registry",
            DeviceInfo=dict,
        ),
        "homeassistant.helpers.entity_platform": _make_module(
            "homeassistant.helpers.entity_platform",
            AddEntitiesCallback=object,
        ),
        "homeassistant.helpers.update_coordinator": _make_module(
            "homeassistant.helpers.update_coordinator",
            CoordinatorEntity=FakeCoordinatorEntity,
            DataUpdateCoordinator=FakeDataUpdateCoordinator,
        ),
    }

    for mod_name in target_modules:
        monkeypatch.delitem(sys.modules, mod_name, raising=False)
    for mod_name, mod in fake_modules.items():
        monkeypatch.setitem(sys.modules, mod_name, mod)

    try:
        media_player_mod = importlib.import_module(target_modules[2])
        healthy = HealthSnapshot(
            overall="healthy",
            subsystems=SubsystemStatus(
                notification_listener="bound",
                usage_stats="granted",
                audio_monitor="active",
            ),
        )
        fetch_calls = 0
        tv_jpeg = b"\xff\xd8\xff\xe0TVJPEG\xff\xd9"
        tv_artwork: tuple[bytes | None, str | None] = (tv_jpeg, "image/jpeg")

        async def fake_fetch_artwork() -> tuple[bytes | None, str | None]:
            nonlocal fetch_calls
            fetch_calls += 1
            return tv_artwork

        coord = types.SimpleNamespace(
            data=BridgeState(
                connected=True,
                device_id="dev-123",
                state=StateSnapshot(
                    screen_on=True,
                    media=MediaSnapshot(state="playing", artwork_hash="aaaa1111bbbb2222"),
                ),
                health=healthy,
            ),
            entry=types.SimpleNamespace(entry_id="entry-1", data={}),
            standby_state="off",
            treat_buffering_as_playing=True,
            use_audio_fallback=True,
            async_fetch_artwork=fake_fetch_artwork,
        )
        entity = media_player_mod.BridgeMediaPlayer(coord)

        # Local TV artwork only + caching
        assert entity.media_image_remotely_accessible is False
        assert entity.media_image_url is None
        assert entity.media_image_hash == "aaaa1111bbbb2222"
        assert await entity.async_get_media_image() == (tv_jpeg, "image/jpeg")
        assert await entity.async_get_media_image() == (tv_jpeg, "image/jpeg")
        assert fetch_calls == 1

        # Remote URL succeeds directly
        remote_jpeg = b"\xff\xd8\xff\xe0REMOTEJPEG\xff\xd9"
        remote_results.append((remote_jpeg, "image/jpeg"))
        coord.data = BridgeState(
            connected=True,
            device_id="dev-123",
            state=StateSnapshot(
                screen_on=True,
                media=MediaSnapshot(
                    state="playing",
                    artwork_url="https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
                ),
            ),
            health=healthy,
        )
        assert entity.media_image_url == "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"
        assert await entity.async_get_media_image() == (remote_jpeg, "image/jpeg")
        assert remote_calls == ["https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"]
        assert fetch_calls == 1

        # Remote URL fails -> falls back to TV artwork endpoint
        fallback_jpeg = b"\xff\xd8\xff\xe0FALLBACKJPEG\xff\xd9"
        remote_results.append((None, None))
        tv_artwork = (fallback_jpeg, "image/jpeg")
        coord.data = BridgeState(
            connected=True,
            device_id="dev-123",
            state=StateSnapshot(
                screen_on=True,
                media=MediaSnapshot(
                    state="paused",
                    artwork_url="https://i.ytimg.com/vi/abcdefghijk/hqdefault.jpg",
                    artwork_hash="cccc3333dddd4444",
                ),
            ),
            health=healthy,
        )
        assert await entity.async_get_media_image() == (fallback_jpeg, "image/jpeg")
        assert len(remote_calls) == 2
        assert fetch_calls == 2

        # Remote URL returns truncated JPEG -> falls back to valid local TV artwork
        truncated_remote = (b"\xff\xd8\xff\xe0" + b"\x11" * 100 + b"\xff\xd9")[:-6]
        remote_results.append((truncated_remote, "image/jpeg"))
        coord.data = BridgeState(
            connected=True,
            device_id="dev-123",
            state=StateSnapshot(
                screen_on=True,
                media=MediaSnapshot(
                    state="playing",
                    artwork_url="https://i.ytimg.com/vi/trunc123456/hqdefault.jpg",
                    artwork_hash="eeee5555ffff6666",
                ),
            ),
            health=healthy,
        )
        assert await entity.async_get_media_image() == (fallback_jpeg, "image/jpeg")
        assert len(remote_calls) == 3
        assert fetch_calls == 3

        # Local TV artwork truncated -> rejected and not cached
        tv_artwork = (truncated_remote, "image/jpeg")
        coord.data = BridgeState(
            connected=True,
            device_id="dev-123",
            state=StateSnapshot(
                screen_on=True,
                media=MediaSnapshot(state="playing", artwork_hash="bad0bad0bad0bad0"),
            ),
            health=healthy,
        )
        assert await entity.async_get_media_image() == (None, None)
        assert await entity.async_get_media_image() == (None, None)
        assert fetch_calls == 5

        # Cleared when idle / screen off / disconnected
        for inactive_state in (
            BridgeState(
                connected=True,
                device_id="dev-123",
                state=StateSnapshot(
                    screen_on=True,
                    media=MediaSnapshot(
                        state="idle",
                        artwork_url="https://i.ytimg.com/vi/abcdefghijk/hqdefault.jpg",
                        artwork_hash="cccc3333dddd4444",
                    ),
                ),
                health=healthy,
            ),
            BridgeState(
                connected=True,
                device_id="dev-123",
                state=StateSnapshot(
                    screen_on=False,
                    media=MediaSnapshot(state="playing", artwork_hash="cccc3333dddd4444"),
                ),
                health=healthy,
            ),
            BridgeState(
                connected=False,
                device_id="dev-123",
                state=StateSnapshot(
                    screen_on=True,
                    media=MediaSnapshot(state="playing", artwork_hash="cccc3333dddd4444"),
                ),
                health=healthy,
            ),
        ):
            coord.data = inactive_state
            assert entity.media_image_url is None
            assert entity.media_image_hash is None
            assert await entity.async_get_media_image() == (None, None)
    finally:
        for mod_name in target_modules:
            sys.modules.pop(mod_name, None)
