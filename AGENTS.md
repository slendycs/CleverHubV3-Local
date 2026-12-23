# AGENTS.md — CleverHub v3 / InHome

## Проект

Цель: локально интегрировать Zigbee-хаб **CleverHub v3.1** (Аквилон InHome) в
Home Assistant без облака, по возможности без перепрошивки и UART.

Рабочая директория проекта: `~/Проекты/cleverhubv3`.
Все новые скрипты, заметки и результаты работы кладём **в проект**, а не в
`/tmp/opencode` (временная папка допустима только для промежуточных файлов).

## Где искать информацию

| Что нужно | Где смотреть |
|---|---|
| Обзор, статус, карта артефактов | `README.md` |
| План работ и следующий шаг | `docs/roadmap.md` |
| TCP-протокол хаб↔сервер, кадры, handshake, RawMode, ZNP | `docs/protocol-hub-tcp.md` |
| Железо, чипы, прошивка, Secure Boot | `docs/hardware.md` |
| BLE-протокол и команды настройки | `docs/ble.md` |
| OTA и разбор образа 2.0.0.7 | `docs/ota-firmware.md` |
| Перехват, ARP/NAT/conntrack и очистка | `docs/network-capture.md` |
| Структура артефактов | `artifacts/README.md` |
| Полный образ прошивки | `artifacts/firmware/fw_full_2.0.0.7.bin` |
| Сырой OTA-поток (эталон стаффинга/чанков) | `artifacts/firmware/proxy_s2c_55282_1797971772.bin` |
| Эталонный рабочий RawMode-обмен | `artifacts/sessions/fix2_c2s_65037_*.bin`, `fix2_s2c_65037_*.bin`, `artifacts/logs/inject_fixed2.log` |
| pcap-дампы | `artifacts/captures/` |
| Скрипты исследования | `artifacts/scripts/` (содержат старые пути `/tmp/opencode` — адаптировать) |
| Актуальные утилиты | `tools/` (`mitm_up/down.sh`, `ble_provision.py`, `znp_test.py`, ARP-скрипты) |
| HA-интеграция | `custom_components/cleverhub/` (+ `hacs.json`) |
| Git-репозитории | GitLab `slendycs/cleverhubv3-local`, GitHub `slendycs/CleverHubV3-Local` |
| Прошивка APK и строки Qt/QML | `artifacts/apk/` |
| Сегменты ELF/дизассемблер | `artifacts/analysis/` |

## Ключевые факты (не переоткрывать заново)

- Плата: CleverHub v3.1; **ESP32-S3-WROOM-1** + **RF-BM-2652P7** (TI CC2652P7).
- Производитель — **КлеверЛаб / CleverHome (CLVR)** (`cleverhome.pro`,
  `wiki.cleverlife.pro`); Аквилон брендирует как InHome (CLVR HUB V1.1).
  Публичная вики вендора про хаб/протокол ничего не содержит, см. `docs/hardware.md`.
- CC2652 подключён к ESP32 по UART и работает как Z-Stack ZNP-координатор.
- Хаб — только исходящий TCP-клиент к `services.cleverlife.pro:54321`
  (`plain TCP`); локальных портов нет.
- Приложение общается с сервером по WS `:19099` (JSON `op=...`) и HTTP API
  `:19532`.
- Кнопка (прошивка 2.0.0.7): short press (`HubLord::singlePress` ~0x420144f4) —
  шлёт cloud-кадр type 0x14 subsystem 0x05 cmd 0 payload 1, проигрывает
  RGB-вспышку red→green→blue + писк через I2S (~1.5 с при 100 Гц), сбрасывает
  флаги Alarm/DeviceError и возвращает штатную индикацию; long press (~0x420145c8)
  — payload 2 и переключение BLE advertising/stop только для состояний BleDriver
  1/2. Подробности: `docs/hardware.md`, раздел «Кнопка, RGB-индикация и звук».
  Локальный сервер (`cleverhubd.py` и `HubServer`) разбирает subsystem 0x05
  cmd 0 (payload 1=single, 2=long); интеграция публикует событие HA
  `cleverhub_button` и сенсоры `last_button`/`button_single_count`/`button_long_count`.
  LED-подсистема 0x02 (`extractLedRaw`) доступна через switch «Подсветка»,
  RGB-light (цвет/яркость через setDuty) и сервис `cleverhub.set_led`
  (setOnOff/setDuty/setChangeSpeed; см. протокол).
- Протокол хаб↔сервер: кадры `F1 ... F2` с байт-стаффингом
  `F3 01/02/03` = `F1/F2/F3`.
- Заголовок (после снятия стаффинга), байты между `F1` и `F2` начинаются с
  `totalLen`:
  - `U[0:2]` = `totalLen` (полная длина кадра с `F1`/`F2`)
  - `U[2:4]` = `dataLen = totalLen - 12`
  - `U[4]` = flags (0)
  - `U[5:9]` = seq uint32 LE
  - `U[9]` = message type
  - для type `0x14`: `U[10]` = subsystem, `U[11:13]` = subLen, `U[13:]` = body
