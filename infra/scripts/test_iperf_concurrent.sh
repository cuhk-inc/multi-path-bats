#!/usr/bin/env bash
set -euo pipefail

KEY=~/.ssh/id_ed25519_bats
SSH="ssh -i $KEY -o BatchMode=yes -o StrictHostKeyChecking=accept-new"

cleanup() {
  $SSH nclab@10.10.10.186 "pkill -f 'iperf3 -s -B 10.255.0.16 -p 520[12]' 2>/dev/null || true"
}
trap cleanup EXIT

cleanup
$SSH nclab@10.10.10.186 "nohup iperf3 -s -B 10.255.0.16 -p 5201 >/dev/null 2>&1 & nohup iperf3 -s -B 10.255.0.16 -p 5202 >/dev/null 2>&1 &"
sleep 1

read_bytes() {
  $SSH nclab@10.10.10.186 "echo \$(cat /sys/class/net/enp6s20/statistics/rx_bytes) \$(cat /sys/class/net/enp6s21/statistics/rx_bytes)"
}

echo "=== Test A: m3001 dual-path concurrent (5s) ==="
read -r b20_0 b21_0 < <(read_bytes)
$SSH nclab@10.10.10.171 "iperf3 -c 10.255.0.16 -p 5201 -S 0x28 -t 5 | grep -E 'sender|receiver'" > /tmp/iperf_a1.out &
p1=$!
$SSH nclab@10.10.10.171 "iperf3 -c 10.255.0.16 -p 5202 -S 0x30 -t 5 | grep -E 'sender|receiver'" > /tmp/iperf_a2.out &
p2=$!
wait $p1 $p2
read -r b20_1 b21_1 < <(read_bytes)
echo "[m3001 Path A DSCP=10]:"
cat /tmp/iperf_a1.out
echo "[m3001 Path B DSCP=12]:"
cat /tmp/iperf_a2.out
echo "m3016 RX bytes delta -> enp6s20(PathA): $(( (b20_1-b20_0)/1048576 )) MiB | enp6s21(PathB): $(( (b21_1-b21_0)/1048576 )) MiB"

echo ""
echo "=== Test B: m3001(Path B) + m3002(Path A) multi-source concurrent (5s) ==="
read -r b20_0 b21_0 < <(read_bytes)
$SSH nclab@10.10.10.172 "iperf3 -c 10.255.0.16 -p 5201 -S 0x28 -t 5 | grep -E 'sender|receiver'" > /tmp/iperf_b1.out &
p1=$!
$SSH nclab@10.10.10.171 "iperf3 -c 10.255.0.16 -p 5202 -S 0x30 -t 5 | grep -E 'sender|receiver'" > /tmp/iperf_b2.out &
p2=$!
wait $p1 $p2
read -r b20_1 b21_1 < <(read_bytes)
echo "[m3002 -> m3016 Path A DSCP=10]:"
cat /tmp/iperf_b1.out
echo "[m3001 -> m3016 Path B DSCP=12]:"
cat /tmp/iperf_b2.out
echo "m3016 RX bytes delta -> enp6s20(PathA/m3002): $(( (b20_1-b20_0)/1048576 )) MiB | enp6s21(PathB/m3001): $(( (b21_1-b21_0)/1048576 )) MiB"
rm -f /tmp/iperf_a1.out /tmp/iperf_a2.out /tmp/iperf_b1.out /tmp/iperf_b2.out
