#!/usr/bin/env python3
"""cleverhubd — локальный сервер-эмулятор облака CleverHub v3 / InHome.

Принимает TCP-подключение хаба (plain TCP, протокол с кадрированием
F1 ... F2 и байт-стаффингом F3), проходит handshake, поддерживает
keepalive, переводит Zigbee-подсистему хаба в RawMode и пробрасывает
сырые байты ZNP координатора CC2652P7 в PTY (и опционально в TCP-порт).

Использование:
    python3 cleverhubd.py --listen 0.0.0.0 --port 54321 \\
        --pty /tmp/ttyCleverHub

Затем Zigbee2MQTT/ZHA указывают serial.port = /tmp/ttyCleverHub
(adapter: zstack).

Протокол: см. docs/protocol-hub-tcp.md.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import pty
import secrets
import signal
import struct
import sys
import termios
import time
import tty
from dataclasses import dataclass
from typing import Callable, Iterable

# ---------------------------------------------------------------------------
# Константы протокола
# ---------------------------------------------------------------------------

FRAME_START = 0xF1
FRAME_END = 0xF2
FRAME_ESC = 0xF3

TYPE_HANDSHAKE_REPLY = 0x01
TYPE_HANDSHAKE = 0x02
TYPE_KEEPALIVE = 0x05
TYPE_SUBSYSTEM = 0x14

SUBSYS_ZIGBEE = 0x03
SUBSYS_BUTTON = 0x05
SUBSYS_SYSTEM = 0x07

BCMD_BUTTON_EVENT = 0x00
BUTTON_SINGLE = 0x01
BUTTON_LONG = 0x02
BUTTON_EVENTS = {BUTTON_SINGLE: "single", BUTTON_LONG: "long"}

ZCMD_SEND_UART = 0x00
ZCMD_COORDINATOR_INFO = 0x0E
ZCMD_RAWMODE = 0x17
ZCMD_VERSION = 0x18

HEADER_SIZE = 10  # totalLen(2) dataLen(2) flags(1) seq(4) type(1)
MIN_TOTAL_LEN = 12  # 10 байт заголовка + F1 + F2

log = logging.getLogger("cleverhubd")


# ---------------------------------------------------------------------------
# Кодек кадров
# ---------------------------------------------------------------------------


def escape(data: bytes) -> bytes:
    """Байт-стаффинг: F1/F2/F3 -> F3 01/02/03."""
    out = bytearray()
    for b in data:
        if b == FRAME_START:
            out += b"\xf3\x01"
        elif b == FRAME_END:
            out += b"\xf3\x02"
        elif b == FRAME_ESC:
            out += b"\xf3\x03"
        else:
            out.append(b)
    return bytes(out)


def unescape(data: bytes) -> bytes:
    """Снятие байт-стаффинга."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        b = data[i]
        if b == FRAME_ESC and i + 1 < n:
            nxt = data[i + 1]
            if nxt == 0x01:
                out.append(FRAME_START)
            elif nxt == 0x02:
                out.append(FRAME_END)
            elif nxt == 0x03:
                out.append(FRAME_ESC)
            else:
                out.append(nxt)
            i += 2
        else:
            out.append(b)
            i += 1
    return bytes(out)


