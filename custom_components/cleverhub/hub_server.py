"""Ядро локального сервера CleverHub (без зависимостей от Home Assistant).

Протокол описан в docs/protocol-hub-tcp.md:
  * кадры F1 ... F2 с байт-стаффингом F3 01/02/03;
  * handshake инициирует сервер (type 0x01 с токеном), хаб отвечает type 0x02;
  * keepalive type 0x05;
  * subsystem 0x03 Zigbee: cmd 0x17 RawMode, cmd 0x00 sendDataToUart;
  * сырые байты ZNP пробрасываются в TCP-порт для ZHA (socket://).
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import struct
import time
from dataclasses import dataclass, field
from typing import Callable

_LOGGER = logging.getLogger(__name__)

FRAME_START = 0xF1
FRAME_END = 0xF2
FRAME_ESC = 0xF3

TYPE_HANDSHAKE_REPLY = 0x01
TYPE_HANDSHAKE = 0x02
TYPE_KEEPALIVE = 0x05
TYPE_SUBSYSTEM = 0x14

SUBSYS_LED = 0x02
SUBSYS_ZIGBEE = 0x03
SUBSYS_BUTTON = 0x05
SUBSYS_SYSTEM = 0x07

LCMD_SET_ONOFF = 0x00
LCMD_SET_DUTY = 0x01
LCMD_SET_SPEED = 0x02
LED_MAX_DUTY = 0x2FF
LED_INDEX = {"red": 1, "green": 2, "blue": 3}

BCMD_BUTTON_EVENT = 0x00
BUTTON_SINGLE = 0x01
BUTTON_LONG = 0x02
BUTTON_EVENTS = {BUTTON_SINGLE: "single", BUTTON_LONG: "long"}

ZCMD_SEND_UART = 0x00
ZCMD_COORDINATOR_INFO = 0x0E
ZCMD_RAWMODE = 0x17
ZCMD_VERSION = 0x18

HEADER_SIZE = 10
MIN_TOTAL_LEN = 12


# ---------------------------------------------------------------------------
# Кодек
# ---------------------------------------------------------------------------


def escape(data: bytes) -> bytes:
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
    raw: bytes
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
        if self.msg_type != TYPE_SUBSYSTEM or len(self.payload) < 3:
            return None
        sub_len = struct.unpack_from("<H", self.payload, 1)[0]
        body = self.payload[3 : 3 + sub_len]
        if len(body) != sub_len:
            return None
        return body

    def subsystem_command(self) -> tuple[int, bytes] | None:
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
        if self.subsystem != SUBSYS_ZIGBEE:
            return None
        return self.subsystem_command()

    def button_event(self) -> str | None:
        if self.subsystem != SUBSYS_BUTTON:
            return None
        z = self.subsystem_command()
        if z is None:
            return None
        cmd, payload = z
        if cmd != BCMD_BUTTON_EVENT or not payload:
            return None
        return BUTTON_EVENTS.get(payload[0], f"unknown:{payload[0]:02x}")


def parse_u(u: bytes) -> Frame:
    if len(u) < HEADER_SIZE:
        raise ValueError(f"слишком короткий кадр: {len(u)} байт")
    total_len, data_len, flags = struct.unpack_from("<HHB", u, 0)
    seq = struct.unpack_from("<I", u, 5)[0]
    msg_type = u[9]
    payload = u[HEADER_SIZE:]
    if total_len != len(u) + 2:
        raise ValueError(
            f"totalLen={total_len}, ожидалось {len(u) + 2}"
        )
    if data_len != total_len - 12:
        raise ValueError(f"bad dataLength={data_len}, ожидалось {total_len - 12}")
    return Frame(u, total_len, data_len, flags, seq, msg_type, payload)


def build_u(seq: int, msg_type: int, payload: bytes = b"", flags: int = 0) -> bytes:
    total_len = MIN_TOTAL_LEN + len(payload)
    data_len = total_len - 12
    return struct.pack("<HHBI", total_len, data_len, flags, seq) + bytes([msg_type]) + payload


def encode_frame(seq: int, msg_type: int, payload: bytes = b"", flags: int = 0) -> bytes:
    u = build_u(seq, msg_type, payload, flags)
    return bytes([FRAME_START]) + escape(u) + bytes([FRAME_END])


def encode_subsystem(seq: int, subsystem: int, body: bytes) -> bytes:
    payload = bytes([subsystem]) + struct.pack("<H", len(body)) + body
    return encode_frame(seq, TYPE_SUBSYSTEM, payload)


def encode_zigbee(seq: int, cmd: int, payload: bytes = b"") -> bytes:
    body = bytes([cmd]) + struct.pack("<H", len(payload)) + payload
    return encode_subsystem(seq, SUBSYS_ZIGBEE, body)


def encode_send_uart(seq: int, raw: bytes) -> bytes:
    return encode_zigbee(seq, ZCMD_SEND_UART, struct.pack("<H", len(raw)) + raw)


def encode_rawmode(seq: int, value: int) -> bytes:
    return encode_zigbee(seq, ZCMD_RAWMODE, bytes([value & 0xFF]))


def encode_handshake_reply(token: bytes, seq: int = 0) -> bytes:
    return encode_frame(seq, TYPE_HANDSHAKE_REPLY, b"\x01\x00\x00\x00" + token)


def encode_keepalive(seq: int, msg_type: int = TYPE_KEEPALIVE) -> bytes:
    return encode_frame(seq, msg_type, b"\x01")


def encode_system_ping(seq: int) -> bytes:
    return encode_subsystem(seq, SUBSYS_SYSTEM, b"\x00\x01\x00\x00")


def parse_send_uart_payload(payload: bytes) -> bytes | None:
    if len(payload) < 2:
        return None
    raw_len = struct.unpack_from("<H", payload, 0)[0]
    raw = payload[2 : 2 + raw_len]
    if len(raw) != raw_len:
        return None
    return raw


class FrameDecoder:
    """Инкрементальный декодер потока байт -> Frame."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self.errors = 0

    def feed(self, data: bytes) -> list[Frame]:
        self._buf += data
        frames: list[Frame] = []
        while True:
            start = self._buf.find(FRAME_START)
            if start < 0:
                if len(self._buf) > 1:
                    _LOGGER.debug("drop %d байт вне кадра", len(self._buf))
                self._buf.clear()
                break
            if start > 0:
                del self._buf[:start]
            if len(self._buf) < 4:
                break
            total_len = self._buf[1] | (self._buf[2] << 8)
            if total_len < MIN_TOTAL_LEN or total_len > 65535:
                self.errors += 1
                del self._buf[:1]
                continue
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
                        break
                    nxt = self._buf[i + 1]
                    if nxt == 0x01:
                        u.append(FRAME_START)
                    elif nxt == 0x02:
                        u.append(FRAME_END)
                    elif nxt == 0x03:
                        u.append(FRAME_ESC)
                    else:
                        u.append(nxt)
                    i += 2
                elif b == FRAME_END:
                    bad = True
                    break
                else:
                    u.append(b)
                    i += 1
                if len(u) == needed:
                    if i < len(self._buf):
                        if self._buf[i] == FRAME_END:
                            complete = True
                            i += 1
                    else:
                        need_more = True
                    break
            if complete:
                del self._buf[:i]
                try:
                    frames.append(parse_u(bytes(u)))
                except ValueError as exc:
                    self.errors += 1
                    _LOGGER.debug("битый кадр: %s", exc)
                continue
            if need_more:
                break
            if bad or len(u) >= needed:
                self.errors += 1
                del self._buf[:1]
                continue
            break
        return frames


