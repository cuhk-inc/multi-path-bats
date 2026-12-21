#!/usr/bin/env python3
"""Profile loader, topology-agnostic model (X nodes, Y paths, Z links), and BATS/channel math.

Zero external dependencies: supports JSON and YAML profiles out of the box
(uses PyYAML if installed, otherwise falls back to a built-in YAML subset parser).
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

BATS_M = 8
MAX_BATCHES = 512

# Default 12-node, 2-path, 12-link topology (used when a profile omits `topology:`).
# Any profile may override `topology:` with arbitrary X nodes, Y paths, and Z links.
DEFAULT_TOPOLOGY: dict[str, Any] = {
    "name": "m3001 → m3016 (12 Nodes · 2 Paths · 12 Links)",
    "source_node": "m3001",
    "dest_node": "m3016",
    "default_dev": "enp6s19",
    "nodes": {
        "m3001": "10.10.10.171",
        "m3002": "10.10.10.172",
        "m3003": "10.10.10.173",
        "m3004": "10.10.10.174",
        "m3005": "10.10.10.175",
        "m3008": "10.10.10.178",
        "m3009": "10.10.10.179",
        "m3012": "10.10.10.182",
        "m3013": "10.10.10.183",
        "m3014": "10.10.10.184",
        "m3015": "10.10.10.185",
        "m3016": "10.10.10.186",
    },
    "paths": [
        {
            "id": "A",
            "name": "Path A (DSCP 0x28)",
            "dscp_tos": "0x28",
            "hops": ["m3001", "m3002", "m3003", "m3004", "m3008", "m3012", "m3016"],
        },
        {
            "id": "B",
            "name": "Path B (DSCP 0x30)",
            "dscp_tos": "0x30",
            "hops": ["m3001", "m3005", "m3009", "m3013", "m3014", "m3015", "m3016"],
        },
    ],
}

DEFAULT_PROFILE: dict[str, Any] = {
    "profile_name": "Default Balanced Demo",
    "topology": copy.deepcopy(DEFAULT_TOPOLOGY),
    "video": {
        "ts_file": "/home/nclab/bats_multipath/demo_3way_1600k_60s.ts",
        "rate_kbps": 1670,
        "loop": True,
        "raw_mode": "udp",
    },
    "bats": {
        "k": 256,
        "t": 376,
        "seed": "0xb1d2",
        "psi_file": "/home/nclab/bats_multipath/psi_k256.txt",
        "delay_ms": 480,
        "flush_ms": 4,
        "hops_per_path": 6,
    },
    "runtime_params": {
        "path_a_total_error_pct": 0.0,
        "path_b_total_error_pct": 0.0,
        "flow_single_redundancy_pct": 15.63,
        "flow_dual_redundancy_pct": 15.63,
        "path_a_capacity_mbps": 100.0,
        "path_b_capacity_mbps": 100.0,
    },
    "server": {
        "http_port": 8088,
        "m3016_http_port": 18088,
        "ctrl_port_single": 19501,
        "ctrl_port_dual": 19502,
        "launch_vlc": True,
    },
}


def clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def total_error_to_per_hop(total_pct: float, hops: int = 6) -> float:
    """Convert total end-to-end path error rate (%) into equal per-hop loss (%)."""
    p_tot = clamp(total_pct, 0.0, 100.0)
    if hops <= 1:
        return round(p_tot, 4)
    if p_tot <= 0.0:
        return 0.0
    if p_tot >= 100.0:
        return 100.0
    p_hop = (1.0 - (1.0 - p_tot / 100.0) ** (1.0 / float(hops))) * 100.0
    return round(p_hop, 4)


def per_hop_to_total_error(hop_pct: float, hops: int = 6) -> float:
    """Convert equal per-hop loss (%) into total end-to-end path error rate (%)."""
    p_hop = clamp(hop_pct, 0.0, 100.0)
    if hops <= 1:
        return round(p_hop, 2)
    if p_hop <= 0.0:
        return 0.0
    if p_hop >= 100.0:
        return 100.0
    p_tot = (1.0 - (1.0 - p_hop / 100.0) ** float(hops)) * 100.0
    return round(p_tot, 2)


def redundancy_to_batches(redundancy_pct: float, k: int = 256, m: int = BATS_M) -> int:
    """Convert sender redundancy (%) into nearest integer BATS batch count N."""
    pct = clamp(redundancy_pct, 0.0, 400.0)
    min_b = (int(k) + m - 1) // m
    target_syms = float(k) * (1.0 + pct / 100.0)
    nb = int(round(target_syms / float(m)))
    return max(min_b, min(MAX_BATCHES, nb))


def batches_to_redundancy(n_batches: int, k: int = 256, m: int = BATS_M) -> float:
    """Exact redundancy (%) corresponding to integer BATS batch count N."""
    if k <= 0:
        return 0.0
    return round(((float(m * n_batches) / float(k)) - 1.0) * 100.0, 2)


def htb_burst_for_rate(rate_mbps: float) -> str:
    """Pick an HTB burst sized appropriately for the target channel capacity."""
    r = float(rate_mbps)
    if r >= 100.0:
        return "512k"
    if r >= 20.0:
        return "128k"
    if r >= 5.0:
        return "32k"
    return "16k"


def rate_mbps_to_tc(rate_mbps: float) -> str:
    """Format Mbps rate as precise tc kbit rate string (clamped to >= 250 kbit)."""
    kbps = max(250, int(round(clamp(rate_mbps, 0.25, 1000.0) * 1000.0)))
    return f"{kbps}kbit"


def parse_tc_rate_to_mbps(val_str: str, unit_str: str) -> float:
    """Convert a `tc class show` rate token (e.g. '100', 'Mbit' or '2500', 'Kbit') to Mbps."""
    val = float(val_str)
    u = unit_str.lower()
    if u in ("gbit", "gbps"):
        return round(val * 1000.0, 2)
    if u in ("mbit", "mbps"):
        return round(val, 2)
    if u in ("kbit", "kbps"):
        return round(val / 1000.0, 2)
    if u in ("bit", "bps"):
        return round(val / 1_000_000.0, 2)
    return round(val, 2)


def _norm_handle(h: str | int) -> str:
    s = str(h).strip()
    return s if s.endswith(":") else f"{s}:"


def normalize_topology(raw_topo: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize an arbitrary X-node, Y-path, Z-link topology into canonical structure.

    Accepts:
      - `paths` with `hops: [n1, n2, ...]` (auto-generates links & tc handles)
      - `paths` with explicit `links: [{id, src, dst, node, dev, classid, handle, ...}]`
      - top-level `links: [...]` (auto-grouped by `path` field)
      - `nodes: {name: ip}` (auto-discovers any missing nodes from link endpoints)
    """
    topo = copy.deepcopy(raw_topo) if isinstance(raw_topo, dict) and raw_topo else copy.deepcopy(DEFAULT_TOPOLOGY)
    default_dev = str(topo.get("default_dev", "enp6s19"))
    nodes: dict[str, str] = {str(k): str(v) for k, v in (topo.get("nodes") or {}).items()}

    links: list[dict[str, Any]] = []
    paths_out: list[dict[str, Any]] = []
    used_link_ids: set[str] = set()
    # Track next class/handle slot per (node, dev) so multi-egress nodes auto-get 1:10/10:, 1:20/20:, ...
    node_dev_slots: dict[tuple[str, str], int] = {}

    def alloc_slot(node: str, dev: str, explicit_cid: str | None, explicit_hdl: str | None) -> tuple[str, str]:
        key = (node, dev)
        idx = node_dev_slots.get(key, 0) + 1
        node_dev_slots[key] = idx
        minor = idx * 10
        cid = str(explicit_cid).strip() if explicit_cid else f"1:{minor}"
        hdl = _norm_handle(explicit_hdl) if explicit_hdl else f"{minor}:"
        return cid, hdl

    def make_unique_id(base: str) -> str:
        cand = base
        suffix = 2
        while cand in used_link_ids:
            cand = f"{base}_{suffix}"
            suffix += 1
        used_link_ids.add(cand)
        return cand

    raw_paths = topo.get("paths")
    raw_flat_links = topo.get("links")

    # Idempotent fast-path: already-normalized topology with top-level `links` and `paths[*].link_ids`
    if (
        isinstance(raw_flat_links, list)
        and raw_flat_links
        and isinstance(raw_paths, list)
        and raw_paths
        and any(isinstance(rp, dict) and isinstance(rp.get("link_ids"), list) for rp in raw_paths)
        and not any(isinstance(rp, dict) and (rp.get("links") or rp.get("hops")) for rp in raw_paths)
    ):
        link_by_id_raw = {str(lk.get("id", "")).strip(): lk for lk in raw_flat_links if isinstance(lk, dict)}
        for p_idx, rp in enumerate(raw_paths):
            if not isinstance(rp, dict):
                continue
            pid = str(rp.get("id", f"P{p_idx + 1}")).strip()
            pname = str(rp.get("name", f"Path {pid}")).strip()
            ptos = str(rp.get("dscp_tos", "")).strip()
            p_link_ids: list[str] = []
            for h_idx, lid_raw in enumerate(rp.get("link_ids") or []):
                rlk = link_by_id_raw.get(str(lid_raw).strip())
                if not rlk:
                    continue
                src = str(rlk.get("src", "")).strip()
                dst = str(rlk.get("dst", "")).strip()
                node = str(rlk.get("node") or src).strip()
                dev = str(rlk.get("dev") or default_dev).strip()
                lid = make_unique_id(str(rlk.get("id") or f"{pid}{h_idx + 1}").strip())
                cid, hdl = alloc_slot(node, dev, rlk.get("classid"), rlk.get("handle"))
                label = str(rlk.get("label") or (f"{lid}: {src} → {dst}" if src and dst else lid))
                lk_tos = str(rlk.get("dscp_tos") or ptos).strip()
                links.append({
                    "id": lid,
                    "path": pid,
                    "hop": int(rlk.get("hop", h_idx + 1)),
                    "src": src or node,
                    "dst": dst,
                    "label": label,
                    "node": node,
                    "dev": dev,
                    "classid": cid,
                    "handle": hdl,
                    "dscp_tos": lk_tos,
                })
                p_link_ids.append(lid)
                for n in (src, dst, node):
                    if n and n not in nodes:
                        nodes[n] = n
            paths_out.append({
                "id": pid,
                "name": pname,
                "dscp_tos": ptos,
                "link_ids": p_link_ids,
            })
    elif isinstance(raw_paths, list) and raw_paths:
        for p_idx, rp in enumerate(raw_paths):
            if not isinstance(rp, dict):
                continue
            pid = str(rp.get("id", f"P{p_idx + 1}")).strip()
            pname = str(rp.get("name", f"Path {pid}")).strip()
            ptos = str(rp.get("dscp_tos", "")).strip()
            p_link_ids: list[str] = []

            if isinstance(rp.get("links"), list) and rp["links"]:
                for h_idx, rlk in enumerate(rp["links"]):
                    if not isinstance(rlk, dict):
                        continue
                    src = str(rlk.get("src", "")).strip()
                    dst = str(rlk.get("dst", "")).strip()
                    node = str(rlk.get("node") or src).strip()
                    dev = str(rlk.get("dev") or rp.get("dev") or default_dev).strip()
                    lid = make_unique_id(str(rlk.get("id") or f"{pid}{h_idx + 1}").strip())
                    cid, hdl = alloc_slot(node, dev, rlk.get("classid"), rlk.get("handle"))
                    label = str(rlk.get("label") or (f"{lid}: {src} → {dst}" if src and dst else lid))
                    lk_tos = str(rlk.get("dscp_tos") or ptos).strip()
                    lk = {
                        "id": lid,
                        "path": pid,
                        "hop": int(rlk.get("hop", h_idx + 1)),
                        "src": src or node,
                        "dst": dst,
                        "label": label,
                        "node": node,
                        "dev": dev,
                        "classid": cid,
                        "handle": hdl,
                        "dscp_tos": lk_tos,
                    }
                    links.append(lk)
                    p_link_ids.append(lid)
                    for n in (src, dst, node):
                        if n and n not in nodes:
                            nodes[n] = n
            elif isinstance(rp.get("hops"), list) and len(rp["hops"]) >= 2:
                hops_list = [str(h).strip() for h in rp["hops"]]
                for h_idx in range(len(hops_list) - 1):
                    src = hops_list[h_idx]
                    dst = hops_list[h_idx + 1]
                    node = src
                    dev = str(rp.get("dev") or default_dev).strip()
                    lid = make_unique_id(f"{pid}{h_idx + 1}")
                    cid, hdl = alloc_slot(node, dev, None, None)
                    lk = {
                        "id": lid,
                        "path": pid,
                        "hop": h_idx + 1,
                        "src": src,
                        "dst": dst,
                        "label": f"{lid}: {src} → {dst}",
                        "node": node,
                        "dev": dev,
                        "classid": cid,
                        "handle": hdl,
                        "dscp_tos": ptos,
                    }
                    links.append(lk)
                    p_link_ids.append(lid)
                    for n in (src, dst):
                        if n and n not in nodes:
                            nodes[n] = n

            paths_out.append({
                "id": pid,
                "name": pname,
                "dscp_tos": ptos,
                "link_ids": p_link_ids,
            })
    elif isinstance(raw_flat_links, list) and raw_flat_links:
        grouped: dict[str, list[str]] = {}
        for idx, rlk in enumerate(raw_flat_links):
            if not isinstance(rlk, dict):
                continue
            pid = str(rlk.get("path", "P1")).strip()
            src = str(rlk.get("src", "")).strip()
            dst = str(rlk.get("dst", "")).strip()
            node = str(rlk.get("node") or src).strip()
            dev = str(rlk.get("dev") or default_dev).strip()
            lid = make_unique_id(str(rlk.get("id") or f"L{idx + 1}").strip())
            cid, hdl = alloc_slot(node, dev, rlk.get("classid"), rlk.get("handle"))
            label = str(rlk.get("label") or (f"{lid}: {src} → {dst}" if src and dst else lid))
            lk = {
                "id": lid,
                "path": pid,
                "hop": int(rlk.get("hop", len(grouped.get(pid, [])) + 1)),
                "src": src or node,
                "dst": dst,
                "label": label,
                "node": node,
                "dev": dev,
                "classid": cid,
                "handle": hdl,
                "dscp_tos": str(rlk.get("dscp_tos", "")).strip(),
            }
            links.append(lk)
            grouped.setdefault(pid, []).append(lid)
            for n in (src, dst, node):
                if n and n not in nodes:
                    nodes[n] = n
        for pid, lids in grouped.items():
            paths_out.append({
                "id": pid,
                "name": f"Path {pid}",
                "dscp_tos": "",
                "link_ids": lids,
            })

    if not links:
        return normalize_topology(DEFAULT_TOPOLOGY)

    src_node = str(topo.get("source_node") or links[0]["src"])
    dst_node = str(topo.get("dest_node") or links[-1]["dst"])
    node_count = len(nodes)
    path_count = len(paths_out)
    link_count = len(links)
    default_name = f"{src_node} → {dst_node} ({node_count} Nodes · {path_count} Paths · {link_count} Links)"

    return {
        "name": str(topo.get("name") or default_name),
        "source_node": src_node,
        "dest_node": dst_node,
        "default_dev": default_dev,
        "nodes": nodes,
        "paths": paths_out,
        "links": links,
        "node_count": node_count,
        "path_count": path_count,
        "link_count": link_count,
    }


