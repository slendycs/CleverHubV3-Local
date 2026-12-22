#!/usr/bin/env python3
"""Восстановить ARP-записи хаба/телефона (реальный MAC шлюза)."""

from __future__ import annotations

import socket
import struct
import time

IFACE = "<IFACE>"
GW_MAC = bytes.fromhex("<ROUTER_MAC>")
GW_IP = socket.inet_aton("<ROUTER_IP>")
TARGETS = [("<HUB_IP>", "<HUB_WIFI_MAC>"), ("<PHONE_IP>", "<PHONE_MAC>")]


def main() -> None:
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0003))
    s.bind((IFACE, 0))
    for ip, mac in TARGETS:
        m = bytes.fromhex(mac)
        tip = socket.inet_aton(ip)
        eth = m + GW_MAC + struct.pack("!H", 0x0806)
        arp = struct.pack("!HHBBH", 1, 0x0800, 6, 4, 2) + GW_MAC + GW_IP + m + tip
        pkt = eth + arp
        for _ in range(10):
            s.send(pkt)
            time.sleep(0.05)
    print("restored")


if __name__ == "__main__":
    main()
