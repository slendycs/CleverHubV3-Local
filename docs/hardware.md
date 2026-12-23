# Железо и прошивка

## Происхождение и брендинг (23.12.2026)

Хаб — не разработка Аквилон, а white-label устройство вендора **КлеверЛаб**
(бренд **CleverHome / CLVR**, Санкт-Петербург, ИНН 7810984732, `cleverhome.pro`).
Аквилон продаёт его как **InHome / CleverHub v3.1** со своим логотипом.

Подтверждения:

- На `cleverhome.pro/ustroistva/` есть «Контроллер умной квартиры CLVR HUB V1.1» —
  тот же компактный Zigbee-хаб; там же панель управления, OP-DIN и датчики.
- В APK InHome (`artifacts/apk/`) пути сборки `.../A7Projects/Clever/CleverHome/CleverApp/CleverHub/...`,
  код `appLabel: Qt.application.name === CB.inHome ? "InHome" : "CleverHome"`,
  логи `[cleverhub]`/`[chble]`, те же домены `services.cleverlife.pro` и
  `update.cleverlife.pro`.
- Облачные домены в прошивке/приложении — `*.cleverlife.pro` (вендорские).

Документация вендора: `https://wiki.cleverlife.pro/` (Wiki.js, «База знаний
CleverHome»). Публичная часть — про CleverBuilding (BMS ЖК, Linux-админка),
CleverPad и мобильное приложение CleverHome 2; протокола хаб↔сервер, ZNP/Zigbee,
BLE-команд (`si`/`sp`) и CLVR HUB там нет (в `sitemap.xml` только эти разделы,
возможно часть страниц закрыта). Напрямую с нашей сети сайт не открывается
(TCP до `95.213.153.196` висит), читается через `r.jina.ai`.

## Плата

Маркировка платы: **CleverHub v3.1**.

Ключевые компоненты:

| Компонент | Что это | Назначение |
|---|---|---|
| **ESP32-S3-WROOM-1** | Espressif ESP32-S3, по маркировке похоже на N16R8 (16 МБ flash + 8 МБ PSRAM; лучше подтвердить дампом) | Wi‑Fi/BLE, сеть, облачный протокол, OTA, управление Zigbee-драйвером |
| **RF-BM-2652P7** | RF-star, модуль на TI **CC2652P7** | Zigbee-координатор, Z-Stack |
| J1 (2×3), J2 (2×5), JP1, SW1/SW2 | неразмеченные площадки/кнопки | вероятно отладка/прошивка/производственный тест, точный pinout не снят |

Связь между ESP32 и CC2652 — UART (`/dev/uart/0` в прошивке ESP32), протокол
Z-Stack ZNP. В прошивке есть строки:

- `ZNP_HAS_CONFIGURED`, `SYS_PING`, `AF_REGISTER`, `ZDO_TC_DEV_IND` и т.п.;
- `full coordinator initialization is not part of this firmware (the server runs it)`;
- `enterRawMode: ... the hub's Zigbee stack is stopped, coordinator bytes go to the server as they are`.

Вывод: ESP32 — «мозг» с облачным протоколом и ограниченным локальным стеком,
CC2652P7 — полноценный ZNP-координатор.

## Прошивка хаба

- Рабочая версия: **2.0.0.7** (`fwVersion = 33554439 = 0x02000007`).
- Предыдущая: 2.0.0.0 (`33554432`).
- Проект: `CleverHub-V3`, сборка: `Oct 30 2026 12:35:46`, IDF `v5.5.3`.
- Полный образ приложения: **1 543 152 байта** (`0x178bf0`).
- SHA-256 всего файла: `fb27eeb0f1426cff7300c9be4a709cc19e7ddc29660efbcd120320365f918737`.
- В конце образа: 8 байт выравнивания/контрольной суммы + SHA-256
  `132ba448a19eda0da3674bee012d6e03f811e1570cd996e11a7f2b971fa841c8`,
  который совпадает с SHA-256 от `образ[:len-32]`.
- Сегменты ESP-образа: 6 сегментов, entry `0x40376224`, chip_id `9` (ESP32-S3),
  `hash_appended=1`.

## Secure Boot / шифрование flash

Признаки:

