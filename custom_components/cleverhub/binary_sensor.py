"""Binary sensors интеграции CleverHub Local."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .hub_server import HubServer, HubState


@dataclass(frozen=True, kw_only=True)
class CleverHubBinarySensorDescription(BinarySensorEntityDescription):
    value_fn: Callable[[HubState], bool]


SENSORS: tuple[CleverHubBinarySensorDescription, ...] = (
    CleverHubBinarySensorDescription(
        key="hub_connected",
        translation_key="hub_connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        value_fn=lambda s: s.hub_connected,
    ),
    CleverHubBinarySensorDescription(
        key="raw_mode",
        translation_key="raw_mode",
        icon="mdi:zigbee",
        value_fn=lambda s: s.rawmode,
    ),
    CleverHubBinarySensorDescription(
        key="znp_client_connected",
        translation_key="znp_client_connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        value_fn=lambda s: s.znp_client_connected,
    ),
    CleverHubBinarySensorDescription(
        key="server_running",
        translation_key="server_running",
        device_class=BinarySensorDeviceClass.RUNNING,
        value_fn=lambda s: s.server_running,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    server: HubServer = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        CleverHubBinarySensor(entry, server, desc) for desc in SENSORS
    )


class CleverHubBinarySensor(BinarySensorEntity):
    _attr_has_entity_name = True
    entity_description: CleverHubBinarySensorDescription

    def __init__(
        self,
        entry: ConfigEntry,
        server: HubServer,
        description: CleverHubBinarySensorDescription,
    ) -> None:
        self.entity_description = description
        self._server = server
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="CleverHub v3",
            manufacturer="CleverHub / Аквилон",
            model="CleverHub v3.1",
        )

    @property
    def is_on(self) -> bool:
        return bool(self.entity_description.value_fn(self._server.state))

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            self._server.add_listener(lambda _state: self.async_write_ha_state())
        )