# Default topology exports (for backward compatibility with scripts that import defaults directly)
DEFAULT_NORMALIZED_TOPOLOGY: dict[str, Any] = normalize_topology(DEFAULT_TOPOLOGY)
LINKS: list[dict[str, Any]] = DEFAULT_NORMALIZED_TOPOLOGY["links"]
LINK_IDS: list[str] = [lk["id"] for lk in LINKS]
PATH_A_LINK_IDS: list[str] = [lk["id"] for lk in LINKS if lk["path"] == "A"]
PATH_B_LINK_IDS: list[str] = [lk["id"] for lk in LINKS if lk["path"] == "B"]
LINK_BY_ID: dict[str, dict[str, Any]] = {lk["id"]: lk for lk in LINKS}


def is_group_target(key: str, topology: dict[str, Any] | None = None) -> bool:
    """Return True if key addresses ALL links or an entire Path rather than a single link."""
    topo = topology if topology and "links" in topology else DEFAULT_NORMALIZED_TOPOLOGY
    k = str(key).strip().upper()
    if k in ("ALL", "*"):
        return True
    for p in topo.get("paths", []):
        pid = str(p["id"]).upper()
        if k in (pid, f"PATH_{pid}", f"PATH{pid}"):
            return True
    return False


def expand_link_targets(key: str, topology: dict[str, Any] | None = None) -> list[str]:
    """Expand a link target ('ALL', 'PATH_<id>', '<path_id>', '<link_id>', or 'src->dst') using topology."""
    topo = topology if topology and "links" in topology else DEFAULT_NORMALIZED_TOPOLOGY
    links = topo.get("links", [])
    all_ids = [lk["id"] for lk in links]
    by_upper = {lk["id"].upper(): lk["id"] for lk in links}

    raw = str(key).strip()
    k = raw.upper()
    if k in ("ALL", "*"):
        return list(all_ids)

    # Exact link ID match first
    if k in by_upper:
        return [by_upper[k]]

    # Path ID match (e.g. PATH_A, PATHA, A, PATH_P1, P1)
    for p in topo.get("paths", []):
        pid = str(p["id"]).upper()
        if k in (pid, f"PATH_{pid}", f"PATH{pid}"):
            return list(p.get("link_ids", []))

    # Match by "src->dst" or "src→dst"
    norm_edge = raw.replace("→", "->").replace(" ", "").lower()
    for lk in links:
        edge = f"{lk['src']}->{lk['dst']}".lower()
        if norm_edge == edge:
            return [lk["id"]]

    path_hints = ", ".join(f"PATH_{p['id']}" for p in topo.get("paths", []))
    raise ValueError(
        f"Unknown link identifier: {key!r} (expected one of {', '.join(all_ids)}, ALL, {path_hints})"
    )


