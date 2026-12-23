"""Switch управления LED-подсветкой CleverHub Local."""

from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .hub_server import HubServer


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    server: HubServer = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([CleverHubLedSwitch(entry, server)])


class CleverHubLedSwitch(SwitchEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "leds"
    _attr_icon = "mdi:led-strip-variant"

    def __init__(self, entry: ConfigEntry, server: HubServer) -> None:
        self._server = server
        self._attr_unique_id = f"{entry.entry_id}_leds"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="CleverHub v3",
            manufacturer="CleverHub / Аквилон",
            model="CleverHub v3.1",
        )

    @property
    def is_on(self) -> bool:
        return bool(self._server.state.leds_enabled)

    async def async_turn_on(self, **kwargs) -> None:
        if not self._server.set_leds_enabled(True):
            raise HomeAssistantError("Хаб не подключён")

    async def async_turn_off(self, **kwargs) -> None:
        if not self._server.set_leds_enabled(False):
            raise HomeAssistantError("Хаб не подключён")

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            self._server.add_listener(lambda _state: self.async_write_ha_state())
        )
