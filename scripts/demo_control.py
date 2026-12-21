#!/usr/bin/env python3
"""Unified Web Dashboard + Runtime Parameter Control Server + HTTP TS Proxy for Multi-Path BATS Demo.

Fully topology-driven (supports arbitrary X nodes, Y paths, Z links defined in profile YAML/JSON):
  - Per-link or locked-all Link Noise / Loss Rate (tc qdisc change netem loss)
  - Per-link or locked-all Link Capacity / Line Rate (tc class change htb rate/ceil)
  - Per-flow Sender Redundancy: Single-Path & Dual-Path BATS (UDP ctrl < 1 ms)
  - Live "Update" readback endpoint (/api/refresh) that reads actual tc & BATS source parameters
  - Proxies live MPEG-TS streams (/raw.ts, /single.ts, /dual.ts) and telemetry from destination.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import copy
import http.client
import http.server
import json
import os
from pathlib import Path
import re
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.request
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import demo_config as cfg  # noqa: E402


def default_state_from_profile(prof: dict[str, Any]) -> dict[str, Any]:
    p = cfg.normalize_profile(prof)
    topo = p["topology"]
    nodes = topo.get("nodes", {})
    src_node = topo.get("source_node", "m3001")
    dst_node = topo.get("dest_node", "m3016")
    return {
        "profile_name": p.get("profile_name", "Default Demo"),
        "profile_path": p.get("profile_path", ""),
        "topology": copy.deepcopy(topo),
        "video": copy.deepcopy(p["video"]),
        "bats": copy.deepcopy(p["bats"]),
        "defaults": copy.deepcopy(p["runtime_params"]),
        "current": copy.deepcopy(p["runtime_params"]),
        "server": copy.deepcopy(p["server"]),
        "endpoints": {
            "m3001_ip": nodes.get(src_node, "10.10.10.171"),
            "m3016_ip": nodes.get(dst_node, "10.10.10.186"),
            "m3016_http_port": int(p["server"].get("m3016_http_port", 18088)),
            "ctrl_port_single": int(p["server"].get("ctrl_port_single", 19501)),
            "ctrl_port_dual": int(p["server"].get("ctrl_port_dual", 19502)),
        },
        "ssh_user": os.environ.get("BATS_SSH_USER", "nclab"),
        "ssh_key": os.environ.get("BATS_SSH_KEY", os.path.expanduser("~/.ssh/id_ed25519_bats")),
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "last_applied_at": time.strftime("%H:%M:%S"),
        "last_apply_ms": 0.0,
        "last_refreshed_at": time.strftime("%H:%M:%S"),
        "last_error": "",
    }


def send_udp_ctrl(ip: str, port: int, cmd: str, timeout: float = 1.0) -> dict[str, Any]:
    """Send a runtime control command (SET/GET) to bats_live_mp source and parse JSON ACK."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        for _ in range(2):
            s.sendto((cmd.strip() + "\n").encode("utf-8"), (ip, int(port)))
            try:
                data, _ = s.recvfrom(1024)
                return json.loads(data.decode("utf-8", errors="replace").strip())
            except socket.timeout:
                continue
        raise TimeoutError(f"No UDP ctrl reply from {ip}:{port}")
    finally:
        s.close()


def _parse_tc_live_output(output: str) -> tuple[dict[str, float], dict[str, float]]:
    """Parse combined `tc qdisc show` + `tc class show` output into (loss_by_handle, cap_by_classid)."""
    loss_by_handle: dict[str, float] = {}
    cap_by_classid: dict[str, float] = {}

    for line in output.splitlines():
        # Example: qdisc netem 10: dev enp6s19 parent 1:10 limit 10000 loss 5%
        m_q = re.search(r"\bqdisc\s+netem\s+([0-9a-fA-F]+:)", line)
        if m_q:
            hdl = m_q.group(1)
            m_loss = re.search(r"\bloss\s+([0-9]+(?:\.[0-9]+)?)%", line)
            loss_by_handle[hdl] = round(float(m_loss.group(1)), 4) if m_loss else 0.0
            continue

        # Example: class htb 1:10 root leaf 10: prio 0 rate 100Mbit ceil 100Mbit ...
        m_c = re.search(r"\bclass\s+htb\s+([0-9a-fA-F]+:[0-9a-fA-F]+)\b.*?\brate\s+([0-9]+(?:\.[0-9]+)?)([KMG]?bit)\b", line, re.IGNORECASE)
        if m_c:
            cid = m_c.group(1)
            cap_by_classid[cid] = cfg.parse_tc_rate_to_mbps(m_c.group(2), m_c.group(3))

    return loss_by_handle, cap_by_classid


