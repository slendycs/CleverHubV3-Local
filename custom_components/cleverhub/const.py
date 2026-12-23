"""Константы интеграции CleverHub Local."""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "cleverhub"
NAME = "CleverHub Local"
VERSION = "0.1.6"

DEFAULT_SERVER_HOST = "0.0.0.0"
DEFAULT_SERVER_PORT = 54321
DEFAULT_ZNP_HOST = "127.0.0.1"
DEFAULT_ZNP_PORT = 6638

CONF_SERVER_HOST = "server_host"
CONF_SERVER_PORT = "server_port"
CONF_ZNP_PORT = "znp_port"
CONF_BLE_ADDRESS = "ble_address"
CONF_PROVISION_MODE = "provision_mode"

PROVISION_BLE = "ble"
PROVISION_MANUAL = "manual"

# BLE GATT сервис/характеристика CleverHub V3
BLE_LOCAL_NAME = "CleverHubV3"
BLE_SERVICE_UUID = "0000abf0-0000-1000-8000-00805f9b34fb"
BLE_CHAR_UUID = "0000abf1-0000-1000-8000-00805f9b34fb"

# Интервал опроса/обновления сенсоров (состояние приходит по push,
# интервал нужен только для last_seen/аптайма)
SCAN_INTERVAL = timedelta(seconds=30)

SIGNAL_STATE_UPDATED = f"{DOMAIN}_state_updated"
EVENT_BUTTON_PRESSED = f"{DOMAIN}_button"
SERVICE_SET_LED = "set_led"
