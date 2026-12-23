"""Sensors интеграции CleverHub Local."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .hub_server import HubServer, HubState


@dataclass(frozen=True, kw_only=True)
class CleverHubSensorDescription(SensorEntityDescription):
    value_fn: Callable[[HubState], Any]


SENSORS: tuple[CleverHubSensorDescription, ...] = (
    CleverHubSensorDescription(
        key="coordinator_ieee",
        translation_key="coordinator_ieee",
        icon="mdi:identifier",
        value_fn=lambda s: s.coordinator_ieee,
    ),
    CleverHubSensorDescription(
        key="hub_version",
        translation_key="hub_version",
        icon="mdi:information-outline",
        value_fn=lambda s: s.hub_version,
    ),
    CleverHubSensorDescription(
        key="hub_peer",
        translation_key="hub_peer",
        icon="mdi:ip-network",
        value_fn=lambda s: s.hub_peer,
    ),
    CleverHubSensorDescription(
        key="znp_rx_bytes",
        translation_key="znp_rx_bytes",
        icon="mdi:download-network",
        state_class="measurement",
        value_fn=lambda s: s.znp_rx_bytes,
    ),
    CleverHubSensorDescription(
        key="znp_tx_bytes",
        translation_key="znp_tx_bytes",
        icon="mdi:upload-network",
        state_class="measurement",
        value_fn=lambda s: s.znp_tx_bytes,
    ),
    CleverHubSensorDescription(
        key="sessions",
        translation_key="sessions",
        icon="mdi:counter",
        state_class="total_increasing",
        value_fn=lambda s: s.sessions,
    ),
    CleverHubSensorDescription(
        key="last_seen",
        translation_key="last_seen",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda s: (
            datetime.fromtimestamp(s.last_seen, tz=timezone.utc)
            if s.last_seen
            else None
        ),
    ),
    CleverHubSensorDescription(
        key="last_button",
        translation_key="last_button",
        device_class=SensorDeviceClass.ENUM,
        options=["single", "long"],
        icon="mdi:gesture-tap-button",
        value_fn=lambda s: s.last_button_event,
    ),
    CleverHubSensorDescription(
        key="button_single_count",
        translation_key="button_single_count",
        icon="mdi:counter",
        state_class="total_increasing",
        value_fn=lambda s: s.button_single_count,
    ),
    CleverHubSensorDescription(
        key="button_long_count",
        translation_key="button_long_count",
        icon="mdi:counter",
        state_class="total_increasing",
        value_fn=lambda s: s.button_long_count,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    server: HubServer = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(CleverHubSensor(entry, server, desc) for desc in SENSORS)


class CleverHubSensor(SensorEntity):
    _attr_has_entity_name = True
    entity_description: CleverHubSensorDescription

    def __init__(
        self,
        entry: ConfigEntry,
        server: HubServer,
        description: CleverHubSensorDescription,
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
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self._server.state)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            self._server.add_listener(lambda _state: self.async_write_ha_state())
        )