@dataclass
class Frame:
    """Разобранный кадр: U после снятия стаффинга."""

    raw: bytes  # U целиком (начиная с totalLen)
    total_len: int
    data_len: int
    flags: int
    seq: int
    msg_type: int
    payload: bytes

    @property
    def subsystem(self) -> int | None:
        if self.msg_type == TYPE_SUBSYSTEM and self.payload:
            return self.payload[0]
        return None

    @property
    def sub_body(self) -> bytes | None:
        """Тело подсистемы (после subsystem + subLen)."""
        if self.msg_type != TYPE_SUBSYSTEM or len(self.payload) < 3:
            return None
        sub_len = struct.unpack_from("<H", self.payload, 1)[0]
        body = self.payload[3 : 3 + sub_len]
        if len(body) != sub_len:
            return None
        return body

    def subsystem_command(self) -> tuple[int, bytes] | None:
        """(cmd, payload) для type=0x14: body = cmd | len16 | payload."""
        body = self.sub_body
        if not body or len(body) < 3:
            return None
        cmd = body[0]
        plen = struct.unpack_from("<H", body, 1)[0]
        payload = body[3 : 3 + plen]
        if len(payload) != plen:
            return None
        return cmd, payload

    def zigbee_command(self) -> tuple[int, bytes] | None:
        """(cmd, payload) для subsystem=0x03."""
        if self.subsystem != SUBSYS_ZIGBEE:
            return None
        return self.subsystem_command()

    def button_event(self) -> str | None:
        """Событие кнопки (subsystem=0x05, cmd=0): single/long."""
        if self.subsystem != SUBSYS_BUTTON:
            return None
        z = self.subsystem_command()
        if z is None:
            return None
        cmd, payload = z
        if cmd != BCMD_BUTTON_EVENT or not payload:
            return None
        return BUTTON_EVENTS.get(payload[0], f"unknown:{payload[0]:02x}")

    def __str__(self) -> str:  # для логов
        extra = ""
        z = self.zigbee_command()
        if z is not None:
            extra = f" zigbee_cmd=0x{z[0]:02x} zpay={len(z[1])}B"
        elif self.msg_type == TYPE_SUBSYSTEM:
            ev = self.button_event()
            if ev is not None:
                extra = f" button={ev}"
            else:
                extra = f" subsys=0x{self.subsystem or 0:02x} body={len(self.sub_body or b'')}B"
        return (
            f"type=0x{self.msg_type:02x} seq={self.seq} flags={self.flags} "
            f"totalLen={self.total_len} dataLen={self.data_len} "
            f"payload={len(self.payload)}B{extra}"
        )


def parse_u(u: bytes) -> Frame:
    """Разобрать U (между F1 и F2, без стаффинга)."""
    if len(u) < HEADER_SIZE:
        raise ValueError(f"слишком короткий кадр: {len(u)} байт")
    total_len, data_len, flags = struct.unpack_from("<HHB", u, 0)
    seq = struct.unpack_from("<I", u, 5)[0]
    msg_type = u[9]
    payload = u[HEADER_SIZE:]
    if total_len != len(u) + 2:
        raise ValueError(
            f"totalLen={total_len}, ожидалось {len(u) + 2} (len(U)={len(u)})"
        )
    if data_len != total_len - 12:
        raise ValueError(
            f"bad dataLength={data_len}, ожидалось {total_len - 12}"
        )
    return Frame(u, total_len, data_len, flags, seq, msg_type, payload)


def build_u(
    seq: int,
    msg_type: int,
    payload: bytes = b"",
    flags: int = 0,
) -> bytes:
    """Собрать U (без F1/F2 и без стаффинга)."""
    total_len = MIN_TOTAL_LEN + len(payload)
    data_len = total_len - 12  # == len(payload)
    header = struct.pack("<HHBI", total_len, data_len, flags, seq)
    return header + bytes([msg_type]) + payload


def encode_frame(
    seq: int,
    msg_type: int,
    payload: bytes = b"",
    flags: int = 0,
) -> bytes:
    """Собрать полный кадр F1 <escaped U> F2."""
    u = build_u(seq, msg_type, payload, flags)
    return bytes([FRAME_START]) + escape(u) + bytes([FRAME_END])


def subsystem_payload(subsystem: int, body: bytes) -> bytes:
    return bytes([subsystem]) + struct.pack("<H", len(body)) + body


def encode_subsystem(seq: int, subsystem: int, body: bytes) -> bytes:
    return encode_frame(seq, TYPE_SUBSYSTEM, subsystem_payload(subsystem, body))


def zigbee_body(cmd: int, payload: bytes = b"") -> bytes:
    return bytes([cmd]) + struct.pack("<H", len(payload)) + payload


def encode_zigbee(seq: int, cmd: int, payload: bytes = b"") -> bytes:
    return encode_subsystem(seq, SUBSYS_ZIGBEE, zigbee_body(cmd, payload))


def encode_send_uart(seq: int, raw: bytes) -> bytes:
    """cmd=0x00 sendDataToUart: payload = <u16 rawLen><raw>."""
    return encode_zigbee(seq, ZCMD_SEND_UART, struct.pack("<H", len(raw)) + raw)


