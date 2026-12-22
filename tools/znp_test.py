#!/usr/bin/env python3
"""Проверка ZNP-туннеля через PTY cleverhubd: SYS_PING (и опционально SYS_VERSION).

Использование:
    python3 tools/znp_test.py /tmp/ttyCleverHub
    python3 tools/znp_test.py /tmp/ttyCleverHub --version
"""

from __future__ import annotations

import argparse
import os
import select
import sys
import termios
import time
import tty

SYS_PING = bytes.fromhex("fe00410140")
# SYS_VERSION (MT_SYS=0x21, SYS_VERSION=0x02): fe 00 21 02 23
SYS_VERSION = bytes.fromhex("fe00210223")


def znp_frame(payload: bytes) -> bytes:
    return b"\xfe" + bytes([len(payload)]) + payload


def read_response(fd: int, timeout: float = 3.0) -> bytes | None:
    """Прочитать один ZNP-ответ (SOF FE, len, ...)."""
    buf = bytearray()
    end = time.time() + timeout
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], max(0.05, end - time.time()))
        if not r:
            continue
        try:
            data = os.read(fd, 256)
        except BlockingIOError:
            continue
        if not data:
            break
        buf += data
        # ищем SOF
        start = buf.find(b"\xfe")
        if start < 0:
            buf.clear()
            continue
        if start > 0:
            del buf[:start]
        if len(buf) < 3:
            continue
        # ZNP: FE <len> <cmd0> <cmd1> <len байт data> <FCS>; len НЕ считает
        # cmd0/cmd1, поэтому полная длина = 1 + 1 + 2 + len + 1 = len + 5.
        length = buf[1]
        total = length + 5
        if len(buf) >= total:
            return bytes(buf[:total])
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("port", nargs="?", default="/tmp/ttyCleverHub")
    ap.add_argument("--version", action="store_true", help="также запросить SYS_VERSION")
    ap.add_argument("--timeout", type=float, default=3.0)
    args = ap.parse_args()

    fd = os.open(args.port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        try:
            tty.setraw(fd)
        except termios.error:
            pass
        # очистить вход
        while True:
            r, _, _ = select.select([fd], [], [], 0)
            if not r:
                break
            try:
                if not os.read(fd, 4096):
                    break
            except BlockingIOError:
                break

        os.write(fd, SYS_PING)
        print("TX SYS_PING:", SYS_PING.hex())
        resp = read_response(fd, args.timeout)
        if resp is None:
            print("TIMEOUT: ответа на SYS_PING нет")
            return 1
        print("RX:", resp.hex())
        # Ответ: FE 02 61 01 59 06 3D (cmd0=0x61, cmd1=0x01)
        ok = len(resp) >= 4 and resp[0] == 0xFE and resp[2] == 0x61 and resp[3] == 0x01
        print("SYS_PING:", "OK" if ok else "НЕОЖИДАННЫЙ ОТВЕТ")
        if not ok:
            return 2

        if args.version:
            os.write(fd, SYS_VERSION)
            print("TX SYS_VERSION:", SYS_VERSION.hex())
            resp = read_response(fd, args.timeout)
            if resp is None:
                print("TIMEOUT: ответа на SYS_VERSION нет")
                return 3
            print("RX SYS_VERSION:", resp.hex())
        return 0
    finally:
        os.close(fd)


if __name__ == "__main__":
    sys.exit(main())
