"""RGB-подсветка CleverHub Local."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
)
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
    async_add_entities([CleverHubLedLight(entry, server)])


class CleverHubLedLight(LightEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "leds"
    _attr_icon = "mdi:led-strip-variant"
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_color_mode = ColorMode.RGB

    def __init__(self, entry: ConfigEntry, server: HubServer) -> None:
        self._server = server
        self._attr_unique_id = f"{entry.entry_id}_leds_light"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="CleverHub v3",
            manufacturer="CleverHub / Аквилон",
            model="CleverHub v3.1",
        )

    @property
    def is_on(self) -> bool:
        return bool(self._server.state.leds_enabled)

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        return self._server.state.led_rgb

    @property
    def brightness(self) -> int | None:
        return self._server.state.led_brightness

    async def async_turn_on(self, **kwargs: Any) -> None:
        state = self._server.state
        rgb = kwargs.get(ATTR_RGB_COLOR, state.led_rgb)
        brightness = kwargs.get(ATTR_BRIGHTNESS, state.led_brightness)
        if not self._server.set_led_rgb(rgb, brightness):
            raise HomeAssistantError("Хаб не подключён")

    async def async_turn_off(self, **kwargs: Any) -> None:
        if not self._server.set_leds_enabled(False):
            raise HomeAssistantError("Хаб не подключён")

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            self._server.add_listener(lambda _state: self.async_write_ha_state())
        )
