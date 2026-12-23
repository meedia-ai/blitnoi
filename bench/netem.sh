#!/usr/bin/env bash
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
#
# Packet loss (and optional delay) towards one host only, both ways, with
# tc netem, for bench/remote_latency.py. Needs root.
#
#   sudo bench/netem.sh up HOST LOSS% [DELAY]   e.g. up example.com 2%
#   sudo bench/netem.sh set LOSS% [DELAY]       change the loss of a running setup
#   sudo bench/netem.sh down                    remove everything
#   bench/netem.sh show
#
# Outgoing packets to the host's addresses go through a prio band with netem;
# incoming ones are redirected to ifb0, which has its own netem. Other
# traffic is untouched. IFACE defaults to the route towards the host.
set -euo pipefail
cmd="${1:-show}"
IFB=ifb0

iface_for() { ip route get "$1" | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -1; }
netem_args() { local args="loss $1"; [ -n "${2:-}" ] && args="delay $2 $args"; echo "$args"; }

case "$cmd" in
up)
    host="$2"; loss="$3"; delay="${4:-}"
    mapfile -t addrs < <(getent ahostsv4 "$host" | awk '{print $1}' | sort -u)
    IFACE="${IFACE:-$(iface_for "${addrs[0]}")}"
    echo "$IFACE: ${addrs[*]} -> $(netem_args "$loss" "$delay")"
    tc qdisc add dev "$IFACE" root handle 1: prio
    tc qdisc add dev "$IFACE" parent 1:3 handle 30: netem $(netem_args "$loss" "$delay")
    modprobe ifb numifbs=1
    ip link set dev "$IFB" up
    tc qdisc add dev "$IFB" root handle 1: netem $(netem_args "$loss" "$delay")
    tc qdisc add dev "$IFACE" handle ffff: ingress
    for a in "${addrs[@]}"; do
        tc filter add dev "$IFACE" parent 1: protocol ip prio 1 u32 match ip dst "$a/32" flowid 1:3
        tc filter add dev "$IFACE" parent ffff: protocol ip prio 1 u32 match ip src "$a/32" \
            action mirred egress redirect dev "$IFB"
    done
    echo "$IFACE" > /run/blitnoi-netem.iface
    ;;
set)
    IFACE="$(cat /run/blitnoi-netem.iface)"
    tc qdisc change dev "$IFACE" parent 1:3 handle 30: netem $(netem_args "$2" "${3:-}")
    tc qdisc change dev "$IFB" root handle 1: netem $(netem_args "$2" "${3:-}")
    ;;
down)
    IFACE="$(cat /run/blitnoi-netem.iface 2>/dev/null || true)"
    if [ -n "$IFACE" ]; then
        tc qdisc del dev "$IFACE" root 2>/dev/null || true
        tc qdisc del dev "$IFACE" ingress 2>/dev/null || true
    fi
    tc qdisc del dev "$IFB" root 2>/dev/null || true
    rm -f /run/blitnoi-netem.iface
    ;;
show)
    IFACE="$(cat /run/blitnoi-netem.iface 2>/dev/null || true)"
    [ -n "$IFACE" ] && tc -s qdisc show dev "$IFACE"
    tc -s qdisc show dev "$IFB" 2>/dev/null || true
    ;;
*)
    echo "usage: $0 up HOST LOSS% [DELAY] | set LOSS% [DELAY] | down | show" >&2
    exit 2
    ;;
esac
