# Обзор исследования CleverHub v3 / Аквилон InHome

> Пользовательская документация интеграции — в [README.md](../README.md).

Проект посвящён локальной интеграции Zigbee-хаба **CleverHub v3.1** (приложение InHome)
в Home Assistant без облака.

## Кратко: что уже известно

- Хаб — это два чипа на одной плате:
  - **ESP32-S3-WROOM-1** — Wi‑Fi/BLE, облачный протокол, OTA;
  - **RF-BM-2652P7** (TI CC2652P7) — Zigbee-координатор, подключён к ESP32 по UART.
- Штатные локальные сервисы у хаба отсутствуют: он сам подключается к
  `services.cleverlife.pro:54321` по plain TCP.
- Протокол хаб↔сервер полностью разобран на уровне кадров, байт-стаффинга,
  handshake/keepalive и команд Zigbee-подсистемы.
- В прошивке найдена команда **RawMode**: хаб останавливает свой Zigbee-стек и
  начинает пробрасывать байты координатора (ZNP) серверу «как есть».
- **Проверено экспериментально**: через MITM-прокси хаб переведён в RawMode,
  в UART координатора отправлен ZNP `SYS_PING`, координатор ответил
  `FE 02 61 01 59 06 3D`, и хаб вернул этот ответ в raw-туннеле.
- Следовательно, **CC2652P7 доступен по ZNP без перепрошивки, паяльника и UART**.
  Рабочий путь к Home Assistant: локальный сервер, эмулирующий облако, + мост
  ZNP↔TCP для ZHA. Это уже реализовано в виде HACS-интеграции и проверено вживую.
- Прошивка хаба 2.0.0.7 получена целиком, проверена по SHA-256; сигнатурного
  блока Secure Boot v2 в образе нет.

## Локальный сервер (dev/CLI)

`cleverhubd.py` — standalone-эмулятор облачного сервера для отладки: handshake,
keepalive, RawMode и мост сырого ZNP координатора в PTY (по умолчанию
`/tmp/ttyCleverHub`). Для эксплуатации с HA используется интеграция ниже.

```bash
python3 cleverhubd.py --listen 0.0.0.0 --port 54321 --pty /tmp/ttyCleverHub
python3 -m unittest discover -s tests -v
```

## HACS-интеграция (Home Assistant)

В репозитории есть custom component `custom_components/cleverhub/` и
`hacs.json`. Интеграция встраивает сервер прямо в HA:

- слушает TCP `0.0.0.0:54321` (хаб подключается сам);
- поднимает ZNP-мост `socket://127.0.0.1:6638` для ZHA (TI Z-Stack);
- config flow умеет привязать хаб по Bluetooth (`si<IP>`/`sp<port>`) или
  показать инструкцию ручной привязки (BLE/DNS);
- создаёт сущности состояния (хаб на связи, RawMode, ZHA, IEEE координатора,
  версия, счётчики ZNP).

Установка: добавить репозиторий в HACS как custom repository, установить
«CleverHub Local», перезапустить HA, добавить интеграцию и привязать хаб.
Для HA в docker нужен `network_mode: host` (или проброшенные порты 54321/6638).

Проверено на OrangePi + HA 2026.11.2 + ZHA: хаб привязан BLE-командами
`si<HA_IP>` / `sp54321` (утилита `tools/ble_provision.py`), подключается
напрямую, ZHA работает через `socket://127.0.0.1:6638` с координатором
TI CC2652 (Z-Stack 2.7.1, IEEE `0x00124B00443A6293`).

## Структура проекта

| Путь | Назначение |
|---|---|
| `custom_components/cleverhub/` | HACS-интеграция: ядро сервера, BLE-привязка, config flow, сущности |
| `hacs.json` | метаданные HACS |
| `cleverhubd.py` | standalone-сервер (отладка/PTY) |
| `tools/` | актуальные утилиты: `mitm_up.sh`/`mitm_down.sh`, `ble_provision.py`, `znp_test.py`, ARP-скрипты |
| `tests/` | unit/loopback-тесты кодека и сервера |
| `artifacts/` | исторические дампы, pcap, сессии, скрипты исследования |

## Документы

- [docs/hardware.md](hardware.md) — плата, чипы, разъёмы, прошивка, безопасность.
- [docs/ble.md](ble.md) — BLE-протокол настройки хаба.
- [docs/protocol-hub-tcp.md](protocol-hub-tcp.md) — TCP-протокол хаб↔сервер,
  кадры, handshake, команды Zigbee, RawMode и схема локального сервера.
- [docs/ota-firmware.md](ota-firmware.md) — OTA-протокол, сборка образа 2.0.0.7,
  проверка подписи/Secure Boot.
- [docs/network-capture.md](network-capture.md) — как перехватывали трафик,
  грабли ARP/NAT/conntrack и правила безопасной очистки.
- [docs/roadmap.md](roadmap.md) — что делать дальше для интеграции в HA.

## Рабочие артефакты

Все артефакты перенесены из `/tmp/opencode` в `artifacts/`:

- `artifacts/firmware/` — полный образ `fw_full_2.0.0.7.bin` (1 543 152 байта),
  частичный образ `fw_partial.bin`, сырые OTA-потоки `proxy_s2c_55282_*.bin` /
  `proxy_c2s_55282_*.bin`, дамп строк `fw_strings.txt`.
- `artifacts/captures/` — pcap-дампы (`ota.pcap`, `hub_join_ts.pcap`,
  `phone_ota.pcap`, `phone_search.pcap`, `hub30.pcap` и др.).
- `artifacts/sessions/` — сырые TCP-потоки отдельных сессий (handshake,
  keepalive, попытки инъекций, финальный рабочий `fix2_*`).
- `artifacts/scripts/` — Python-парсеры и MITM/инъекционные скрипты
  (`hubstream.py`, `wsdump.py`, `capture_hub.py`, `inject_fixed2.py` и др.).
  В скриптах остались исторические пути `/tmp/opencode` — при повторном
  запуске их нужно адаптировать под `artifacts/`.
- `artifacts/apk/` — APK приложения InHome, извлечённые `libInHome_arm64-v8a.so`
  и дампы строк Qt/QML.
- `artifacts/analysis/` — сегменты ESP-образа, `seg2.elf`, дизассемблер
  `seg2.dis`, результаты сканирования.
- `artifacts/logs/` — логи перехвата, logcat, вывод tcpdump; живой лог
  `cleverhubd_live.log`.
- `artifacts/screenshots/` — скриншоты экранов приложения.

## Текущее состояние

- Хаб прошит на 2.0.0.7. Через BLE прописан локальный сервер
  `<HA_IP>:54321` (OrangePi с Home Assistant 2026.11.2 в docker,
  `network_mode: host`).
- Интеграция `cleverhub` установлена в HA на OrangePi, поднимает сервер
  `:54321` и ZNP-мост `127.0.0.1:6638`.
- ZHA подключена к `socket://127.0.0.1:6638`, определила координатор
  **TI CC2652** (`0x00124B00443A6293`, Z-Stack 2.7.1 rev 20260102) и
  сформировала новую Zigbee-сеть; `zigbee.db` создан.
- Облако InHome при этом хаб не видит. Откат на облако — BLE-команды
  `su services.cleverlife.pro` и `sp54321` (исходный сервер
  `services.cleverlife.pro:54321`, `135.106.169.138`).
- Все временные правила MITM/ARP/sysctl после экспериментов сняты; в постоянной
  конфигурации их нет.
