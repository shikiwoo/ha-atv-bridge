"""Config flow and options flow for Android TV HA Bridge."""

from __future__ import annotations

import logging
import re
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.instance_id import async_get as async_get_instance_id
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

try:
    from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
except ImportError:  # pragma: no cover - HA < 2025.2 fallback
    from homeassistant.components.zeroconf import ZeroconfServiceInfo

from .client import (
    BridgeCertMismatchError,
    BridgeConnectionError,
    BridgeError,
    BridgePairError,
    BridgeProtocolError,
    BridgeRateLimitError,
    BridgeTlsHandshakeError,
    async_fetch_info,
    async_pair,
    normalize_cert_fp,
)
from .const import (
    CONF_ADB_ENTITY_ID,
    CONF_APP_VERSION,
    CONF_AUTO_RECOVERY_ENABLED,
    CONF_CERT_FP,
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_MODEL,
    CONF_PORT,
    CONF_RECOVERY_GRACE_SECONDS,
    CONF_STANDBY_STATE,
    CONF_TOKEN,
    CONF_TREAT_BUFFERING_AS_PLAYING,
    CONF_USE_AUDIO_FALLBACK,
    DEFAULT_AUTO_RECOVERY_ENABLED,
    DEFAULT_PORT,
    DEFAULT_RECOVERY_GRACE_SECONDS,
    DEFAULT_STANDBY_STATE,
    DEFAULT_TREAT_BUFFERING_AS_PLAYING,
    DEFAULT_USE_AUDIO_FALLBACK,
    DOMAIN,
    PROTO_VERSION,
)

_LOGGER = logging.getLogger(__name__)
_PIN_RE = re.compile(r"^\d{6}$")


class HaAtvBridgeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle config flow for Android TV HA Bridge."""

    VERSION = 1

    def __init__(self) -> None:
        self._pending: dict[str, Any] = {}
        self._reauth_entry: ConfigEntry | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> HaAtvBridgeOptionsFlow:
        """Return the options flow handler."""
        return HaAtvBridgeOptionsFlow()

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle discovery via mDNS (_ha-atv-bridge._tcp.local.)."""
        host = discovery_info.host
        port = discovery_info.port or DEFAULT_PORT
        props = discovery_info.properties or {}

        proto_raw = props.get("proto")
        if proto_raw is not None:
            try:
                if int(proto_raw) != PROTO_VERSION:
                    return self.async_abort(reason="unsupported_protocol")
            except ValueError:
                return self.async_abort(reason="unsupported_protocol")

        device_id = props.get("id")
        txt_fp = props.get("fp")
        if device_id:
            await self.async_set_unique_id(device_id)
            self._abort_if_unique_id_configured(
                updates={CONF_HOST: host, CONF_PORT: port}
            )

        try:
            info = await async_fetch_info(host, port)
        except BridgeCertMismatchError:
            return self.async_abort(reason="cert_mismatch")
        except BridgeProtocolError:
            return self.async_abort(reason="unsupported_protocol")
        except BridgeTlsHandshakeError as err:
            _LOGGER.warning(
                "Zeroconf discovery aborted for %s:%s: TLS handshake failed: %s",
                host,
                port,
                err,
            )
            return self.async_abort(reason="tls_handshake_failed")
        except BridgeConnectionError as err:
            _LOGGER.debug(
                "Zeroconf discovery aborted for %s:%s: TCP connect failed: %s",
                host,
                port,
                err,
            )
            return self.async_abort(reason="cannot_connect")

        if txt_fp:
            try:
                if normalize_cert_fp(txt_fp) != info.cert_fp:
                    return self.async_abort(reason="cert_mismatch")
            except ValueError:
                return self.async_abort(reason="cert_mismatch")

        await self.async_set_unique_id(info.device_id)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host, CONF_PORT: port})

        self._pending = {
            CONF_HOST: host,
            CONF_PORT: port,
            CONF_DEVICE_ID: info.device_id,
            CONF_MODEL: info.model or props.get("model") or host,
            CONF_APP_VERSION: info.app_version or props.get("app_ver", ""),
            CONF_CERT_FP: info.cert_fp,
        }
        self.context["title_placeholders"] = {
            "name": self._pending[CONF_MODEL] or host
        }
        return await self.async_step_pair()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle manual IP + port setup."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = str(user_input[CONF_HOST]).strip()
            port = int(user_input.get(CONF_PORT, DEFAULT_PORT))
            try:
                info = await async_fetch_info(host, port)
            except BridgeCertMismatchError:
                errors["base"] = "cert_mismatch"
            except BridgeProtocolError:
                errors["base"] = "unsupported_protocol"
            except BridgeTlsHandshakeError as err:
                _LOGGER.warning(
                    "TLS handshake failed connecting to %s:%s: %s", host, port, err
                )
                errors["base"] = "tls_handshake_failed"
            except BridgeConnectionError as err:
                _LOGGER.debug(
                    "TCP connection failed connecting to %s:%s: %s", host, port, err
                )
                errors["base"] = "cannot_connect"
            except BridgeError:
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(info.device_id)
                self._abort_if_unique_id_configured(
                    updates={CONF_HOST: host, CONF_PORT: port}
                )
                self._pending = {
                    CONF_HOST: host,
                    CONF_PORT: port,
                    CONF_DEVICE_ID: info.device_id,
                    CONF_MODEL: info.model or host,
                    CONF_APP_VERSION: info.app_version,
                    CONF_CERT_FP: info.cert_fp,
                }
                return await self.async_step_pair()

        schema = vol.Schema(
            {
                vol.Required(CONF_HOST): str,
                vol.Optional(CONF_PORT, default=DEFAULT_PORT): int,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_pair(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Exchange the 6-digit PIN shown on the TV for a bearer token."""
        errors: dict[str, str] = {}
        if user_input is not None:
            pin = str(user_input.get("pin", "")).strip()
            if not _PIN_RE.match(pin):
                errors["pin"] = "invalid_pin"
            else:
                ha_instance_id = await async_get_instance_id(self.hass)
                client_name = self.hass.config.location_name or "Home Assistant"
                try:
                    pair_resp = await async_pair(
                        host=self._pending[CONF_HOST],
                        port=self._pending[CONF_PORT],
                        pin=pin,
                        ha_instance_id=ha_instance_id,
                        client_name=client_name,
                        expected_fp=self._pending[CONF_CERT_FP],
                    )
                except BridgeRateLimitError:
                    errors["base"] = "rate_limited"
                except BridgePairError:
                    errors["base"] = "invalid_pin"
                except BridgeCertMismatchError:
                    errors["base"] = "cert_mismatch"
                except BridgeTlsHandshakeError as err:
                    _LOGGER.warning(
                        "TLS handshake failed pairing with %s:%s: %s",
                        self._pending[CONF_HOST],
                        self._pending[CONF_PORT],
                        err,
                    )
                    errors["base"] = "tls_handshake_failed"
                except BridgeConnectionError as err:
                    _LOGGER.debug(
                        "TCP connection failed pairing with %s:%s: %s",
                        self._pending[CONF_HOST],
                        self._pending[CONF_PORT],
                        err,
                    )
                    errors["base"] = "cannot_connect"
                except BridgeError:
                    errors["base"] = "unknown"
                else:
                    entry_data = {
                        CONF_HOST: self._pending[CONF_HOST],
                        CONF_PORT: self._pending[CONF_PORT],
                        CONF_DEVICE_ID: pair_resp.device_id,
                        CONF_MODEL: pair_resp.model or self._pending[CONF_MODEL],
                        CONF_APP_VERSION: pair_resp.app_version
                        or self._pending[CONF_APP_VERSION],
                        CONF_CERT_FP: pair_resp.cert_fp,
                        CONF_TOKEN: pair_resp.token,
                    }
                    if self._reauth_entry is not None:
                        self.hass.config_entries.async_update_entry(
                            self._reauth_entry, data=entry_data
                        )
                        await self.hass.config_entries.async_reload(
                            self._reauth_entry.entry_id
                        )
                        return self.async_abort(reason="reauth_successful")

                    title = entry_data[CONF_MODEL] or f"Android TV ({entry_data[CONF_HOST]})"
                    return self.async_create_entry(title=title, data=entry_data)

        schema = vol.Schema({vol.Required("pin"): str})
        return self.async_show_form(
            step_id="pair",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "model": str(self._pending.get(CONF_MODEL, "")),
                "host": str(self._pending.get(CONF_HOST, "")),
            },
        )

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Start re-authentication after token revocation or cert change."""
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        self._pending = {
            CONF_HOST: entry_data[CONF_HOST],
            CONF_PORT: int(entry_data.get(CONF_PORT, DEFAULT_PORT)),
            CONF_DEVICE_ID: entry_data.get(CONF_DEVICE_ID, ""),
            CONF_MODEL: entry_data.get(CONF_MODEL, ""),
            CONF_APP_VERSION: entry_data.get(CONF_APP_VERSION, ""),
            CONF_CERT_FP: entry_data.get(CONF_CERT_FP, ""),
        }
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Re-fetch server info (TOFU refresh) and re-pair with a new 6-digit PIN."""
        errors: dict[str, str] = {}
        if user_input is not None:
            pin = str(user_input.get("pin", "")).strip()
            if not _PIN_RE.match(pin):
                errors["pin"] = "invalid_pin"
            else:
                host = self._pending[CONF_HOST]
                port = self._pending[CONF_PORT]
                try:
                    info = await async_fetch_info(host, port)
                    ha_instance_id = await async_get_instance_id(self.hass)
                    client_name = self.hass.config.location_name or "Home Assistant"
                    pair_resp = await async_pair(
                        host=host,
                        port=port,
                        pin=pin,
                        ha_instance_id=ha_instance_id,
                        client_name=client_name,
                        expected_fp=info.cert_fp,
                    )
                except BridgeRateLimitError:
                    errors["base"] = "rate_limited"
                except BridgePairError:
                    errors["base"] = "invalid_pin"
                except BridgeCertMismatchError:
                    errors["base"] = "cert_mismatch"
                except BridgeProtocolError:
                    errors["base"] = "unsupported_protocol"
                except BridgeTlsHandshakeError as err:
                    _LOGGER.warning(
                        "TLS handshake failed re-authenticating with %s:%s: %s",
                        host,
                        port,
                        err,
                    )
                    errors["base"] = "tls_handshake_failed"
                except BridgeConnectionError as err:
                    _LOGGER.debug(
                        "TCP connection failed re-authenticating with %s:%s: %s",
                        host,
                        port,
                        err,
                    )
                    errors["base"] = "cannot_connect"
                except BridgeError:
                    errors["base"] = "unknown"
                else:
                    if self._reauth_entry is not None:
                        updated = {
                            **self._reauth_entry.data,
                            CONF_HOST: host,
                            CONF_PORT: port,
                            CONF_DEVICE_ID: pair_resp.device_id,
                            CONF_MODEL: pair_resp.model or info.model,
                            CONF_APP_VERSION: pair_resp.app_version or info.app_version,
                            CONF_CERT_FP: pair_resp.cert_fp,
                            CONF_TOKEN: pair_resp.token,
                        }
                        self.hass.config_entries.async_update_entry(
                            self._reauth_entry, data=updated
                        )
                        await self.hass.config_entries.async_reload(
                            self._reauth_entry.entry_id
                        )
                    return self.async_abort(reason="reauth_successful")

        schema = vol.Schema({vol.Required("pin"): str})
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "model": str(self._pending.get(CONF_MODEL, "")),
                "host": str(self._pending.get(CONF_HOST, "")),
            },
        )


class HaAtvBridgeOptionsFlow(OptionsFlow):
    """Handle options flow for Android TV HA Bridge."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage integration options."""
        if user_input is not None:
            data = dict(user_input)
            if not data.get(CONF_ADB_ENTITY_ID):
                data[CONF_ADB_ENTITY_ID] = None
            data[CONF_RECOVERY_GRACE_SECONDS] = int(
                data.get(CONF_RECOVERY_GRACE_SECONDS, DEFAULT_RECOVERY_GRACE_SECONDS)
            )
            return self.async_create_entry(title="", data=data)

        options = self.config_entry.options
        current_adb = options.get(CONF_ADB_ENTITY_ID)

        schema_dict: dict[Any, Any] = {}
        if current_adb:
            schema_dict[vol.Optional(CONF_ADB_ENTITY_ID, default=current_adb)] = (
                EntitySelector(EntitySelectorConfig(domain="media_player"))
            )
        else:
            schema_dict[vol.Optional(CONF_ADB_ENTITY_ID)] = EntitySelector(
                EntitySelectorConfig(domain="media_player")
            )

        schema_dict[
            vol.Optional(
                CONF_AUTO_RECOVERY_ENABLED,
                default=options.get(
                    CONF_AUTO_RECOVERY_ENABLED, DEFAULT_AUTO_RECOVERY_ENABLED
                ),
            )
        ] = bool
        schema_dict[
            vol.Optional(
                CONF_RECOVERY_GRACE_SECONDS,
                default=options.get(
                    CONF_RECOVERY_GRACE_SECONDS, DEFAULT_RECOVERY_GRACE_SECONDS
                ),
            )
        ] = NumberSelector(
            NumberSelectorConfig(
                min=5,
                max=300,
                step=1,
                mode=NumberSelectorMode.BOX,
            )
        )
        schema_dict[
            vol.Optional(
                CONF_USE_AUDIO_FALLBACK,
                default=options.get(
                    CONF_USE_AUDIO_FALLBACK, DEFAULT_USE_AUDIO_FALLBACK
                ),
            )
        ] = bool
        schema_dict[
            vol.Optional(
                CONF_TREAT_BUFFERING_AS_PLAYING,
                default=options.get(
                    CONF_TREAT_BUFFERING_AS_PLAYING, DEFAULT_TREAT_BUFFERING_AS_PLAYING
                ),
            )
        ] = bool
        current_standby = options.get(CONF_STANDBY_STATE, DEFAULT_STANDBY_STATE)
        if current_standby not in ("off", "idle"):
            current_standby = DEFAULT_STANDBY_STATE
        schema_dict[
            vol.Optional(
                CONF_STANDBY_STATE,
                default=current_standby,
            )
        ] = SelectSelector(
            SelectSelectorConfig(
                options=["off", "idle"],
                mode=SelectSelectorMode.DROPDOWN,
            )
        )

        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema_dict))
