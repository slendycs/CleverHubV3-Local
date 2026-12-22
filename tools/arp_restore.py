#!/usr/bin/env python3
"""Восстановить ARP-записи устройств (реальный MAC шлюза).

Параметры сети передаются аргументами (см. tools/mitm_down.sh).
"""

from __future__ import annotations

import argparse
import socket
import struct
import time


def _mac(value: str) -> bytes:
    raw = bytes.fromhex(value.replace(":", "").replace("-", ""))
    if len(raw) != 6:
        raise argparse.ArgumentTypeError(f"некорректный MAC: {value}")
    return raw


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iface", required=True)
    ap.add_argument("--gw-ip", required=True)
    ap.add_argument("--gw-mac", required=True, type=_mac)
    ap.add_argument(
        "--target",
        action="append",
        default=[],
        help="IP=MAC устройства, которому шлём ARP-ответ (можно несколько)",
    )
    args = ap.parse_args()

    gw_ip = socket.inet_aton(args.gw_ip)
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0003))
    s.bind((args.iface, 0))
    for item in args.target:
        ip, _, mac = item.partition("=")
        m = _mac(mac)
        tip = socket.inet_aton(ip)
        eth = m + args.gw_mac + struct.pack("!H", 0x0806)
        arp = struct.pack("!HHBBH", 1, 0x0800, 6, 4, 2) + args.gw_mac + gw_ip + m + tip
        pkt = eth + arp
        for _ in range(10):
            s.send(pkt)
            time.sleep(0.05)
    print("restored")


if __name__ == "__main__":
    main()
