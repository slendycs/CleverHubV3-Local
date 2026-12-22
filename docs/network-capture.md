# Сеть, перехват и подводные камни

## Адресация в квартире

| Устройство | IP | MAC |
|---|---|---|
| Ноутбук (`<IFACE>`) | `<LAPTOP_IP>` | `<LAPTOP_MAC>` |
| OrangePi (HA, `<IFACE>`) | `<HA_IP>` | `<HA_HOST_MAC>` |
| Роутер | `<ROUTER_IP>` | `<ROUTER_MAC>` |
| Хаб | `<HUB_IP>` | `<HUB_WIFI_MAC>` |
| Телефон | `<PHONE_IP>` | `<PHONE_MAC>` |

Сервер хаба: `services.cleverlife.pro:54321` (`135.106.169.138`).
WS приложения: `ws://services.cleverlife.pro:19099`, HTTP API: `:19532`.

## Как перехватывали

1. **ARP poison**:
   - хабу отвечаем, что шлюз `<ROUTER_IP>` — это MAC ноутбука;
   - телефону — аналогично;
   - для возврата трафика от роутера к хабу нужен ARP poison и роутера
     (говорим роутеру, что `<HUB_IP>` — наш MAC), либо SNAT/DNAT.
2. `sysctl net.ipv4.ip_forward=1`, `send_redirects=0`.
3. `iptables`:
   - `FORWARD -s/-d <ip> -j ACCEPT`;
   - для телефона `POSTROUTING MASQUERADE`;
   - для хаба удобнее **DNAT**:
     `PREROUTING -s <HUB_IP> -p tcp --dport 54321 -j DNAT --to-destination <LAPTOP_IP>:15433`
     и локальный Python-прокси, слушающий `15433`.
4. Телефон: `tcpdump` + MITM по ARP с MASQUERADE; WS удобно разбирать парсером
   (сообщения JSON `op=resume/subscribe/get/call`, события `zigbeeEvent` и т.д.).
5. Для OTA: прокси сохраняет оба направления в файлы `*_c2s_*.bin` / `*_s2c_*.bin`.

## Актуальные команды MITM (23.12.2026)

Постоянная привязка хаба теперь сделана через BLE (`si`/`sp`), поэтому MITM
нужен только для исследований/отладки. На ноутбуке подготовлены скрипты:

```bash
# параметры конкретной сети задаются через переменные окружения (пример):
export IFACE=<IFACE> HUB_IP=<HUB_IP> HUB_MAC=<HUB_WIFI_MAC> \
       OUR_IP=<LAPTOP_IP> OUR_MAC=<LAPTOP_MAC> \
       GW_IP=<ROUTER_IP> GW_MAC=<ROUTER_MAC>

# перенаправить хаб на локальный сервер на ноутбуке (OUR_IP:15433):
bash tools/mitm_up.sh
# или сразу на интеграцию на HA-хосте (<HA_IP>:54321):
TARGET_IP=<HA_IP> TARGET_PORT=54321 bash tools/mitm_up.sh

# снять правила/ARP (передать те же переменные и TARGET_IP/TARGET_PORT):
TARGET_IP=<HA_IP> TARGET_PORT=54321 bash tools/mitm_down.sh
```

- Для DNAT на OrangePi на ноутбуке уже работает `POSTROUTING MASQUERADE` для
  адреса хаба (`<HUB_IP>`), поэтому OrangePi видит источником ноутбука и отвечает обратно через
  conntrack (хаб видит ответ от `135.106.169.138:54321`).
- Root-команды скрипты выполняют через привилегированный docker-контейнер
  (`moby/buildkit:buildx-stable-1`, chroot `/host`), а не через `sudo`/`pkexec`.
- `arp_poison_hub.py` при SIGTERM сам восстанавливает ARP хаба;
  `mitm_down.sh` дополнительно запускает `arp_restore.py` и удаляет правила.
- После проверки обязательно убедиться, что правила и контейнер
  `cleverhub-arp-poison` удалены, `send_redirects=1`, хаб пингуется.

## Главные грабли

### 1. Старые conntrack-записи и NAT

`MASQUERADE`/`DNAT` применяются к **первому пакету соединения**. Если TCP-сессия
хаба с `:54321` установилась до добавления правила (или до перезапуска MITM),
её пакеты идут мимо NAT — ответы сервера идут к хабу напрямую через роутер, и в
дамп попадает только исходящий трафик хаба.

Лечение:
- перезагружать хаб после установки правил (он переподключается и попадает в
  новые правила), либо
- удалять conntrack-записи (`conntrack -D -s <HUB_IP>`), либо
- для уже идущего OTA не трогать соединение и добавить ARP poison роутера.

### 2. «Лишние байты» в OTA

Это не мусор, а байт-стаффинг `F3 01/02/03`. Наивный парсер по фиксированной
длине `1048` спотыкался на кадрах, где встречались `F1/F2/F3`, и терял чанки.
Правильный порядок: найти сырые `F1..F2`, снять стаффинг, проверить `dataLen`.

### 3. Смена версии для повторного OTA

Сервер не предлагает обновление, если хаб уже на 2.0.0.7. В handshake хаб
сообщает версию (`07 00 00 02` LE = 2.0.0.7). Прозрачный прокси может подменить
её на `00 00 00 02` (2.0.0.0), тогда сервер снова шлёт OTA. Так и был получен
полный образ после успешного обновления.

### 4. Root-операции: `sudo`/`pkexec` vs docker

`sudo` требует интерактивного пароля, `pkexec` в фоне часто возвращает
«Request dismissed». В проекте root-операции выполняются через
привилегированный docker-контейнер (пользователь в группе `docker`):

```bash
docker run --rm --privileged --net=host --pid=host -v /:/host \
  --entrypoint /usr/sbin/chroot moby/buildkit:buildx-stable-1 /host <command>
```

Для sysctl используется контейнерный `/sbin/sysctl` (busybox); для iptables,
python и tcpdump — бинарники хоста через chroot. На хосте есть предупреждение
о legacy-таблицах iptables, но правила `iptables` (nft) применяются корректно.

## Обязательная очистка после экспериментов

1. Убить `tcpdump`, MITM-прокси, ARP-poison процессы (проверить `pgrep -af`).
2. Удалить правила:
   - `PREROUTING ... DNAT ...:15433`;
   - `POSTROUTING ... MASQUERADE` для адресов телефона/хаба;
   - `FORWARD ... ACCEPT` для адресов телефона/хаба.
3. Восстановить ARP:
   - отправить хабу и телефону ARP-ответ с реальным MAC роутера
     `<ROUTER_MAC>`;
   - отправить роутеру ARP-ответ, что `<HUB_IP>` имеет реальный MAC
     `<HUB_WIFI_MAC>`;
   - удалить статический neighbor для `<HUB_IP>`, если ставили `nud permanent`.
4. Вернуть `send_redirects=1` на `all` и `<IFACE>`.
5. Проверить `ping` хаба/телефона и отсутствие лишних правил/процессов.
