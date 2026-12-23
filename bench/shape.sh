#!/usr/bin/env bash
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
#
# A slower network and a smaller machine, on this machine, for the
# benchmarks: bench/bench_network.py, and bench/run_all.py with
# --address 127.0.0.2 or --server-cpus. Needs root, except for `show`.
#
#   shape.sh net RTT_MS [DOWN_MBIT [UP_MBIT]]  |  shape.sh net off
#       The traffic of 127.0.0.2, and of it only, takes RTT_MS to go there
#       and back, and flows at DOWN_MBIT from it and UP_MBIT to it: from the
#       servers to the clients, and back. No rate: as fast as loopback.
#   shape.sh cpu CPUS MHZ
#       Fixes the cores CPUS (as 16,17) at MHZ, which also keeps them from
#       slowing down between two requests.
#   shape.sh down        Undoes both.
#   shape.sh show        What is set.
#
# The benchmarks run it with `sudo -n`, which needs it installed where only
# root can change it, and a rule that lets this user run it, and only it:
#
#   sudo install -o root -g root -m 755 bench/shape.sh /usr/local/sbin/blitnoi-bench-shape
#   echo "$USER ALL=(root) NOPASSWD: /usr/local/sbin/blitnoi-bench-shape" |
#       sudo tee /etc/sudoers.d/blitnoi-bench && sudo chmod 440 /etc/sudoers.d/blitnoi-bench
#
# A client that connects to 127.0.0.2 does it from 127.0.0.1: the packets
# from 127.0.0.2 go to the servers' clients, those to it come from them.
# Each direction gets a netem of its own, with half the round trip.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
ADDRESS=127.0.0.2
STATE=/run/blitnoi-bench-shape

fail() { echo "shape.sh: $*" >&2; exit 2; }
integer() { [[ "$2" =~ ^[0-9]+$ ]] && (( $2 >= $3 && $2 <= $4 )) || fail "$1 must be $3 to $4: $2"; }
rate() { [ -n "${1:-}" ] && echo "rate ${1}mbit" || true; }

net_down() { tc qdisc del dev lo root 2>/dev/null || true; }

net_up() {
    local rtt="$1" down="${2:-}" up="${3:-${2:-}}"
    integer "round trip (ms)" "$rtt" 0 5000
    [ -z "$down" ] || integer "rate down (Mbit/s)" "$down" 1 100000
    [ -z "$up" ] || integer "rate up (Mbit/s)" "$up" 1 100000
    # Half the round trip each way, in microseconds.
    local half=$(( rtt * 500 ))
    net_down
    # Everything else goes to band 1:1, without delay.
    tc qdisc add dev lo root handle 1: prio bands 3 priomap 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0
    tc qdisc add dev lo parent 1:2 handle 20: netem delay "${half}us" $(rate "$down") limit 100000
    tc qdisc add dev lo parent 1:3 handle 30: netem delay "${half}us" $(rate "$up") limit 100000
    tc filter add dev lo parent 1: protocol ip prio 1 u32 match ip src "$ADDRESS/32" flowid 1:2
    tc filter add dev lo parent 1: protocol ip prio 2 u32 match ip dst "$ADDRESS/32" flowid 1:3
}

cpu_restore() {
    [ -d "$STATE" ] || return 0
    local saved cpu dir
    for saved in "$STATE"/cpu*.min; do
        [ -e "$saved" ] || continue
        cpu=$(basename "$saved" .min)
        dir=/sys/devices/system/cpu/$cpu/cpufreq
        cat "$dir/cpuinfo_min_freq" > "$dir/scaling_min_freq"
        cat "$STATE/$cpu.max" > "$dir/scaling_max_freq"
        cat "$saved" > "$dir/scaling_min_freq"
        rm -f "$saved" "$STATE/$cpu.max"
    done
}

cpu_fix() {
    local cpus="$1" mhz="$2" cpu dir khz
    [[ "$cpus" =~ ^[0-9]{1,4}(,[0-9]{1,4})*$ ]] || fail "cores must be as 16,17: $cpus"
    integer "frequency (MHz)" "$mhz" 400 10000
    khz=$(( mhz * 1000 ))
    cpu_restore
    mkdir -p "$STATE"
    for cpu in ${cpus//,/ }; do
        dir=/sys/devices/system/cpu/cpu$cpu/cpufreq
        [ -d "$dir" ] || fail "no core $cpu"
        (( khz >= $(cat "$dir/cpuinfo_min_freq") && khz <= $(cat "$dir/cpuinfo_max_freq") )) ||
            fail "core $cpu runs from $(cat "$dir/cpuinfo_min_freq") to $(cat "$dir/cpuinfo_max_freq") kHz"
        cat "$dir/scaling_min_freq" > "$STATE/cpu$cpu.min"
        cat "$dir/scaling_max_freq" > "$STATE/cpu$cpu.max"
        cat "$dir/cpuinfo_min_freq" > "$dir/scaling_min_freq"
        echo "$khz" > "$dir/scaling_max_freq"
        echo "$khz" > "$dir/scaling_min_freq"
    done
}

show() {
    tc qdisc show dev lo
    local dir
    for dir in /sys/devices/system/cpu/cpu[0-9]*/cpufreq; do
        echo "$(basename "$(dirname "$dir")"): $(cat "$dir/scaling_min_freq")-$(cat "$dir/scaling_max_freq") kHz"
    done | sort -V | uniq -f1 -c | sed 's/^ *//'
}

case "${1:-show}" in
net)
    [ $# -ge 2 ] && [ $# -le 4 ] || fail "net RTT_MS [DOWN_MBIT [UP_MBIT]], or net off"
    if [ "$2" = off ]; then net_down; else net_up "${@:2}"; fi ;;
cpu) [ $# -eq 3 ] || fail "cpu CPUS MHZ"; cpu_fix "$2" "$3" ;;
down) [ $# -eq 1 ] || fail "down"; net_down; cpu_restore ;;
show) show ;;
*) fail "net, cpu, down or show" ;;
esac