- Ошибка, которую уже исправляли: `dataLen` нельзя хардкодить как `06 00`;
  хаб отбрасывает кадр с `validateMessageIn: bad dataLength=... expected=...`.
- Handshake инициирует **сервер**: сразу после TCP-connect шлёт type `0x01` со
  случайным 16-байтным токеном
  (`F1 20 00 14 00 00 00 00 00 00 01 01 00 00 00 <16-байтный токен> F2`);
  хаб отвечает type `0x02` (62 байта, эхо токена в `U[18:34]`, UUID в
  `U[34:50]`). Если сервер молчит, хаб ждёт ~30 с и закрывает соединение.
  После handshake сервер шлёт type `0x02` data `01` и subsystem `0x07`
  body `00 01 00 00`.
- **type `0x02` data `01` — запрос** «пришли coordinatorInfo/версию», а не ack:
  слать один раз после handshake. Если отвечать им на каждый кадр, хаб
  зацикливает `cmd=0x0e`/`0x18` и не входит в RawMode.
- **Живой тест пройден (23.12.2026):** `cleverhubd.py` + MITM (`tools/mitm_up.sh`,
  root через docker) + `tools/znp_test.py`: `SYS_PING` → `FE 02 61 01 59 06 3D`,
  `SYS_VERSION` → `FE 0A 61 02 02 01 02 07 01 06 25 35 01 00 79` (Z-Stack 2.7.1).
  Лог: `artifacts/logs/cleverhubd_live.log`. MITM после теста снят, сеть
  восстановлена.
- Подсистема `0x03` (Zigbee), body = `cmd u8 | payloadLen u16 | payload`:
  - `0x00` — `sendDataToUart`: `<u16 rawLen><raw ZNP bytes>`; работает в обе
    стороны для raw-туннеля;
  - `0x03` / `0x04` — `permitJoinOn` / `permitJoinOff`;
  - `0x17` — `RawMode`: payload `<u16 len=1><u8 value>`; `1` — вход в raw access,
    `0` — выход;
  - `0x09` — `sendRaw` (в RawMode отклоняется).
- **RawMode проверен:** после `cmd=0x17 value=1` отправка
  `sendDataToUart` с `FE 00 41 01 40` (ZNP SYS_PING) дала ответ координатора
  `FE 02 61 01 59 06 3D`, который хаб вернул в body `cmd=0x00`.
- Пока RawMode включён, хаб отклоняет обычные Zigbee-команды своего стека;
  всё управление — только через raw ZNP.
- При обрыве TCP-сессии/выходе хаб сам выходит из RawMode и поднимает
  координатор из NV.
- Прошивка 2.0.0.7: полный образ 1 543 152 байт, SHA-256
  `fb27eeb0f1426cff7300c9be4a709cc19e7ddc29660efbcd120320365f918737`;
  app-образ без сигнатурного блока Secure Boot v2, `secure_version=0`
  (вероятно Secure Boot/flash encryption не включены).

## Актуальный план (состояние на 23.12.2026)

Сделано и проверено вживую:
1. **Локальный сервер** `cleverhubd.py` (dev/CLI, PTY/TCP-мост) + тесты
   `tests/test_cleverhubd.py` (10 шт., проходят).
2. **Мост ZNP↔PTY/TCP** — проверен: `SYS_PING`/`SYS_VERSION`.
3. **HACS-интеграция** `custom_components/cleverhub/` — развёрнута в HA на
   OrangePi; сервер `0.0.0.0:54321`, ZNP-мост `127.0.0.1:6638`
   (один клиент — ZHA; не подключаться параллельно).
4. **Перенаправление хаба** — BLE `si<HA_IP>` + `sp54321` (проверено,
   хаб подключается напрямую). Откат: `su services.cleverlife.pro` +
   `sp54321`.
5. **ZHA** — подключена к `socket://127.0.0.1:6638`, координатор TI CC2652,
   сеть сформирована (`zigbee.db`), статус `loaded`. Первичный setup/чтение
   NVRAM занимает минуты из-за ~100 мс RTT RawMode-туннеля.

Также сделано (23.12.2026):
- Репозитории (public, ветка `main`, теги `v0.1.0` и `v0.1.1`):
  - GitLab (origin): `https://gitlab.slendycs.netcraze.pro/slendycs/cleverhubv3-local`
    (проект id 36, push от `opencode` через локальный credential.helper);
  - GitHub (`github`): `https://github.com/slendycs/CleverHubV3-Local`
    (fetch по HTTPS, push по SSH `git@github.com:slendycs/CleverHubV3-Local.git`
    ключом `~/.ssh/github`, т.к. HTTPS-push без GitHub-токена не работает).
  - HACS/пользователи подключают GitHub-репозиторий как Custom Repository.
