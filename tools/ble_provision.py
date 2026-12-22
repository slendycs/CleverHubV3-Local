#!/usr/bin/env python3
"""Разовая BLE-привязка хаба CleverHub V3 (без Home Assistant).

Отправляет хабу команды si<ip> и sp<port> через GATT-характеристику abf1.
Хаб должен быть в режиме сопряжения (кнопка на корпусе).

Требуется bleak:  pip install bleak
Использование:
    python3 tools/ble_provision.py --host <HA_IP> --port 54321
    python3 tools/ble_provision.py --address AA:BB:CC:DD:EE:FF --host <HA_IP> --port 54321
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from bleak import BleakClient, BleakScanner

SERVICE_UUID = "0000abf0-0000-1000-8000-00805f9b34fb"
CHAR_UUID = "0000abf1-0000-1000-8000-00805f9b34fb"
LOCAL_NAME = "CleverHubV3"


async def find_hub(address: str | None) -> str:
    print("BLE-сканирование 8 с...")
    devices = await BleakScanner.discover(timeout=8.0)
    for d in devices:
        name = d.name or ""
        rssi = getattr(d, "rssi", None)
        if rssi is None:
            adv = getattr(d, "advertisement_data", None)
            rssi = getattr(adv, "rssi", None) if adv else None
        print(f"  {d.address}  {name}  RSSI={rssi}")
    if address:
        return address
    for d in devices:
        if (d.name or "").lower().startswith(LOCAL_NAME.lower()):
            return d.address
    raise SystemExit(
        "Хаб CleverHubV3 не найден. Включите режим сопряжения кнопкой и повторите."
    )


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--address", default=None)
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", type=int, default=54321)
    ap.add_argument("--no-scan", action="store_true")
    args = ap.parse_args()

    address = args.address
    if not address:
        address = await find_hub(None)

    print(f"Подключаюсь к {address}...")
    disconnected = asyncio.Event()

    def _disc(_client):
        disconnected.set()

    async with BleakClient(address, disconnected_callback=_disc, timeout=15.0) as client:
        print("Подключено, services:", [str(s.uuid) for s in client.services])
        try:
            await client.start_notify(CHAR_UUID, lambda _c, data: print("NOTIFY:", data))
        except Exception as exc:  # noqa: BLE001
            print("notify не включён:", exc)

        async def write(data: bytes) -> None:
            print("TX:", data)
            try:
                await client.write_gatt_char(CHAR_UUID, data, response=True)
            except Exception as exc:  # noqa: BLE001
                print("write with response failed:", exc)
                await client.write_gatt_char(CHAR_UUID, data, response=False)

        await write(f"si{args.host}\x00".encode())
        await asyncio.sleep(0.2)
        await write(f"sp{args.port}\x00".encode())
        await asyncio.sleep(0.8)
        print("Готово, отключаюсь")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
