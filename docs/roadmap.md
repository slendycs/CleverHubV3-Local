# План работ: локальная интеграция в Home Assistant

## Что уже доказано

- Хаб можно перевести в RawMode локальной командой по TCP (через MITM-прокси
  или локальный сервер).
- В RawMode координатор CC2652P7 отвечает по ZNP (`SYS_PING` проверен),
  а хаб пробрасывает байты в обе стороны.
- Значит, цель «отдать координатор в HA» достижима **без перепрошивки и UART**.

## Этап 1. Локальный сервер-эмулятор облака — СДЕЛАНО

Файл: `cleverhubd.py` (корень проекта), тесты: `tests/test_cleverhubd.py`.

Реализовано:

1. TCP-сервер (`--listen`, `--port`, по умолчанию `0.0.0.0:54321`).
2. Кодек кадров: стаффинг `F3 01/02/03`, потоковый декодер с ресинхронизацией,
   проверка `totalLen`/`dataLen = totalLen-12`.
3. Handshake (исправлено после живого теста): сервер сразу после connect шлёт
   type `0x01` со случайным токеном; хаб отвечает type `0x02` с эхом токена в
   `U[18:34]` (`payload[8:24]`); затем сервер один раз шлёт type `0x02`
   data `01` (запрос coordinatorInfo/версии) и subsystem `0x07`
   body `00 01 00 00`.
4. Keepalive: ответ на type `0x05` и свой каждые ~5 с (`--keepalive`).
5. RawMode: `cmd=0x17` value=1 после handshake (`--rawmode-delay`),
   приём/отправка `cmd=0x00` с сырыми ZNP-байтами, `--no-rawmode` для отладки.
6. PTY-мост: `--pty /tmp/ttyCleverHub` (symlink на slave), raw-режим;
   опционально TCP-мост сырого ZNP `--znp-tcp-port`.

Запуск:

```bash
python3 cleverhubd.py --listen 0.0.0.0 --port 54321 --pty /tmp/ttyCleverHub
python3 -m unittest discover -s tests -v   # 10 тестов, все проходят
```

Проверено на эталонных потоках `artifacts/sessions/fix2_*` (байт-в-байт
совпадение кадров RawMode/sendDataToUart/handshake-reply) и loopback-тестом
«фейковый хаб ↔ сервер ↔ PTY».

## Этап 2. Мост ZNP ↔ PTY/TCP — СДЕЛАНО и ПРОВЕРЕНО ВЖИВУЮ

- PTY создаётся при старте, symlink `--pty`; при входе хаба в RawMode
  master PTY подключается к сессии (при обрыве — отключается).
- Поток «хаб→PTY»: `cmd=0x00` → raw ZNP → PTY (и TCP-клиентам, если есть).
- Поток «PTY→хаб»: байты PTY → `cmd=0x00` → хабу.
- **Живая проверка 23.12.2026** (MITM через `tools/mitm_up.sh`, лог
  `artifacts/logs/cleverhubd_live.log`):
  - хаб подключился, handshake прошёл, RawMode включён;
  - `tools/znp_test.py /tmp/ttyCleverHub --version`:
    - `SYS_PING` (`fe 00 41 01 40`) → `FE 02 61 01 59 06 3D` — OK;
    - `SYS_VERSION` (`fe 00 21 02 23`) → `FE 0A 61 02 02 01 02 07 01 06 25 35 01 00 79`
      (transport 2, product 1, Z-Stack 2.7.1, commit 0x01352506) — OK.
- Найдено при живом тесте (исправлено в `cleverhubd.py`):
  1. **Handshake инициирует сервер**: сразу после TCP-connect шлёт type `0x01`
     со случайным токеном; хаб отвечает type `0x02` с эхом. Если сервер
     молчит, хаб ждёт ~30 с и закрывает соединение.
  2. **type `0x02`, data `01` — это запрос** сервера «пришли
     coordinatorInfo/версию», а не ack. Слать его надо один раз после
     handshake. Если отвечать им на каждый входящий кадр, хаб зацикливает
     отправку `cmd=0x0e`/`0x18` и не входит в RawMode.
- Вспомогательные инструменты: `tools/mitm_up.sh`, `tools/mitm_down.sh`,
  `tools/arp_poison_hub.py`, `tools/arp_restore.py`, `tools/znp_test.py`,
  `tools/ble_provision.py` (root-операции — через привилегированный
  docker-контейнер, т.к. sudo требует интерактивного пароля).
- Следующий этап (ZHA) выполнен — см. этап 3.

## Этап 3. HACS-интеграция и ZHA — СДЕЛАНО (23.12.2026)