def encode_rawmode(seq: int, value: int) -> bytes:
    """cmd=0x17 RawMode: body = 17 01 00 <value> (payloadLen=1)."""
    return encode_zigbee(seq, ZCMD_RAWMODE, bytes([value & 0xFF]))


def encode_handshake_reply(token: bytes, seq: int = 0) -> bytes:
    """type=0x01: payload = 01 00 00 00 <16-байтный токен>."""
    if len(token) != 16:
        raise ValueError(f"токен должен быть 16 байт, получено {len(token)}")
    return encode_frame(seq, TYPE_HANDSHAKE_REPLY, b"\x01\x00\x00\x00" + token)


def encode_keepalive(seq: int, msg_type: int = TYPE_KEEPALIVE) -> bytes:
    return encode_frame(seq, msg_type, b"\x01")


def encode_system_ping(seq: int) -> bytes:
    """type=0x14, subsystem=0x07, body=00 01 00 00 (как реальный сервер)."""
    return encode_subsystem(seq, SUBSYS_SYSTEM, b"\x00\x01\x00\x00")


def parse_send_uart_payload(payload: bytes) -> bytes | None:
    """Из payload команды 0x00 вырезать сырые байты ZNP."""
    if len(payload) < 2:
        return None
    raw_len = struct.unpack_from("<H", payload, 0)[0]
    raw = payload[2 : 2 + raw_len]
    if len(raw) != raw_len:
        return None
    return raw


# ---------------------------------------------------------------------------
# Потоковый декодер кадров
# ---------------------------------------------------------------------------


class FrameDecoder:
    """Инкрементальный декодер потока байт -> Frame."""

    def __init__(self, on_frame: Callable[[Frame], None] | None = None):
        self._buf = bytearray()
        self.on_frame = on_frame
        self.errors = 0

    def feed(self, data: bytes) -> list[Frame]:
        self._buf += data
        frames: list[Frame] = []
        while True:
            start = self._buf.find(FRAME_START)
            if start < 0:
                # мусор до следующего F1
                if len(self._buf) > 1:
                    log.debug("drop %d байт вне кадра", len(self._buf))
                self._buf.clear()
                break
            if start > 0:
                log.debug("drop %d байт до F1", start)
                del self._buf[:start]
            if len(self._buf) < 4:
                break
            total_len = self._buf[1] | (self._buf[2] << 8)
            if total_len < MIN_TOTAL_LEN or total_len > 65535:
                log.debug("некорректный totalLen=%d, пропуск F1", total_len)
                self.errors += 1
                del self._buf[:1]
                continue
            # Ищем конец кадра: после F1 должно быть total_len-2 байт U
            # (после снятия стаффинга) и затем F2.
            i = 1
            u = bytearray()
            needed = total_len - 2
            complete = False
            need_more = False
            bad = False
            while i < len(self._buf):
                b = self._buf[i]
                if b == FRAME_ESC:
                    if i + 1 >= len(self._buf):
                        need_more = True
                        break  # ждём второй байт escape-последовательности
                    nxt = self._buf[i + 1]
                    if nxt == 0x01:
                        u.append(FRAME_START)
                    elif nxt == 0x02:
                        u.append(FRAME_END)
                    elif nxt == 0x03:
                        u.append(FRAME_ESC)
                    else:
                        log.debug("неизвестный escape F3 %02x", nxt)
                        u.append(nxt)
                    i += 2
                elif b == FRAME_END:
                    # F2 раньше времени — кадр битый
                    bad = True
                    break
                else:
                    u.append(b)
                    i += 1
                if len(u) == needed:
                    # дальше должен идти F2 (возможно, ещё не пришёл)
                    if i < len(self._buf):
                        if self._buf[i] == FRAME_END:
                            complete = True
                            i += 1
                        else:
                            log.debug(
                                "ожидался F2 после U, получено %02x",
                                self._buf[i],
                            )
                    else:
                        need_more = True
                    break
            if complete:
                del self._buf[:i]
                try:
                    frame = parse_u(bytes(u))
                except ValueError as exc:
                    self.errors += 1
                    log.warning("битый кадр: %s; U=%s", exc, bytes(u).hex())
                    continue
                frames.append(frame)
                if self.on_frame is not None:
                    self.on_frame(frame)
                continue
            if need_more:
                break  # ждём ещё данных
            if bad or len(u) >= needed:
                # кадр не завершён корректно (битый F2 / мусор) — ресинхронизация
                self.errors += 1
                log.debug("ресинхронизация после битого кадра")
                del self._buf[:1]
                continue
            break  # ждём ещё данных
        return frames


