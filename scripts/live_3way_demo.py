#!/usr/bin/env python3
"""3-Way Side-by-Side Live Video Comparison Controller:
   [1] RAW (6-hop Raw UDP without BATS, or Lossless Reference via --raw-mode ref)
   [2] SINGLE-PATH BATS (6-hop Path A, hop-by-hop bats_recode)
   [3] DUAL-PATH BATS   (6-hop Path A + Path B, hop-by-hop bats_recode)

Features:
  - Profile-based initialization (--profile configs/demo_default.yaml)
  - Independent runtime control of:
      a) Total channel error rate on Path A and Path B (distributed across 6 hops)
      b) Sender redundancy per flow (Single-Path & Dual-Path via live UDP ctrl, zero restart)
      c) Channel capacity / line rate on Path A and Path B (atomic HTB class change)
  - Interactive Web UI with up/down buttons, sliders, and numeric readouts on be0:8088
  - Seamless infinite video loop playback (hardened for long-running demos)
  - Runs natively on be0 (direct LAN SSH, fast) OR remotely from a dev laptop via SSH.

Usage:
  python3 scripts/live_3way_demo.py start --profile configs/demo_default.yaml
  python3 scripts/live_3way_demo.py set --error-a 26.5 --error-b 0 --redundancy-single 25 --cap-a 20
  python3 scripts/live_3way_demo.py loss --loss-a 5 --loss-b 0
  python3 scripts/live_3way_demo.py status
  python3 scripts/live_3way_demo.py stop
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import demo_config as cfg  # noqa: E402
import demo_control as ctrl_mod  # noqa: E402
import run_full_benchmark as bench  # noqa: E402

BATS_BIN = "/home/nclab/bats_multipath/bats_live_mp"
RAW_BIN = "/home/nclab/bats_multipath/raw_ts_hop"

# Mesh UDP ports
PORT_RAW = 19300
PORT_SINGLE = 19201
PORT_DUAL = 19202

# m3016 local playback ports (VLC + HTTP broadcaster)
VLC_PORT_RAW = 18100
VLC_PORT_SINGLE = 18101
VLC_PORT_DUAL = 18102

HTTP_UDP_RAW = 18200
HTTP_UDP_SINGLE = 18201
HTTP_UDP_DUAL = 18202

STATE_FILE_M3016 = "/tmp/live3_state.json"
STATE_FILE_BE0 = "/tmp/live3_ctrl_state.json"
CSV_RAW = "/tmp/live3_raw.csv"
CSV_SINGLE = "/tmp/live3_single.csv"
CSV_DUAL = "/tmp/live3_dual.csv"
DEFAULT_PROFILE_PATH = REPO / "configs" / "demo_default.yaml"

SSH_KEY_DEFAULT = os.path.expanduser("~/.ssh/id_ed25519_bats")
SSH_USER_DEFAULT = os.environ.get("BATS_SSH_USER", "nclab")


def is_running_on_be0() -> bool:
    """Detect whether this script is executing directly on be0."""
    if os.environ.get("BATS_ON_BE0") == "1":
        return True
    if os.environ.get("BATS_ON_BE0") == "0":
        return False
    hn = socket.gethostname().split(".")[0].lower()
    if hn == "be0":
        return True
    if os.path.exists(SSH_KEY_DEFAULT):
        # Also verify we have the 10.10.10.101 management interface or be0 key
        try:
            out = subprocess.run(["ip", "-4", "addr"], text=True, capture_output=True, timeout=3).stdout
            if "10.10.10.101" in out:
                return True
        except Exception:
            pass
    return False


ON_BE0 = is_running_on_be0()


def exec_be0(script: str, check: bool = True, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    if ON_BE0:
        proc = subprocess.run(["bash", "-lc", script], text=True, capture_output=True, timeout=timeout)
        if check and proc.returncode != 0:
            sys.stderr.write(f"FAIL on be0:\n{proc.stdout[-1500:]}{proc.stderr[-1500:]}\n")
            raise SystemExit(proc.returncode or 1)
        return proc
    return bench.ssh_be0(script, check=check, timeout=timeout)


def exec_node(node: str, script: str, check: bool = True, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    if ON_BE0:
        ip = bench.NODE_MGMT[node]
        cmd = [
            "ssh",
            "-n",
            "-i", SSH_KEY_DEFAULT,
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=no",
            "-o", "ControlMaster=auto",
            "-o", "ControlPersist=180s",
            "-o", "ControlPath=/tmp/live3-ctrl-ssh-%r@%h:%p",
            f"{SSH_USER_DEFAULT}@{ip}",
            script,
        ]
        proc = subprocess.run(cmd, text=True, capture_output=True, timeout=timeout)
        if check and proc.returncode != 0:
            sys.stderr.write(f"FAIL on {node} ({ip}):\n{proc.stdout[-1500:]}{proc.stderr[-1500:]}\n")
            raise SystemExit(proc.returncode or 1)
        return proc
    return bench.ssh_node(node, script, check=check, timeout=timeout)


def parallel_exec(items: list, fn) -> dict:
    out = {}
    with ThreadPoolExecutor(max_workers=max(1, min(12, len(items)))) as pool:
        futs = {item: pool.submit(fn, item) for item in items}
        for item, fut in futs.items():
            out[item] = fut.result()
    return out


def wait_node_log(node: str, log_path: str, needle: str, timeout_s: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        proc = exec_node(node, f"grep -F {needle!r} {log_path} 2>/dev/null || true", check=False, timeout=10)
        if needle in proc.stdout:
            return True
        time.sleep(0.25)
    return False


def clear_all_tc(topology: dict | None = None) -> None:
    topo = cfg.normalize_topology(topology) if topology else cfg.DEFAULT_NORMALIZED_TOPOLOGY
    node_devs: dict[str, set[str]] = {}
    for lk in topo["links"]:
        node_devs.setdefault(lk["node"], set()).add(lk["dev"])

    def clear_one(item: tuple[str, set[str]]) -> None:
        node, devs = item
        cmds = " ; ".join(f"sudo tc qdisc del dev {d} root 2>/dev/null || true" for d in sorted(devs))
        exec_node(node, cmds, check=False, timeout=15)

    parallel_exec(list(node_devs.items()), clear_one)


def apply_tc_independent(
    topology: dict,
    link_capacity_mbps: dict[str, float],
    link_loss_pct: dict[str, float],
) -> None:
    """Install HTB + netem on every forwarding (node, dev) in any X-node, Y-path, Z-link topology."""
    topo = cfg.normalize_topology(topology)
    max_cap = max([float(v) for v in link_capacity_mbps.values()] or [100.0])
    def_rate = cfg.rate_mbps_to_tc(max_cap * 2.0)

    # Group links by node -> dev
    by_node_dev: dict[str, dict[str, list[dict]]] = {}
    for lk in topo["links"]:
        by_node_dev.setdefault(lk["node"], {}).setdefault(lk["dev"], []).append(lk)

    def build_node_script(dev_map: dict[str, list[dict]]) -> str:
        lines = ["set -euo pipefail"]
        for dev, dev_links in dev_map.items():
            lines.append(f"sudo ethtool -K {dev} tso off gso off >/dev/null 2>&1 || true")
            lines.append(f"sudo tc qdisc del dev {dev} root 2>/dev/null || true")
            if len(dev_links) == 1:
                lk = dev_links[0]
                lid = lk["id"]
                minor = lk["classid"].split(":")[-1]
                cap = float(link_capacity_mbps.get(lid, 100.0))
                loss = float(link_loss_pct.get(lid, 0.0))
                rate = cfg.rate_mbps_to_tc(cap)
                burst = cfg.htb_burst_for_rate(cap)
                lines.append(f"sudo tc qdisc add dev {dev} root handle 1: htb default {minor}")
                lines.append(f"sudo tc class add dev {dev} parent 1: classid {lk['classid']} htb rate {rate} ceil {rate} burst {burst} cburst {burst}")
                lines.append(f"sudo tc qdisc add dev {dev} parent {lk['classid']} handle {lk['handle']} netem loss {loss:g}% limit 10000")
            else:
                # Multi-egress node: create one HTB class + netem + TOS filter per outgoing link
                used_minors = {int(lk["classid"].split(":")[-1]) for lk in dev_links if lk["classid"].split(":")[-1].isdigit()}
                def_minor = 30
                while def_minor in used_minors:
                    def_minor += 10
                lines.append(f"sudo tc qdisc add dev {dev} root handle 1: htb default {def_minor}")
                for lk in dev_links:
                    lid = lk["id"]
                    cap = float(link_capacity_mbps.get(lid, 100.0))
                    rate = cfg.rate_mbps_to_tc(cap)
                    burst = cfg.htb_burst_for_rate(cap)
                    lines.append(f"sudo tc class add dev {dev} parent 1: classid {lk['classid']} htb rate {rate} ceil {rate} burst {burst} cburst {burst}")
                lines.append(f"sudo tc class add dev {dev} parent 1: classid 1:{def_minor} htb rate {def_rate} ceil {def_rate}")
                for lk in dev_links:
                    lid = lk["id"]
                    loss = float(link_loss_pct.get(lid, 0.0))
                    lines.append(f"sudo tc qdisc add dev {dev} parent {lk['classid']} handle {lk['handle']} netem loss {loss:g}% limit 10000")
                for prio, lk in enumerate(dev_links, start=1):
                    tos = lk.get("dscp_tos", "").strip()
                    if tos:
                        lines.append(f"sudo tc filter add dev {dev} protocol ip parent 1: prio {prio} u32 match ip tos {tos} 0xfc flowid {lk['classid']}")
        return "\n".join(lines) + "\n"

    nodes = list(by_node_dev.keys())

    def apply_one(n: str) -> None:
        exec_node(n, build_node_script(by_node_dev[n]), timeout=25)

    if ON_BE0:
        parallel_exec(nodes, apply_one)
    else:
        # Chunk into batches of 6 when off-be0 to prevent ProxyJump burst resets
        for i in range(0, len(nodes), 6):
            parallel_exec(nodes[i : i + 6], apply_one)


# Lightweight m3016 HTTP MPEG-TS broadcaster + O(1)-tail CSV telemetry server
HTTP_3WAY_SERVER = r'''#!/usr/bin/env python3
"""3-Stream UDP MPEG-TS -> HTTP multi-client broadcaster + O(1) tail telemetry endpoint (runs on m3016)."""
import csv
import http.server
import io
import json
import os
import socket
import socketserver
import threading

STREAMS = {
    "raw": int(os.environ.get("HTTP_UDP_RAW", "18200")),
    "single": int(os.environ.get("HTTP_UDP_SINGLE", "18201")),
    "dual": int(os.environ.get("HTTP_UDP_DUAL", "18202")),
}
HTTP_PORT = int(os.environ.get("M3016_HTTP_PORT", "18088"))
STATE_FILE = "/tmp/live3_state.json"
CSV_MAP = {"raw": "/tmp/live3_raw.csv", "single": "/tmp/live3_single.csv", "dual": "/tmp/live3_dual.csv"}

lock = threading.Lock()
clients = {k: [] for k in STREAMS}
rx_bytes = {k: 0 for k in STREAMS}


class Pipe:
    def __init__(self):
        self.buf = []
        self.cond = threading.Condition()
        self.closed = False

    def push(self, data: bytes):
        with self.cond:
            if self.closed:
                return
            if len(self.buf) > 512:
                self.buf.pop(0)
            self.buf.append(data)
            self.cond.notify()

    def pop(self, timeout=2.0):
        with self.cond:
            if not self.buf and not self.closed:
                self.cond.wait(timeout)
            if self.closed:
                return None
            return self.buf.pop(0) if self.buf else b""

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify_all()


def udp_worker(name: str, port: int):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    s.bind(("127.0.0.1", port))
    while True:
        data, _ = s.recvfrom(65536)
        rx_bytes[name] += len(data)
        with lock:
            dead = []
            for c in clients[name]:
                if c.closed:
                    dead.append(c)
                else:
                    c.push(data)
            for c in dead:
                clients[name].remove(c)


def tail_csv_rows(path: str, max_rows: int = 20):
    """Read only header + tail chunk of CSV so indefinite looping stays O(1)."""
    if not os.path.exists(path):
        return []
    try:
        with open(path, "rb") as f:
            header = f.readline().decode("utf-8", errors="ignore").strip()
            if not header:
                return []
            f.seek(0, os.SEEK_END)
            size = f.tell()
            tail_bytes = 16384
            start = max(len(header) + 1, size - tail_bytes)
            f.seek(start)
            chunk = f.read().decode("utf-8", errors="ignore")
            lines = chunk.splitlines()
            if start > len(header) + 1 and lines:
                lines = lines[1:]  # drop partial first line
            lines = [ln for ln in lines if ln.strip()][-max_rows:]
            if not lines:
                return []
            buf = io.StringIO(header + "\n" + "\n".join(lines) + "\n")
            return list(csv.DictReader(buf))
    except Exception:
        return []


def read_bats_csv(path: str):
    rec = tail_csv_rows(path, 20)
    ok_rec = sum(1 for r in rec if r.get("ok") == "1")
    pa = sum(int(r.get("pkts_a", 0) or 0) for r in rec)
    pb = sum(int(r.get("pkts_b", 0) or 0) for r in rec)
    lats = [int(r.get("decode_ms", -1)) for r in rec if r.get("ok") == "1" and int(r.get("decode_ms", -1)) >= 0]
    last_gen = int(rec[-1]["gen"]) + 1 if rec else 0
    last_batches = int(rec[-1].get("n_batches", 0) or 0) if rec else 0
    return {
        "gens_total": last_gen,
        "gens_ok": ok_rec,
        "recent_pct": round(100.0 * ok_rec / len(rec), 1) if rec else 0.0,
        "pkts_a": pa,
        "pkts_b": pb,
        "last_batches": last_batches,
        "avg_lat_ms": round(sum(lats) / len(lats), 1) if lats else 0.0,
        "recent": [{"id": int(r["gen"]), "ok": int(r["ok"])} for r in rec],
    }


def read_raw_csv(path: str):
    rec = tail_csv_rows(path, 20)
    avg_pct = round(sum(float(r.get("recv_pct", 0) or 0) for r in rec) / len(rec), 1) if rec else 0.0
    last_win = int(rec[-1]["win"]) + 1 if rec else 0
    return {
        "windows": last_win,
        "recent_pct": avg_pct,
        "recent": [{"id": int(r["win"]), "pct": float(r["recv_pct"])} for r in rec],
    }


def get_status():
    st = {}
    if os.path.exists(STATE_FILE):
        try:
            st = json.load(open(STATE_FILE))
        except Exception:
            pass
    return {
        "state": st,
        "raw": read_raw_csv(CSV_MAP["raw"]),
        "single": read_bats_csv(CSV_MAP["single"]),
        "dual": read_bats_csv(CSV_MAP["dual"]),
        "rx_mb": {k: round(v / (1024 * 1024), 2) for k, v in rx_bytes.items()},
    }


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, fmt, *args): pass

    def serve_ts(self, key: str):
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.send_header("Cache-Control", "no-cache, no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        p = Pipe()
        with lock:
            clients[key].append(p)
        try:
            while True:
                ch = p.pop(2.0)
                if ch is None: break
                if ch:
                    self.wfile.write(ch)
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            p.close()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/raw.ts": return self.serve_ts("raw")
        if path == "/single.ts": return self.serve_ts("single")
        if path == "/dual.ts": return self.serve_ts("dual")
        body = json.dumps(get_status()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)


class Srv(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


if __name__ == "__main__":
    for k, port in STREAMS.items():
        threading.Thread(target=udp_worker, args=(k, port), daemon=True).start()
    Srv(("0.0.0.0", HTTP_PORT), Handler).serve_forever()
'''


def stop_3way(clear_tc: bool = True, kill_vlc: bool = False) -> None:
    vlc_kill = "pkill -f '[u]dp://@127.0.0.1:1810' 2>/dev/null || true;" if kill_vlc else ""
    cmd = (
        "pkill -9 -x bats_live_mp 2>/dev/null || true; "
        "pkill -9 -x raw_ts_hop 2>/dev/null || true; "
        "[ -f /tmp/live3_http.pid ] && kill -9 $(cat /tmp/live3_http.pid) 2>/dev/null || true; "
        "rm -f /tmp/live3_http.pid; "
        "fuser -k 18088/tcp 2>/dev/null || true; "
        f"{vlc_kill}"
    )
    if ON_BE0:
        parallel_exec(bench.ALL_NODES, lambda n: exec_node(n, cmd, check=False, timeout=15))
    else:
        parallel_exec(bench.ALL_NODES[:6], lambda n: exec_node(n, cmd, check=False, timeout=15))
        parallel_exec(bench.ALL_NODES[6:], lambda n: exec_node(n, cmd, check=False, timeout=15))

    # Stop be0 Web Control Server & any legacy SSH tunnels
    be0_stop = (
        "[ -f /tmp/live3_ctrl.pid ] && kill -9 $(cat /tmp/live3_ctrl.pid) 2>/dev/null || true; "
        "rm -f /tmp/live3_ctrl.pid; "
        "pkill -f 'demo_control.py' 2>/dev/null || true; "
        "pkill -f 'ssh.*18088' 2>/dev/null || true"
    )
    exec_be0(be0_stop, check=False, timeout=15)
    if clear_tc:
        clear_all_tc()


def setup_3way_vlc_on_m3016(raw_label: str, launch_vlc: bool) -> str:
    launcher_sh = f"""#!/usr/bin/env bash