- `secure_version = 0` в `esp_app_desc`;
- строк `secure_boot`, `sb_v2`, `flash_encryption` в образе нет;
- в хвосте образа **нет сигнатурного блока Secure Boot v2** (magic `0xE7`,
  4 КБ подписи) — только SHA-256.

Вывод: **образ не подписан по Secure Boot v2**, скорее всего Secure Boot и
шифрование flash не включены. Это относится только к app-образу; для 100%-й
проверки eFuse нужен доступ к flash/UART (пока не делали).

## Подтверждено в работе (23.12.2026)

- ZHA по ZNP определила координатор как **Texas Instruments CC2652**,
  Z-Stack **2.7.1** (`SYS_VERSION` → `FE 0A 61 02 02 01 02 07 01 06 25 35 01 00 79`),
  IEEE `0x00124B00443A6293`.
- Настройки сервера в NVS изменены через BLE: `serverIp = <HA_IP>`,
  `serverPort = 54321` (исходные значения: `services.cleverlife.pro` /
  `135.106.169.138`, порт `54321`). Дамп NVS при этом не снимался.

## Кнопка, RGB-индикация и звук (разбор прошивки 2.0.0.7)

Аппаратная кнопка опрашивается драйвером `ButtonDriver` (компонент
`iot_button`). Он различает short click и long press (start/hold/up), но в
`HubLord` реально уходят только два события:

- **single press** → `HubLord::singlePress` (код ~`0x420144f4`);
- **long press hold** (один раз на удержание) → обработчик ~`0x420145c8`.

Что делает **один короткий клик** (то самое «засветилось разными цветами и
запищало» — это штатное поведение, а не сбой):

1. Отправляет в облачный протокол кадр `type=0x14`, `subsystem=0x05`,
   `cmd=0x00`, `payload=0x01` (для long press — `payload=0x02`).
2. Настраивает все три LED-канала (duty `0x2ff`, mode 0), включает звук
   (`SoundDriver::setOnOff(1)`), затем по очереди зажигает **red → green →
   blue** (led 1/2/3) с задержкой `vTaskDelay(50)` между шагами и гасит.
   При стандартных 100 Гц FreeRTOS это ~0,5 с на цвет (~1,5 с всего).
3. Выключает звук (`SoundDriver::setOnOff(0)`).
4. Сбрасывает внутренние флаги **Alarm** (offset 56) и **DeviceError**
   (offset 57), после чего `calcState()`/`applyState()` возвращают штатную
   индикацию.
5. Пока флаг `Alarm` взведён, отдельная `alarmTask` периодически пищит
   (`setOnOff(1)`/`setOnOff(0)` по 50 тиков) и горит красный blink —
   короткое нажатие кнопки эту тревогу сбрасывает/подтверждает.

Штатные состояния LED (led 1 = red, 2 = green, 3 = blue, duty max `0x2ff`):

| Состояние | Индикация |
|---|---|
| `Starting` (1) | зелёный blink (mode 1, speed 5) |
| `Work` (2) | зелёный steadily |
| `BleAdvrtising` (3) | синий blink |
| `BleConnected` (4) | синий steadily |
| `Alarm` (5) | красный blink |
| error/`DeviceError`/`LoginError` (6) | красный steadily |

**Long press** отправляет событие с `payload=0x02` и дополнительно смотрит
состояние `BleDriver`: если BLE в состоянии advertising (1) — вызывает
`stopAdvertising()`, если connected (2) — `startAdvertising()`. Прямого вызова
запуска BLE-рекламы из short press в прошивке нет; `factory reset` по
удержанию кнопки в этой прошивке также не найден (строка `FACTORY RESET!`
относится к другому пути). Поэтому фразу «кнопка переводит в режим
сопряжения» стоит перепроверить: вероятно, реклама включается по событию
`subsystem=0x05`/через облако/сервер, а не локально одним кликом.

Звук — не отдельный «бипер», а I2S-канал (std mode, 8 кГц, 16 бит), который
формирует тон и выводит его на динамик/усилитель.

## Что НЕ снято с устройства

- bootloader, таблица разделов, NVS, eFuse, содержимое flash CC2652;
- точное назначение J1/J2/JP1/SW1/SW2;
- полный образ координатора (Z-Stack) и его настройки.

Наличие UART-адаптера дало бы резервный путь восстановления/дамп flash, но
основной сценарий интеграции в HA реализован и работает **без UART**.