# ---------------------------------------------------------------------------
# PTY-мост
# ---------------------------------------------------------------------------


class PtyBridge:
    """Создаёт PTY и связывает его master с активной сессией хаба."""

    def __init__(self, link_path: str | None = None, mode: int = 0o660):
        self.master_fd, self.slave_fd = pty.openpty()
        tty.setraw(self.slave_fd)
        # Отключаем эхо/переводы строк на всякий случай
        attrs = termios.tcgetattr(self.slave_fd)
        attrs[3] &= ~(termios.ECHO | termios.ICANON | termios.ISIG | termios.IEXTEN)
        attrs[0] &= ~(termios.ICRNL | termios.INLCR | termios.IGNCR | termios.IXON)
        attrs[1] &= ~termios.OPOST
        termios.tcsetattr(self.slave_fd, termios.TCSANOW, attrs)
        self.slave_name = os.ttyname(self.slave_fd)
        self.link_path = link_path
        os.set_blocking(self.master_fd, False)
        if link_path:
            try:
                if os.path.islink(link_path) or os.path.exists(link_path):
                    os.unlink(link_path)
            except FileNotFoundError:
                pass
            os.symlink(self.slave_name, link_path)
            try:
                os.chmod(self.slave_name, mode)
            except OSError:
                pass
        self._loop: asyncio.AbstractEventLoop | None = None
        self._on_data: Callable[[bytes], None] | None = None
        self._closed = False

    def start(
        self,
        loop: asyncio.AbstractEventLoop,
        on_data: Callable[[bytes], None],
    ) -> None:
        self._loop = loop
        self._on_data = on_data
        loop.add_reader(self.master_fd, self._readable)

    def _readable(self) -> None:
        try:
            data = os.read(self.master_fd, 4096)
        except BlockingIOError:
            return
        except OSError as exc:
            # EIO бывает, когда slave-сторона ещё не открыта
            log.debug("pty read: %s", exc)
            return
        if data and self._on_data is not None:
            self._on_data(data)

    def write(self, data: bytes) -> None:
        if not data or self._closed:
            return
        try:
            os.write(self.master_fd, data)
        except BlockingIOError:
            log.warning("pty: буфер переполнен, теряю %d байт", len(data))
        except OSError as exc:
            log.debug("pty write: %s", exc)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._loop is not None:
            try:
                self._loop.remove_reader(self.master_fd)
            except Exception:
                pass
        if self.link_path:
            try:
                if os.path.islink(self.link_path):
                    os.unlink(self.link_path)
            except OSError:
                pass
        for fd in (self.master_fd, self.slave_fd):
            try:
                os.close(fd)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Сессия хаба
# ---------------------------------------------------------------------------


