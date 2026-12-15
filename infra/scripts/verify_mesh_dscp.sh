#!/usr/bin/env bash
set -euo pipefail

KEY=~/.ssh/id_ed25519_bats
SSH="ssh -i $KEY -o BatchMode=yes -o StrictHostKeyChecking=accept-new"

echo "=== 1. m3001 -> m3016 (DSCP=10 / TOS 0x28, XY Path A) ==="
$SSH nclab@10.10.10.171 "traceroute -n -N 1 -q 1 -w 1 -t 0x28 10.255.0.16"

echo "=== 2. m3001 -> m3016 (DSCP=12 / TOS 0x30, YX Path B) ==="
$SSH nclab@10.10.10.171 "traceroute -n -N 1 -q 1 -w 1 -t 0x30 10.255.0.16"

echo "=== 3. m3002 -> m3016 (DSCP=10 / TOS 0x28, XY Path) ==="
$SSH nclab@10.10.10.172 "traceroute -n -N 1 -q 1 -w 1 -t 0x28 10.255.0.16"

echo "=== 4. m3002 -> m3016 (DSCP=12 / TOS 0x30, YX Path) ==="
$SSH nclab@10.10.10.172 "traceroute -n -N 1 -q 1 -w 1 -t 0x30 10.255.0.16"

read_m3016_stats() {
  $SSH nclab@10.10.10.186 "echo \$(cat /sys/class/net/enp6s20/statistics/rx_packets) \$(cat /sys/class/net/enp6s20/statistics/tx_packets) \$(cat /sys/class/net/enp6s21/statistics/rx_packets) \$(cat /sys/class/net/enp6s21/statistics/tx_packets)"
}

check_symmetry() {
  local label=$1 src_ip=$2 tos=$3
  read -r r20_0 t20_0 r21_0 t21_0 < <(read_m3016_stats)
  local out
  out=$($SSH "nclab@${src_ip}" "ping -c 10 -i 0.05 -Q ${tos} 10.255.0.16 | tail -n 2")
  read -r r20_1 t20_1 r21_1 t21_1 < <(read_m3016_stats)
  echo "=== Symmetry: ${label} ==="
  echo "$out"
  echo "m3016 delta -> enp6s20(PathA/m3012): rx+$((r20_1-r20_0)) tx+$((t20_1-t20_0)) | enp6s21(PathB/m3015): rx+$((r21_1-r21_0)) tx+$((t21_1-t21_0))"
}

check_symmetry "m3001 -> m3016 DSCP=10 (XY)" 10.10.10.171 0x28
check_symmetry "m3001 -> m3016 DSCP=12 (YX)" 10.10.10.171 0x30
check_symmetry "m3002 -> m3016 DSCP=10 (XY)" 10.10.10.172 0x28
check_symmetry "m3002 -> m3016 DSCP=12 (YX)" 10.10.10.172 0x30
