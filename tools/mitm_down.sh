#!/usr/bin/env bash
# Снять MITM-перехват и восстановить сеть хаба.
# Переменные окружения — те же, что в mitm_up.sh (IFACE, HUB_IP, HUB_MAC,
# OUR_IP, OUR_MAC, GW_IP, GW_MAC; опционально LOCAL_PORT/TARGET_IP/TARGET_PORT).
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IFACE="${IFACE:-wlan0}"
: "${HUB_IP:?задайте HUB_IP}"
: "${HUB_MAC:?задайте HUB_MAC}"
: "${OUR_IP:?задайте OUR_IP}"
: "${GW_IP:?задайте GW_IP}"
: "${GW_MAC:?задайте GW_MAC}"
LOCAL_PORT="${LOCAL_PORT:-15433}"
TARGET_IP="${TARGET_IP:-$OUR_IP}"
TARGET_PORT="${TARGET_PORT:-$LOCAL_PORT}"
IMAGE="${IMAGE:-moby/buildkit:buildx-stable-1}"
CHROOT=(docker run --rm --privileged --net=host --pid=host -v /:/host
        --entrypoint /usr/sbin/chroot "$IMAGE" /host)

echo "[mitm] stop ARP poison..."
docker stop -t 2 cleverhub-arp-poison >/dev/null 2>&1 || true
docker rm -f cleverhub-arp-poison >/dev/null 2>&1 || true

echo "[mitm] restore ARP..."
TARGET_ARGS=(--target "${HUB_IP}=${HUB_MAC}")
if [[ -n "${PHONE_IP:-}" && -n "${PHONE_MAC:-}" ]]; then
  TARGET_ARGS+=(--target "${PHONE_IP}=${PHONE_MAC}")
fi
"${CHROOT[@]}" /usr/bin/python3 "$PROJECT_DIR/tools/arp_restore.py" \
  --iface "$IFACE" --gw-ip "$GW_IP" --gw-mac "$GW_MAC" "${TARGET_ARGS[@]}" || true

echo "[mitm] iptables cleanup..."
while "${CHROOT[@]}" iptables -D FORWARD -s "$HUB_IP" -j ACCEPT 2>/dev/null; do :; done
while "${CHROOT[@]}" iptables -D FORWARD -d "$HUB_IP" -j ACCEPT 2>/dev/null; do :; done
while "${CHROOT[@]}" iptables -t nat -D POSTROUTING -s "$HUB_IP" -o "$IFACE" -j MASQUERADE 2>/dev/null; do :; done
while "${CHROOT[@]}" iptables -t nat -D PREROUTING -s "$HUB_IP" -p tcp --dport 54321 \
  -j DNAT --to-destination "${TARGET_IP}:${TARGET_PORT}" 2>/dev/null; do :; done

echo "[mitm] restore sysctl..."
docker run --rm --privileged --net=host --entrypoint /sbin/sysctl "$IMAGE" -q \
  -w net.ipv4.conf.all.send_redirects=1 \
     "net.ipv4.conf.${IFACE}.send_redirects=1" >/dev/null

echo "[mitm] down"
