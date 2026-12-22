"""BLE-провижининг хаба CleverHub V3 через Home Assistant Bluetooth."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from homeassistant.core import HomeAssistant

from .const import BLE_CHAR_UUID, BLE_LOCAL_NAME, BLE_SERVICE_UUID

_LOGGER = logging.getLogger(__name__)


class ProvisionError(Exception):
    """Ошибка BLE-привязки."""


@dataclass
class DiscoveredHub:
    address: str
    name: str
    rssi: int | None = None


def _looks_like_hub(info) -> bool:
    name = (getattr(info, "name", None) or "").strip()
    if name.lower().startswith(BLE_LOCAL_NAME.lower()) or "cleverhub" in name.lower():
        return True
    uuids = [str(u).lower() for u in (getattr(info, "service_uuids", None) or [])]
    return any(u.endswith("abf0") or u == BLE_SERVICE_UUID for u in uuids)


def discover_hubs(hass: HomeAssistant) -> list[DiscoveredHub]:
    """Вернуть обнаруженные через HA Bluetooth хабы CleverHub."""
    try:
        from homeassistant.components import bluetooth
    except ImportError:
        return []

    result: dict[str, DiscoveredHub] = {}
    try:
        infos = bluetooth.async_discovered_service_info(hass, connectable=True)
    except Exception:  # noqa: BLE001
        return []
    for info in infos:
        if not _looks_like_hub(info):
            continue
        address = getattr(info, "address", None)
        if not address:
            continue
        result[address] = DiscoveredHub(
            address=address,
            name=(getattr(info, "name", None) or BLE_LOCAL_NAME),
            rssi=getattr(info, "rssi", None),
        )
    return list(result.values())


async def _write_cmd(client, data: bytes) -> None:
    """Записать команду в характеристику abf1 (с ответом или без)."""
    try:
        await client.write_gatt_char(BLE_CHAR_UUID, data, response=True)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("write response=True не удался (%s), пробую без ответа", exc)
        try:
            await client.write_gatt_char(BLE_CHAR_UUID, data, response=False)
        except Exception as exc2:  # noqa: BLE001
            raise ProvisionError(f"не удалось записать BLE-команду: {exc2}") from exc2


async def async_provision_hub(
    hass: HomeAssistant,
    address: str,
    server_host: str,
    server_port: int,
) -> None:
    """Отправить хабу BLE-команды si<ip> и sp<port>.

    Хаб должен быть в режиме сопряжения (кнопка на корпусе).
    """
    try:
        from homeassistant.components import bluetooth
        from bleak_retry_connector import (
            BleakClientWithServiceCache,
            establish_connection,
        )
    except ImportError as exc:
        raise ProvisionError("Bluetooth/bleak недоступны в этом HA") from exc

    device = bluetooth.async_ble_device_from_address(
        hass, address, connectable=True
    )
    if device is None:
        raise ProvisionError(
            "Хаб не найден в зоне Bluetooth. Включите режим сопряжения "
            "кнопкой на хабе и повторите."
        )

    _LOGGER.info("BLE: подключаюсь к %s (%s)", address, getattr(device, "name", "?"))
    client = None
    try:
        client = await asyncio.wait_for(
            establish_connection(
                BleakClientWithServiceCache,
                device,
                name=getattr(device, "name", None) or BLE_LOCAL_NAME,
                max_attempts=3,
            ),
            timeout=25,
        )
        # Подписка на notify не обязательна, но помогает видеть ответы хаба
        try:
            await client.start_notify(BLE_CHAR_UUID, lambda *_: None)
        except Exception:  # noqa: BLE001
            pass

        host_cmd = f"si{server_host}\x00".encode("ascii")
        port_cmd = f"sp{server_port}\x00".encode("ascii")
        _LOGGER.info("BLE: отправляю si%s и sp%s", server_host, server_port)
        await _write_cmd(client, host_cmd)
        await asyncio.sleep(0.15)
        await _write_cmd(client, port_cmd)
        await asyncio.sleep(0.3)
    except ProvisionError:
        raise
    except asyncio.TimeoutError as exc:
        raise ProvisionError("таймаут BLE-подключения к хабу") from exc
    except Exception as exc:  # noqa: BLE001
        raise ProvisionError(f"ошибка BLE-привязки: {exc}") from exc
    finally:
        if client is not None:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