# Launch 3 side-by-side VLC windows on m3016 desktop (Raw | Single-Path BATS | Dual-Path BATS)
pkill -f 'udp://@127.0.0.1:1810' 2>/dev/null || true
pkill -f 'udp://@127.0.0.1:18001' 2>/dev/null || true
sleep 0.4

DISP="${{DISPLAY:-}}"
if [ -z "$DISP" ]; then
    for s in /tmp/.X11-unix/X*; do
        [ -S "$s" ] || continue
        if [ "$(stat -c '%U' "$s" 2>/dev/null)" = "nclab" ]; then
            DISP=":${{s##*X}}"
            break
        fi
    done
fi
export DISPLAY="${{DISP:-:0}}"
export XDG_RUNTIME_DIR=/run/user/1000

COMMON="--no-audio --network-caching=400 --no-video-title-show --qt-minimal-view --no-embedded-video --width=410 --height=230 --sub-source=marq --marq-position=5 --marq-size=20 --marq-color=16776960 --marq-opacity=230"

nohup vlc $COMMON --video-x=10  --video-y=140 --video-title="1. {raw_label}" --marq-marquee="1. {raw_label}" udp://@127.0.0.1:{VLC_PORT_RAW} >/tmp/vlc_raw.log 2>&1 &
nohup vlc $COMMON --video-x=430 --video-y=140 --video-title="2. SINGLE-PATH BATS" --marq-marquee="2. SINGLE-PATH BATS" udp://@127.0.0.1:{VLC_PORT_SINGLE} >/tmp/vlc_single.log 2>&1 &
nohup vlc $COMMON --video-x=850 --video-y=140 --video-title="3. DUAL-PATH BATS" --marq-marquee="3. DUAL-PATH BATS" udp://@127.0.0.1:{VLC_PORT_DUAL} >/tmp/vlc_dual.log 2>&1 &
echo "VLC3_LAUNCHED:$DISPLAY"
"""
    desktop_entry = """[Desktop Entry]