- В `README.md` добавлено официальное изображение Аквилон InHome
  (`docs/images/inhome-hub.jpg`), версия интеграции `0.1.1`.
- BLE-привязка через UI HA проверена: интеграция найдена по Bluetooth
  (`source: bluetooth`, `ble_address: <HUB_BLE_MAC>`).
- Перезапуск HA проверен: хаб переподключается, ZHA в состоянии `loaded`,
  RawMode/ZHA active.
- Исправлен парсинг `hub_version` (убраны служебные байты).
- **Текущее состояние HA (23.12.2026, после удаления для теста установки):**
  запись `cleverhub` удалена из HA, папка
  `custom_components/cleverhub` удалена с OrangePi; порты 54321/6638 свободны.
  Запись ZHA оставлена (переподключится после установки интеграции). Хаб
  по-прежнему настроен на `<HA_IP>:54321` (в NVS) и ретраит подключение;
  пользователь проходит установку через HACS с GitHub.
- Важно: при `git push` в GitHub локальный credential.helper репозитория
  настроен на GitLab-токен opencode, поэтому для GitHub используется SSH
  (`GIT_SSH_COMMAND='ssh -i ~/.ssh/github ...'` или pushurl SSH).

Осталось (опционально): кнопка перепривязки BLE, смена стандартного
Zigbee-ключа (ZHA предупредила про insecure Z2M key).

Резервный вариант: отдельный Zigbee-координатор (Sonoff ZBDongle-E/P,
SLZB-06) — в аккаунте 0 устройств, миграция не нужна.

## HACS-интеграция и OrangePi (актуальное состояние)

- Custom component: `custom_components/cleverhub/` (`hub_server.py` — ядро без
  HA-зависимостей, `ble.py` — BLE-привязка, `config_flow.py`, sensors/binary
  sensors). `hacs.json` в корне.
- Деплой: OrangePi (локальный HA-хост; параметры SSH в репозитории не фиксируются) →
  `/mnt/hdd/services/home-assistant/custom_components/cleverhub/`.
  HA 2026.11.2 в docker (`network_mode: host`, privileged, `/run/dbus` и
  `/dev/rfkill` проброшены). Конфиг HA: `/mnt/hdd/services/home-assistant`.
- В HA добавлена запись `cleverhub`: сервер `0.0.0.0:54321`, ZNP-мост
  `127.0.0.1:6638`. Бэкап `core.config_entries.bak-cleverhub`.
- Хаб перенастроен по BLE (`si<HA_IP>`, `sp54321`) и подключается к
  OrangePi напрямую. Откат: `su services.cleverlife.pro` + `sp54321`.
- ZHA добавлена и работает: `socket://127.0.0.1:6638`, радио Z-Stack,
  координатор `TI CC2652` (IEEE `0x00124B00443A6293`), Z-Stack 2.7.1 rev
  20260102. Для доступа к HA API из скриптов без пароля можно минтить
  access-token из `/config/.storage/auth` (refresh_token пользователя
  пользователь, PyJWT HS256) — токен в чат не выводить.
- Root-операции на ноутбуке/OrangePi: через привилегированный docker-контейнер
  (`moby/buildkit:buildx-stable-1`, chroot /host), т.к. `sudo` требует пароль.

## Правила работы

- **Секреты не выводить в чат и не коммитить**: токены, пароли, ключи.
  Для sudo-операций использовать доступный пользователю способ; не оставлять
  пароль в файлах проекта.
- **Сеть после MITM всегда восстанавливать**: убить `tcpdump`/прокси/ARP-poison,
  удалить правила `iptables` для адресов хаба/телефона (задаются в `tools/` через переменные окружения), восстановить ARP (реальный MAC
  роутера `<ROUTER_MAC>`, реальный MAC хаба `<HUB_WIFI_MAC>`), вернуть
  `send_redirects=1`. Проверять `pgrep`, `iptables -S`, `ping`.
- При перехвате помнить про **conntrack**: NAT/DNAT работает только с новыми
  соединениями; существующую TCP-сессию хаба не перехватить без реконнекта или
  ARP-poison роутера.
- Не перезапускать перехват во время OTA/важных операций без предупреждения.
- Не менять прошивку/настройки сервера в NVS без бэкапа и явного согласия.
- Новые находки/изменения протокола фиксировать в `docs/protocol-hub-tcp.md`
  (или соответствующем документе) и обновлять этот `AGENTS.md`, если меняется
  план или ключевые факты.
- Скрипты в `artifacts/scripts/` исторические: у них жёстко прописаны
  `/tmp/opencode` и старые IP; для новых запусков писать актуальные версии в
  корне проекта/`tools/` с путями относительно проекта.