- Создан custom component `custom_components/cleverhub/` (HACS-совместимый,
  `custom_components/cleverhub/manifest.json`, `hacs.json`):
  - встроенный TCP-сервер хаба `0.0.0.0:54321`;
  - ZNP-мост `127.0.0.1:6638` для ZHA;
  - config flow: BLE-привязка (`si`/`sp`) или ручной режим + автодискавери
    `CleverHubV3` через Bluetooth;
  - сущности: хаб на связи, RawMode, ZHA подключена, сервер запущен,
    IEEE координатора, версия хаба, адрес хаба, счётчики ZNP, сессии, last_seen.
- Развёрнуто на OrangePi (`<HA_IP>`) в HA 2026.11.2 (docker,
  `network_mode: host`, Bluetooth через `/run/dbus`):
  `/mnt/hdd/services/home-assistant/custom_components/cleverhub/`.
- **BLE-привязка проверена вживую**: через `tools/ble_provision.py` (запуск в
  контейнере HA, bleak/BlueZ) хабу отправлены `si<HA_IP>` и `sp54321`;
  хаб сохранил адрес и сам подключился к OrangePi напрямую (без MITM).
- **ZHA подключена вживую**: `socket://127.0.0.1:6638`, радио TI Z-Stack,
  ZHA определила координатор **Texas Instruments CC2652** и сформировала новую
  Zigbee-сеть (Z-Stack 2.7.1 rev 20260102, координатор
  `0x00124B00443A6293`). `zigbee.db` создан, ZHA в состоянии `loaded`.
- Нюанс: первый setup/формирование сети в ZHA занимает несколько минут —
  zigpy читает/бэкапит весь NVRAM координатора, а RawMode-туннель даёт ~100 мс
  на ZNP-запрос.
- Важно: после BLE-привязки хаб больше не выходит в облако InHome. Откат —
  BLE-команды `su services.cleverlife.pro` и `sp54321` (или `si135.106.169.138`).
- Осталось для публикации: оформить git-репозиторий с тегом для HACS, проверить
  BLE-ветку config flow через UI HA (сам BLE-скрипт уже проверен), добавить
  README для пользователей/скриншоты, при желании — сервис/кнопку
  перепривязки и смену сетевого ключа Zigbee.

## Этап 4. Постоянная настройка хаба и HA — СДЕЛАНО

- Вместо отдельного systemd-сервиса на OrangePi работает HACS-интеграция
  `cleverhub` внутри Home Assistant (сервис перезапускается вместе с HA).
- Хаб постоянно перенаправлен на OrangePi BLE-командами `si<HA_IP>` +
  `sp54321`; адрес сохранён в NVS. Исходные значения для отката:
  `services.cleverlife.pro` / `135.106.169.138`, порт `54321`.
- Проверено: хаб подключается к OrangePi напрямую, ZHA работает.
- **GitLab/HACS (23.12.2026):** репозиторий
  `https://gitlab.slendycs.netcraze.pro/slendycs/cleverhubv3-local`,
  ветка `main`, тег/релиз `v0.1.0`; пользовательский `README.md`, `LICENSE`,
  `.gitignore` (артефакты не коммитятся).
- **BLE-ветка config flow проверена через UI HA (23.12.2026):** хаб обнаружен
  как `CleverHubV3`, запись создана с `source: bluetooth`,
  `unique_id: ble:<HUB_BLE_MAC>`, `ble_address` сохранён в data.
- **Перезапуск HA проверен (23.12.2026):** после `docker restart homeassistant`
  интеграция и ZHA поднялись, хаб сам переподключился, RawMode/ZHA active.
- **Исправлено:** парсинг `hub_version` очищен от служебных байтов.
- Осталось при желании: кнопка перепривязки BLE, смена стандартного
  Zigbee-ключа (ZHA предупредила про insecure Z2M key).

## Проверки и риски

- **RawMode не любит обычные Zigbee-команды**: пока raw access ON, хаб
  отклоняет `permitJoinOn` и др. — всё через ZNP.
- ZNP-мост (`127.0.0.1:6638`) принимает одного клиента (ZHA); не подключаться
  к нему параллельно сторонними ZNP-утилитами.
- RTT RawMode-туннеля ~100 мс; первичный setup/бэкап NVRAM в ZHA идёт минуты.
- При обрыве TCP-сессии хаб выходит из RawMode и поднимает координатор из NV;
  при возврате интеграции хаб переподключается и RawMode включается снова.
- Не запускать одновременно два сервера/прокси на одном порту (`54321`).
- Не оставлять ARP/iptables после MITM-экспериментов; после BLE-привязки MITM
  в штатной работе не используется.
- Хаб больше не видит облако InHome; OTA из облака недоступно. Откат — BLE
  `su services.cleverlife.pro` + `sp54321`.
- Резервный путь на случай проблем: отдельный Zigbee-координатор
  (Sonoff ZBDongle-E/P, SLZB-06) — в аккаунте 0 устройств, миграция не нужна.