Type=Application
Name=Watch 3-Way Comparison (3x VLC)
Comment=Side-by-side Raw vs Single-Path BATS vs Dual-Path BATS
Exec=/home/nclab/Desktop/Watch_3Way_SideBySide_VLC.sh
Icon=vlc
Terminal=false
"""
    setup_cmd = (
        f"mkdir -p /home/nclab/Desktop\n"
        f"cat <<'EOF' > /home/nclab/Desktop/Watch_3Way_SideBySide_VLC.sh\n{launcher_sh}EOF\n"
        "chmod +x /home/nclab/Desktop/Watch_3Way_SideBySide_VLC.sh\n"
        f"cat <<'EOF' > /home/nclab/Desktop/Watch_3Way_SideBySide_VLC.desktop\n{desktop_entry}EOF\n"
        "chmod +x /home/nclab/Desktop/Watch_3Way_SideBySide_VLC.desktop\n"
    )
    exec_node("m3016", setup_cmd, check=False, timeout=15)
    if not launch_vlc:
        return "SKIPPED"
    check_gui = (
        "if pgrep -u nclab -f 'gnome-shell|xfce4-session|Xorg|Xwayland' >/dev/null 2>&1; then "
        "/home/nclab/Desktop/Watch_3Way_SideBySide_VLC.sh; else echo NO_ACTIVE_GUI; fi"
    )
    return exec_node("m3016", check_gui, check=False, timeout=15).stdout.strip()


def _resolve_profile_with_overrides(args: argparse.Namespace) -> dict:
    prof_path = args.profile
    if prof_path is None and DEFAULT_PROFILE_PATH.exists():
        prof_path = str(DEFAULT_PROFILE_PATH)
    prof = cfg.load_profile(prof_path)

    vid = prof["video"]
    bats = prof["bats"]
    rp = prof["runtime_params"]
    srv = prof["server"]

    if args.raw_mode is not None:
        vid["raw_mode"] = args.raw_mode
    if args.ts_file is not None:
        vid["ts_file"] = args.ts_file
    if args.rate_kbps is not None:
        vid["rate_kbps"] = args.rate_kbps
    if args.no_loop:
        vid["loop"] = False
    elif args.loop:
        vid["loop"] = True

    if args.k is not None:
        bats["k"] = args.k
    if args.t is not None:
        bats["t"] = args.t
    if args.delay_ms is not None:
        bats["delay_ms"] = args.delay_ms
    if args.psi is not None:
        bats["psi_file"] = args.psi

    hops = int(bats.get("hops_per_path", 6))
    k = int(bats["k"])

    # Channel error rate: --error-a/b (total %) take precedence, --loss-a/b (per-hop %) supported for compatibility
    if args.error_a is not None:
        rp["path_a_total_error_pct"] = args.error_a
    elif args.loss_a is not None:
        rp["path_a_total_error_pct"] = cfg.per_hop_to_total_error(args.loss_a, hops)

    if args.error_b is not None:
        rp["path_b_total_error_pct"] = args.error_b
    elif args.loss_b is not None:
        rp["path_b_total_error_pct"] = cfg.per_hop_to_total_error(args.loss_b, hops)

    # Redundancy per flow
    if args.batches is not None:
        r_pct = cfg.batches_to_redundancy(args.batches, k)
        rp["flow_single_redundancy_pct"] = r_pct
        rp["flow_dual_redundancy_pct"] = r_pct
    if args.redundancy_single is not None:
        rp["flow_single_redundancy_pct"] = args.redundancy_single
    if args.redundancy_dual is not None:
        rp["flow_dual_redundancy_pct"] = args.redundancy_dual

    # Capacity per path
    if args.cap_mbps is not None:
        rp["path_a_capacity_mbps"] = float(args.cap_mbps)
        rp["path_b_capacity_mbps"] = float(args.cap_mbps)
    if args.cap_a is not None:
        rp["path_a_capacity_mbps"] = args.cap_a
    if args.cap_b is not None:
        rp["path_b_capacity_mbps"] = args.cap_b

    if args.http_port is not None:
        srv["http_port"] = args.http_port
    if args.no_vlc:
        srv["launch_vlc"] = False

    return cfg.normalize_profile(prof)


def launch_be0_control_server(state: dict, http_port: int) -> None:
    """Start scripts/demo_control.py on be0:http_port with the initial state."""
    state_json = json.dumps(state, indent=2)
    if ON_BE0:
        ctrl_script = str(HERE / "demo_control.py")
        Path(STATE_FILE_BE0).write_text(state_json, encoding="utf-8")
        cmd = (
            f"nohup python3 {ctrl_script} --bind 0.0.0.0 --port {http_port} "
            f"--state-file {STATE_FILE_BE0} >/tmp/live3_ctrl.log 2>&1 </dev/null & "
            f"echo $! > /tmp/live3_ctrl.pid"
        )
        exec_be0(cmd, timeout=15)
    else:
        # Sync demo_config.py + demo_control.py to be0:/tmp/live3_ctrl/ and start there
        cfg_src = (HERE / "demo_config.py").read_text(encoding="utf-8")
        ctrl_src = (HERE / "demo_control.py").read_text(encoding="utf-8")
        cmd = (
            "mkdir -p /tmp/live3_ctrl\n"
            f"cat <<'__CFG_EOF__' > /tmp/live3_ctrl/demo_config.py\n{cfg_src}\n__CFG_EOF__\n"
            f"cat <<'__CTRL_EOF__' > /tmp/live3_ctrl/demo_control.py\n{ctrl_src}\n__CTRL_EOF__\n"
            f"cat <<'__STATE_EOF__' > {STATE_FILE_BE0}\n{state_json}\n__STATE_EOF__\n"
            f"nohup python3 /tmp/live3_ctrl/demo_control.py --bind 0.0.0.0 --port {http_port} "
            f"--state-file {STATE_FILE_BE0} >/tmp/live3_ctrl.log 2>&1 </dev/null & "
            f"echo $! > /tmp/live3_ctrl.pid\n"
        )
        exec_be0(cmd, timeout=25)

    # Verify control server is up
    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        proc = exec_be0(f"curl -sf http://127.0.0.1:{http_port}/api/params >/dev/null && echo UP || true", check=False, timeout=8)
        if "UP" in proc.stdout:
            return
        time.sleep(0.25)
    raise RuntimeError("be0 demo_control.py failed to start (check /tmp/live3_ctrl.log on be0)")


def cmd_start(args: argparse.Namespace) -> None:
    prof = _resolve_profile_with_overrides(args)
    vid = prof["video"]
    bats = prof["bats"]
    rp = prof["runtime_params"]
    srv = prof["server"]

    k = int(bats["k"])
    t_sz = int(bats["t"])
    seed = str(bats["seed"])
    psi_file = str(bats["psi_file"])
    delay_ms = int(bats["delay_ms"])
    flush_ms = int(bats["flush_ms"])
    rate_kbps = int(vid["rate_kbps"])
    vid_file = str(vid["ts_file"])
    raw_mode = str(vid["raw_mode"])
    loop_flag = "--loop" if vid.get("loop", True) else ""

    http_port = int(srv["http_port"])
    m3016_http_port = int(srv["m3016_http_port"])
    ctrl_port_single = int(srv["ctrl_port_single"])
    ctrl_port_dual = int(srv["ctrl_port_dual"])
    launch_vlc = bool(srv.get("launch_vlc", True))

    raw_label = "RAW UDP (No BATS)" if raw_mode == "udp" else "RAW SOURCE (Ref)"
    print(
        f"[3way-demo] Profile: {prof.get('profile_name', 'Default')} (on_be0={ON_BE0})\n"
        f"[3way-demo] Channel Error: Path A={rp['path_a_total_error_pct']:g}% total ({rp['path_a_hop_loss_pct']:.2f}%/hop) | "
        f"Path B={rp['path_b_total_error_pct']:g}% total ({rp['path_b_hop_loss_pct']:.2f}%/hop)\n"
        f"[3way-demo] Redundancy:    Single={rp['flow_single_actual_redundancy_pct']:g}% (N={rp['batches_single']}) | "
        f"Dual={rp['flow_dual_actual_redundancy_pct']:g}% (N={rp['batches_dual']})\n"
        f"[3way-demo] Capacity:      Path A={rp['path_a_capacity_mbps']:g} Mbps | Path B={rp['path_b_capacity_mbps']:g} Mbps | "
        f"Loop={'ON' if loop_flag else 'OFF'}",
        flush=True,
    )

    stop_3way(clear_tc=False, kill_vlc=False)
    apply_tc_independent(
        prof["topology"],
        rp["link_capacity_mbps"],
        rp["link_loss_pct"],
    )

    state_be0 = ctrl_mod.default_state_from_profile(prof)

    # 1) Start HTTP broadcaster + 3 destinations on m3016
    m3016_cmd = (
        f"cat <<'EOF' > /tmp/live3_http_server.py\n{HTTP_3WAY_SERVER}\nEOF\n"
        f"cat <<'EOF' > {STATE_FILE_M3016}\n{json.dumps(state_be0)}\nEOF\n"
        f"rm -f {CSV_RAW} {CSV_SINGLE} {CSV_DUAL} /tmp/live3_*.log\n"
        f"nohup env HTTP_UDP_RAW={HTTP_UDP_RAW} HTTP_UDP_SINGLE={HTTP_UDP_SINGLE} "
        f"HTTP_UDP_DUAL={HTTP_UDP_DUAL} M3016_HTTP_PORT={m3016_http_port} "
        f"python3 /tmp/live3_http_server.py >/tmp/live3_http.log 2>&1 </dev/null & echo $! > /tmp/live3_http.pid\n"
        f"nohup {RAW_BIN} --role dest --bind 0.0.0.0 --listen {PORT_RAW} "
        f"--delay-ms {delay_ms} --udp-out 127.0.0.1:{VLC_PORT_RAW} "
        f"--udp-out2 127.0.0.1:{HTTP_UDP_RAW} --stats-csv {CSV_RAW} >/tmp/live3_dest_raw.log 2>&1 &\n"
        f"nohup {BATS_BIN} --role dest --bind 0.0.0.0 --listen {PORT_SINGLE} --paths 1 "
        f"--delay-ms {delay_ms} --coalesce-ms 8 --k {k} --t {t_sz} "
        f"--seed {seed} --psi {psi_file} --rate-kbps {rate_kbps} "
        f"--udp-out 127.0.0.1:{VLC_PORT_SINGLE} --udp-out2 127.0.0.1:{HTTP_UDP_SINGLE} "
        f"--stats-csv {CSV_SINGLE} --quiet >/tmp/live3_dest_single.log 2>&1 &\n"
        f"nohup {BATS_BIN} --role dest --bind 0.0.0.0 --listen {PORT_DUAL} --paths 2 "
        f"--delay-ms {delay_ms} --coalesce-ms 8 --k {k} --t {t_sz} "
        f"--seed {seed} --psi {psi_file} --rate-kbps {rate_kbps} "
        f"--udp-out 127.0.0.1:{VLC_PORT_DUAL} --udp-out2 127.0.0.1:{HTTP_UDP_DUAL} "
        f"--stats-csv {CSV_DUAL} --quiet >/tmp/live3_dest_dual.log 2>&1 &\n"
    )
    exec_node("m3016", m3016_cmd, timeout=20)
    for logf in ("/tmp/live3_dest_raw.log", "/tmp/live3_dest_single.log", "/tmp/live3_dest_dual.log"):
        if not wait_node_log("m3016", logf, "listening"):
            raise RuntimeError(f"m3016 dest failed: {logf}")

    # 2) Start relays on Path A and Path B
    def start_path_a(spec: tuple[str, int, str, str, int]) -> None:
        node, _pid, rx_ip, next_ip, rseed = spec
        raw_part = (
            f"nohup {RAW_BIN} --role relay --bind {rx_ip} --listen {PORT_RAW} "
            f"--to {next_ip}:{PORT_RAW} --tos 0x28 >/tmp/live3_relay_raw.log 2>&1 &\n"
            if raw_mode == "udp"
            else ""
        )
        cmd = (
            "rm -f /tmp/live3_relay_*.log\n"
            f"{raw_part}"
            f"nohup {BATS_BIN} --role relay --bind {rx_ip} --listen {PORT_SINGLE} "
            f"--to {next_ip}:{PORT_SINGLE} --tos 0x28 --flush-ms {flush_ms} "
            f"--recode-seed {rseed} --quiet >/tmp/live3_relay_single.log 2>&1 &\n"
            f"nohup {BATS_BIN} --role relay --bind {rx_ip} --listen {PORT_DUAL} "
            f"--to {next_ip}:{PORT_DUAL} --tos 0x28 --flush-ms {flush_ms} "
            f"--recode-seed {rseed + 1000} --quiet >/tmp/live3_relay_dual.log 2>&1 &\n"
        )
        exec_node(node, cmd, timeout=20)
        wait_node_log(node, "/tmp/live3_relay_dual.log", "listening")

    def start_path_b(spec: tuple[str, int, str, str, int]) -> None:
        node, _pid, rx_ip, next_ip, rseed = spec
        cmd = (
            "rm -f /tmp/live3_relay_*.log\n"
            f"nohup {BATS_BIN} --role relay --bind {rx_ip} --listen {PORT_DUAL} "
            f"--to {next_ip}:{PORT_DUAL} --tos 0x30 --flush-ms {flush_ms} "
            f"--recode-seed {rseed + 1000} --quiet >/tmp/live3_relay_dual.log 2>&1 &\n"
        )
        exec_node(node, cmd, timeout=20)
        wait_node_log(node, "/tmp/live3_relay_dual.log", "listening")

    parallel_exec(bench.PATH_A_RELAYS, start_path_a)
    parallel_exec(bench.PATH_B_RELAYS, start_path_b)

    # 3) Launch all 3 sources simultaneously with per-flow batches + live UDP control ports!
    if raw_mode == "udp":
        raw_src_cmd = (
            f"nohup {RAW_BIN} --role source --ts-file {vid_file} --rate-kbps {rate_kbps} {loop_flag} "
            f"--tx-bind 10.1.1.1 --to 10.1.1.3:{PORT_RAW} --tos 0x28 >/tmp/live3_src_raw.log 2>&1 &\n"
        )
    else:
        raw_src_cmd = ""

    m3001_cmd = (
        "rm -f /tmp/live3_src_*.log\n"
        f"{raw_src_cmd}"
        f"nohup {BATS_BIN} --role source --ts-file {vid_file} --rate-kbps {rate_kbps} {loop_flag} "
        f"--k {k} --t {t_sz} --batches {rp['batches_single']} --seed {seed} --psi {psi_file} "
        f"--ctrl-bind 0.0.0.0 --ctrl-port {ctrl_port_single} "
        f"--tx-bind 10.1.1.1 --to 10.1.1.3:{PORT_SINGLE} --tos 0x28 --quiet >/tmp/live3_src_single.log 2>&1 &\n"
        f"nohup {BATS_BIN} --role source --ts-file {vid_file} --rate-kbps {rate_kbps} {loop_flag} "
        f"--k {k} --t {t_sz} --batches {rp['batches_dual']} --seed {seed} --psi {psi_file} "
        f"--ctrl-bind 0.0.0.0 --ctrl-port {ctrl_port_dual} "
        f"--tx-bind 10.1.1.1 --to 10.1.1.3:{PORT_DUAL} --tos 0x28 --to2 10.1.1.2:{PORT_DUAL} --tos2 0x30 "
        f"--quiet >/tmp/live3_src_dual.log 2>&1 &\n"
    )
    if raw_mode == "ref":
        exec_node(
            "m3016",
            f"nohup {RAW_BIN} --role source --ts-file {vid_file} --rate-kbps {rate_kbps} {loop_flag} "
            f"--to 127.0.0.1:{PORT_RAW} >/tmp/live3_src_raw.log 2>&1 &",
            timeout=15,
        )
    exec_node("m3001", m3001_cmd, timeout=20)

    # 4) Start unified Web Control & Dashboard Server on be0
    launch_be0_control_server(state_be0, http_port)

    vlc_res = setup_3way_vlc_on_m3016(raw_label, launch_vlc)

    print("\n================ 3-WAY LIVE VIDEO DEMO & CONTROL ACTIVE ================")
    print(f"  Profile:        {prof.get('profile_name', 'Default')}")
    print(f"  Total Error:    Path A = {rp['path_a_total_error_pct']:g}% ({rp['path_a_hop_loss_pct']:.2f}%/hop) | Path B = {rp['path_b_total_error_pct']:g}% ({rp['path_b_hop_loss_pct']:.2f}%/hop)")
    print(f"  Redundancy:     Single = {rp['flow_single_actual_redundancy_pct']:g}% (N={rp['batches_single']}) | Dual = {rp['flow_dual_actual_redundancy_pct']:g}% (N={rp['batches_dual']})")
    print(f"  Line Rate:      Path A = {rp['path_a_capacity_mbps']:g} Mbps | Path B = {rp['path_b_capacity_mbps']:g} Mbps")
    print(f"  Video Loop:     {'ENABLED' if loop_flag else 'DISABLED'} ({rate_kbps} kbps, K={k}, T={t_sz}B)")
    print(f"  m3016 3x VLC:   {vlc_res}")
    print(f"  Interactive Dashboard & Controls:  http://10.173.248.48:{http_port}/")
    print(f"    1) {raw_label:<18}: http://10.173.248.48:{http_port}/raw.ts")
    print(f"    2) SINGLE-PATH BATS  : http://10.173.248.48:{http_port}/single.ts")
    print(f"    3) DUAL-PATH BATS    : http://10.173.248.48:{http_port}/dual.ts")
    print("========================================================================\n")


def _post_be0_api(http_port: int, path: str, payload: dict) -> dict:
    body = json.dumps(payload)
    if ON_BE0:
        req = urllib.request.Request(
            f"http://127.0.0.1:{http_port}{path}",
            data=body.encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    proc = exec_be0(
        f"curl -sf -X POST -H 'Content-Type: application/json' -d {body!r} "
        f"http://127.0.0.1:{http_port}{path}",
        timeout=25,
    )
    return json.loads(proc.stdout)


def cmd_set(args: argparse.Namespace) -> None:
    payload: dict = {}
    if args.error_a is not None:
        payload["path_a_total_error_pct"] = args.error_a
    if args.error_b is not None:
        payload["path_b_total_error_pct"] = args.error_b
    if args.redundancy_single is not None:
        payload["flow_single_redundancy_pct"] = args.redundancy_single
    if args.redundancy_dual is not None:
        payload["flow_dual_redundancy_pct"] = args.redundancy_dual
    if args.cap_a is not None:
        payload["path_a_capacity_mbps"] = args.cap_a
    if args.cap_b is not None:
        payload["path_b_capacity_mbps"] = args.cap_b
    if args.loss is not None:
        target = args.link or "ALL"
        payload.setdefault("link_loss_pct", {})[target] = args.loss
    if args.cap is not None:
        target = args.link or "ALL"
        payload.setdefault("link_capacity_mbps", {})[target] = args.cap
    if not payload:
        raise SystemExit(
            "Specify at least one parameter (--link A1..B6|ALL --loss/--cap, "
            "--error-a/b, --redundancy-single/dual, --cap-a/b)"
        )
    res = _post_be0_api(args.http_port, "/api/params", payload)
    print(json.dumps(res, indent=2))


def cmd_loss(args: argparse.Namespace) -> None:
    """Backward-compatible per-hop loss mutation helper."""
    if args.loss_a is None and args.loss_b is None:
        raise SystemExit("Specify --loss-a and/or --loss-b (per-hop %)")
    payload = {}
    if args.loss_a is not None:
        payload["path_a_total_error_pct"] = cfg.per_hop_to_total_error(args.loss_a, 6)
    if args.loss_b is not None:
        payload["path_b_total_error_pct"] = cfg.per_hop_to_total_error(args.loss_b, 6)
    res = _post_be0_api(args.http_port, "/api/params", payload)
    print(f"[3way-demo] atomic live loss updated ({res.get('apply_ms', '?')} ms): {res.get('current', {})}")


def cmd_status(args: argparse.Namespace) -> None:
    if ON_BE0:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{args.http_port}/status.json", timeout=5) as resp:
                d = json.loads(resp.read().decode("utf-8"))
        except Exception:
            print("3-way demo does not appear to be running on be0.")
            return
    else:
        out = exec_be0(f"curl -sf http://127.0.0.1:{args.http_port}/status.json || echo '{{}}'", check=False, timeout=12).stdout.strip()
        try:
            d = json.loads(out)
        except Exception:
            print("3-way demo does not appear to be running.")
            return
    if not d or "state" not in d:
        print("3-way demo does not appear to be running.")
        return
    st = d["state"]
    cur = st.get("current", {})
    vid = st.get("video", {})
    topo = d.get("topology") or st.get("topology") or cfg.DEFAULT_NORMALIZED_TOPOLOGY
    loss_map = cur.get("link_loss_pct", {})
    cap_map = cur.get("link_capacity_mbps", {})
    summaries = cur.get("path_summaries") or {}
    path_lines = ""
    for p in topo.get("paths", []):
        pid = p["id"]
        lids = p.get("link_ids", [])
        ps = summaries.get(pid, {})
        tot_err = ps.get("total_error_pct", cfg.links_total_error_pct(loss_map, lids))
        min_cap = ps.get("min_capacity_mbps", cfg.links_bottleneck_capacity_mbps(cap_map, lids))
        l_str = " ".join(f"{lid}={loss_map.get(lid, 0):g}%" for lid in lids)
        c_str = " ".join(f"{lid}={cap_map.get(lid, 100):g}M" for lid in lids)
        path_lines += (
            f"  Path {pid} (E2E={tot_err:g}%, MinCap={min_cap:g}M):\n"
            f"    Loss: [{l_str}]\n"
            f"    Cap:  [{c_str}]\n"
        )
    print(
        f"Profile: {st.get('profile_name', '?')} | Topology: {topo.get('node_count','?')}N/{topo.get('path_count','?')}P/{topo.get('link_count','?')}L | "
        f"Loop: {'ON' if vid.get('loop', True) else 'OFF'}\n"
        f"{path_lines}"
        f"  Sender Redundancy:     Single={cur.get('flow_single_actual_redundancy_pct','?')}% (N={cur.get('batches_single','?')}) | "
        f"Dual={cur.get('flow_dual_actual_redundancy_pct','?')}% (N={cur.get('batches_dual','?')})\n"
        f"  1) RAW ({vid.get('raw_mode','?')}):    survival={d['raw'].get('recent_pct',0):.1f}% | rx={d['rx_mb'].get('raw',0):.2f}MB\n"
        f"  2) SINGLE-PATH:  decode={d['single'].get('recent_pct',0):.1f}% | Pkts A/B={d['single'].get('pkts_a',0)}/{d['single'].get('pkts_b',0)} | lat={d['single'].get('avg_lat_ms',0):.1f}ms\n"
        f"  3) DUAL-PATH:    decode={d['dual'].get('recent_pct',0):.1f}% | Pkts A/B={d['dual'].get('pkts_a',0)}/{d['dual'].get('pkts_b',0)} | lat={d['dual'].get('avg_lat_ms',0):.1f}ms"
    )


def cmd_stop(_args: argparse.Namespace) -> None:
    stop_3way(clear_tc=True, kill_vlc=True)
    print("[3way-demo] stopped all 3-way streams, web control server, demo VLCs, and cleared tc rules on all 12 VMs.")


def main() -> None:
    p = argparse.ArgumentParser(description="3-Way Side-by-Side Live Video Demo Controller")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("start", help="Start synchronized Raw + Single-Path + Dual-Path live streams")
    ps.add_argument("--profile", default=None, help="YAML/JSON profile path (default: configs/demo_default.yaml)")
    ps.add_argument("--raw-mode", choices=["udp", "ref"], default=None)
    ps.add_argument("--ts-file", default=None)
    ps.add_argument("--error-a", type=float, default=None, help="Path A total end-to-end channel error rate (%%)")
    ps.add_argument("--error-b", type=float, default=None, help="Path B total end-to-end channel error rate (%%)")
    ps.add_argument("--loss-a", type=float, default=None, help="Legacy per-hop Path A loss (%%)")
    ps.add_argument("--loss-b", type=float, default=None, help="Legacy per-hop Path B loss (%%)")
    ps.add_argument("--redundancy-single", type=float, default=None, help="Single-Path flow sender redundancy (%%)")
    ps.add_argument("--redundancy-dual", type=float, default=None, help="Dual-Path flow sender redundancy (%%)")
    ps.add_argument("--batches", type=int, default=None, help="Legacy batch count N for both flows")
    ps.add_argument("--cap-a", type=float, default=None, help="Path A channel capacity / line rate (Mbps)")
    ps.add_argument("--cap-b", type=float, default=None, help="Path B channel capacity / line rate (Mbps)")
    ps.add_argument("--cap-mbps", type=float, default=None, help="Legacy shared channel capacity (Mbps)")
    ps.add_argument("--k", type=int, default=None)
    ps.add_argument("--t", type=int, default=None)
    ps.add_argument("--rate-kbps", type=int, default=None)
    ps.add_argument("--delay-ms", type=int, default=None)
    ps.add_argument("--psi", default=None)
    ps.add_argument("--http-port", type=int, default=None)
    ps.add_argument("--loop", action="store_true", help="Force video loop enabled")
    ps.add_argument("--no-loop", action="store_true", help="Disable video loop")
    ps.add_argument("--no-vlc", action="store_true")
    ps.set_defaults(func=cmd_start)

    pset = sub.add_parser("set", help="Atomically update runtime parameters without restarting playback")
    pset.add_argument("--link", default=None, help="Target link ID (A1..A6, B1..B6, ALL, PATH_A, PATH_B)")
    pset.add_argument("--loss", type=float, default=None, help="Per-link noise/loss rate (%%) for --link (default ALL)")
    pset.add_argument("--cap", type=float, default=None, help="Per-link capacity (Mbps) for --link (default ALL)")
    pset.add_argument("--error-a", type=float, default=None, help="Path A total error rate (%%)")
    pset.add_argument("--error-b", type=float, default=None, help="Path B total error rate (%%)")
    pset.add_argument("--redundancy-single", type=float, default=None, help="Single-Path redundancy (%%)")
    pset.add_argument("--redundancy-dual", type=float, default=None, help="Dual-Path redundancy (%%)")
    pset.add_argument("--cap-a", type=float, default=None, help="Path A capacity (Mbps)")
    pset.add_argument("--cap-b", type=float, default=None, help="Path B capacity (Mbps)")
    pset.add_argument("--http-port", type=int, default=8088)
    pset.set_defaults(func=cmd_set)

    pl = sub.add_parser("loss", help="Legacy per-hop loss update (converts to total error rate)")
    pl.add_argument("--loss-a", type=float, default=None)
    pl.add_argument("--loss-b", type=float, default=None)
    pl.add_argument("--http-port", type=int, default=8088)
    pl.set_defaults(func=cmd_loss)

    pst = sub.add_parser("status", help="Show live parameters and stats for all 3 streams")
    pst.add_argument("--http-port", type=int, default=8088)
    pst.set_defaults(func=cmd_status)

    px = sub.add_parser("stop", help="Stop all 3-way streams, web server, and restore tc rules")
    px.set_defaults(func=cmd_stop)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