# ---------------------------------------------------------------------------
# Состояние и сервер
# ---------------------------------------------------------------------------


@dataclass
class HubState:
    """Снимок состояния сервера для сенсоров HA."""

    server_running: bool = False
    hub_connected: bool = False
    handshaken: bool = False
    rawmode: bool = False
    hub_peer: str | None = None
    coordinator_ieee: str | None = None
    hub_version: str | None = None
    hub_uuid: str | None = None
    znp_client_connected: bool = False
    znp_client_peer: str | None = None
    znp_rx_bytes: int = 0
    znp_tx_bytes: int = 0
    hub_reconnects: int = 0
    last_seen: float | None = None
    last_error: str | None = None
    sessions: int = 0
    last_button_event: str | None = None
    last_button_time: float | None = None
    button_single_count: int = 0
    button_long_count: int = 0
    leds_enabled: bool = True
    led_rgb: tuple[int, int, int] = (0, 255, 0)
    led_brightness: int = 255


class HubSession:
    def __init__(self, server: "HubServer", reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.server = server
        self.reader = reader
        self.writer = writer
        peer = writer.get_extra_info("peername")
        self.peer = f"{peer[0]}:{peer[1]}" if peer else "?"
        self.decoder = FrameDecoder()
        self.seq = 0
        self.handshaken = False
        self.token = secrets.token_bytes(16)
        self.rawmode = False
        self.closed = False
        self.tasks: list[asyncio.Task] = []

    def next_seq(self) -> int:
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        return self.seq

    def send(self, data: bytes) -> None:
        if self.closed:
            return
        try:
            self.writer.write(data)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("send fail: %s", exc)

    async def flush(self) -> None:
        if self.closed:
            return
        try:
            await self.writer.drain()
        except Exception:  # noqa: BLE001
            pass

    def send_raw(self, raw: bytes) -> None:
        self.send(encode_send_uart(self.next_seq(), raw))

    def enter_rawmode(self) -> None:
        if self.rawmode:
            return
        _LOGGER.info("Вход в RawMode (cmd=0x17 value=1) [%s]", self.peer)
        self.send(encode_rawmode(self.next_seq(), 1))
        self.rawmode = True
        self.server._update_state(rawmode=True)

    def leave_rawmode(self) -> None:
        if not self.rawmode:
            return
        _LOGGER.info("Выход из RawMode [%s]", self.peer)
        self.send(encode_rawmode(self.next_seq(), 0))
        self.rawmode = False
        self.server._update_state(rawmode=False)

    def handle_frame(self, frame: Frame) -> None:
        self.server._update_state(last_seen=time.time())
        if frame.msg_type == TYPE_HANDSHAKE:
            self._handle_handshake(frame)
            return
        if not self.handshaken:
            _LOGGER.debug("кадр до handshake, игнорирую [%s]", self.peer)
            return
        if frame.msg_type == TYPE_KEEPALIVE:
            self.send(encode_keepalive(frame.seq, TYPE_KEEPALIVE))
            return
        if frame.msg_type == TYPE_SUBSYSTEM:
            self._handle_subsystem(frame)
            return
        _LOGGER.debug("неизвестный тип 0x%02x [%s]", frame.msg_type, self.peer)

    def _handle_handshake(self, frame: Frame) -> None:
        if len(frame.payload) < 40:
            _LOGGER.warning("handshake слишком короткий: %d", len(frame.payload))
            return
        token = frame.payload[8:24]
        uuid = frame.payload[24:40]
        if token != self.token:
            _LOGGER.warning(
                "токен хаба %s не совпадает с выданным %s",
                token.hex(),
                self.token.hex(),
            )
        self.handshaken = True
        _LOGGER.info("Handshake OK [%s], UUID=%s", self.peer, uuid.hex())
        self.server._update_state(
            handshaken=True,
            hub_uuid=uuid.hex(),
            leds_enabled=True,
            led_rgb=(0, 255, 0),
            led_brightness=255,
        )
        self.server._on_hub_handshake()
        # type=0x02 data=01 — запрос coordinatorInfo/версии (один раз!)
        self.send(encode_keepalive(frame.seq, TYPE_HANDSHAKE))
        self.send(encode_system_ping(self.next_seq()))
        self.tasks.append(asyncio.create_task(self._keepalive_loop()))
        if self.server.rawmode_enabled:
            self.tasks.append(asyncio.create_task(self._rawmode_loop()))

    def _handle_subsystem(self, frame: Frame) -> None:
        sub = frame.subsystem
        if sub == SUBSYS_BUTTON:
            event = frame.button_event()
            if event is None:
                _LOGGER.warning(
                    "некорректное событие кнопки: %s",
                    (frame.sub_body or b"").hex(),
                )
                return
            _LOGGER.info("Кнопка хаба: %s", event)
            self.server._on_button_event(event)
            return
        if sub != SUBSYS_ZIGBEE:
            _LOGGER.debug("subsystem=0x%02x body=%s", sub, (frame.sub_body or b"").hex())
            return
        z = frame.zigbee_command()
        if z is None:
            _LOGGER.warning("некорректная zigbee-команда")
            return
        cmd, payload = z
        if cmd == ZCMD_SEND_UART:
            raw = parse_send_uart_payload(payload)
            if raw is None:
                _LOGGER.warning("sendDataToUart: битый payload %s", payload.hex())
                return
            _LOGGER.debug("ZNP H->C %d байт: %s", len(raw), raw.hex())
            self.server._znp_from_hub(raw)
        elif cmd == ZCMD_COORDINATOR_INFO:
            ieee = payload[:8][::-1].hex() if len(payload) >= 8 else payload.hex()
            self.server._update_state(coordinator_ieee=ieee)
            _LOGGER.info("coordinatorInfo IEEE=%s", ieee)
        elif cmd == ZCMD_VERSION:
            # payload: служебные байты + ASCII-строка версии
            # (например "\x02\x02\x00\x01(2.7.1 rev 20260102 product 1 transport 2")
            printable = bytes(b for b in payload if 0x20 <= b < 0x7F)
            text = printable.decode("ascii", errors="replace").strip()
            self.server._update_state(hub_version=text)
            _LOGGER.info("версия/инфо хаба: %r", text)
        else:
            _LOGGER.debug("zigbee cmd=0x%02x payload=%s", cmd, payload.hex())

    async def _keepalive_loop(self) -> None:
        try:
            while not self.closed:
                await asyncio.sleep(self.server.keepalive_interval)
                if self.closed:
                    break
                self.send(encode_keepalive(self.next_seq(), TYPE_KEEPALIVE))
                await self.flush()
        except asyncio.CancelledError:
            pass

    async def _rawmode_loop(self) -> None:
        try:
            await asyncio.sleep(self.server.rawmode_delay)
            if not self.closed and self.handshaken:
                self.enter_rawmode()
        except asyncio.CancelledError:
            pass

    async def run(self) -> None:
        _LOGGER.info("Хаб подключился: %s", self.peer)
        self.server._update_state(
            hub_connected=True,
            hub_peer=self.peer,
            sessions=self.server._state.sessions + 1,
            last_error=None,
        )
        try:
            self.send(encode_handshake_reply(self.token, seq=0))
            await self.flush()
            while not self.closed:
                data = await self.reader.read(65536)
                if not data:
                    break
                for frame in self.decoder.feed(data):
                    self.handle_frame(frame)
                await self.flush()
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("ошибка сессии хаба: %s", exc)
            self.server._update_state(last_error=str(exc))
        finally:
            await self.close()

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for task in self.tasks:
            task.cancel()
        self.tasks.clear()
        try:
            self.writer.close()
        except Exception:  # noqa: BLE001
            pass
        self.server._on_hub_closed(self)
        _LOGGER.info("Сессия хаба закрыта: %s", self.peer)


class HubServer:
    """TCP-сервер для хаба + TCP-мост сырого ZNP для ZHA."""

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 54321,
        znp_host: str = "127.0.0.1",
        znp_port: int = 6638,
        rawmode_enabled: bool = True,
        rawmode_delay: float = 1.0,
        keepalive_interval: float = 5.0,
    ) -> None:
        self.host = host
        self.port = port
        self.znp_host = znp_host
        self.znp_port = znp_port
        self.rawmode_enabled = rawmode_enabled
        self.rawmode_delay = rawmode_delay
        self.keepalive_interval = keepalive_interval
        self._state = HubState()
        self._listeners: list[Callable[[HubState], None]] = []
        self._button_listeners: list[Callable[[str, float], None]] = []
        self._hub_server: asyncio.AbstractServer | None = None
        self._znp_server: asyncio.AbstractServer | None = None
        self._session: HubSession | None = None
        self._znp_writer: asyncio.StreamWriter | None = None
        self._hub_connected_event = asyncio.Event()
        self._handshaken_event = asyncio.Event()
        self._running = False

    @property
    def state(self) -> HubState:
        return self._state

    def add_listener(self, callback: Callable[[HubState], None]) -> Callable[[], None]:
        self._listeners.append(callback)

        def _remove() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return _remove

    def _update_state(self, **changes) -> None:
        for key, value in changes.items():
            setattr(self._state, key, value)
        for cb in list(self._listeners):
            try:
                cb(self._state)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("ошибка listener")

    def add_button_listener(
        self, callback: Callable[[str, float], None]
    ) -> Callable[[], None]:
        self._button_listeners.append(callback)

        def _remove() -> None:
            if callback in self._button_listeners:
                self._button_listeners.remove(callback)

        return _remove

    def _on_button_event(self, event: str) -> None:
        now = time.time()
        changes: dict[str, object] = {
            "last_button_event": event,
            "last_button_time": now,
        }
        if event == "single":
            changes["button_single_count"] = self._state.button_single_count + 1
        elif event == "long":
            changes["button_long_count"] = self._state.button_long_count + 1
        self._update_state(**changes)
        for cb in list(self._button_listeners):
            try:
                cb(event, now)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("ошибка button listener")

    def _send_led_command(self, cmd: int, led: int, payload: bytes = b"") -> bool:
        session = self._session
        if session is None or session.closed or not session.handshaken:
            return False
        body = bytes([cmd, led, len(payload)]) + payload
        session.send(encode_subsystem(session.next_seq(), SUBSYS_LED, body))
        return True

    def set_led(
        self,
        led: str = "all",
        on: bool | None = None,
        duty: int | None = None,
        speed: int | None = None,
    ) -> bool:
        """Отправить LED-команды хабу (led: red/green/blue/all)."""
        if led == "all":
            leds = [1, 2, 3]
        elif led in LED_INDEX:
            leds = [LED_INDEX[led]]
        else:
            return False
        if on is None and duty is None and speed is None:
            return False
        ok = True
        for idx in leds:
            if on is not None:
                ok = self._send_led_command(
                    LCMD_SET_ONOFF, idx, bytes([1 if on else 0])
                ) and ok
            if duty is not None:
                value = max(0, min(LED_MAX_DUTY, int(duty)))
                ok = self._send_led_command(
                    LCMD_SET_DUTY, idx, struct.pack("<H", value)
                ) and ok
            if speed is not None:
                value = max(0, min(0xFFFF, int(speed)))
                ok = self._send_led_command(
                    LCMD_SET_SPEED, idx, struct.pack("<H", value)
                ) and ok
        if ok and led == "all" and on is not None and duty is None and speed is None:
            self._update_state(leds_enabled=bool(on))
        return ok

    def set_leds_enabled(self, enabled: bool) -> bool:
        return self.set_led("all", on=enabled)

    def set_led_rgb(
        self, rgb: tuple[int, int, int], brightness: int = 255
    ) -> bool:
        """Установить RGB-цвет и яркость (0..255) через duty трёх каналов."""
        r, g, b = (max(0, min(255, int(v))) for v in rgb)
        brightness = max(0, min(255, int(brightness)))
        if brightness == 0 or max(r, g, b) == 0:
            return self.set_leds_enabled(False)
        session = self._session
        if session is None or session.closed or not session.handshaken:
            return False
        duties = [
            round(component * brightness * LED_MAX_DUTY / (255 * 255))
            for component in (r, g, b)
        ]
        ok = True
        for idx, duty in enumerate(duties, start=1):
            ok = self._send_led_command(
                LCMD_SET_DUTY, idx, struct.pack("<H", duty)
            ) and ok
        for idx in (1, 2, 3):
            ok = self._send_led_command(
                LCMD_SET_ONOFF, idx, bytes([1])
            ) and ok
        if ok:
            self._update_state(
                leds_enabled=True,
                led_rgb=(r, g, b),
                led_brightness=brightness,
            )
        return ok

    def _on_hub_handshake(self) -> None:
        self._handshaken_event.set()

    def _on_hub_closed(self, session: HubSession) -> None:
        if self._session is not session:
            return
        self._session = None
        self._update_state(
            hub_connected=False,
            handshaken=False,
            rawmode=False,
            hub_peer=None,
            hub_reconnects=self._state.hub_reconnects + 1,
        )
        self._handshaken_event.clear()

    def _znp_from_hub(self, raw: bytes) -> None:
        self._state.znp_rx_bytes += len(raw)
        writer = self._znp_writer
        if writer is None:
            self._update_state(znp_rx_bytes=self._state.znp_rx_bytes)
            return
        try:
            writer.write(raw)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("znp write fail: %s", exc)
        self._update_state(znp_rx_bytes=self._state.znp_rx_bytes)

    def _znp_to_hub(self, raw: bytes) -> None:
        self._state.znp_tx_bytes += len(raw)
        session = self._session
        if session is not None and not session.closed and session.rawmode:
            session.send_raw(raw)
        self._update_state(znp_tx_bytes=self._state.znp_tx_bytes)

    async def _handle_hub(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        session = HubSession(self, reader, writer)
        if self._session is not None and not self._session.closed:
            old = self._session
            await old.close()
        self._session = session
        await session.run()

    async def _handle_znp_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        peer_str = f"{peer[0]}:{peer[1]}" if peer else "?"
        # ZHA может переподключаться: новый клиент вытесняет старого
        if self._znp_writer is not None:
            try:
                self._znp_writer.close()
            except Exception:  # noqa: BLE001
                pass
        self._znp_writer = writer
        self._update_state(znp_client_connected=True, znp_client_peer=peer_str)
        _LOGGER.info("ZNP-клиент подключён: %s", peer_str)
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                self._znp_to_hub(data)
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("ZNP-клиент %s: %s", peer_str, exc)
        finally:
            if self._znp_writer is writer:
                self._znp_writer = None
                self._update_state(
                    znp_client_connected=False, znp_client_peer=None
                )
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass
            _LOGGER.info("ZNP-клиент отключён: %s", peer_str)

    async def start(self) -> None:
        if self._running:
            return
        self._hub_server = await asyncio.start_server(
            self._handle_hub, self.host, self.port
        )
        try:
            if self.znp_port:
                self._znp_server = await asyncio.start_server(
                    self._handle_znp_client, self.znp_host, self.znp_port
                )
        except Exception:
            self._hub_server.close()
            await self._hub_server.wait_closed()
            self._hub_server = None
            raise
        self._running = True
        self._update_state(server_running=True, last_error=None)
        _LOGGER.info(
            "CleverHub сервер слушает %s:%s (RawMode=%s), ZNP-мост %s:%s",
            self.host,
            self.port,
            self.rawmode_enabled,
            self.znp_host,
            self.znp_port,
        )

    async def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        if self._session is not None:
            await self._session.close()
            self._session = None
        if self._znp_writer is not None:
            try:
                self._znp_writer.close()
            except Exception:  # noqa: BLE001
                pass
            self._znp_writer = None
        for srv in (self._hub_server, self._znp_server):
            if srv is not None:
                srv.close()
                await srv.wait_closed()
        self._hub_server = None
        self._znp_server = None
        self._handshaken_event.clear()
        self._update_state(
            server_running=False,
            hub_connected=False,
            handshaken=False,
            rawmode=False,
            hub_peer=None,
            znp_client_connected=False,
            znp_client_peer=None,
        )

    async def wait_for_hub(self, timeout: float = 30.0) -> bool:
        """Ждать handshake хаба (для config flow)."""
        if self._state.handshaken:
            return True
        try:
            await asyncio.wait_for(self._handshaken_event.wait(), timeout)
        except asyncio.TimeoutError:
            return False
        return True

    async def wait_for_hub_connection(self, timeout: float = 30.0) -> bool:
        """Ждать любое TCP-подключение хаба."""
        if self._state.hub_connected:
            return True
        deadline = asyncio.get_running_loop().time() + timeout
        while not self._state.hub_connected:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return False
            await asyncio.sleep(0.1)
        return True
