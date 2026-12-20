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
