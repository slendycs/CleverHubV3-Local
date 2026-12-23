"""Интеграция CleverHub Local для Home Assistant."""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv

from .const import (
    CONF_SERVER_HOST,
    CONF_SERVER_PORT,
    CONF_ZNP_PORT,
    DEFAULT_SERVER_HOST,
    DEFAULT_SERVER_PORT,
    DEFAULT_ZNP_HOST,
    DEFAULT_ZNP_PORT,
    DOMAIN,
    EVENT_BUTTON_PRESSED,
    SERVICE_SET_LED,
)
from .hub_server import HubServer

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.LIGHT,
]

DATA_PENDING_SERVER = "pending_server"

SET_LED_SCHEMA = vol.Schema(
    {
        vol.Optional("led", default="all"): vol.In(
            ["red", "green", "blue", "all"]
        ),
        vol.Optional("on"): cv.boolean,
        vol.Optional("duty"): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=0x2FF)
        ),
        vol.Optional("speed"): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=0xFFFF)
        ),
    }
)


async def _async_set_led(hass: HomeAssistant, call: ServiceCall) -> None:
    store = hass.data.get(DOMAIN, {})
    servers = [v for v in store.values() if isinstance(v, HubServer)]
    if not servers:
        raise HomeAssistantError("CleverHub сервер не запущен")
    data = call.data
    if (
        data.get("on") is None
        and data.get("duty") is None
        and data.get("speed") is None
    ):
        raise HomeAssistantError("Укажите on, duty или speed")
    sent = False
    for server in servers:
        sent = (
            server.set_led(
                data.get("led", "all"),
                on=data.get("on"),
                duty=data.get("duty"),
                speed=data.get("speed"),
            )
            or sent
        )
    if not sent:
        raise HomeAssistantError("Хаб не подключён или не прошёл handshake")


def _server_matches(server: HubServer, data: dict) -> bool:
    # Сервер всегда слушает 0.0.0.0; CONF_SERVER_HOST — адрес, который
    # сообщается хабу (для BLE-команд / инструкций).
    return (
        server.port == data.get(CONF_SERVER_PORT, DEFAULT_SERVER_PORT)
        and server.znp_port == data.get(CONF_ZNP_PORT, DEFAULT_ZNP_PORT)
    )


def create_server(data: dict) -> HubServer:
    return HubServer(
        host=DEFAULT_SERVER_HOST,
        port=data.get(CONF_SERVER_PORT, DEFAULT_SERVER_PORT),
        znp_host=DEFAULT_ZNP_HOST,
        znp_port=data.get(CONF_ZNP_PORT, DEFAULT_ZNP_PORT),
        rawmode_enabled=True,
        rawmode_delay=1.0,
        keepalive_interval=5.0,
    )


async def async_get_pending_server(hass: HomeAssistant, data: dict) -> HubServer:
    """Получить/запустить сервер во время config flow (до создания entry)."""
    store = hass.data.setdefault(DOMAIN, {})
    server: HubServer | None = store.get(DATA_PENDING_SERVER)
    if server is not None and server.state.server_running:
        if _server_matches(server, data):
            return server
        await server.stop()
    server = create_server(data)
    await server.start()
    store[DATA_PENDING_SERVER] = server
    return server


async def async_release_pending_server(hass: HomeAssistant) -> None:
    store = hass.data.get(DOMAIN, {})
    server: HubServer | None = store.pop(DATA_PENDING_SERVER, None)
    if server is not None:
        await server.stop()


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    store = hass.data.setdefault(DOMAIN, {})
    pending: HubServer | None = store.pop(DATA_PENDING_SERVER, None)
    if pending is not None and _server_matches(pending, entry.data):
        server = pending
        _LOGGER.debug("Использую сервер из config flow")
    else:
        if pending is not None:
            await pending.stop()
        server = create_server(entry.data)
        await server.start()

    store[entry.entry_id] = server

    notified = False

    def _on_state(state) -> None:
        nonlocal notified
        if state.rawmode and not notified:
            notified = True
            url = f"socket://{DEFAULT_ZNP_HOST}:{server.znp_port}"
            hass.async_create_task(
                hass.services.async_call(
                    "persistent_notification",
                    "create",
                    {
                        "notification_id": f"cleverhub_zha_{entry.entry_id}",
                        "title": "CleverHub готов для ZHA",
                        "message": (
                            "Хаб подключён и переведён в RawMode.\n\n"
                            "Добавьте интеграцию **Zigbee Home Automation (ZHA)**, "
                            "выберите радио **TI Z-Stack** и укажите порт:\n\n"
                            f"`{url}`\n\n"
                            "После подключения ZHA можно управлять Zigbee-устройствами "
                            "локально, без облака."
                        ),
                    },
                    blocking=False,
                )
            )

    entry.async_on_unload(server.add_listener(_on_state))

    def _on_button(press_type: str, pressed_at: float) -> None:
        hass.bus.async_fire(
            EVENT_BUTTON_PRESSED,
            {
                "entry_id": entry.entry_id,
                "button": press_type,
                "timestamp": pressed_at,
            },
        )

    entry.async_on_unload(server.add_button_listener(_on_button))

    if not hass.services.has_service(DOMAIN, SERVICE_SET_LED):
        async def _handle_set_led(call: ServiceCall) -> None:
            await _async_set_led(hass, call)

        hass.services.async_register(
            DOMAIN, SERVICE_SET_LED, _handle_set_led, schema=SET_LED_SCHEMA
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    store = hass.data.get(DOMAIN, {})
    server: HubServer | None = store.pop(entry.entry_id, None)
    if server is not None:
        await server.stop()
    if unload_ok and not any(
        isinstance(v, HubServer) for v in store.values()
    ):
        # не удаляем hass.data[DOMAIN], если там ещё pending server
        pass
    return unload_ok