def links_total_error_pct(link_loss_pct: dict[str, float], link_ids: list[str]) -> float:
    """Exact end-to-end path error rate (%) across heterogeneous per-link losses."""
    surv = 1.0
    for lid in link_ids:
        p = clamp(float(link_loss_pct.get(lid, 0.0)), 0.0, 100.0)
        surv *= (1.0 - p / 100.0)
    return round((1.0 - surv) * 100.0, 2)


def links_bottleneck_capacity_mbps(link_cap_mbps: dict[str, float], link_ids: list[str]) -> float:
    """Effective path bottleneck capacity (Mbps) = minimum link capacity along the path."""
    vals = [clamp(float(link_cap_mbps.get(lid, 100.0)), 0.5, 500.0) for lid in link_ids]
    return round(min(vals) if vals else 100.0, 2)


def sync_path_summaries(rp: dict[str, Any], topology: dict[str, Any] | None = None, hops: int | None = None) -> dict[str, Any]:
    """Ensure all topology links exist in link_loss_pct / link_capacity_mbps and compute per-path summaries."""
    topo = normalize_topology(topology) if topology else DEFAULT_NORMALIZED_TOPOLOGY
    links = topo["links"]
    paths = topo["paths"]

    raw_losses = rp.get("link_loss_pct") if isinstance(rp.get("link_loss_pct"), dict) else {}
    raw_caps = rp.get("link_capacity_mbps") if isinstance(rp.get("link_capacity_mbps"), dict) else {}
    raw_losses_ci = {str(k).upper(): v for k, v in raw_losses.items()}
    raw_caps_ci = {str(k).upper(): v for k, v in raw_caps.items()}

    # Compute per-path fallback defaults from any path_<id>_total_error_pct / path_<id>_capacity_mbps keys
    path_default_hop_loss: dict[str, float] = {}
    path_default_cap: dict[str, float] = {}
    global_def_loss = clamp(float(rp.get("default_link_loss_pct", 0.0)), 0.0, 100.0)
    global_def_cap = clamp(float(rp.get("default_link_capacity_mbps", 100.0)), 0.5, 500.0)

    for p in paths:
        pid = p["id"]
        pid_lo = pid.lower()
        n_hops = max(1, len(p.get("link_ids", [])) or (hops or 6))
        tot_key = f"path_{pid_lo}_total_error_pct"
        cap_key = f"path_{pid_lo}_capacity_mbps"
        if tot_key in rp and rp[tot_key] is not None:
            path_default_hop_loss[pid] = total_error_to_per_hop(float(rp[tot_key]), n_hops)
        else:
            path_default_hop_loss[pid] = global_def_loss
        if cap_key in rp and rp[cap_key] is not None:
            path_default_cap[pid] = round(clamp(float(rp[cap_key]), 0.5, 500.0), 2)
        else:
            path_default_cap[pid] = round(global_def_cap, 2)

    norm_losses: dict[str, float] = {}
    norm_caps: dict[str, float] = {}
    for lk in links:
        lid = lk["id"]
        pid = lk["path"]
        l_val = raw_losses.get(lid, raw_losses_ci.get(lid.upper(), path_default_hop_loss.get(pid, global_def_loss)))
        c_val = raw_caps.get(lid, raw_caps_ci.get(lid.upper(), path_default_cap.get(pid, global_def_cap)))
        norm_losses[lid] = round(clamp(float(l_val), 0.0, 100.0), 4)
        norm_caps[lid] = round(clamp(float(c_val), 0.5, 500.0), 2)

    rp["link_loss_pct"] = norm_losses
    rp["link_capacity_mbps"] = norm_caps

    summaries: dict[str, dict[str, Any]] = {}
    for p in paths:
        pid = p["id"]
        lids = p.get("link_ids", [])
        n_hops = max(1, len(lids))
        tot_err = links_total_error_pct(norm_losses, lids)
        eq_hop = total_error_to_per_hop(tot_err, n_hops)
        min_cap = links_bottleneck_capacity_mbps(norm_caps, lids)
        summaries[pid] = {
            "id": pid,
            "name": p.get("name", f"Path {pid}"),
            "link_count": len(lids),
            "total_error_pct": tot_err,
            "equiv_hop_loss_pct": eq_hop,
            "min_capacity_mbps": min_cap,
        }
        # Keep dynamic path_<id>_* summary keys updated (also covers legacy path_a_* / path_b_*)
        pid_lo = pid.lower()
        rp[f"path_{pid_lo}_total_error_pct"] = tot_err
        rp[f"path_{pid_lo}_hop_loss_pct"] = eq_hop
        rp[f"path_{pid_lo}_capacity_mbps"] = min_cap

    rp["path_summaries"] = summaries
    return rp


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return line[:idx]
    return line


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    in_s = False
    in_d = False
    for ch in text:
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s:
            in_d = not in_d
        elif not in_s and not in_d:
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth = max(0, depth - 1)
            elif ch == sep and depth == 0:
                parts.append("".join(buf).strip())
                buf = []
                continue
        buf.append(ch)
    if buf:
        parts.append("".join(buf).strip())
    return [p for p in parts if p]