class RuntimeController:
    def __init__(self, state_file: Path, dry_run: bool = False):
        self.state_file = state_file
        self.dry_run = dry_run
        self.lock = threading.Lock()
        self.apply_lock = threading.Lock()
        self.state: dict[str, Any] = self._load_state()
        self._m3016_cache: dict[str, Any] = {}
        self._m3016_cache_ts: float = 0.0

    def _load_state(self) -> dict[str, Any]:
        if self.state_file.exists():
            try:
                st = json.loads(self.state_file.read_text(encoding="utf-8"))
                topo = cfg.normalize_topology(st.get("topology"))
                st["topology"] = topo
                if isinstance(st.get("current"), dict):
                    cfg.sync_path_summaries(st["current"], topology=topo)
                if isinstance(st.get("defaults"), dict):
                    cfg.sync_path_summaries(st["defaults"], topology=topo)
                return st
            except Exception:
                pass
        return default_state_from_profile(cfg.DEFAULT_PROFILE)

    def _save_state_locked(self) -> None:
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        tmp.replace(self.state_file)

    def _node_ip(self, node: str, topo: dict[str, Any]) -> str:
        nodes = topo.get("nodes") or {}
        if node in nodes and nodes[node]:
            return str(nodes[node])
        return node

    def _ssh_exec(self, node: str, script: str, topo: dict[str, Any], timeout: int = 12) -> tuple[bool, str]:
        if self.dry_run:
            return True, "dry-run"
        ip = self._node_ip(node, topo)
        user = self.state.get("ssh_user", "nclab")
        key = self.state.get("ssh_key", os.path.expanduser("~/.ssh/id_ed25519_bats"))
        ctrl_path = "/tmp/live3-ctrl-ssh-%r@%h:%p"
        cmd = [
            "ssh",
            "-n",
            "-i", key,
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=5",
            "-o", "StrictHostKeyChecking=no",
            "-o", "ControlMaster=auto",
            "-o", "ControlPersist=180s",
            "-o", f"ControlPath={ctrl_path}",
            f"{user}@{ip}",
            script,
        ]
        try:
            proc = subprocess.run(cmd, text=True, capture_output=True, timeout=timeout)
            if proc.returncode != 0:
                return False, f"{node}: {(proc.stderr or proc.stdout).strip()[:200]}"
            return True, proc.stdout.strip()
        except Exception as exc:
            return False, f"{node}: {exc}"

    def _run_node_cmds(self, node_cmds: dict[str, list[str]], topo: dict[str, Any]) -> list[str]:
        if not node_cmds:
            return []
        errors: list[str] = []
        with ThreadPoolExecutor(max_workers=max(1, min(16, len(node_cmds)))) as pool:
            futs = {
                node: pool.submit(self._ssh_exec, node, " && ".join(cmds), topo)
                for node, cmds in node_cmds.items()
            }
            for _node, fut in futs.items():
                ok, msg = fut.result()
                if not ok:
                    errors.append(msg)
        return errors

    def apply_params(self, updates: dict[str, Any], force_all: bool = False) -> dict[str, Any]:
        """Atomically validate & apply per-link, per-path, or per-flow parameters for any topology."""
        t0 = time.monotonic()
        with self.apply_lock:
            with self.lock:
                topo = copy.deepcopy(self.state["topology"])
                cur = copy.deepcopy(self.state["current"])
                bats = self.state["bats"]
                ep = self.state["endpoints"]
                k = int(bats["k"])

            cfg.sync_path_summaries(cur, topology=topo)
            nxt = copy.deepcopy(cur)
            links: list[dict[str, Any]] = topo["links"]
            link_by_id: dict[str, dict[str, Any]] = {lk["id"]: lk for lk in links}
            all_link_ids: list[str] = [lk["id"] for lk in links]

            cur_losses: dict[str, float] = cur["link_loss_pct"]
            cur_caps: dict[str, float] = cur["link_capacity_mbps"]
            nxt_losses: dict[str, float] = nxt["link_loss_pct"]
            nxt_caps: dict[str, float] = nxt["link_capacity_mbps"]

            changed_loss_links: set[str] = set(all_link_ids) if force_all else set()
            changed_cap_links: set[str] = set(all_link_ids) if force_all else set()
            changed_red_single = force_all
            changed_red_dual = force_all
            errors: list[str] = []

            # Path-level updates for ANY configured path (including legacy path_a_* / path_b_*)
            for p in topo["paths"]:
                pid_lo = p["id"].lower()
                lids = p.get("link_ids", [])
                n_hops = max(1, len(lids))
                err_key = f"path_{pid_lo}_total_error_pct"
                cap_key = f"path_{pid_lo}_capacity_mbps"

                if err_key in updates and updates[err_key] is not None:
                    v = round(cfg.clamp(float(updates[err_key]), 0.0, 100.0), 2)
                    hop_v = cfg.total_error_to_per_hop(v, n_hops)
                    for lid in lids:
                        if force_all or hop_v != cur_losses.get(lid):
                            nxt_losses[lid] = hop_v
                            changed_loss_links.add(lid)

                if cap_key in updates and updates[cap_key] is not None:
                    v = round(cfg.clamp(float(updates[cap_key]), 0.5, 500.0), 2)
                    for lid in lids:
                        if force_all or v != cur_caps.get(lid):
                            nxt_caps[lid] = v
                            changed_cap_links.add(lid)

            # Per-link loss updates (group targets ALL / PATH_<id> expanded before individual link IDs)
            raw_link_loss = updates.get("link_loss_pct")
            if isinstance(raw_link_loss, dict):
                ordered_items = sorted(
                    raw_link_loss.items(),
                    key=lambda kv: 0 if cfg.is_group_target(kv[0], topo) else 1,
                )
                for target_key, raw_val in ordered_items:
                    if raw_val is None:
                        continue
                    try:
                        tids = cfg.expand_link_targets(target_key, topo)
                    except ValueError as exc:
                        errors.append(str(exc))
                        continue
                    v = round(cfg.clamp(float(raw_val), 0.0, 100.0), 4)
                    for lid in tids:
                        if force_all or v != cur_losses.get(lid) or v != nxt_losses.get(lid):
                            nxt_losses[lid] = v
                            changed_loss_links.add(lid)

            # Per-link capacity updates (group targets expanded before individual link IDs)
            raw_link_cap = updates.get("link_capacity_mbps")
            if isinstance(raw_link_cap, dict):
                ordered_items = sorted(
                    raw_link_cap.items(),
                    key=lambda kv: 0 if cfg.is_group_target(kv[0], topo) else 1,
                )
                for target_key, raw_val in ordered_items:
                    if raw_val is None:
                        continue
                    try:
                        tids = cfg.expand_link_targets(target_key, topo)
                    except ValueError as exc:
                        errors.append(str(exc))
                        continue
                    v = round(cfg.clamp(float(raw_val), 0.5, 500.0), 2)
                    for lid in tids:
                        if force_all or v != cur_caps.get(lid) or v != nxt_caps.get(lid):
                            nxt_caps[lid] = v
                            changed_cap_links.add(lid)

            # Recompute derived per-path summaries dynamically
            cfg.sync_path_summaries(nxt, topology=topo)

            if "flow_single_redundancy_pct" in updates and updates["flow_single_redundancy_pct"] is not None:
                v = round(cfg.clamp(float(updates["flow_single_redundancy_pct"]), 0.0, 200.0), 2)
                nb = cfg.redundancy_to_batches(v, k)
                actual = cfg.batches_to_redundancy(nb, k)
                if force_all or nb != cur.get("batches_single") or v != cur.get("flow_single_redundancy_pct"):
                    nxt["flow_single_redundancy_pct"] = actual
                    nxt["flow_single_actual_redundancy_pct"] = actual
                    nxt["batches_single"] = nb
                    changed_red_single = True

            if "flow_dual_redundancy_pct" in updates and updates["flow_dual_redundancy_pct"] is not None:
                v = round(cfg.clamp(float(updates["flow_dual_redundancy_pct"]), 0.0, 200.0), 2)
                nb = cfg.redundancy_to_batches(v, k)
                actual = cfg.batches_to_redundancy(nb, k)
                if force_all or nb != cur.get("batches_dual") or v != cur.get("flow_dual_redundancy_pct"):
                    nxt["flow_dual_redundancy_pct"] = actual
                    nxt["flow_dual_actual_redundancy_pct"] = actual
                    nxt["batches_dual"] = nb
                    changed_red_dual = True

            # 1) Direct UDP control to source BATS processes (< 1 ms)
            src_ip = ep.get("m3001_ip") or self._node_ip(topo.get("source_node", "m3001"), topo)
            if changed_red_single and not self.dry_run:
                try:
                    res = send_udp_ctrl(
                        src_ip,
                        int(ep.get("ctrl_port_single", 19501)),
                        f"SET batches {nxt['batches_single']}",
                    )
                    if res.get("ok"):
                        nxt["batches_single"] = int(res["batches"])
                        nxt["flow_single_redundancy_pct"] = float(res["redundancy_pct"])
                        nxt["flow_single_actual_redundancy_pct"] = float(res["redundancy_pct"])
                except Exception as exc:
                    errors.append(f"single_ctrl: {exc}")

            if changed_red_dual and not self.dry_run:
                try:
                    res = send_udp_ctrl(
                        src_ip,
                        int(ep.get("ctrl_port_dual", 19502)),
                        f"SET batches {nxt['batches_dual']}",
                    )
                    if res.get("ok"):
                        nxt["batches_dual"] = int(res["batches"])
                        nxt["flow_dual_redundancy_pct"] = float(res["redundancy_pct"])
                        nxt["flow_dual_actual_redundancy_pct"] = float(res["redundancy_pct"])
                except Exception as exc:
                    errors.append(f"dual_ctrl: {exc}")

            # 2) Atomic per-link tc qdisc/class change (ONLY touches actually modified links!)
            node_cmds: dict[str, list[str]] = {}
            for lid in all_link_ids:
                if lid in changed_cap_links:
                    lk = link_by_id[lid]
                    cap_val = nxt_caps[lid]
                    rate = cfg.rate_mbps_to_tc(cap_val)
                    burst = cfg.htb_burst_for_rate(cap_val)
                    cmd = (
                        f"sudo tc class change dev {lk['dev']} parent 1: classid {lk['classid']} "
                        f"htb rate {rate} ceil {rate} burst {burst} cburst {burst}"
                    )
                    node_cmds.setdefault(lk["node"], []).append(cmd)

            for lid in all_link_ids:
                if lid in changed_loss_links:
                    lk = link_by_id[lid]
                    loss_val = nxt_losses[lid]
                    cmd = (
                        f"sudo tc qdisc change dev {lk['dev']} parent {lk['classid']} "
                        f"handle {lk['handle']} netem loss {loss_val:g}% limit 10000"
                    )
                    node_cmds.setdefault(lk["node"], []).append(cmd)

            if node_cmds:
                errors.extend(self._run_node_cmds(node_cmds, topo))

            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
            with self.lock:
                self.state["current"] = nxt
                self.state["last_apply_ms"] = elapsed_ms
                self.state["last_applied_at"] = time.strftime("%H:%M:%S")
                self.state["last_error"] = "; ".join(errors)
                self._save_state_locked()

            return {
                "ok": len(errors) == 0,
                "errors": errors,
                "apply_ms": elapsed_ms,
                "changed_loss_links": sorted(changed_loss_links),
                "changed_cap_links": sorted(changed_cap_links),
                "current": nxt,
            }

    def refresh_live_state(self) -> dict[str, Any]:
        """Actively read current live tc loss/capacity from all topology nodes & UDP GET from BATS sources."""
        t0 = time.monotonic()
        with self.apply_lock:
            with self.lock:
                topo = copy.deepcopy(self.state["topology"])
                nxt = copy.deepcopy(self.state["current"])
                ep = copy.deepcopy(self.state["endpoints"])

            cfg.sync_path_summaries(nxt, topology=topo)
            errors: list[str] = []

            if not self.dry_run:
                # 1) Read live tc qdisc & class from every unique (node, dev) in topology
                node_devs: dict[str, set[str]] = {}
                for lk in topo["links"]:
                    node_devs.setdefault(lk["node"], set()).add(lk["dev"])

                def read_node_tc(node: str, devs: set[str]) -> tuple[str, bool, str]:
                    parts = [
                        f"echo __DEV__:{d}; tc qdisc show dev {d} 2>/dev/null || true; tc class show dev {d} 2>/dev/null || true"
                        for d in sorted(devs)
                    ]
                    ok, out = self._ssh_exec(node, " ; ".join(parts), topo, timeout=10)
                    return node, ok, out

                tc_parsed: dict[tuple[str, str], tuple[dict[str, float], dict[str, float]]] = {}
                with ThreadPoolExecutor(max_workers=max(1, min(16, len(node_devs)))) as pool:
                    futs = [pool.submit(read_node_tc, n, ds) for n, ds in node_devs.items()]
                    for fut in futs:
                        node, ok, out = fut.result()
                        if not ok:
                            errors.append(f"read_tc({node}): {out}")
                            continue
                        cur_dev = None
                        dev_buf: dict[str, list[str]] = {}
                        for ln in out.splitlines():
                            if ln.startswith("__DEV__:"):
                                cur_dev = ln.split(":", 1)[1].strip()
                                dev_buf.setdefault(cur_dev, [])
                            elif cur_dev is not None:
                                dev_buf[cur_dev].append(ln)
                        for d, lines in dev_buf.items():
                            tc_parsed[(node, d)] = _parse_tc_live_output("\n".join(lines))

                for lk in topo["links"]:
                    lid = lk["id"]
                    parsed = tc_parsed.get((lk["node"], lk["dev"]))
                    if not parsed:
                        continue
                    loss_map, cap_map = parsed
                    if lk["handle"] in loss_map:
                        nxt["link_loss_pct"][lid] = loss_map[lk["handle"]]
                    if lk["classid"] in cap_map:
                        nxt["link_capacity_mbps"][lid] = cap_map[lk["classid"]]

                # 2) Read live BATS batch counts / redundancy via UDP GET
                src_ip = ep.get("m3001_ip") or self._node_ip(topo.get("source_node", "m3001"), topo)
                for key_prefix, port_key in (("single", "ctrl_port_single"), ("dual", "ctrl_port_dual")):
                    try:
                        res = send_udp_ctrl(src_ip, int(ep.get(port_key, 19501)), "GET", timeout=0.8)
                        if res.get("ok"):
                            nxt[f"batches_{key_prefix}"] = int(res["batches"])
                            nxt[f"flow_{key_prefix}_redundancy_pct"] = float(res["redundancy_pct"])
                            nxt[f"flow_{key_prefix}_actual_redundancy_pct"] = float(res["redundancy_pct"])
                    except Exception as exc:
                        errors.append(f"{key_prefix}_get: {exc}")

            cfg.sync_path_summaries(nxt, topology=topo)
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
            with self.lock:
                self.state["current"] = nxt
                self.state["last_refreshed_at"] = time.strftime("%H:%M:%S")
                self.state["last_error"] = "; ".join(errors)
                self._save_state_locked()

            # Force a fresh m3016 telemetry read as well
            self._m3016_cache_ts = 0.0
            full = self.get_full_status()
            full["ok"] = len(errors) == 0
            full["errors"] = errors
            full["refresh_ms"] = elapsed_ms
            full["current"] = nxt
            return full

    def reset_to_defaults(self) -> dict[str, Any]:
        with self.lock:
            defaults = copy.deepcopy(self.state["defaults"])
        return self.apply_params(defaults, force_all=True)

    def _fetch_m3016_status(self) -> dict[str, Any]:
        now = time.monotonic()
        if now - self._m3016_cache_ts < 0.35 and self._m3016_cache:
            return self._m3016_cache
        if self.dry_run:
            return {
                "raw": {"windows": 20, "recent_pct": 100.0, "recent": [{"id": i, "pct": 100.0} for i in range(20)]},
                "single": {"gens_total": 20, "gens_ok": 20, "recent_pct": 100.0, "pkts_a": 2960, "pkts_b": 0, "avg_lat_ms": 12.4, "recent": [{"id": i, "ok": 1} for i in range(20)]},
                "dual": {"gens_total": 20, "gens_ok": 20, "recent_pct": 100.0, "pkts_a": 1520, "pkts_b": 1440, "avg_lat_ms": 11.8, "recent": [{"id": i, "ok": 1} for i in range(20)]},
                "rx_mb": {"raw": 12.4, "single": 12.4, "dual": 12.4},
                "m3016_online": True,
            }
        ep = self.state["endpoints"]
        url = f"http://{ep['m3016_ip']}:{ep['m3016_http_port']}/status.json"
        try:
            with urllib.request.urlopen(url, timeout=1.2) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                data["m3016_online"] = True
                self._m3016_cache = data
                self._m3016_cache_ts = now
                return data
        except Exception:
            fallback = dict(self._m3016_cache) if self._m3016_cache else {
                "raw": {"windows": 0, "recent_pct": 0.0, "recent": []},
                "single": {"gens_total": 0, "gens_ok": 0, "recent_pct": 0.0, "pkts_a": 0, "pkts_b": 0, "avg_lat_ms": 0.0, "recent": []},
                "dual": {"gens_total": 0, "gens_ok": 0, "recent_pct": 0.0, "pkts_a": 0, "pkts_b": 0, "avg_lat_ms": 0.0, "recent": []},
                "rx_mb": {"raw": 0.0, "single": 0.0, "dual": 0.0},
            }
            fallback["m3016_online"] = False
            return fallback

    def get_full_status(self) -> dict[str, Any]:
        m_data = self._fetch_m3016_status()
        with self.lock:
            topo = copy.deepcopy(self.state["topology"])
            st = {
                "profile_name": self.state.get("profile_name", ""),
                "profile_path": self.state.get("profile_path", ""),
                "topology": topo,
                "video": self.state.get("video", {}),
                "bats": self.state.get("bats", {}),
                "defaults": self.state.get("defaults", {}),
                "current": self.state.get("current", {}),
                "started_at": self.state.get("started_at", ""),
                "last_applied_at": self.state.get("last_applied_at", ""),
                "last_apply_ms": self.state.get("last_apply_ms", 0.0),
                "last_refreshed_at": self.state.get("last_refreshed_at", ""),
                "last_error": self.state.get("last_error", ""),
                "dry_run": self.dry_run,
            }
        return {
            "state": st,
            "topology": topo,
            "links": topo["links"],
            "dest_online": m_data.get("m3016_online", False),
            "m3016_online": m_data.get("m3016_online", False),
            "raw": m_data.get("raw", {}),
            "single": m_data.get("single", {}),
            "dual": m_data.get("dual", {}),
            "rx_mb": m_data.get("rx_mb", {"raw": 0, "single": 0, "dual": 0}),
        }


DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Multi-Path BATS Live Video Demo &amp; Runtime Control</title>
<style>
:root {
  --bg: #0b1120;
  --panel: #131c31;
  --panel-2: #1a2640;
  --border: #263554;
  --text: #e2e8f0;
  --muted: #94a3b8;
  --accent: #38bdf8;
  --green: #4ade80;
  --amber: #fbbf24;
  --red: #f87171;
  --purple: #a78bfa;
}
* { box-sizing: border-box; }
body {
  font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
  background: var(--bg);
  color: var(--text);
  max-width: 1280px;
  margin: 18px auto;
  padding: 0 16px 32px;
}
.hdr {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 14px;
  padding: 16px 20px;
  margin-bottom: 16px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.hdr h1 { margin: 0; font-size: 20px; letter-spacing: -0.01em; }
.badges { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-top: 6px; }
.badge {
  font-size: 12px;
  padding: 3px 9px;
  border-radius: 999px;
  background: var(--panel-2);
  border: 1px solid var(--border);
  color: var(--muted);
}
.badge.ok { color: var(--green); border-color: #166534; background: #052e16; }
.badge.warn { color: var(--amber); border-color: #854d0e; background: #422006; }
.badge.err { color: var(--red); border-color: #991b1b; background: #450a0a; }
.badge.info { color: var(--accent); border-color: #075985; background: #082f49; }

.cols { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; margin-bottom: 16px; }
@media (max-width: 920px) { .cols { grid-template-columns: 1fr; } }
.card {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 14px;
  padding: 16px 18px;
  box-shadow: 0 4px 18px rgba(0, 0, 0, 0.25);
}
.card h3 { margin: 0 0 6px 0; font-size: 15px; display: flex; justify-content: space-between; align-items: center; }
.big { font-size: 40px; font-weight: 800; line-height: 1.1; margin: 8px 0 6px; font-variant-numeric: tabular-nums; }
.sub { color: var(--muted); font-size: 12.5px; }
.bar { display: flex; gap: 3px; height: 22px; margin-top: 10px; }
.cell { flex: 1; border-radius: 3px; min-width: 4px; }
.ok-cell { background: #16a34a; }
.warn-cell { background: #d97706; }
.drop-cell { background: #dc2626; }
.url-row { display: flex; align-items: center; gap: 6px; margin-top: 4px; }
.url-row code {
  background: var(--bg); padding: 3px 7px; border-radius: 6px;
  color: var(--amber); font-size: 11.5px; word-break: break-all; flex: 1;
}
.btn-copy {
  background: var(--panel-2); color: var(--text); border: 1px solid var(--border);
  border-radius: 6px; padding: 3px 8px; font-size: 11px; cursor: pointer;
}
.btn-copy:hover { border-color: var(--accent); color: var(--accent); }

/* Runtime Control Panel */
.ctrl-section {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 14px;
  padding: 18px 20px;
  margin-bottom: 16px;
}
.ctrl-head {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
  gap: 10px; margin-bottom: 14px; padding-bottom: 12px; border-bottom: 1px solid var(--border);
}
.ctrl-head h2 { margin: 0; font-size: 17px; }
.ctrl-grid { display: grid; grid-template-columns: 1.6fr 1fr; gap: 14px; }
@media (max-width: 960px) { .ctrl-grid { grid-template-columns: 1fr; } }

/* Dynamic Topology Strip (arbitrary X nodes, Y paths, Z links) */
.topo-wrap {
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 10px 12px;
  margin-bottom: 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.topo-row {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}
.topo-path-tag {
  font-size: 11.5px;
  font-weight: 700;
  min-width: 64px;
}
.topo-node {
  font-size: 11px;
  font-weight: 600;
  color: var(--muted);
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 3px 6px;
}
.link-pill {
  background: var(--panel-2);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 4px 7px;
  cursor: pointer;
  color: var(--text);
  font-size: 11px;
  line-height: 1.25;
  text-align: center;
  transition: border-color .12s, background .12s, transform .1s, box-shadow .12s;
  min-width: 68px;
}
.link-pill:hover { border-color: var(--accent); transform: translateY(-1px); }
.link-pill .lid { font-weight: 800; display: block; font-size: 11.5px; }
.link-pill .lval { color: var(--muted); font-size: 10.5px; font-variant-numeric: tabular-nums; }
.link-pill.loss-warn { border-color: #b45309; background: #2c1a06; }
.link-pill.loss-warn .lval { color: var(--amber); }
.link-pill.loss-high { border-color: #b91c1c; background: #360c0c; }
.link-pill.loss-high .lval { color: var(--red); }
.link-pill.cap-low { border-color: #0284c7; background: #0c2742; }
.link-pill.selected {
  border-color: var(--accent) !important;
  box-shadow: 0 0 0 2px rgba(56, 189, 248, 0.35);
}
.link-pill.locked-all {
  border-color: #475569;
  box-shadow: 0 0 0 1px rgba(56, 189, 248, 0.2);
}
.topo-summary {
  margin-left: auto;
  font-size: 11.5px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.selector-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 14px;
  padding: 10px 12px;
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 10px;
}
.link-select {
  background: var(--panel);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 6px 10px;
  font-size: 13px;
  font-weight: 600;
  outline: none;
  cursor: pointer;
  min-width: 220px;
}
.link-select:focus { border-color: var(--accent); }
.link-select:disabled { opacity: 0.55; cursor: not-allowed; }
.lock-check {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 12.5px;
  font-weight: 700;
  color: var(--text);
  cursor: pointer;
  user-select: none;
  padding: 5px 10px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--panel);
}
.lock-check.active {
  border-color: #0284c7;
  background: #082f49;
  color: var(--accent);
}
.lock-check input[type="checkbox"] {
  width: 15px;
  height: 15px;
  accent-color: var(--accent);
  cursor: pointer;
}

.param-group {
  background: var(--panel-2);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 14px 15px;
}
.param-group-title {
  font-size: 13.5px; font-weight: 700; margin: 0 0 12px 0;
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
}
.param-item { margin-bottom: 14px; }
.param-item:last-child { margin-bottom: 0; }
.param-label-row {
  display: flex; justify-content: space-between; align-items: baseline;
  margin-bottom: 6px; gap: 8px;
}
.param-label { font-size: 13px; font-weight: 600; color: var(--text); }
.param-derived { font-size: 11.5px; color: var(--muted); font-variant-numeric: tabular-nums; }

.param-controls {
  display: flex;
  align-items: center;
  gap: 8px;
}
.step-btn {
  width: 32px;
  height: 32px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg);
  color: var(--text);
  font-size: 14px;
  font-weight: 700;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  user-select: none;
  flex-shrink: 0;
  transition: border-color .12s, background .12s;
}
.step-btn:hover { border-color: var(--accent); background: #1e293b; color: var(--accent); }
.step-btn:active { transform: scale(0.95); }

input[type="range"].slider {
  flex: 1;
  accent-color: var(--accent);
  height: 6px;
  cursor: pointer;
  min-width: 70px;
}
.num-wrap {
  display: flex;
  align-items: center;
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 2px 7px;
  flex-shrink: 0;
}
.num-wrap:focus-within { border-color: var(--accent); }
.num-input {
  width: 58px;
  background: transparent;
  border: none;
  color: #fff;
  font-size: 13.5px;
  font-weight: 700;
  text-align: right;
  font-variant-numeric: tabular-nums;
  outline: none;
}
.num-unit {
  color: var(--muted);
  font-size: 11.5px;
  margin-left: 3px;
  user-select: none;
}

.preset-row {
  display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px;
  padding-top: 12px; border-top: 1px solid var(--border); align-items: center;
}
.btn {
  background: var(--panel-2);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 6px 12px;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  transition: border-color .15s, background .15s;
}
.btn:hover { border-color: var(--accent); color: #fff; }
.btn.primary { background: #0369a1; border-color: #0284c7; color: #fff; }
.btn.primary:hover { background: #0284c7; }
.btn.refresh { background: #064e3b; border-color: #059669; color: #d1fae5; }
.btn.refresh:hover { background: #047857; color: #fff; }
</style>
</head>
<body>
<div class="hdr">
  <div>
    <h1 id="hdr_title">Multi-Path BATS Live Video Demo &amp; Runtime Control</h1>
    <div class="badges">
      <span class="badge info" id="b_profile">Profile: Loading...</span>
      <span class="badge" id="b_topo">Topology: Loading...</span>
      <span class="badge ok" id="b_loop">Video Loop: ON</span>
      <span class="badge" id="b_bats">K=256, T=376B</span>
      <span class="badge" id="b_dest">Streams: checking...</span>
    </div>
  </div>
  <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
    <span class="badge" id="b_apply">Ready</span>
    <button class="btn refresh" title="Read live parameter values directly from nodes &amp; sources" onclick="refreshFromLive()">Update (Read Live)</button>
    <button class="btn primary" onclick="resetProfile()">Reset to Profile Defaults</button>
  </div>
</div>

<!-- 3-Way Live Video Telemetry -->
<div class="cols">
  <div class="card">
    <h3 style="color:#f59e0b">
      <span>1. RAW (<span id="rawmode">UDP</span>)</span>
      <span class="badge" id="r_rx">0 MB</span>
    </h3>
    <div class="url-row">
      <code id="u_raw"></code>
      <button class="btn-copy" onclick="copyText('u_raw')">Copy</button>
    </div>
    <div class="big" id="p_raw">-</div>
    <div class="sub" id="m_raw">Packet Survival Rate (last 10s)</div>
    <div class="bar" id="b_raw"></div>
  </div>

  <div class="card">
    <h3 style="color:#f87171">
      <span>2. SINGLE-PATH BATS</span>
      <span class="badge" id="s_tag">N=37</span>
    </h3>
    <div class="url-row">
      <code id="u_single"></code>
      <button class="btn-copy" onclick="copyText('u_single')">Copy</button>
    </div>
    <div class="big" id="p_single">-</div>
    <div class="sub" id="m_single">Decode Rate (last 20 gens)</div>
    <div class="bar" id="b_single"></div>
  </div>

  <div class="card">
    <h3 style="color:#4ade80">
      <span>3. DUAL-PATH BATS</span>
      <span class="badge" id="d_tag">N=37</span>
    </h3>
    <div class="url-row">
      <code id="u_dual"></code>
      <button class="btn-copy" onclick="copyText('u_dual')">Copy</button>
    </div>
    <div class="big" id="p_dual">-</div>
    <div class="sub" id="m_dual">Decode Rate (last 20 gens)</div>
    <div class="bar" id="b_dual"></div>
  </div>
</div>

<!-- Interactive Runtime Parameter Controls -->
<div class="ctrl-section">
  <div class="ctrl-head">
    <h2>Live Runtime Parameter Controls (Zero-Restart)</h2>
    <span class="sub" id="ctrl_err" style="color:#f87171"></span>
  </div>

  <!-- Dynamically Rendered Topology Strip (X nodes, Y paths, Z links) -->
  <div class="topo-wrap" id="topo_wrap">
    <span class="sub">Loading topology...</span>
  </div>

  <div class="ctrl-grid">
    <!-- a) Per-Link / Locked-All Link & Node Controls -->
    <div class="param-group">
      <div class="param-group-title" style="color:#f87171">
        <span>a) Link / Node Parameters (Individual or All Locked)</span>
        <span class="sub" id="mode_badge">Locked: All links</span>
      </div>

      <div class="selector-bar">
        <label for="sel_link" class="param-label">Target Link:</label>
        <select id="sel_link" class="link-select" onchange="onSelectLink(this.value)" disabled></select>

        <label class="lock-check active" id="lbl_lock_all" title="Lock all links together to change simultaneously; uncheck to edit one link individually">
          <input type="checkbox" id="chk_lock_all" checked onchange="onToggleLockAll(this.checked)">
          <span>Change all links (Lock all)</span>
        </label>

        <button type="button" class="btn refresh" style="margin-left:auto" title="Read current live parameter values from nodes" onclick="refreshFromLive()">Update</button>
      </div>

      <div class="param-item">
        <div class="param-label-row">
          <span class="param-label">Link Noise / Loss Rate</span>
          <span class="param-derived" id="der_link_loss">All links: 0%</span>
        </div>
        <div class="param-controls">
          <button class="step-btn" title="Decrease loss rate (-1%)" onclick="stepLinkLoss(-1)">&minus;</button>
          <input type="range" class="slider" id="sl_link_loss" min="0" max="100" step="0.5" value="0"
                 oninput="onLinkLossSlider(this.value)">
          <button class="step-btn" title="Increase loss rate (+1%)" onclick="stepLinkLoss(1)">+</button>
          <div class="num-wrap">
            <input type="number" class="num-input" id="num_link_loss" min="0" max="100" step="0.5" value="0"
                   onchange="onLinkLossNumber(this.value)">
            <span class="num-unit">%</span>
          </div>
        </div>
      </div>

      <div class="param-item">
        <div class="param-label-row">
          <span class="param-label">Link Capacity / Line Rate</span>
          <span class="param-derived" id="der_link_cap">All links: 100 Mbps</span>
        </div>
        <div class="param-controls">
          <button class="step-btn" title="Decrease link capacity" onclick="stepLinkCap(-1)">&minus;</button>
          <input type="range" class="slider" id="sl_link_cap" min="1" max="300" step="1" value="100"
                 oninput="onLinkCapSlider(this.value)">
          <button class="step-btn" title="Increase link capacity" onclick="stepLinkCap(1)">+</button>
          <div class="num-wrap">
            <input type="number" class="num-input" id="num_link_cap" min="0.5" max="500" step="0.5" value="100"
                   onchange="onLinkCapNumber(this.value)">
            <span class="num-unit">Mbps</span>
          </div>
        </div>
      </div>
    </div>

    <!-- b) Sender Redundancy Per Flow -->
    <div class="param-group">
      <div class="param-group-title" style="color:#a78bfa">
        <span>b) Sender Redundancy (Per Flow)</span>
        <span class="sub">Step = 1 batch</span>
      </div>

      <div class="param-item">
        <div class="param-label-row">
          <span class="param-label">Single-Path Flow</span>
          <span class="param-derived" id="der_red_single">N=37</span>
        </div>
        <div class="param-controls">
          <button class="step-btn" title="Decrease by 1 batch" onclick="stepRedundancy('flow_single_redundancy_pct', -1)">&minus;</button>
          <input type="range" class="slider" id="sl_flow_single_redundancy_pct" min="0" max="100" step="3.125" value="15.63"
                 oninput="onFlowSlider('flow_single_redundancy_pct', this.value)">
          <button class="step-btn" title="Increase by 1 batch" onclick="stepRedundancy('flow_single_redundancy_pct', 1)">+</button>
          <div class="num-wrap">
            <input type="number" class="num-input" id="num_flow_single_redundancy_pct" min="0" max="200" step="3.125" value="15.63"
                   onchange="onFlowNumber('flow_single_redundancy_pct', this.value)">
            <span class="num-unit">%</span>
          </div>
        </div>
      </div>

      <div class="param-item">
        <div class="param-label-row">
          <span class="param-label">Dual-Path Flow</span>
          <span class="param-derived" id="der_red_dual">N=37</span>
        </div>
        <div class="param-controls">
          <button class="step-btn" title="Decrease by 1 batch" onclick="stepRedundancy('flow_dual_redundancy_pct', -1)">&minus;</button>
          <input type="range" class="slider" id="sl_flow_dual_redundancy_pct" min="0" max="100" step="3.125" value="15.63"
                 oninput="onFlowSlider('flow_dual_redundancy_pct', this.value)">
          <button class="step-btn" title="Increase by 1 batch" onclick="stepRedundancy('flow_dual_redundancy_pct', 1)">+</button>
          <div class="num-wrap">
            <input type="number" class="num-input" id="num_flow_dual_redundancy_pct" min="0" max="200" step="3.125" value="15.63"
                   onchange="onFlowNumber('flow_dual_redundancy_pct', this.value)">
            <span class="num-unit">%</span>
          </div>
        </div>
      </div>
    </div>
  </div>

  <!-- Dynamically Built Quick Demo Scenarios -->
  <div class="preset-row" id="preset_row"></div>
</div>

<script>
const ORIGIN = location.origin;
document.getElementById('u_raw').textContent = ORIGIN + '/raw.ts';
document.getElementById('u_single').textContent = ORIGIN + '/single.ts';
document.getElementById('u_dual').textContent = ORIGIN + '/dual.ts';

const FLOW_KEYS = ['flow_single_redundancy_pct', 'flow_dual_redundancy_pct'];
const PATH_COLORS = ['#38bdf8', '#a78bfa', '#34d399', '#fbbf24', '#f472b6', '#fb923c'];

let gTopo = { name: '', nodes: {}, paths: [], links: [], node_count: 0, path_count: 0, link_count: 0 };
let gTopoSig = '';
let gK = 256;
let gLockAll = true;        // Default: all links locked together at 0% noise
let gSelectedLink = '';
let gCurrent = {
  link_loss_pct: {},
  link_capacity_mbps: {},
  flow_single_redundancy_pct: 15.63,
  flow_dual_redundancy_pct: 15.63,
};
let dirtyUntil = {};
let pendingUpdates = {};
let debounceTimer = null;

function copyText(id) {
  const txt = document.getElementById(id).textContent;
  navigator.clipboard?.writeText(txt).catch(() => {});
}

function escHtml(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function col(p) { return p >= 95 ? '#4ade80' : (p >= 60 ? '#fbbf24' : '#f87171'); }

function clampNum(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }

function fmtShort(v) {
  const n = Number(v) || 0;
  return Number.isInteger(n) ? String(n) : n.toFixed(1).replace(/\.0$/, '');
}

function allLinkIds() { return (gTopo.links || []).map(l => l.id); }

function linkMeta(id) {
  return (gTopo.links || []).find(l => l.id === id) || { id: id || '-', label: id || '-', path: '', src: '', dst: '' };
}

function pathTotalError(ids) {
  const map = gCurrent.link_loss_pct || {};
  let surv = 1.0;
  for (const id of ids) {
    const p = clampNum(Number(map[id] ?? 0), 0, 100);
    surv *= (1 - p / 100);
  }
  return Math.round((1 - surv) * 10000) / 100;
}

function pathMinCap(ids) {
  const map = gCurrent.link_capacity_mbps || {};
  if (!ids.length) return 100;
  let m = 500;
  for (const id of ids) {
    m = Math.min(m, clampNum(Number(map[id] ?? 100), 0.5, 500));
  }
  return Math.round(m * 100) / 100;
}

function redToBatches(pct) {
  const p = clampNum(Number(pct) || 0, 0, 200);
  const minB = Math.ceil(gK / 8);
  return Math.max(minB, Math.min(512, Math.round((gK * (1 + p / 100)) / 8)));
}

function batchesToRed(nb) {
  return Math.round(((8 * nb) / gK - 1) * 10000) / 100;
}

function markDirty(key) { dirtyUntil[key] = Date.now() + 2000; }

function setLockUI(lockAll) {
  gLockAll = !!lockAll;
  const chk = document.getElementById('chk_lock_all');
  const sel = document.getElementById('sel_link');
  const lbl = document.getElementById('lbl_lock_all');
  if (chk) chk.checked = gLockAll;
  if (sel) sel.disabled = gLockAll;
  if (lbl) lbl.classList.toggle('active', gLockAll);
}

function applyTopology(topo) {
  if (!topo || !Array.isArray(topo.links) || topo.links.length === 0) return;
  const sig = JSON.stringify(topo.links.map(l => [l.id, l.path, l.label, l.src, l.dst])) + '|' +
              JSON.stringify((topo.paths || []).map(p => [p.id, p.name, p.link_ids]));
  gTopo = topo;

  const ids = allLinkIds();
  if (!gSelectedLink || !ids.includes(gSelectedLink)) {
    gSelectedLink = ids[0] || '';
  }

  document.getElementById('hdr_title').textContent = `Multi-Path BATS Live Video Demo (${topo.name || ''})`;
  document.getElementById('b_topo').textContent =
    `${topo.node_count || Object.keys(topo.nodes || {}).length} Nodes · ${topo.path_count || (topo.paths || []).length} Paths · ${ids.length} Links`;

  if (sig === gTopoSig) return;
  gTopoSig = sig;

  // Rebuild Target Link dropdown dynamically from topology (zero hardcoding)
  const sel = document.getElementById('sel_link');
  sel.innerHTML = '';
  for (const p of (topo.paths || [])) {
    const grp = document.createElement('optgroup');
    grp.label = `${p.name || ('Path ' + p.id)} (${(p.link_ids || []).length} links)`;
    for (const lid of (p.link_ids || [])) {
      const lk = linkMeta(lid);
      const opt = document.createElement('option');
      opt.value = lk.id;
      opt.textContent = `${lk.label} (Hop ${lk.hop})`;
      grp.appendChild(opt);
    }
    sel.appendChild(grp);
  }
  sel.value = gSelectedLink;
  setLockUI(gLockAll);

  // Rebuild Quick Scenarios dynamically based on loaded topology
  renderPresets();
}

function renderPresets() {
  const row = document.getElementById('preset_row');
  if (!row) return;
  const ids = allLinkIds();
  const paths = gTopo.paths || [];
  if (!ids.length) { row.innerHTML = ''; return; }

  const p0 = paths[0];
  const p0Links = (p0 && p0.link_ids && p0.link_ids.length) ? p0.link_ids : ids;
  const midLink = p0Links[Math.floor((p0Links.length - 1) / 2)] || ids[0];

  const presets = [
    { label: `Clean (All ${ids.length} Links 0%)`, payload: { link_loss_pct: { ALL: 0 } }, opts: { lockAll: true } },
    { label: `Bottleneck ${midLink} (20% Loss)`, payload: { link_loss_pct: { ALL: 0, [midLink]: 20 } }, opts: { lockAll: false, selectLink: midLink } },
    { label: `Bottleneck ${midLink} (2 Mbps)`, payload: { link_capacity_mbps: { ALL: 100, [midLink]: 2 } }, opts: { lockAll: false, selectLink: midLink } },
  ];
  if (paths.length >= 2) {
    const faultMap = { ALL: 0, ['PATH_' + p0.id]: 5 };
    presets.push({
      label: `Path ${p0.id} Fault (5%/hop)`,
      payload: { link_loss_pct: faultMap },
      opts: { lockAll: false, selectLink: p0Links[0] },
    });
  }
  presets.push(
    { label: 'All Links 3%/hop', payload: { link_loss_pct: { ALL: 3 } }, opts: { lockAll: true } },
    { label: 'Restore 100 Mbps (All)', payload: { link_capacity_mbps: { ALL: 100 } }, opts: { lockAll: true } },
  );

  row.innerHTML = '<span class="sub" style="margin-right:4px"><b>Quick Scenarios:</b></span>';
  for (const pr of presets) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'btn';
    b.textContent = pr.label;
    b.onclick = () => applyPreset(pr.payload, pr.opts);
    row.appendChild(b);
  }
}

function onToggleLockAll(checked) {
  setLockUI(checked);
  dirtyUntil['link_loss'] = 0;
  dirtyUntil['link_cap'] = 0;
  syncLinkWidgets();
  renderTopology();
}

function onSelectLink(id) {
  if (!allLinkIds().includes(id)) return;
  gSelectedLink = id;
  dirtyUntil['link_loss'] = 0;
  dirtyUntil['link_cap'] = 0;
  syncLinkWidgets();
  renderTopology();
}

function pickLinkFromTopology(id) {
  if (!allLinkIds().includes(id)) return;
  gSelectedLink = id;
  document.getElementById('sel_link').value = id;
  setLockUI(false);
  dirtyUntil['link_loss'] = 0;
  dirtyUntil['link_cap'] = 0;
  syncLinkWidgets();
  renderTopology();
}

function renderTopology() {
  const wrap = document.getElementById('topo_wrap');
  if (!wrap) return;
  const paths = gTopo.paths || [];
  if (!paths.length) return;

  const lossMap = gCurrent.link_loss_pct || {};
  const capMap = gCurrent.link_capacity_mbps || {};

  let html = '';
  paths.forEach((p, idx) => {
    const lids = p.link_ids || [];
    if (!lids.length) return;
    const color = PATH_COLORS[idx % PATH_COLORS.length];
    const links = lids.map(id => linkMeta(id));
    let rowHtml = `<div class="topo-row">`;
    rowHtml += `<span class="topo-path-tag" style="color:${color}" title="${escHtml(p.name || p.id)}">Path ${escHtml(p.id)}</span>`;
    let prevDst = null;
    for (const lk of links) {
      if (lk.src && lk.src !== prevDst) {
        rowHtml += `<span class="topo-node">${escHtml(lk.src)}</span>`;
      }
      const loss = Number(lossMap[lk.id] ?? 0);
      const cap = Number(capMap[lk.id] ?? 100);
      const cls = ['link-pill'];
      if (loss >= 10) cls.push('loss-high');
      else if (loss > 0) cls.push('loss-warn');
      else if (cap < 20) cls.push('cap-low');
      if (gLockAll) cls.push('locked-all');
      else if (lk.id === gSelectedLink) cls.push('selected');
      const tip = `${lk.label} | Node: ${lk.node} (${lk.dev}, ${lk.classid}) | Loss: ${loss}% | Cap: ${cap} Mbps — Click to edit individually`;
      rowHtml += `<button type="button" class="${cls.join(' ')}" title="${escHtml(tip)}" onclick="pickLinkFromTopology('${escHtml(lk.id)}')">` +
                 `<span class="lid">${escHtml(lk.id)}</span>` +
                 `<span class="lval">${fmtShort(loss)}% · ${fmtShort(cap)}M</span>` +
                 `</button>`;
      if (lk.dst) {
        rowHtml += `<span class="topo-node">${escHtml(lk.dst)}</span>`;
        prevDst = lk.dst;
      } else {
        prevDst = null;
      }
    }
    const e2e = pathTotalError(lids);
    const minC = pathMinCap(lids);
    rowHtml += `<span class="topo-summary">E2E Loss: <b>${e2e.toFixed(1)}%</b> · Min Cap: <b>${fmtShort(minC)}M</b></span>`;
    rowHtml += `</div>`;
    html += rowHtml;
  });
  wrap.innerHTML = html;
}

function syncLinkWidgets() {
  const ids = allLinkIds();
  if (!ids.length) return;
  const lossMap = gCurrent.link_loss_pct || {};
  const capMap = gCurrent.link_capacity_mbps || {};
  const now = Date.now();
  const meta = linkMeta(gSelectedLink);

  const lossVals = ids.map(id => Number(lossMap[id] ?? 0));
  const capVals = ids.map(id => Number(capMap[id] ?? 100));
  const minLoss = Math.min(...lossVals), maxLoss = Math.max(...lossVals);
  const minCap = Math.min(...capVals), maxCap = Math.max(...capVals);
  const lossMixed = Math.abs(maxLoss - minLoss) > 0.005;
  const capMixed = Math.abs(maxCap - minCap) > 0.05;

  const dispLoss = gLockAll
    ? (lossMixed ? Number(lossMap[gSelectedLink] ?? minLoss) : minLoss)
    : Number(lossMap[gSelectedLink] ?? 0);
  const dispCap = gLockAll
    ? (capMixed ? Number(capMap[gSelectedLink] ?? minCap) : minCap)
    : Number(capMap[gSelectedLink] ?? 100);

  if ((dirtyUntil['link_loss'] || 0) < now) {
    const sl = document.getElementById('sl_link_loss');
    const num = document.getElementById('num_link_loss');
    if (sl) sl.value = dispLoss;
    if (num && document.activeElement !== num) num.value = Math.round(dispLoss * 100) / 100;
  }
  if ((dirtyUntil['link_cap'] || 0) < now) {
    const sl = document.getElementById('sl_link_cap');
    const num = document.getElementById('num_link_cap');
    if (sl) sl.value = Math.min(300, dispCap);
    if (num && document.activeElement !== num) num.value = Math.round(dispCap * 100) / 100;
  }

  const modeBadge = document.getElementById('mode_badge');
  const derLoss = document.getElementById('der_link_loss');
  const derCap = document.getElementById('der_link_cap');
  const paths = gTopo.paths || [];
  const e2eSummary = paths.map(p => `${p.id}:${pathTotalError(p.link_ids || []).toFixed(1)}%`).join(' ');

  if (gLockAll) {
    modeBadge.textContent = `Locked: All ${ids.length} links`;
    derLoss.textContent = lossMixed
      ? `All ${ids.length} (Mixed ${fmtShort(minLoss)}%–${fmtShort(maxLoss)}%) · E2E ${e2eSummary}`
      : `All ${ids.length} links: ${fmtShort(minLoss)}%/hop · E2E ${e2eSummary}`;
    derCap.textContent = capMixed
      ? `All ${ids.length} (Mixed ${fmtShort(minCap)}–${fmtShort(maxCap)} Mbps)`
      : `All ${ids.length} links: ${fmtShort(minCap)} Mbps`;
  } else {
    const curPath = paths.find(p => p.id === meta.path);
    const pLids = curPath ? (curPath.link_ids || []) : [meta.id];
    modeBadge.textContent = `Single: ${meta.label}`;
    derLoss.textContent = `${meta.label} · Path ${meta.path} E2E: ${pathTotalError(pLids).toFixed(1)}%`;
    derCap.textContent = `${meta.label} · Path ${meta.path} Min: ${fmtShort(pathMinCap(pLids))} Mbps`;
  }
}

function updateFlowLabels(p) {
  const ns = redToBatches(p.flow_single_redundancy_pct ?? 15.63);
  const nd = redToBatches(p.flow_dual_redundancy_pct ?? 15.63);
  document.getElementById('der_red_single').textContent = `N=${ns} batches (${batchesToRed(ns).toFixed(1)}%)`;
  document.getElementById('der_red_dual').textContent = `N=${nd} batches (${batchesToRed(nd).toFixed(1)}%)`;
  document.getElementById('s_tag').textContent = `N=${ns} (${batchesToRed(ns).toFixed(1)}%)`;
  document.getElementById('d_tag').textContent = `N=${nd} (${batchesToRed(nd).toFixed(1)}%)`;
}

function syncFlowWidget(key, val) {
  const sl = document.getElementById('sl_' + key);
  const num = document.getElementById('num_' + key);
  if (sl) sl.value = val;
  if (num && document.activeElement !== num) num.value = val;
}

function queuePending(partial, immediate = false) {
  if (partial.link_loss_pct) {
    pendingUpdates.link_loss_pct = { ...(pendingUpdates.link_loss_pct || {}), ...partial.link_loss_pct };
  }
  if (partial.link_capacity_mbps) {
    pendingUpdates.link_capacity_mbps = { ...(pendingUpdates.link_capacity_mbps || {}), ...partial.link_capacity_mbps };
  }
  for (const k of FLOW_KEYS) {
    if (partial[k] !== undefined) pendingUpdates[k] = partial[k];
  }
  clearTimeout(debounceTimer);
  debounceTimer = setTimeout(flushApply, immediate ? 0 : 160);
}

// --- Link Loss Controls ---
function applyLinkLossUniform(val, immediate) {
  const ids = allLinkIds();
  if (!ids.length) return;
  const v = Math.round(clampNum(val, 0, 100) * 100) / 100;
  markDirty('link_loss');
  const sl = document.getElementById('sl_link_loss');
  const num = document.getElementById('num_link_loss');
  if (sl) sl.value = v;
  if (num && document.activeElement !== num) num.value = v;

  if (gLockAll) {
    for (const id of ids) gCurrent.link_loss_pct[id] = v;
    pendingUpdates.link_loss_pct = { ALL: v };
  } else {
    gCurrent.link_loss_pct[gSelectedLink] = v;
    queuePending({ link_loss_pct: { [gSelectedLink]: v } }, immediate);
    syncLinkWidgets();
    renderTopology();
    return;
  }
  syncLinkWidgets();
  renderTopology();
  clearTimeout(debounceTimer);
  debounceTimer = setTimeout(flushApply, immediate ? 0 : 160);
}

function onLinkLossSlider(raw) { applyLinkLossUniform(parseFloat(raw), false); }

function onLinkLossNumber(raw) {
  const v = parseFloat(raw);
  if (isNaN(v)) return;
  applyLinkLossUniform(v, true);
}

function stepLinkLoss(delta) {
  const ids = allLinkIds();
  if (!ids.length) return;
  markDirty('link_loss');
  if (gLockAll) {
    const patch = {};
    for (const id of ids) {
      const cur = Number(gCurrent.link_loss_pct[id] ?? 0);
      const nxt = Math.round(clampNum(cur + delta, 0, 100) * 100) / 100;
      gCurrent.link_loss_pct[id] = nxt;
      patch[id] = nxt;
    }
    const disp = gCurrent.link_loss_pct[gSelectedLink];
    document.getElementById('sl_link_loss').value = disp;
    document.getElementById('num_link_loss').value = disp;
    pendingUpdates.link_loss_pct = patch;
    syncLinkWidgets();
    renderTopology();
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(flushApply, 0);
  } else {
    const cur = Number(gCurrent.link_loss_pct[gSelectedLink] ?? 0);
    const nxt = Math.round(clampNum(cur + delta, 0, 100) * 100) / 100;
    applyLinkLossUniform(nxt, true);
  }
}

// --- Link Capacity Controls ---
function applyLinkCapUniform(val, immediate) {
  const ids = allLinkIds();
  if (!ids.length) return;
  const v = Math.round(clampNum(val, 0.5, 500) * 100) / 100;
  markDirty('link_cap');
  const sl = document.getElementById('sl_link_cap');
  const num = document.getElementById('num_link_cap');
  if (sl) sl.value = Math.min(300, v);
  if (num && document.activeElement !== num) num.value = v;

  if (gLockAll) {
    for (const id of ids) gCurrent.link_capacity_mbps[id] = v;
    pendingUpdates.link_capacity_mbps = { ALL: v };
  } else {
    gCurrent.link_capacity_mbps[gSelectedLink] = v;
    queuePending({ link_capacity_mbps: { [gSelectedLink]: v } }, immediate);
    syncLinkWidgets();
    renderTopology();
    return;
  }
  syncLinkWidgets();
  renderTopology();
  clearTimeout(debounceTimer);
  debounceTimer = setTimeout(flushApply, immediate ? 0 : 160);
}

function onLinkCapSlider(raw) { applyLinkCapUniform(parseFloat(raw), false); }

function onLinkCapNumber(raw) {
  const v = parseFloat(raw);
  if (isNaN(v)) return;
  applyLinkCapUniform(v, true);
}

function nextCapValue(cur, dir) {
  const step = (cur < 10 || (cur === 10 && dir < 0)) ? 0.5
             : ((cur < 50 || (cur === 50 && dir < 0)) ? 5 : 10);
  return Math.round(clampNum(cur + dir * step, 0.5, 500) * 10) / 10;
}

function stepLinkCap(dir) {
  const ids = allLinkIds();
  if (!ids.length) return;
  markDirty('link_cap');
  if (gLockAll) {
    const patch = {};
    for (const id of ids) {
      const cur = Number(gCurrent.link_capacity_mbps[id] ?? 100);
      const nxt = nextCapValue(cur, dir);
      gCurrent.link_capacity_mbps[id] = nxt;
      patch[id] = nxt;
    }
    const disp = gCurrent.link_capacity_mbps[gSelectedLink];
    document.getElementById('sl_link_cap').value = Math.min(300, disp);
    document.getElementById('num_link_cap').value = disp;
    pendingUpdates.link_capacity_mbps = patch;
    syncLinkWidgets();
    renderTopology();
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(flushApply, 0);
  } else {
    const cur = Number(gCurrent.link_capacity_mbps[gSelectedLink] ?? 100);
    applyLinkCapUniform(nextCapValue(cur, dir), true);
  }
}

// --- Flow Redundancy Controls ---
function scheduleFlowApply(key, val, immediate = false) {
  gCurrent[key] = val;
  markDirty(key);
  syncFlowWidget(key, val);
  updateFlowLabels(gCurrent);
  queuePending({ [key]: val }, immediate);
}

function onFlowSlider(key, raw) { scheduleFlowApply(key, parseFloat(raw), false); }

function onFlowNumber(key, raw) {
  const v = parseFloat(raw);
  if (isNaN(v)) return;
  scheduleFlowApply(key, v, true);
}

function stepRedundancy(key, batchDelta) {
  const cur = Number(document.getElementById('num_' + key).value) || 0;
  const minB = Math.ceil(gK / 8);
  const nb = Math.max(minB, Math.min(512, redToBatches(cur) + batchDelta));
  scheduleFlowApply(key, batchesToRed(nb), true);
}

// --- Presets & API ---
function applyPreset(obj, uiOpts = {}) {
  if (uiOpts.selectLink && allLinkIds().includes(uiOpts.selectLink)) {
    gSelectedLink = uiOpts.selectLink;
    document.getElementById('sel_link').value = gSelectedLink;
  }
  if (typeof uiOpts.lockAll === 'boolean') {
    setLockUI(uiOpts.lockAll);
  }
  if (obj.link_loss_pct) {
    pendingUpdates.link_loss_pct = { ...obj.link_loss_pct };
    dirtyUntil['link_loss'] = 0;
  }
  if (obj.link_capacity_mbps) {
    pendingUpdates.link_capacity_mbps = { ...obj.link_capacity_mbps };
    dirtyUntil['link_cap'] = 0;
  }
  for (const k of FLOW_KEYS) {
    if (obj[k] !== undefined) {
      pendingUpdates[k] = obj[k];
      dirtyUntil[k] = 0;
    }
  }
  clearTimeout(debounceTimer);
  flushApply();
}

async function flushApply() {
  const payload = { ...pendingUpdates };
  pendingUpdates = {};
  if (Object.keys(payload).length === 0) return;

  const badge = document.getElementById('b_apply');
  badge.className = 'badge warn';
  badge.textContent = 'Applying...';
  try {
    const res = await fetch('/api/params', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const d = await res.json();
    if (d.current) {
      if (!pendingUpdates.link_loss_pct && d.current.link_loss_pct) {
        gCurrent.link_loss_pct = { ...d.current.link_loss_pct };
        dirtyUntil['link_loss'] = 0;
      }
      if (!pendingUpdates.link_capacity_mbps && d.current.link_capacity_mbps) {
        gCurrent.link_capacity_mbps = { ...d.current.link_capacity_mbps };
        dirtyUntil['link_cap'] = 0;
      }
      for (const k of FLOW_KEYS) {
        if (pendingUpdates[k] === undefined && d.current[k] !== undefined) {
          gCurrent[k] = d.current[k];
          dirtyUntil[k] = 0;
          syncFlowWidget(k, d.current[k]);
        }
      }
      updateFlowLabels(gCurrent);
      syncLinkWidgets();
      renderTopology();
    }
    if (d.ok) {
      badge.className = 'badge ok';
      badge.textContent = `Applied (${d.apply_ms} ms)`;
      document.getElementById('ctrl_err').textContent = '';
    } else {
      badge.className = 'badge err';
      badge.textContent = 'Partial Error';
      document.getElementById('ctrl_err').textContent = (d.errors || []).join(' | ');
    }
  } catch (e) {
    badge.className = 'badge err';
    badge.textContent = 'Apply Failed';
    document.getElementById('ctrl_err').textContent = String(e);
  }
}

async function refreshFromLive() {
  const badge = document.getElementById('b_apply');
  badge.className = 'badge warn';
  badge.textContent = 'Reading Live...';
  try {
    const res = await fetch('/api/refresh', { method: 'POST' });
    const d = await res.json();
    if (d.topology) applyTopology(d.topology);
    if (d.current) {
      gCurrent = { ...gCurrent, ...d.current };
      dirtyUntil = {};
      for (const k of FLOW_KEYS) {
        if (d.current[k] !== undefined) syncFlowWidget(k, d.current[k]);
      }
      updateFlowLabels(gCurrent);
      syncLinkWidgets();
      renderTopology();
    }
    renderTelemetry(d);
    badge.className = d.ok ? 'badge ok' : 'badge err';
    badge.textContent = d.ok ? `Updated (${d.refresh_ms} ms)` : 'Update Partial Error';
    document.getElementById('ctrl_err').textContent = (d.errors || []).join(' | ');
  } catch (e) {
    badge.className = 'badge err';
    badge.textContent = 'Update Failed';
    document.getElementById('ctrl_err').textContent = String(e);
  }
}

async function resetProfile() {
  const badge = document.getElementById('b_apply');
  badge.className = 'badge warn';
  badge.textContent = 'Resetting...';
  try {
    const res = await fetch('/api/reset', { method: 'POST' });
    const d = await res.json();
    if (d.current) {
      gCurrent = { ...d.current };
      dirtyUntil = {};
      setLockUI(true);
      for (const k of FLOW_KEYS) {
        if (d.current[k] !== undefined) syncFlowWidget(k, d.current[k]);
      }
      updateFlowLabels(gCurrent);
      syncLinkWidgets();
      renderTopology();
    }
    badge.className = d.ok ? 'badge ok' : 'badge err';
    badge.textContent = d.ok ? `Reset (${d.apply_ms} ms)` : 'Reset Error';
    document.getElementById('ctrl_err').textContent = (d.errors || []).join(' | ');
  } catch (e) {
    badge.className = 'badge err';
    badge.textContent = 'Reset Failed';
  }
}

function renderTelemetry(d) {
  const raw = d.raw || {};
  const pr = document.getElementById('p_raw');
  pr.textContent = (raw.recent_pct ?? 0) + '%';
  pr.style.color = col(raw.recent_pct ?? 0);
  document.getElementById('r_rx').textContent = `${(d.rx_mb?.raw ?? 0).toFixed(1)} MB`;
  const br = document.getElementById('b_raw');
  br.innerHTML = '';
  for (const w of (raw.recent || [])) {
    const c = document.createElement('div');
    c.className = 'cell ' + (w.pct >= 99 ? 'ok-cell' : (w.pct >= 88 ? 'warn-cell' : 'drop-cell'));
    c.title = `win=${w.id} survival=${w.pct}%`;
    br.appendChild(c);
  }

  for (const k of ['single', 'dual']) {
    const info = d[k] || {};
    const el = document.getElementById('p_' + k);
    el.textContent = (info.recent_pct ?? 0) + '%';
    el.style.color = col(info.recent_pct ?? 0);
    document.getElementById('m_' + k).textContent =
      `Decode (last 20) | Pkts A/B: ${info.pkts_a ?? 0}/${info.pkts_b ?? 0} | Lat: ${info.avg_lat_ms ?? 0}ms`;
    const b = document.getElementById('b_' + k);
    b.innerHTML = '';
    for (const g of (info.recent || [])) {
      const c = document.createElement('div');
      c.className = 'cell ' + (g.ok ? 'ok-cell' : 'drop-cell');
      c.title = `gen=${g.id} ok=${g.ok}`;
      b.appendChild(c);
    }
  }
}

async function poll() {
  try {
    const d = await (await fetch('/status.json')).json();
    const st = d.state || {};
    const bats = st.bats || {};
    const vid = st.video || {};
    const cur = st.current || {};

    if (d.topology) applyTopology(d.topology);
    gK = Number(bats.k || 256);

    document.getElementById('b_profile').textContent = `Profile: ${st.profile_name || 'Default'}`;
    document.getElementById('b_loop').textContent = `Video Loop: ${vid.loop === false ? 'OFF' : 'ON'}`;
    document.getElementById('b_bats').textContent =
      `K=${gK}, T=${bats.t || 376}B | ${vid.rate_kbps || 1670} kbps H.264`;

    const bm = document.getElementById('b_dest');
    const online = Boolean(d.dest_online);
    bm.className = online ? 'badge ok' : 'badge warn';
    bm.textContent = online ? 'Streams: LIVE' : 'Streams: Waiting...';

    document.getElementById('rawmode').textContent = (vid.raw_mode || 'udp').toUpperCase();

    const now = Date.now();
    if ((dirtyUntil['link_loss'] || 0) < now && cur.link_loss_pct) {
      gCurrent.link_loss_pct = { ...cur.link_loss_pct };
    }
    if ((dirtyUntil['link_cap'] || 0) < now && cur.link_capacity_mbps) {
      gCurrent.link_capacity_mbps = { ...cur.link_capacity_mbps };
    }
    for (const k of FLOW_KEYS) {
      if ((dirtyUntil[k] || 0) < now && cur[k] !== undefined) {
        gCurrent[k] = cur[k];
        syncFlowWidget(k, cur[k]);
      }
    }
    updateFlowLabels(gCurrent);
    syncLinkWidgets();
    renderTopology();
    renderTelemetry(d);
  } catch (e) {}
}

poll();
setInterval(poll, 500);
</script>
</body>
</html>
"""


def make_handler(ctrl: RuntimeController):
    class ControlHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            pass

        def _send_json(self, code: int, obj: Any) -> None:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

        def _proxy_ts(self, stream_path: str) -> None:
            ep = ctrl.state["endpoints"]
            conn = http.client.HTTPConnection(ep["m3016_ip"], int(ep["m3016_http_port"]), timeout=10)
            try:
                conn.request("GET", stream_path)
                resp = conn.getresponse()
                self.send_response(resp.status)
                self.send_header("Content-Type", "video/mp2t")
                self.send_header("Cache-Control", "no-cache, no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                while True:
                    chunk = resp.read(1316 * 4)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            except Exception as exc:
                try:
                    self._send_json(502, {"ok": False, "error": str(exc)})
                except Exception:
                    pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path in ("/raw.ts", "/single.ts", "/dual.ts"):
                self._proxy_ts(path)
                return
            if path == "/status.json":
                self._send_json(200, ctrl.get_full_status())
                return
            if path == "/api/refresh":
                res = ctrl.refresh_live_state()
                self._send_json(200 if res["ok"] else 207, res)
                return
            if path == "/api/params":
                with ctrl.lock:
                    topo = copy.deepcopy(ctrl.state["topology"])
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "topology": topo,
                            "links": topo["links"],
                            "current": ctrl.state["current"],
                            "defaults": ctrl.state["defaults"],
                        },
                    )
                return
            body = DASHBOARD_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            if path == "/api/params":
                try:
                    payload = json.loads(raw.decode("utf-8"))
                    if not isinstance(payload, dict):
                        raise ValueError("JSON body must be an object")
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": f"Invalid JSON: {exc}"})
                    return
                res = ctrl.apply_params(payload)
                self._send_json(200 if res["ok"] else 207, res)
                return
            if path == "/api/refresh":
                res = ctrl.refresh_live_state()
                self._send_json(200 if res["ok"] else 207, res)
                return
            if path == "/api/reset":
                res = ctrl.reset_to_defaults()
                self._send_json(200 if res["ok"] else 207, res)
                return
            self._send_json(404, {"ok": False, "error": "Not found"})

    return ControlHandler


class ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> None:
    p = argparse.ArgumentParser(description="Multi-Path BATS Demo Web UI & Runtime Control Server (runs on be0)")
    p.add_argument("--bind", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8088)
    p.add_argument("--state-file", default="/tmp/live3_ctrl_state.json")
    p.add_argument("--profile", default=None, help="Optional initial profile (YAML/JSON) if state file does not exist")
    p.add_argument("--dry-run", action="store_true", help="Mock SSH/UDP calls for local UI testing")
    args = p.parse_args()

    sf = Path(args.state_file)
    if args.profile:
        prof = cfg.load_profile(args.profile)
        sf.write_text(json.dumps(default_state_from_profile(prof), indent=2), encoding="utf-8")

    ctrl = RuntimeController(sf, dry_run=args.dry_run)
    srv = ThreadedServer((args.bind, args.port), make_handler(ctrl))
    topo = ctrl.state["topology"]
    print(
        f"[demo-control] listening on http://{args.bind}:{args.port}/ "
        f"(topology={topo['node_count']}N/{topo['path_count']}P/{topo['link_count']}L, state={sf}, dry_run={args.dry_run})",
        flush=True,
    )
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
