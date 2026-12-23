# CleverHub Local

Локальная интеграция для Home Assistant, превращающая Zigbee-хаб
**CleverHub v3.1** (Аквилон InHome) в обычный ZNP-координатор для **ZHA** —
без облака, перепрошивки и UART.

Хаб подключается к Home Assistant, интеграция эмулирует облачный сервер
протокола CleverHub, переводит Zigbee-подсистему хаба в RawMode и отдаёт
координатор **TI CC2652P7 (Z-Stack)** в ZHA через локальный TCP-порт.

![CleverHub v3 / InHome](docs/images/inhome-hub.jpg)

*Официальное изображение Аквилон InHome из поста о запуске хабов CleverHub v3.*

## Возможности

- Эмуляция облачного сервера CleverHub (handshake, keepalive, RawMode).
- ZNP-мост `socket://127.0.0.1:6638` для штатной интеграции ZHA.
- Привязка хаба через Bluetooth прямо из Home Assistant (кнопка сопряжения на
  хабе) либо автоматическое обнаружение `CleverHubV3`.
- Ручной режим: если Bluetooth в HA недоступен — подсказка по DNS/BLE-привязке.
- Сущности состояния: хаб на связи, RawMode, ZHA подключена, сервер запущен,
  IEEE координатора, версия хаба, адрес хаба, счётчики ZNP, сессии.
- События кнопки хаба: короткое/длинное нажатие приходит в HA событием
  `cleverhub_button` и отражается сенсорами последнего нажатия и счётчиков.
- Управление LED-подсветкой: RGB-light «RGB-подсветка хаба» (цвет + яркость),
  switch «Подсветка хаба» (вкл/выкл все каналы) и сервис `cleverhub.set_led`
  (канал red/green/blue/all, on, duty, speed).

Проверено на прошивке хаба **2.0.0.7**, Home Assistant **2026.11.2**, ZHA
(радио TI Z-Stack), координатор `0x00124B00443A6293`.

## Требования

- Home Assistant 2024.1+ (проверено на 2026.11.2).
- Хаб CleverHub v3.1 с прошивкой 2.0.0.7 (другие версии не проверялись).
- Порт **54321/tcp** доступен хабу в LAN (хаб подключается сам).
- Порт **6638/tcp** — только localhost (ZNP для ZHA, без авторизации).
  В Docker-установке HA нужен `network_mode: host` либо проброс портов
  `54321:54321` и `6638:6638`.
- Для BLE-привязки: Bluetooth-адаптер в HA или ESPHome Bluetooth proxy
  (в Docker — проброшенный `/run/dbus` и доступ к BlueZ).
- Статический IP (или DHCP-резервация) для хоста Home Assistant.

## Установка через HACS

1. HACS → **Интеграции** → меню (⋮) → **Custom repositories**.
2. Добавить репозиторий:
   `https://gitlab.slendycs.netcraze.pro/slendycs/cleverhubv3-local`
   (категория **Integration**).
3. Найти **CleverHub Local** и установить.
4. Перезапустить Home Assistant.

## Подключение хаба

1. **Настройки → Устройства и службы → Добавить интеграцию →
   CleverHub Local**.
2. Указать IP Home Assistant (по умолчанию определяется автоматически),
   порт сервера `54321`, порт ZNP `6638`, способ привязки
   **Bluetooth (автоматически)**.
3. Перевести хаб в режим сопряжения кнопкой. HA обнаружит `CleverHubV3`
   (или выбрать ручной ввод MAC `AA:BB:CC:DD:EE:FF`).
4. Нажать «Привязать»: интеграция отправит хабу BLE-команды
   `si<IP_HA>` и `sp54321`, хаб сохранит адрес и подключится к HA.

Если Bluetooth в HA недоступен, выберите ручной режим и выполните привязку
самостоятельно: BLE-командами `si<IP_HA>`/`sp54321` или DNS-переопределением
`services.cleverlife.pro -> <IP_HA>` на роутере.

## Подключение ZHA

1. **Настройки → Устройства и службы → Добавить интеграцию →
   Zigbee Home Automation (ZHA)**.
2. В качестве последовательного порта указать:
   `socket://127.0.0.1:6638`
3. ZHA определит радио **TI Z-Stack** и координатор **TI CC2652**.
4. Выбрать формирование новой сети (или восстановление из бэкапа).

> Первичное формирование сети/чтение NVRAM может занять несколько минут:
> RawMode-туннель добавляет ~100 мс на ZNP-запрос.

После подключения ZHA управление Zigbee-устройствами идёт полностью локально.

## Сущности

