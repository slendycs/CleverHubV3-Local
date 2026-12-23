#!/usr/bin/env python3
"""Тесты кодека и интеграционного цикла cleverhubd.py.

Запуск: python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import socket
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cleverhubd as chd  # noqa: E402

SESSIONS = ROOT / "artifacts" / "sessions"


def raw_stream_frames(path: pathlib.Path) -> list[chd.Frame]:
    dec = chd.FrameDecoder()
    return dec.feed(path.read_bytes())


class CodecTests(unittest.TestCase):
    def test_escape_roundtrip(self):
        data = bytes(range(256))
        self.assertEqual(chd.unescape(chd.escape(data)), data)

    def test_escape_rules(self):
        self.assertEqual(chd.escape(b"\xf1\xf2\xf3"), b"\xf3\x01\xf3\x02\xf3\x03")

    def test_known_rawmode_frame(self):
        # Эталон из artifacts/logs/inject_fixed2.log
        expected = bytes.fromhex(
            "f11300070000010000001403040017010001f2"
        )
        self.assertEqual(chd.encode_rawmode(1, 1), expected)

    def test_known_send_uart_ping(self):
        expected = bytes.fromhex(
            "f119000d00000200000014030a000007000500fe00410140f2"
        )
        self.assertEqual(
            chd.encode_send_uart(2, bytes.fromhex("fe00410140")), expected
        )

    def test_known_handshake_reply(self):
        token = bytes.fromhex("16addb3cfd54a5b06796a6a9024db0bc")
        expected = bytes.fromhex(
            "f12000140000000000000101000000" + token.hex() + "f2"
        )
        self.assertEqual(chd.encode_handshake_reply(token, seq=0), expected)

    def test_parse_captured_c2s_stream(self):
        frames = raw_stream_frames(
            SESSIONS / "fix2_c2s_65037_1797975616.bin"
        )
        self.assertEqual(len(frames), 19)
        hs = frames[0]
        self.assertEqual(hs.msg_type, chd.TYPE_HANDSHAKE)
        self.assertEqual(hs.total_len, 62)
        self.assertEqual(hs.data_len, 50)
        self.assertEqual(
            hs.payload[8:24].hex(), "16addb3cfd54a5b06796a6a9024db0bc"
        )
        self.assertEqual(len(hs.payload[24:40]), 16)
        # coordinatorInfo
        z = frames[1].zigbee_command()
        self.assertIsNotNone(z)
        self.assertEqual(z[0], chd.ZCMD_COORDINATOR_INFO)
        self.assertEqual(z[1].hex(), "93623a44004b1200")
        # ответ координатора на SYS_PING
        z = frames[4].zigbee_command()
        self.assertEqual(z[0], chd.ZCMD_SEND_UART)
        self.assertEqual(chd.parse_send_uart_payload(z[1]).hex(), "fe02610159063d")
        # keepalive
        self.assertEqual(frames[-1].msg_type, chd.TYPE_KEEPALIVE)
        self.assertEqual(frames[-1].payload, b"\x01")

    def test_parse_captured_s2c_stream(self):
        frames = raw_stream_frames(
            SESSIONS / "fix2_s2c_65037_1797975616.bin"
        )
        self.assertEqual(len(frames), 17)
        self.assertEqual(frames[0].msg_type, chd.TYPE_HANDSHAKE_REPLY)
        self.assertEqual(frames[0].payload[4:].hex(), "16addb3cfd54a5b06796a6a9024db0bc")
        self.assertEqual(frames[1].msg_type, chd.TYPE_HANDSHAKE)
        self.assertEqual(frames[1].payload, b"\x01")
        self.assertEqual(frames[2].msg_type, chd.TYPE_SUBSYSTEM)
        self.assertEqual(frames[2].subsystem, chd.SUBSYS_SYSTEM)
        self.assertEqual(frames[2].sub_body, b"\x00\x01\x00\x00")

    def test_decoder_handles_split_chunks(self):
        data = (SESSIONS / "fix2_s2c_65037_1797975616.bin").read_bytes()
        dec = chd.FrameDecoder()
        got = []
        for i in range(0, len(data), 3):
            got.extend(dec.feed(data[i : i + 3]))
        self.assertEqual(len(got), 17)

    def test_button_event_frame(self):
        body = bytes([chd.BCMD_BUTTON_EVENT, 1, 0, chd.BUTTON_SINGLE])
        raw = chd.encode_subsystem(0x01020304, chd.SUBSYS_BUTTON, body)
        self.assertEqual(
            raw.hex(),
            "f11300070000040302011405040000010001f2",
        )
        frames = chd.FrameDecoder().feed(raw)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0].button_event(), "single")
        raw_long = chd.encode_subsystem(
            5, chd.SUBSYS_BUTTON, bytes([0, 1, 0, chd.BUTTON_LONG])
        )
        self.assertEqual(chd.FrameDecoder().feed(raw_long)[0].button_event(), "long")

    def test_decoder_skips_garbage(self):
        dec = chd.FrameDecoder()
        frame = chd.encode_keepalive(7)
        got = dec.feed(b"\x00\x01\x02garbage" + frame)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].seq, 7)


class LoopbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_session_with_pty(self):
        with tempfile.TemporaryDirectory() as td:
            link = os.path.join(td, "ttyCleverHub")
            srv = chd.CleverHubServer(
                host="127.0.0.1",
                port=0,
                pty_path=link,
                rawmode_enabled=True,
                rawmode_delay=0.05,
                keepalive_interval=0.2,
            )
            await srv.start()
            port = srv._server.sockets[0].getsockname()[1]
            try:
                self.assertTrue(os.path.islink(link))
                slave_path = os.readlink(link)

                reader, writer = await asyncio.open_connection("127.0.0.1", port)

                dec = chd.FrameDecoder()
                pending: list[chd.Frame] = []

                async def read_frame(timeout=2.0):
                    while not pending:
                        data = await asyncio.wait_for(reader.read(4096), timeout)
                        pending.extend(dec.feed(data))
                    return pending.pop(0)

                # 1. сервер первым шлёт type=0x01 со случайным токеном
                f = await read_frame()
                self.assertEqual(f.msg_type, chd.TYPE_HANDSHAKE_REPLY)
                token = f.payload[4:]
                self.assertEqual(len(token), 16)

                # хаб отвечает handshake type=0x02 с эхом токена
                u = bytes.fromhex(
                    "3e003200007a020000020700000200000103"
                ) + token + bytes.fromhex(
                    "00112233445566778899aabbccddeeff620ae8b96c774b400100"
                )
                writer.write(b"\xf1" + chd.escape(u) + b"\xf2")
                await writer.drain()

                # 2. ack type 0x02
                f = await read_frame()
                self.assertEqual(f.msg_type, chd.TYPE_HANDSHAKE)
                # 3. system ping
                f = await read_frame()
                self.assertEqual(f.subsystem, chd.SUBSYS_SYSTEM)
                # 4. RawMode=1
                f = await read_frame()
                self.assertEqual(f.zigbee_command()[0], chd.ZCMD_RAWMODE)
                self.assertEqual(f.zigbee_command()[1], b"\x01")

                # открываем slave-сторону PTY как Z2M
                slave_fd = os.open(slave_path, os.O_RDWR | os.O_NOCTTY)
                os.set_blocking(slave_fd, False)
                try:
                    # хаб шлёт сырой ответ координатора
                    ping_resp = bytes.fromhex("fe02610159063d")
                    writer.write(
                        chd.encode_send_uart(10, ping_resp)
                    )
                    await writer.drain()
                    # должен прийти в PTY slave
                    got = b""
                    for _ in range(50):
                        try:
                            got += os.read(slave_fd, 1024)
                        except BlockingIOError:
                            pass
                        if len(got) >= len(ping_resp):
                            break
                        await asyncio.sleep(0.02)
                    self.assertEqual(got, ping_resp)

                    # Z2M шлёт SYS_PING в PTY -> хабу в cmd=0x00
                    ping = bytes.fromhex("fe00410140")
                    os.write(slave_fd, ping)
                    seen = None
                    for _ in range(20):
                        if pending:
                            f = pending.pop(0)
                        else:
                            f = await read_frame(timeout=1.0)
                        z = f.zigbee_command()
                        if z and z[0] == chd.ZCMD_SEND_UART:
                            seen = chd.parse_send_uart_payload(z[1])
                            break
                    self.assertEqual(seen, ping)
                finally:
                    os.close(slave_fd)
                    writer.close()
                    await writer.wait_closed()
            finally:
                await srv.stop()


if __name__ == "__main__":
    unittest.main()
