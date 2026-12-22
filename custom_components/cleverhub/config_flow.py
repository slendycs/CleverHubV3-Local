"""Config flow интеграции CleverHub Local."""

from __future__ import annotations

import logging
import socket
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector

from .ble import DiscoveredHub, ProvisionError, async_provision_hub, discover_hubs
from .const import (
    BLE_LOCAL_NAME,
    CONF_BLE_ADDRESS,
    CONF_PROVISION_MODE,
    CONF_SERVER_HOST,
    CONF_SERVER_PORT,
    CONF_ZNP_PORT,
    DEFAULT_SERVER_HOST,
    DEFAULT_SERVER_PORT,
    DEFAULT_ZNP_HOST,
    DEFAULT_ZNP_PORT,
    DOMAIN,
    NAME,
    PROVISION_BLE,
    PROVISION_MANUAL,
)
from .hub_server import HubServer

_LOGGER = logging.getLogger(__name__)


def _detect_local_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        try:
            sock.connect(("<ROUTER_IP>", 80))
        except OSError:
            sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "<ROUTER_IP>00"
    finally:
        sock.close()


async def _get_server(hass: HomeAssistant, data: dict[str, Any]) -> HubServer:
    from . import async_get_pending_server

    return await async_get_pending_server(hass, data)


class CleverHubConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Мастер добавления хаба CleverHub."""

    VERSION = 1

    def __init__(self) -> None:
        self._server_host: str = _detect_local_ip()
        self._server_port: int = DEFAULT_SERVER_PORT
        self._znp_port: int = DEFAULT_ZNP_PORT
        self._ble_address: str | None = None
        self._discovered: list[DiscoveredHub] = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return CleverHubOptionsFlow()

    # --- шаг 1: параметры сервера и способ привязки ---

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._server_host = user_input[CONF_SERVER_HOST].strip()
            self._server_port = int(user_input[CONF_SERVER_PORT])
            self._znp_port = int(user_input[CONF_ZNP_PORT])
            mode = user_input[CONF_PROVISION_MODE]
            if not self._server_host:
                errors["base"] = "invalid_host"
            elif mode == PROVISION_BLE:
                return await self.async_step_ble_select()
            else:
                return await self.async_step_manual()

        data_schema = vol.Schema(
            {
                vol.Required(CONF_SERVER_HOST, default=self._server_host): str,
                vol.Required(CONF_SERVER_PORT, default=self._server_port): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=65535)
                ),
                vol.Required(CONF_ZNP_PORT, default=self._znp_port): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=65535)
                ),
                vol.Required(
                    CONF_PROVISION_MODE, default=PROVISION_BLE
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(
                                value=PROVISION_BLE,
                                label="Bluetooth (автоматически)",
                            ),
                            selector.SelectOptionDict(
                                value=PROVISION_MANUAL,
                                label="Вручную (DNS/уже настроен)",
                            ),
                        ],
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=data_schema,
            errors=errors,
            description_placeholders={
                "local_ip": _detect_local_ip(),
                "hostname": socket.gethostname(),
            },
        )

    # --- BLE: выбор/поиск устройства ---

    async def async_step_ble_select(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        self._discovered = discover_hubs(self.hass)
        if not self._discovered:
            return await self.async_step_ble_manual()

        options = {
            d.address: f"{d.name} ({d.address}, RSSI {d.rssi})"
            for d in self._discovered
        }
        options["manual"] = "Ввести MAC-адрес вручную"

        if user_input is not None:
            choice = user_input["address"]
            if choice == "manual":
                return await self.async_step_ble_manual()
            self._ble_address = choice
            return await self.async_step_ble_provision()

        return self.async_show_form(
            step_id="ble_select",
            data_schema=vol.Schema({vol.Required("address"): vol.In(options)}),
            description_placeholders={"name": BLE_LOCAL_NAME},
        )

    async def async_step_ble_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            address = user_input[CONF_BLE_ADDRESS].strip().upper()
            if len(address) != 17 or address.count(":") != 5:
                errors[CONF_BLE_ADDRESS] = "invalid_address"
            else:
                self._ble_address = address
                return await self.async_step_ble_provision()

        return self.async_show_form(
            step_id="ble_manual",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_BLE_ADDRESS, default=self._ble_address or ""
                    ): str
                }
            ),
            errors=errors,
            description_placeholders={"name": BLE_LOCAL_NAME},
        )

    # --- BLE: привязка и ожидание хаба ---

    async def async_step_ble_provision(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        data = {
            CONF_SERVER_HOST: self._server_host,
            CONF_SERVER_PORT: self._server_port,
            CONF_ZNP_PORT: self._znp_port,
        }

        if user_input is not None:
            # 1. Сервер должен слушать порт ДО того, как хаб получит новый адрес
            try:
                server = await _get_server(self.hass, data)
            except OSError:
                errors["base"] = "cannot_listen"
            else:
                # 2. Отправляем BLE-команды
                try:
                    await async_provision_hub(
                        self.hass,
                        self._ble_address or "",
                        self._server_host,
                        self._server_port,
                    )
                except ProvisionError as exc:
                    _LOGGER.warning("BLE-привязка не удалась: %s", exc)
                    errors["base"] = "provision_failed"
                else:
                    # 3. Ждём подключение хаба
                    if await server.wait_for_hub(timeout=25.0):
                        return await self._async_create_entry(data)
                    errors["base"] = "hub_not_connected"

        return self.async_show_form(
            step_id="ble_provision",
            errors=errors,
            description_placeholders={
                "address": self._ble_address or "?",
                "host": self._server_host,
                "port": str(self._server_port),
                "name": BLE_LOCAL_NAME,
            },
        )

    # --- ручной режим ---

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        data = {
            CONF_SERVER_HOST: self._server_host,
            CONF_SERVER_PORT: self._server_port,
            CONF_ZNP_PORT: self._znp_port,
        }
        if user_input is not None:
            try:
                await _get_server(self.hass, data)
            except OSError:
                errors["base"] = "cannot_listen"
            else:
                return await self._async_create_entry(data)

        return self.async_show_form(
            step_id="manual",
            errors=errors,
            description_placeholders={
                "host": self._server_host,
                "port": str(self._server_port),
                "znp_url": f"socket://{DEFAULT_ZNP_HOST}:{self._znp_port}",
            },
        )

    # --- автодискавери через Bluetooth ---

    async def async_step_bluetooth(
        self, discovery_info: Any
    ) -> FlowResult:
        address = getattr(discovery_info, "address", None)
        if not address:
            return self.async_abort(reason="no_address")
        await self.async_set_unique_id(f"ble:{address}")
        self._abort_if_unique_id_configured()
        self._ble_address = address
        self._server_host = _detect_local_ip()
        self._server_port = DEFAULT_SERVER_PORT
        self._znp_port = DEFAULT_ZNP_PORT
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            return await self.async_step_ble_provision()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={
                "name": BLE_LOCAL_NAME,
                "address": self._ble_address or "?",
                "host": self._server_host,
                "port": str(self._server_port),
            },
        )

    async def _async_create_entry(self, data: dict[str, Any]) -> FlowResult:
        await self.async_set_unique_id(
            f"ble:{self._ble_address}"
            if self._ble_address
            else f"server:{self._server_host}:{self._server_port}"
        )
        self._abort_if_unique_id_configured()
        entry_data = dict(data)
        if self._ble_address:
            entry_data[CONF_BLE_ADDRESS] = self._ble_address
        return self.async_create_entry(title=NAME, data=entry_data)

    async def async_step_import(self, import_data: dict[str, Any]) -> FlowResult:
        data = {
            CONF_SERVER_HOST: import_data.get(CONF_SERVER_HOST, DEFAULT_SERVER_HOST),
            CONF_SERVER_PORT: import_data.get(CONF_SERVER_PORT, DEFAULT_SERVER_PORT),
            CONF_ZNP_PORT: import_data.get(CONF_ZNP_PORT, DEFAULT_ZNP_PORT),
        }
        try:
            await _get_server(self.hass, data)
        except OSError:
            return self.async_abort(reason="cannot_listen")
        return await self._async_create_entry(data)


class CleverHubOptionsFlow(config_entries.OptionsFlow):
    """Опции интеграции (пока только информационные)."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data={})
        return self.async_show_form(step_id="init", data_schema=vol.Schema({}))