| Сущность | Что показывает |
|---|---|
| `binary_sensor.*_hub_connected` | хаб на связи |
| `binary_sensor.*_rawmode_active` | RawMode активен |
| `binary_sensor.*_zha_connected_to_znp` | ZHA подключена к ZNP-мосту |
| `binary_sensor.*_server_running` | локальный сервер запущен |
| `sensor.*_coordinator_ieee` | IEEE координатора |
| `sensor.*_hub_version` | версия ПО хаба/координатора |
| `sensor.*_hub_connection_address` | адрес, с которого подключился хаб |
| `sensor.*_znp_received_bytes` / `znp_sent_bytes` | трафик ZNP |
| `sensor.*_hub_sessions` | число сессий хаба |
| `sensor.*_last_hub_activity` | время последней активности |
| `sensor.*_last_button` | последнее событие кнопки (`single` / `long`) |
| `sensor.*_button_single_count` | счётчик коротких нажатий |
| `sensor.*_button_long_count` | счётчик длинных нажатий |
| `switch.*_leds` | включение/выключение LED-подсветки хаба |
| `light.*_leds` | RGB-цвет и яркость подсветки хаба (для сценариев) |

Сервис `cleverhub.set_led` позволяет управлять LED-каналами напрямую:

```yaml
service: cleverhub.set_led
data:
  led: all          # red / green / blue / all
  on: false         # on/off
  # duty: 767       # яркость 0..767 (0x2ff)
  # speed: 5        # скорость мигания
```

RGB-light маппит цвет/яркость на три PWM-канала (duty `0..767`): цвет
задаётся через `setDuty` для red/green/blue, яркость масштабирует все каналы.
В сценариях HA можно использовать стандартные действия `light.turn_on`
(`rgb_color`, `brightness`) и `light.turn_off`.

Учтите: после изменения состояния хаба (подключение, Alarm, нажатие кнопки)
прошивка заново применяет штатный цвет/режим LED, поэтому «выключено» — это
состояние до следующего пересчёта `HubLord::applyState()`.

При каждом нажатии кнопки интеграция также публикует событие Home Assistant
`cleverhub_button` с данными:

```yaml
event_type: cleverhub_button
data:
  entry_id: "<id записи интеграции>"
  button: "single"   # или "long"
  timestamp: 1797971772.0
```

Пример автоматизации:

```yaml
trigger:
  - platform: event
    event_type: cleverhub_button
    event_data:
      button: single
action:
  - service: light.toggle
    target:
      entity_id: light.kitchen
```

## Возврат к облаку Аквилон

После локальной привязки хаб не видит облако InHome, приложение не работает,
OTA из облака недоступно. Для возврата отправьте хабу BLE-команды:

```text
su services.cleverlife.pro\0
sp54321\0
```

(либо `si135.106.169.138\0` + `sp54321\0`).

## Решение проблем

- **Не найден `CleverHubV3`** — хаб рекламируется только в режиме сопряжения;
  нажмите кнопку на хабе и повторите поиск; проверьте, что HA Bluetooth
  работает (`/run/dbus` проброшен в контейнер).
- **`cannot_listen`** — порт `54321` занят или HA в bridge-сети Docker без
  проброса портов; используйте `network_mode: host` или пробросьте порты.
- **Хаб не подключается после BLE-команд** — проверьте, что указан IP именно
  того интерфейса, который доступен хабу в LAN, и что порт `54321` открыт.
- **ZHA не подключается / ошибки таймаута** — ZNP-мост обслуживает только
  одного клиента (ZHA); не подключайтесь к `6638` сторонними утилитами.
- **Долгий первый запуск ZHA** — нормально: идёт чтение/бэкап NVRAM
  координатора через туннель.
- **В логе ZHA предупреждение про insecure Zigbee2MQTT network key** — сеть
  сформирована со стандартным ключом; для продакшена можно пересоздать сеть
  со своим ключом (ZHA → настройки сети).

## Разработка

```bash
python3 -m unittest discover -s tests -v
python3 cleverhubd.py --listen 0.0.0.0 --port 54321 --pty /tmp/ttyCleverHub
```

- `custom_components/cleverhub/` — интеграция (`hub_server.py` — ядро
  протокола без зависимостей от HA, `ble.py` — BLE-привязка,
  `config_flow.py`, сенсоры).
- `cleverhubd.py` — standalone-сервер для отладки.
- `tools/` — утилиты для BLE-привязки (`ble_provision.py`), проверки ZNP
  (`znp_test.py`), временного MITM (`mitm_up.sh`/`mitm_down.sh`).
- `docs/` — исследовательские заметки: протокол, железо, BLE, OTA, перехват.

## Ограничения

- Протокол и прошивка исследованы для CleverHub v3.1 / 2.0.0.7; на других
  версиях возможны отличия.
- Хаб должен быть доступен HA по TCP, а HA — хабу по BLE для первичной
  привязки.
- Пока хаб работает локально, облачный аккаунт и приложение InHome его не
  видят.

## Лицензия

MIT — см. [LICENSE](LICENSE).