class HubSession:
    def __init__(
        self,
        server: "CleverHubServer",
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ):
        self.server = server
        self.reader = reader
        self.writer = writer
        peer = writer.get_extra_info("peername")
        self.peer = f"{peer[0]}:{peer[1]}" if peer else "?"
        self.decoder = FrameDecoder()
        self.seq = 0
        self.handshaken = False
        # Сервер сам генерирует токен и шлёт его хабу сразу после connect
        # (type=0x01); хаб отвечает type=0x02 с эхом токена.
        self.token: bytes = secrets.token_bytes(16)
        self.rawmode = False
        self.closed = False
        self.tasks: list[asyncio.Task] = []
        self.last_hub_frame = time.monotonic()

    def next_seq(self) -> int:
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        return self.seq

    def send(self, data: bytes) -> None:
        if self.closed:
            return
        log.debug("S->H %s", data.hex())
        try:
            self.writer.write(data)
        except Exception as exc:
            log.debug("send fail: %s", exc)

    async def flush(self) -> None:
        if self.closed:
            return
        try:
            await self.writer.drain()
        except Exception:
            pass

    def send_zigbee(self, cmd: int, payload: bytes = b"", seq: int | None = None) -> None:
        self.send(encode_zigbee(self.next_seq() if seq is None else seq, cmd, payload))

    def send_raw(self, raw: bytes) -> None:
        """Обернуть сырые байты ZNP в cmd=0x00 и отправить хабу."""
        self.send(encode_send_uart(self.next_seq(), raw))

    def send_rawmode(self, value: int) -> None:
        self.send(encode_rawmode(self.next_seq(), value))

    def enter_rawmode(self) -> None:
        if self.rawmode:
            return
        log.info("[%s] вход в RawMode (cmd=0x17 value=1)", self.peer)
        self.send_rawmode(1)
        self.rawmode = True
        self.server.attach_session(self)

    def leave_rawmode(self) -> None:
        if not self.rawmode:
            return
        log.info("[%s] выход из RawMode", self.peer)
        self.send_rawmode(0)
        self.rawmode = False
        self.server.detach_session(self)

    # --- обработка входящих кадров ---

    def handle_frame(self, frame: Frame) -> None:
        self.last_hub_frame = time.monotonic()
        log.info("[%s] H->S %s", self.peer, frame)
        log.debug("[%s] H->S raw %s", self.peer, frame.raw.hex())

        if frame.msg_type == TYPE_HANDSHAKE:
            self.handle_handshake(frame)
            return

        if not self.handshaken:
            log.debug("[%s] кадр до handshake, игнорирую", self.peer)
            return

        if frame.msg_type == TYPE_KEEPALIVE:
            # Отвечаем keepalive с тем же seq
            self.send(encode_keepalive(frame.seq, TYPE_KEEPALIVE))
            return

        if frame.msg_type == TYPE_SUBSYSTEM:
            self.handle_subsystem(frame)
            return

        if frame.msg_type == TYPE_HANDSHAKE_REPLY:
            log.debug("[%s] type 0x01 от хаба", self.peer)
            return

        log.info("[%s] неизвестный тип 0x%02x (%d байт)", self.peer, frame.msg_type, len(frame.payload))

    def handle_handshake(self, frame: Frame) -> None:
        if len(frame.payload) < 32:
            log.warning("[%s] handshake слишком короткий: %d", self.peer, len(frame.payload))
            return
        # В U токен лежит в U[18:34] => в payload (U[10:]) это payload[8:24]
        token = frame.payload[8:24]
        uuid = frame.payload[24:40]
        if token != self.token:
            log.warning(
                "[%s] handshake: токен хаба %s не совпадает с выданным %s",
                self.peer,
                token.hex(),
                self.token.hex(),
            )
        self.handshaken = True
        log.info(
            "[%s] handshake: токен=%s UUID=%s",
            self.peer,
            token.hex(),
            uuid.hex(),
        )
        # Реальный сервер сразу шлёт ack type=0x02 data=01
        self.send(encode_keepalive(frame.seq, TYPE_HANDSHAKE))
        # и системный кадр subsystem=0x07 body=00 01 00 00
        self.send(encode_system_ping(self.next_seq()))

        # запускаем фоновые задачи
        self.tasks.append(asyncio.create_task(self.keepalive_loop()))
        if self.server.rawmode_enabled:
            self.tasks.append(asyncio.create_task(self.rawmode_loop()))

    def handle_subsystem(self, frame: Frame) -> None:
        sub = frame.subsystem
        if sub == SUBSYS_ZIGBEE:
            z = frame.zigbee_command()
            if z is None:
                log.warning("[%s] некорректная zigbee-команда", self.peer)
                return
            cmd, payload = z
            if cmd == ZCMD_SEND_UART:
                raw = parse_send_uart_payload(payload)
                if raw is None:
                    log.warning("[%s] sendDataToUart: битый payload %s", self.peer, payload.hex())
                    return
                log.info("[%s] ZNP H->C %d байт: %s", self.peer, len(raw), raw.hex())
                self.server.write_to_znp(raw)
            elif cmd == ZCMD_COORDINATOR_INFO:
                ieee = payload[:8]
                log.info("[%s] coordinatorInfo IEEE=%s", self.peer, ieee[::-1].hex())
            elif cmd == ZCMD_VERSION:
                log.info("[%s] версия/инфо хаба: %r", self.peer, payload)
            elif cmd == ZCMD_RAWMODE:
                log.info("[%s] RawMode-команда от хаба: %s", self.peer, payload.hex())
            else:
                log.info(
                    "[%s] zigbee cmd=0x%02x payload=%s",
                    self.peer,
                    cmd,
                    payload.hex(),
                )
            # ВАЖНО: type=0x02 data=01 — это запрос сервера «пришли
            # coordinatorInfo/версию», а не ack. Отвечать им на каждый
            # входящий кадр нельзя: хаб уходит в бесконечный цикл
            # coordinatorInfo/version. Сервер шлёт его один раз после handshake.
            return
        if sub == SUBSYS_BUTTON:
            ev = frame.button_event()
            if ev is None:
                log.warning(
                    "[%s] некорректное событие кнопки: %s",
                    self.peer,
                    (frame.sub_body or b"").hex(),
                )
                return
            log.info("[%s] НАЖАТИЕ КНОПКИ: %s", self.peer, ev)
            return
        log.info(
            "[%s] subsystem=0x%02x body=%s",
            self.peer,
            sub or 0,
            (frame.sub_body or b"").hex(),
        )

    # --- фоновые задачи ---

    async def keepalive_loop(self) -> None:
        interval = self.server.keepalive_interval
        try:
            while not self.closed:
                await asyncio.sleep(interval)
                if self.closed:
                    break
                self.send(encode_keepalive(self.next_seq(), TYPE_KEEPALIVE))
                await self.flush()
        except asyncio.CancelledError:
            pass

    async def rawmode_loop(self) -> None:
        try:
            await asyncio.sleep(self.server.rawmode_delay)
            if not self.closed and self.handshaken:
                self.enter_rawmode()
        except asyncio.CancelledError:
            pass

    # --- основной цикл ---

    async def run(self) -> None:
        log.info("[%s] подключение хаба", self.peer)
        try:
            # Сервер инициирует handshake: шлёт type=0x01 со случайным токеном
            self.send(encode_handshake_reply(self.token, seq=0))
            await self.flush()
            while not self.closed:
                data = await self.reader.read(65536)
                if not data:
                    break
                log.debug("[%s] H->S bytes %s", self.peer, data.hex())
                for frame in self.decoder.feed(data):
                    self.handle_frame(frame)
                await self.flush()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            log.warning("[%s] ошибка сессии: %s", self.peer, exc)
        finally:
            await self.close()

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self.rawmode:
            self.rawmode = False
            self.server.detach_session(self)
        for task in self.tasks:
            task.cancel()
        self.tasks.clear()
        try:
            self.writer.close()
        except Exception:
            pass
        log.info("[%s] сессия закрыта", self.peer)


