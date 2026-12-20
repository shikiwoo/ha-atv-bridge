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
        from custom_components.ha_atv_bridge.client import compute_artwork_hash
        from custom_components.ha_atv_bridge.models import ReadyArtwork

        tv_jpeg = b"\xff\xd8\xff\xe0TVJPEG\xff\xd9"
        tv_hash = compute_artwork_hash(tv_jpeg)

        coord = types.SimpleNamespace(
            data=BridgeState(
                connected=True,
                device_id="dev-123",
                state=StateSnapshot(
                    screen_on=True,
                    media=MediaSnapshot(state="playing", artwork_hash=tv_hash),
                ),
                health=healthy,
            ),
            entry=types.SimpleNamespace(entry_id="entry-1", data={}),
            standby_state="off",
            treat_buffering_as_playing=True,
            use_audio_fallback=True,
            ready_artwork=None,
        )
        entity = media_player_mod.BridgeMediaPlayer(coord)

        # Before coordinator finishes fetching/validating, entity exposes no picture.
        assert entity.media_image_remotely_accessible is False
        assert entity.media_image_url is None
        assert entity.media_image_hash is None
        assert await entity.async_get_media_image() == (None, None)

        # Once ReadyArtwork is published, hash and bytes appear atomically.
        coord.ready_artwork = ReadyArtwork(
            data=tv_jpeg,
            content_type="image/jpeg",
            content_hash=tv_hash,
            source_key=f"|{tv_hash}|",
            source_url=None,
        )
        assert entity.media_image_url is None
        assert entity.media_image_hash == tv_hash
        assert await entity.async_get_media_image() == (tv_jpeg, "image/jpeg")

        # Remote-backed ReadyArtwork exposes source_url and content SHA-256 hash.
        remote_jpeg = b"\xff\xd8\xff\xe0REMOTEJPEG\xff\xd9"
        remote_hash = compute_artwork_hash(remote_jpeg)
        remote_url = "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"
        coord.ready_artwork = ReadyArtwork(
            data=remote_jpeg,
            content_type="image/jpeg",
            content_hash=remote_hash,
            source_key=f"{remote_url}|",
            source_url=remote_url,
        )
        assert entity.media_image_url == remote_url
        assert entity.media_image_hash == remote_hash
        assert await entity.async_get_media_image() == (remote_jpeg, "image/jpeg")

        # Corrupt ReadyArtwork is refused (never served).
        truncated_remote = (b"\xff\xd8\xff\xe0" + b"\x11" * 100 + b"\xff\xd9")[:-68]
        coord.ready_artwork = ReadyArtwork(
            data=truncated_remote,
            content_type="image/jpeg",
            content_hash=compute_artwork_hash(truncated_remote),
            source_key="bad",
            source_url=None,
        )
        assert entity.media_image_url is None
        assert entity.media_image_hash is None
        assert await entity.async_get_media_image() == (None, None)

        # Cleared when idle / screen off / disconnected
        coord.ready_artwork = ReadyArtwork(
            data=tv_jpeg,
            content_type="image/jpeg",
            content_hash=tv_hash,
            source_key=f"|{tv_hash}|",
            source_url=None,
        )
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