def _parse_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val:
        return ""
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        return [_parse_scalar(x) for x in _split_top_level(inner)] if inner else []
    if val.startswith("{") and val.endswith("}"):
        inner = val[1:-1].strip()
        out: dict[str, Any] = {}
        if inner:
            for item in _split_top_level(inner):
                if ":" in item:
                    k, v = item.split(":", 1)
                    out[k.strip().strip("'\"")] = _parse_scalar(v)
        return out
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "none", "~"):
        return None
    try:
        if val.startswith("0x") or val.startswith("0X"):
            return val  # keep hex seeds/tos like 0xb1d2, 0x28 as string
        return int(val)
    except ValueError:
        pass
    try:
        return float(val)
    except ValueError:
        return val


def parse_simple_yaml(text: str) -> dict[str, Any]:
    """Minimal indentation-based YAML parser supporting mappings, lists, and inline flow syntax."""
    lines: list[tuple[int, str]] = []
    for raw_line in text.splitlines():
        cleaned = _strip_yaml_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        lines.append((indent, cleaned.strip()))

    def parse_block(idx: int, min_indent: int) -> tuple[Any, int]:
        if idx >= len(lines):
            return {}, idx
        if lines[idx][1].startswith("- ") or lines[idx][1] == "-":
            arr: list[Any] = []
            list_indent = lines[idx][0]
            while idx < len(lines) and lines[idx][0] == list_indent and (
                lines[idx][1].startswith("- ") or lines[idx][1] == "-"
            ):
                rest = lines[idx][1][1:].strip()
                idx += 1
                if not rest:
                    val, idx = parse_block(idx, list_indent + 1)
                    arr.append(val)
                elif ":" in rest and not rest.startswith("{") and not rest.startswith("["):
                    k, v = rest.split(":", 1)
                    item: dict[str, Any] = {}
                    k = k.strip().strip("'\"")
                    v = v.strip()
                    if v == "":
                        item[k], idx = parse_block(idx, list_indent + 2)
                    else:
                        item[k] = _parse_scalar(v)
                    while idx < len(lines) and lines[idx][0] > list_indent:
                        sub_indent, sub_content = lines[idx]
                        if sub_content.startswith("- ") or ":" not in sub_content:
                            break
                        sk, sv = sub_content.split(":", 1)
                        sk = sk.strip().strip("'\"")
                        sv = sv.strip()
                        idx += 1
                        if sv == "":
                            item[sk], idx = parse_block(idx, sub_indent + 1)
                        else:
                            item[sk] = _parse_scalar(sv)
                    arr.append(item)
                else:
                    arr.append(_parse_scalar(rest))
            return arr, idx

        mapping: dict[str, Any] = {}
        while idx < len(lines) and lines[idx][0] >= min_indent:
            cur_indent, content = lines[idx]
            if content.startswith("- ") or ":" not in content:
                break
            k, rest = content.split(":", 1)
            k = k.strip().strip("'\"")
            rest = rest.strip()
            idx += 1
            if rest == "":
                if idx < len(lines) and lines[idx][0] > cur_indent:
                    mapping[k], idx = parse_block(idx, lines[idx][0])
                else:
                    mapping[k] = {}
            else:
                mapping[k] = _parse_scalar(rest)
        return mapping, idx

    parsed, _ = parse_block(0, 0)
    return parsed if isinstance(parsed, dict) else {}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if k == "topology" and isinstance(v, dict):
            # Custom topology replaces default topology cleanly rather than mixing old paths with new paths
            out[k] = copy.deepcopy(v)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_profile(path: str | Path | None) -> dict[str, Any]:
    """Load a YAML or JSON profile and merge with DEFAULT_PROFILE."""
    if path is None:
        return normalize_profile(copy.deepcopy(DEFAULT_PROFILE))
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Profile not found: {p}")
    text = p.read_text(encoding="utf-8")
    data: dict[str, Any]
    if p.suffix.lower() == ".json":
        data = json.loads(text)
    else:
        try:
            import yaml  # type: ignore
            loaded = yaml.safe_load(text)
            data = loaded if isinstance(loaded, dict) else {}
        except ImportError:
            data = parse_simple_yaml(text)
    if not isinstance(data, dict):
        raise ValueError(f"Profile root must be a mapping: {p}")
    merged = _deep_merge(DEFAULT_PROFILE, data)
    merged["profile_path"] = str(p)
    return normalize_profile(merged)