# ---------------------------------------------------------------------------
# Сервер
# ---------------------------------------------------------------------------


class CleverHubServer:
    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 54321,
        pty_path: str | None = "/tmp/ttyCleverHub",
        rawmode_enabled: bool = True,
        rawmode_delay: float = 1.0,
        keepalive_interval: float = 5.0,
        znp_tcp_port: int | None = None,
    ):
        self.host = host
        self.port = port
        self.rawmode_enabled = rawmode_enabled
        self.rawmode_delay = rawmode_delay
        self.keepalive_interval = keepalive_interval
        self.znp_tcp_port = znp_tcp_port
        self.pty = PtyBridge(pty_path) if pty_path else None
        self.session: HubSession | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: asyncio.AbstractServer | None = None
        self._znp_server: asyncio.AbstractServer | None = None
        self._znp_clients: set[asyncio.StreamWriter] = set()

    # --- мост к ZNP ---

    def attach_session(self, session: HubSession) -> None:
        if self.session is not None and self.session is not session:
            log.warning("заменяю активную сессию хаба")
            old = self.session
            old.rawmode = False
            old.closed = True
        self.session = session
        if self.pty is not None and self._loop is not None:
            try:
                self._loop.remove_reader(self.pty.master_fd)
            except Exception:
                pass
            self.pty.start(self._loop, self._znp_to_hub)
        log.info("ZNP-мост подключён к сессии %s", session.peer)

    def detach_session(self, session: HubSession) -> None:
        if self.session is session:
            self.session = None
            if self.pty is not None and self._loop is not None:
                try:
                    self._loop.remove_reader(self.pty.master_fd)
                except Exception:
                    pass
            log.info("ZNP-мост отключён от сессии %s", session.peer)

    def write_to_znp(self, raw: bytes) -> None:
        if self.pty is not None:
            self.pty.write(raw)
        for writer in list(self._znp_clients):
            try:
                writer.write(raw)
            except Exception:
                self._znp_clients.discard(writer)

    def _znp_to_hub(self, raw: bytes) -> None:
        log.info("ZNP C->H %d байт: %s", len(raw), raw.hex())
        if self.session is not None and not self.session.closed:
            self.session.send_raw(raw)
        for writer in list(self._znp_clients):
            try:
                writer.write(raw)
            except Exception:
                self._znp_clients.discard(writer)

    # --- TCP для ZNP (ser2net-стиль) ---

    async def _handle_znp_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        peer = writer.get_extra_info("peername")
        log.info("ZNP TCP-клиент подключён: %s", peer)
        self._znp_clients.add(writer)
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                log.info("ZNP C->H %d байт: %s", len(data), data.hex())
                if self.session is not None and not self.session.closed:
                    self.session.send_raw(data)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            log.debug("ZNP TCP-клиент: %s", exc)
        finally:
            self._znp_clients.discard(writer)
            try:
                writer.close()
            except Exception:
                pass
            log.info("ZNP TCP-клиент отключён: %s", peer)

    # --- приём хаба ---

    async def _handle_hub(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        session = HubSession(self, reader, writer)
        if self.session is not None and not self.session.closed:
            log.warning("новое подключение хаба при активной сессии; закрываю старую")
            await self.session.close()
        self.session = session
        await session.run()
        if self.session is session:
            self.session = None

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        if self.pty is not None:
            log.info("PTY для ZNP: %s -> %s", self.pty.link_path, self.pty.slave_name)
        self._server = await asyncio.start_server(
            self._handle_hub, self.host, self.port
        )
        addrs = ", ".join(str(s.getsockname()) for s in self._server.sockets)
        log.info("слушаю TCP %s (RawMode=%s)", addrs, self.rawmode_enabled)
        if self.znp_tcp_port is not None:
            self._znp_server = await asyncio.start_server(
                self._handle_znp_client, self.host, self.znp_tcp_port
            )
            zaddrs = ", ".join(str(s.getsockname()) for s in self._znp_server.sockets)
            log.info("ZNP TCP-мост слушает %s", zaddrs)

    async def stop(self) -> None:
        if self.session is not None:
            await self.session.close()
        for srv in (self._server, self._znp_server):
            if srv is not None:
                srv.close()
                await srv.wait_closed()
        for writer in list(self._znp_clients):
            try:
                writer.close()
            except Exception:
                pass
        if self.pty is not None:
            self.pty.close()

    async def serve_forever(self) -> None:
        await self.start()
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass
        try:
            await stop.wait()
        finally:
            log.info("останавливаюсь...")
            await self.stop()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Локальный сервер-эмулятор облака CleverHub v3"
    )
    parser.add_argument("--listen", default="0.0.0.0", help="адрес прослушивания")
    parser.add_argument("--port", type=int, default=54321, help="TCP-порт для хаба")
    parser.add_argument(
        "--pty",
        default="/tmp/ttyCleverHub",
        help="путь symlink на PTY для ZHA/Z2M (пустая строка — не создавать)",
    )
    parser.add_argument(
        "--no-rawmode",
        action="store_true",
        help="не переводить хаб в RawMode (только handshake/keepalive)",
    )
    parser.add_argument(
        "--rawmode-delay",
        type=float,
        default=1.0,
        help="задержка перед входом в RawMode после handshake, с",
    )
    parser.add_argument(
        "--keepalive",
        type=float,
        default=5.0,
        help="интервал keepalive сервера, с",
    )
    parser.add_argument(
        "--znp-tcp-port",
        type=int,
        default=None,
        help="доп. TCP-порт для сырого ZNP (ser2net-стиль)",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )

    server = CleverHubServer(
        host=args.listen,
        port=args.port,
        pty_path=args.pty or None,
        rawmode_enabled=not args.no_rawmode,
        rawmode_delay=args.rawmode_delay,
        keepalive_interval=args.keepalive,
        znp_tcp_port=args.znp_tcp_port,
    )
    try:
        asyncio.run(server.serve_forever())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