async def test_coordinator_atomic_artwork_publish_no_race(
    monkeypatch: pytest.MonkeyPatch,
    tls_cert_and_fp: tuple[Any, str],
    v1_vectors: dict[str, Any],
) -> None:
    """End-to-end test proving entity_picture only publishes once full bytes are validated."""
    import asyncio
    import enum

    from aiohttp import web
    from custom_components.ha_atv_bridge.client import compute_artwork_hash
    from custom_components.ha_atv_bridge.const import (
        CONF_CERT_FP,
        CONF_DEVICE_ID,
        CONF_HOST,
        CONF_MODEL,
        CONF_PORT,
        CONF_TOKEN,
    )
    from custom_components.ha_atv_bridge.models import MediaSnapshot, StateSnapshot
    from tests.test_client import VALID_TOKEN, MockBridgeServer, _make_jpeg_bytes

    class FakeMediaPlayerState(enum.StrEnum):
        OFF = "off"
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

    class FakeMediaPlayerEntity:
        _attr_media_image_remotely_accessible = False

        @property
        def entity_picture(self) -> str | None:
            h = self.media_image_hash
            if not h:
                return None
            return f"/api/media_player_proxy/media_player.tcl_smart_tv_pro?token=tok&cache={h}"

    class FakeCoordinatorEntity:
        def __class_getitem__(cls, _item: Any) -> type[FakeCoordinatorEntity]:
            return cls

        def __init__(self, coordinator: Any) -> None:
            self.coordinator = coordinator

    published_pictures: list[str | None] = []
    published_states: list[tuple[Any, str | None, str | None]] = []

    class FakeDataUpdateCoordinator:
        def __class_getitem__(cls, _item: Any) -> type[FakeDataUpdateCoordinator]:
            return cls

        def __init__(self, hass: Any, logger: Any, **kwargs: Any) -> None:
            self.hass = hass
            self.logger = logger
            self.config_entry = kwargs.get("config_entry")
            self.data: Any = None
            self._entity: Any = None

        def async_set_updated_data(self, data: Any) -> None:
            self.data = data
            if self._entity is not None:
                pic = self._entity.entity_picture
                published_states.append((self._entity.state, self._entity.media_title, pic))
                if not published_pictures or published_pictures[-1] != pic:
                    published_pictures.append(pic)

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
        "homeassistant.core": _make_module("homeassistant.core", HomeAssistant=object),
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

    ssl_ctx, cert_fp = tls_cert_and_fp
    server = MockBridgeServer(ssl_ctx, cert_fp, v1_vectors)
    await server.start()

    # Local plain-HTTP server for remote artwork URL fallback testing
    remote_payload: dict[str, bytes] = {}

    async def handle_remote(_req: web.Request) -> web.Response:
        return web.Response(body=remote_payload["bytes"], content_type="image/jpeg")

    remote_app = web.Application()
    remote_app.router.add_get("/thumb.jpg", handle_remote)
    remote_runner = web.AppRunner(remote_app)
    await remote_runner.setup()
    remote_site = web.TCPSite(remote_runner, "127.0.0.1", 0)
    await remote_site.start()
    assert remote_site._server is not None
    remote_port = remote_site._server.sockets[0].getsockname()[1]
    remote_url = f"http://127.0.0.1:{remote_port}/thumb.jpg"

    class FakeHass:
        async def async_add_executor_job(self, fn: Any, *args: Any) -> Any:
            return fn(*args)

    coord_mod = importlib.import_module(target_modules[0])
    mp_mod = importlib.import_module(target_modules[2])
    entry = types.SimpleNamespace(
        entry_id="entry-1",
        data={
            CONF_HOST: server.host,
            CONF_PORT: server.port,
            CONF_TOKEN: VALID_TOKEN,
            CONF_CERT_FP: cert_fp,
            CONF_DEVICE_ID: "dev-race-test",
            CONF_MODEL: "TCL 55C6K",
        },
        options={},
    )
    coord = coord_mod.BridgeCoordinator(FakeHass(), entry)
    entity = mp_mod.BridgeMediaPlayer(coord)
    coord._entity = entity

    try:
        # 1) Playback starts immediately with NO artwork yet.
        jpg1 = _make_jpeg_bytes(40 * 1024, include_internal_eoi=True)
        h1 = compute_artwork_hash(jpg1)
        await coord._handle_state(
            StateSnapshot(
                screen_on=True,
                media=MediaSnapshot(state="playing", title="Video 1"),
            )
        )
        assert entity.state == FakeMediaPlayerState.PLAYING
        assert entity.media_title == "Video 1"
        assert entity.entity_picture is None
        assert await entity.async_get_media_image() == (None, None)

        # 2) Artwork metadata arrives; server streams chunk 1 then blocks on gate.
        gate1 = asyncio.Event()
        sent1 = asyncio.Event()
        server.artwork_bytes = jpg1
        server.artwork_chunk_size = 8192
        server.artwork_first_chunk_sent = sent1
        server.artwork_chunk_gate = gate1

        await coord._handle_state(
            StateSnapshot(
                screen_on=True,
                media=MediaSnapshot(
                    state="playing",
                    title="Video 1",
                    artwork_hash=h1,
                    artwork_size=len(jpg1),
                    artwork_mime="image/jpeg",
                ),
            )
        )
        await asyncio.wait_for(sent1.wait(), timeout=3.0)
        # While artwork is mid-stream, entity_picture MUST stay unset and serve (None, None).
        assert entity.entity_picture is None
        assert await entity.async_get_media_image() == (None, None)

        # Release remaining chunks; artwork validates and publishes atomically ONCE.
        gate1.set()
        assert coord._artwork_task is not None
        await asyncio.wait_for(coord._artwork_task, timeout=3.0)
        assert entity.media_image_hash == h1
        assert entity.entity_picture is not None and entity.entity_picture.endswith(f"cache={h1}")
        assert await entity.async_get_media_image() == (jpg1, "image/jpeg")
        assert published_pictures == [None, entity.entity_picture]

        # 3) Truncated artwork (68 bytes short) is rejected, never cached, never published.
        jpg2_full = _make_jpeg_bytes(24 * 1024)
        jpg2_trunc = jpg2_full[:-68]
        h2 = compute_artwork_hash(jpg2_full)
        server.artwork_bytes = jpg2_trunc
        server.artwork_chunk_size = None
        server.artwork_chunk_gate = None
        server.artwork_first_chunk_sent = None
        await coord._handle_state(
            StateSnapshot(
                screen_on=True,
                media=MediaSnapshot(
                    state="playing",
                    title="Video 2",
                    artwork_hash=h2,
                    artwork_size=len(jpg2_full),
                    artwork_mime="image/jpeg",
                ),
            )
        )
        assert coord._artwork_task is not None
        await asyncio.wait_for(coord._artwork_task, timeout=3.0)
        assert entity.media_image_hash is None
        assert entity.entity_picture is None
        assert await entity.async_get_media_image() == (None, None)

        # 4) Superseding track switch: A is gated, B arrives before A finishes -> only B publishes.
        jpg_a = _make_jpeg_bytes(20 * 1024)
        jpg_b = _make_jpeg_bytes(28 * 1024)
        ha = compute_artwork_hash(jpg_a)
        hb = compute_artwork_hash(jpg_b)
        gate_a = asyncio.Event()
        sent_a = asyncio.Event()
        server.artwork_bytes = jpg_a
        server.artwork_chunk_size = 4096
        server.artwork_first_chunk_sent = sent_a
        server.artwork_chunk_gate = gate_a

        await coord._handle_state(
            StateSnapshot(
                screen_on=True,
                media=MediaSnapshot(
                    state="playing",
                    title="Video A",
                    artwork_hash=ha,
                    artwork_size=len(jpg_a),
                    artwork_mime="image/jpeg",
                ),
            )
        )
        await asyncio.wait_for(sent_a.wait(), timeout=3.0)

        # Switch to B before A finishes.
        server.artwork_bytes = jpg_b
        server.artwork_chunk_size = None
        server.artwork_chunk_gate = None
        server.artwork_first_chunk_sent = None
        await coord._handle_state(
            StateSnapshot(
                screen_on=True,
                media=MediaSnapshot(
                    state="playing",
                    title="Video B",
                    artwork_hash=hb,
                    artwork_size=len(jpg_b),
                    artwork_mime="image/jpeg",
                ),
            )
        )
        gate_a.set()
        assert coord._artwork_task is not None
        await asyncio.wait_for(coord._artwork_task, timeout=3.0)
        assert entity.media_image_hash == hb
        assert await entity.async_get_media_image() == (jpg_b, "image/jpeg")

        # 5) Truncated remote artwork_url falls back to valid local TV artwork.
        jpg_local = _make_jpeg_bytes(18 * 1024)
        h_local = compute_artwork_hash(jpg_local)
        remote_payload["bytes"] = jpg_local[:-68]
        server.artwork_bytes = jpg_local
        await coord._handle_state(
            StateSnapshot(
                screen_on=True,
                media=MediaSnapshot(
                    state="playing",
                    title="Video Remote Fallback",
                    artwork_url=remote_url,
                    artwork_hash=h_local,
                    artwork_size=len(jpg_local),
                    artwork_mime="image/jpeg",
                ),
            )
        )
        assert coord._artwork_task is not None
        await asyncio.wait_for(coord._artwork_task, timeout=3.0)
        assert entity.media_image_url is None
        assert entity.media_image_hash == h_local
        assert await entity.async_get_media_image() == (jpg_local, "image/jpeg")

        # 6) Same final bytes across a new track keep media_image_hash identical.
        await coord._handle_state(
            StateSnapshot(
                screen_on=True,
                media=MediaSnapshot(
                    state="playing",
                    title="Video Same Art",
                    artwork_hash=h_local,
                    artwork_size=len(jpg_local),
                    artwork_mime="image/jpeg",
                ),
            )
        )
        assert coord._artwork_task is not None
        await asyncio.wait_for(coord._artwork_task, timeout=3.0)
        assert entity.media_image_hash == h_local
    finally:
        await coord.async_shutdown()
        await remote_runner.cleanup()
        await server.stop()
        for mod_name in target_modules:
            sys.modules.pop(mod_name, None)
