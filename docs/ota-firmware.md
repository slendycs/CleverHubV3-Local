# OTA и образ прошивки 2.0.0.7

## Как проходит OTA

- Кнопка «Обновить» в приложении вызывает WS-операцию `updateHub` с `flatid`.
- Сервер шлёт хабу команду по уже открытому TCP `:54321`.
- Прошивка передаётся **не по HTTP**, а кадрами по тому же TCP-соединению.
- Прогресс приходит в приложение событиями WS:
  `{"collection":"hub","mode":"overlay","otaPercent":N,"otaStatus":"downloading"}`;
  статусы: `starting`, `downloading`, `applying`, `done`/`failed`/`reverted`.
- Доступная версия в API была: `availableUpgrade:{version:33554439,versionString:"2.0.0.7", comment:"..."}`.

## Формат OTA-кадров

OTA-кадры имеют type `0x0c` (обычные чанки) / `0xfc` (последний неполный),
идут в потоке сервер→хаб с байт-стаффингом `F3 01/02/03` (как и все кадры).

Полезная нагрузка (после снятия стаффинга; в терминах `p = U[2:]`, где `U` —
байты между `F1` и `F2`, начиная с `totalLen`):

| Смещение в `p` | Поле |
|---|---|
| `p[12:14]` | длина данных чанка, uint16 LE (обычно `0x0400` = 1024; у последнего `0x03f0` = 1008) |
| `p[14:16]` | chunkId, uint16 LE |
| `p[16:20]` | offset в образе, uint32 LE (`chunkId * 1024`) |
| `p[20:20+dlen]` | данные образа |

Итого в образе 2.0.0.7: **1507 чанков** (cid 0..1506), первые 1506 по 1024 байта,
последний 1008 байт. Размер: `1506*1024 + 1008 = 1 543 152` байт.

## Сборка образа

Скрипт-схема (реально использовалась на сыром `proxy_s2c_55282_...bin`):

1. Идти по сырому потоку, находить `F1`, затем `F2` (сырой `F2` не встречается
   внутри payload, потому что он экранируется как `F3 02`).
2. Снять стаффинг: `F3 01 -> F1`, `F3 02 -> F2`, `F3 03 -> F3`.
3. Для каждого кадра с `p[12:14]` = длина данных, `p[14:16]` = cid,
   `p[16:20]` = offset проверить `offset == cid*1024`.
4. Склеить данные по offset. Проверить SHA-256 хвоста.

Результат:

- `artifacts/firmware/fw_full_2.0.0.7.bin`
- размер `1 543 152` (`0x178bf0`)
- SHA-256: `fb27eeb0f1426cff7300c9be4a709cc19e7ddc29660efbcd120320365f918737`
- SHA-256 последних 32 байт совпадает с SHA-256 от `образ[:-32]`:
  `132ba448a19eda0da3674bee012d6e03f811e1570cd996e11a7f2b971fa841c8`.

## Разбор образа

Заголовок ESP32-S3: `magic=0xE9`, 6 сегментов, entry `0x40376224`,
`chip_id=9`, `hash_appended=1`.

Сегменты:

| # | Адрес | Длина | Файловый offset |
|---|---:|---:|---:|
| 0 | `0x3c130020` | 194 932 | `0x20` |
| 1 | `0x3fca2000` | 1 660 | `0x2f99c` |
| 2 | `0x42000020` | 1 202 332 | `0x30020` |
| 3 | `0x3fca267c` | 21 312 | `0x1558c4` |
| 4 | `0x40374000` | 122 772 | `0x15ac0c` |
| 5 | `0x50000000` | 32 | `0x178ba8` |

`esp_app_desc` по offset `0x20`: `2.0.0.7`, `CleverHub-V3`,
`12:35:46`, `Oct 30 2026`, `v5.5.3`, `secure_version=0`.

## Secure Boot v2

- Сигнатурного блока Secure Boot v2 (magic `0xE7`) в конце нет.
- Есть только 8 байт выравнивания/контрольной суммы и 32-байтный SHA-256.
- Строк `secure_boot` / `sb_v2` / `flash_encryption` нет.
- Вывод: app-образ **не подписан** в формате Secure Boot v2; вероятно Secure Boot
  и flash encryption не включены. Для окончательного подтверждения нужен
  `espefuse summary`/дамп flash через UART.

## Полезные строки из прошивки

В образе много логов и имён классов, удобных для реверса:

- `extractZigbeeRaw`, `extractSubsysCmd`, `extractMessageIn`, `dataReceived: invalid frame, dropped`;
- `BsysCmdParser`, `BotaCmdParser`, `BledCmdParser`, `BsndCmdParser`, `BbleCmdParser`, `BzbCmdParser`;
- `RawMode 0 from the server`, `enterRawMode`, `exitRawMode`;
- `sendRaw`, `sendDataToUart`, `permitJoinOn`, `permitJoinOff`, `resetChip`, `prepareFlashChip`;
- `raw access is on (%s): the coordinator belongs to the server until raw access ends`;
- `Diagnostics completed successfully (login + the Zigbee coordinator answers the server in raw access)`.

Это подтверждает, что сервер штатно использует raw-access для работы с
координатором, а хаб — просто транспорт ZNP.