def normalize_profile(prof: dict[str, Any]) -> dict[str, Any]:
    """Normalize topology, clamp runtime parameters, enrich per-link maps & batch counts."""
    p = copy.deepcopy(prof)
    topo = normalize_topology(p.get("topology"))
    p["topology"] = topo

    bats = p.setdefault("bats", copy.deepcopy(DEFAULT_PROFILE["bats"]))
    rp = p.setdefault("runtime_params", copy.deepcopy(DEFAULT_PROFILE["runtime_params"]))
    k = int(bats.get("k", 256))

    sync_path_summaries(rp, topology=topo)

    rp["flow_single_redundancy_pct"] = round(clamp(rp.get("flow_single_redundancy_pct", 15.63), 0.0, 200.0), 2)
    rp["flow_dual_redundancy_pct"] = round(clamp(rp.get("flow_dual_redundancy_pct", 15.63), 0.0, 200.0), 2)
    rp["batches_single"] = redundancy_to_batches(rp["flow_single_redundancy_pct"], k)
    rp["batches_dual"] = redundancy_to_batches(rp["flow_dual_redundancy_pct"], k)
    rp["flow_single_actual_redundancy_pct"] = batches_to_redundancy(rp["batches_single"], k)
    rp["flow_dual_actual_redundancy_pct"] = batches_to_redundancy(rp["batches_dual"], k)
    return p
