#!/usr/bin/env python3
"""
Idempotent Zabbix + Grafana provisioner for BATS-Mesh (m3001-m3016).
Does NOT modify any shared templates, host groups, hosts, or dashboards.
"""
import base64
import json
import os
import subprocess
import sys
import urllib.request

ZABBIX_URL = os.environ.get("ZABBIX_URL", "http://127.0.0.1:8080/api_jsonrpc.php")
GRAFANA_URL = os.environ.get("GRAFANA_URL", "http://127.0.0.1:3000")
ZABBIX_USER = os.environ.get("ZABBIX_USER", "Admin")
ZABBIX_PASS = os.environ.get("ZABBIX_PASS", "")
GRAFANA_USER = os.environ.get("GRAFANA_USER", "Admin")
GRAFANA_PASS = os.environ.get("GRAFANA_PASS", "")

if not ZABBIX_PASS or not GRAFANA_PASS:
    sys.exit("Please export ZABBIX_PASS and GRAFANA_PASS before running this script.")

GROUP_NAME = "BATS-Mesh"
BASE_TPL_NAME = "Linux by Zabbix agent active"
FAST_TPL_HOST = "BATS-Mesh Fast NIC 10s"       # technical host key kept stable for idempotency
FAST_TPL_NAME = "BATS-Mesh Fast Metrics 5s"    # visible name
FOLDER_UID = "bats-mesh-folder"
FOLDER_TITLE = "BATS-Mesh"
DASH_UID = "bats-mesh-16vm"


def zrpc(method, params, token=None, rid=1):
    payload = {"jsonrpc": "2.0", "method": method, "params": params, "id": rid}
    headers = {"Content-Type": "application/json-rpc"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(ZABBIX_URL, data=json.dumps(payload).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        res = json.loads(resp.read().decode())
    if "error" in res:
        raise RuntimeError(f"Zabbix RPC {method} error: {res['error']}")
    return res["result"]


def gapi(path, method="GET", body=None):
    creds = base64.b64encode(f"{GRAFANA_USER}:{GRAFANA_PASS}".encode()).decode()
    headers = {"Authorization": f"Basic {creds}", "Content-Type": "application/json"}
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(GRAFANA_URL + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode())


def ensure_zabbix():
    token = zrpc("user.login", {"username": ZABBIX_USER, "password": ZABBIX_PASS})

    # 1. Host group
    hgs = zrpc("hostgroup.get", {"filter": {"name": [GROUP_NAME]}, "output": ["groupid", "name"]}, token)
    if hgs:
        gid = hgs[0]["groupid"]
    else:
        gid = zrpc("hostgroup.create", {"name": GROUP_NAME}, token)["groupids"][0]

    # 2. Base Linux active template
    base_tpls = zrpc("template.get", {"filter": {"name": [BASE_TPL_NAME]}, "output": ["templateid", "name"]}, token)
    if not base_tpls:
        raise RuntimeError(f"Base template '{BASE_TPL_NAME}' not found in Zabbix")
    base_tid = base_tpls[0]["templateid"]

    # 3. Dedicated 5s template
    tgs = zrpc("templategroup.get", {"filter": {"name": ["Templates/Operating systems"]}, "output": ["groupid"]}, token)
    tgid = tgs[0]["groupid"] if tgs else zrpc("templategroup.get", {"output": ["groupid"], "limit": 1}, token)[0]["groupid"]

    fast_tpls = zrpc("template.get", {"filter": {"host": [FAST_TPL_HOST]}, "output": ["templateid", "host", "name"]}, token)
    if not fast_tpls:
        fast_tpls = zrpc("template.get", {"filter": {"name": [FAST_TPL_NAME]}, "output": ["templateid", "host", "name"]}, token)

    if fast_tpls:
        fast_tid = fast_tpls[0]["templateid"]
        if fast_tpls[0].get("name") != FAST_TPL_NAME:
            zrpc("template.update", {"templateid": fast_tid, "name": FAST_TPL_NAME}, token)
    else:
        fast_tid = zrpc("template.create", {
            "host": FAST_TPL_HOST,
            "name": FAST_TPL_NAME,
            "groups": [{"groupid": tgid}],
        }, token)["templateids"][0]

    # Ensure all 18 5s items exist on dedicated template
    cur_items = zrpc("item.get", {"hostids": [fast_tid], "output": ["itemid", "key_", "delay"]}, token)
    cur_by_key = {it["key_"]: it for it in cur_items}

    desired_items = []
    for nic in ["enp6s18", "enp6s19", "enp6s20", "enp6s21"]:
        desired_items.append((
            f"BATS NIC {nic} Rx (bps)", f"net.if.in[{nic},bytes]", "bps",
            [
                {"type": "10", "params": "", "error_handler": "0", "error_handler_params": ""},
                {"type": "1", "params": "8", "error_handler": "0", "error_handler_params": ""},
            ],
        ))
        desired_items.append((
            f"BATS NIC {nic} Tx (bps)", f"net.if.out[{nic},bytes]", "bps",
            [
                {"type": "10", "params": "", "error_handler": "0", "error_handler_params": ""},
                {"type": "1", "params": "8", "error_handler": "0", "error_handler_params": ""},
            ],
        ))
    for nic in ["enp6s19", "enp6s20", "enp6s21"]:
        desired_items.append((
            f"BATS NIC {nic} Rx (pps)", f"net.if.in[{nic},packets]", "pps",
            [{"type": "10", "params": "", "error_handler": "0", "error_handler_params": ""}],
        ))
        desired_items.append((
            f"BATS NIC {nic} Tx (pps)", f"net.if.out[{nic},packets]", "pps",
            [{"type": "10", "params": "", "error_handler": "0", "error_handler_params": ""}],
        ))
        desired_items.append((
            f"BATS NIC {nic} Drops (pps)", f"net.if.total[{nic},dropped]", "pps",
            [{"type": "10", "params": "", "error_handler": "0", "error_handler_params": ""}],
        ))
    desired_items.append((
        "BATS CPU Utilization (%)", "system.cpu.util[all,idle,avg1]", "%",
        [{"type": "21", "params": "return Math.max(0, 100 - parseFloat(value)).toFixed(2);", "error_handler": "0", "error_handler_params": ""}],
    ))

    items_created = 0
    items_updated = 0
    for name, key, units, preproc in desired_items:
        if key not in cur_by_key:
            zrpc("item.create", {
                "name": name, "key_": key, "hostid": fast_tid,
                "type": 7, "value_type": 0, "delay": "5s",
                "history": "7d", "trends": "30d", "units": units,
                "preprocessing": preproc,
            }, token)
            items_created += 1
        elif cur_by_key[key]["delay"] != "5s":
            zrpc("item.update", {"itemid": cur_by_key[key]["itemid"], "delay": "5s"}, token)
            items_updated += 1

    # Template-level calculated items: aggregated data-plane Rx/Tx across enp6s19/20/21
    calc_tpl_items = [
        (
            "BATS Mesh Total Rx (bps)", "bats.mesh.total.rx", "bps",
            "last(//net.if.in[enp6s19,bytes])+last(//net.if.in[enp6s20,bytes])+last(//net.if.in[enp6s21,bytes])",
        ),
        (
            "BATS Mesh Total Tx (bps)", "bats.mesh.total.tx", "bps",
            "last(//net.if.out[enp6s19,bytes])+last(//net.if.out[enp6s20,bytes])+last(//net.if.out[enp6s21,bytes])",
        ),
    ]
    for name, key, units, formula in calc_tpl_items:
        if key not in cur_by_key:
            zrpc("item.create", {
                "name": name, "key_": key, "hostid": fast_tid,
                "type": 15, "value_type": 0, "delay": "5s",
                "history": "7d", "trends": "30d", "units": units,
                "params": formula,
            }, token)
            items_created += 1
        else:
            zrpc("item.update", {
                "itemid": cur_by_key[key]["itemid"],
                "name": name, "delay": "5s", "units": units, "params": formula,
            }, token)
            items_updated += 1

    # 4. Ensure 16 hosts m3001..m3016
    existing_hosts = zrpc("host.get", {
        "filter": {"host": [f"m30{i:02d}" for i in range(1, 17)]},
        "output": ["hostid", "host"],
        "selectParentTemplates": ["templateid"],
        "selectHostGroups": ["groupid"],
    }, token)
    host_map = {h["host"]: h for h in existing_hosts}

    hosts_created = 0
    hosts_updated = 0
    for idx in range(1, 17):
        name = f"m30{idx:02d}"
        ip = f"10.10.10.{170 + idx}"
        row = str((idx - 1) // 4 + 1)
        col = str((idx - 1) % 4 + 1)
        if name not in host_map:
            created = zrpc("host.create", {
                "host": name, "name": name,
                "groups": [{"groupid": gid}],
                "templates": [{"templateid": base_tid}, {"templateid": fast_tid}],
                "interfaces": [{"type": 1, "main": 1, "useip": 1, "ip": ip, "dns": "", "port": "10050"}],
                "tags": [
                    {"tag": "project", "value": "bats-mesh"},
                    {"tag": "grid_row", "value": row},
                    {"tag": "grid_col", "value": col},
                ],
            }, token)
            host_map[name] = {"hostid": created["hostids"][0], "host": name}
            hosts_created += 1
        else:
            h = host_map[name]
            cur_tids = {t["templateid"] for t in h["parentTemplates"]}
            cur_gids = {g["groupid"] for g in h.get("hostgroups", [])}
            need_tids = cur_tids | {base_tid, fast_tid}
            need_gids = cur_gids | {gid}
            if need_tids != cur_tids or need_gids != cur_gids:
                zrpc("host.update", {
                    "hostid": h["hostid"],
                    "groups": [{"groupid": x} for x in sorted(need_gids)],
                    "templates": [{"templateid": x} for x in sorted(need_tids)],
                }, token)
                hosts_updated += 1

    # 5. Per-path host-level calculated items so Path 1 and Path 2 linear bar charts
    #    show exact path-specific NIC traffic per hop (e.g., m3016 splits enp6s20 vs enp6s21).
    path_specs = [
        ("Path1", "path1", [
            ("m3001", ["enp6s19"]),
            ("m3002", ["enp6s21", "enp6s19"]),
            ("m3003", ["enp6s21", "enp6s19"]),
            ("m3004", ["enp6s21", "enp6s19"]),
            ("m3008", ["enp6s20", "enp6s19"]),
            ("m3012", ["enp6s20", "enp6s19"]),
            ("m3016", ["enp6s20"]),
        ]),
        ("Path2", "path2", [
            ("m3001", ["enp6s19"]),
            ("m3005", ["enp6s20", "enp6s19"]),
            ("m3009", ["enp6s20", "enp6s19"]),
            ("m3013", ["enp6s20", "enp6s19"]),
            ("m3014", ["enp6s21", "enp6s19"]),
            ("m3015", ["enp6s21", "enp6s19"]),
            ("m3016", ["enp6s21"]),
        ]),
    ]
    for label, key_tag, nodes in path_specs:
        for hname, nics in nodes:
            hid = host_map[hname]["hostid"]
            h_items = zrpc("item.get", {
                "hostids": [hid],
                "filter": {"key_": [f"bats.{key_tag}.rx", f"bats.{key_tag}.tx"]},
                "output": ["itemid", "key_", "params", "delay"],
            }, token)
            h_by_key = {it["key_"]: it for it in h_items}
            for direction, iface_metric in [("Rx", "in"), ("Tx", "out")]:
                ikey = f"bats.{key_tag}.{direction.lower()}"
                iname = f"BATS {label} {direction} (bps)"
                formula = "+".join(f"last(//net.if.{iface_metric}[{nic},bytes])" for nic in nics)
                if ikey not in h_by_key:
                    zrpc("item.create", {
                        "name": iname, "key_": ikey, "hostid": hid,
                        "type": 15, "value_type": 0, "delay": "5s",
                        "history": "7d", "trends": "30d", "units": "bps",
                        "params": formula,
                    }, token)
                    items_created += 1
                elif h_by_key[ikey].get("params") != formula or h_by_key[ikey].get("delay") != "5s":
                    zrpc("item.update", {
                        "itemid": h_by_key[ikey]["itemid"],
                        "name": iname, "delay": "5s", "units": "bps", "params": formula,
                    }, token)
                    items_updated += 1

    if items_created or items_updated or hosts_created or hosts_updated:
        subprocess.run(["docker", "exec", "zabbix-server", "zabbix_server", "-R", "config_cache_reload"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    print(f"ZABBIX OK: group='{GROUP_NAME}'({gid}), template='{FAST_TPL_NAME}'({fast_tid}), "
          f"items_created={items_created}, items_updated={items_updated}, "
          f"hosts_created={hosts_created}, hosts_updated={hosts_updated}")


def ensure_grafana():
    # Auto-detect Zabbix datasource UID
    datasources = gapi("/api/datasources")
    zds = next((d for d in datasources if d.get("type") == "alexanderzobnin-zabbix-datasource"), None)
    if not zds:
        raise RuntimeError("No Zabbix datasource found in Grafana")
    ds_uid = zds["uid"]
    ds_type = zds["type"]

    # Ensure isolated folder
    folders = gapi("/api/folders")
    folder = next((f for f in folders if f.get("uid") == FOLDER_UID or f.get("title") == FOLDER_TITLE), None)
    if folder:
        fuid = folder["uid"]
    else:
        fuid = gapi("/api/folders", method="POST", body={"uid": FOLDER_UID, "title": FOLDER_TITLE})["uid"]

    def ztarget(ref_id, host_filter, item_filter):
        return {
            "refId": ref_id,
            "datasource": {"type": ds_type, "uid": ds_uid},
            "schema": 12,
            "queryType": "0",
            "resultFormat": "time_series",
            "evaltype": "0",
            "group": {"filter": GROUP_NAME},
            "host": {"filter": host_filter},
            "application": {"filter": ""},
            "itemTag": {"filter": ""},
            "item": {"filter": item_filter},
            "proxy": {"filter": ""},
            "macro": {"filter": ""},
            "tags": {"filter": ""},
            "textFilter": "",
            "functions": [],
            "options": {
                "count": False,
                "disableDataAlignment": False,
                "showDisabledItems": False,
                "skipEmptyValues": False,
                "useTrends": "default",
                "useZabbixValueMapping": False,
            },
        }

    def ts_panel(pid, title, grid_pos, targets, unit="short", min_val=0, max_val=None):
        defaults = {
            "unit": unit,
            "min": min_val,
            "custom": {
                "drawStyle": "line", "lineInterpolation": "smooth", "lineWidth": 2,
                "fillOpacity": 10, "showPoints": "never", "spanNulls": True,
            },
        }
        if max_val is not None:
            defaults["max"] = max_val
        return {
            "id": pid, "type": "timeseries", "title": title,
            "datasource": {"type": ds_type, "uid": ds_uid},
            "gridPos": grid_pos, "targets": targets,
            "fieldConfig": {"defaults": defaults, "overrides": []},
            "options": {
                "legend": {"displayMode": "table", "placement": "bottom", "calcs": ["lastNotNull", "mean", "max"]},
                "tooltip": {"mode": "multi", "sort": "desc"},
            },
        }

    def rx_tx_barchart(pid, title, description, grid_pos, rx_item, tx_item, node_label_map):
        mappings = [{
            "type": "value",
            "options": {
                raw: {"text": disp, "index": idx}
                for idx, (raw, disp) in enumerate(node_label_map)
            },
        }]
        return {
            "id": pid,
            "type": "barchart",
            "title": title,
            "description": description,
            "datasource": {"type": ds_type, "uid": ds_uid},
            "gridPos": grid_pos,
            "targets": [
                ztarget("A", "/.*/", rx_item),
                ztarget("B", "/.*/", tx_item),
            ],
            "transformations": [
                {
                    "id": "reduce",
                    "options": {
                        "includeTimeField": False,
                        "labelsToFields": False,
                        "mode": "reduceFields",
                        "reducers": ["lastNotNull"],
                    },
                },
                {
                    "id": "labelsToFields",
                    "options": {
                        "mode": "columns",
                        "keepLabels": ["host"],
                    },
                },
                {
                    "id": "merge",
                    "options": {},
                },
                {
                    "id": "organize",
                    "options": {
                        "excludeByName": {},
                        "includeByName": {},
                        "indexByName": {"host": 0, rx_item: 1, tx_item: 2},
                        "renameByName": {
                            "host": "Node",
                            rx_item: "RX",
                            tx_item: "TX",
                        },
                    },
                },
                {
                    "id": "sortBy",
                    "options": {
                        "fields": {},
                        "sort": [{"field": "Node", "desc": False}],
                    },
                },
            ],
            "fieldConfig": {
                "defaults": {
                    "unit": "bps",
                    "min": 0,
                    "custom": {
                        "lineWidth": 1,
                        "fillOpacity": 85,
                        "gradientMode": "none",
                        "axisCenteredZero": False,
                        "axisPlacement": "auto",
                    },
                },
                "overrides": [
                    {
                        "matcher": {"id": "byName", "options": "Node"},
                        "properties": [
                            {"id": "mappings", "value": mappings},
                        ],
                    },
                    {
                        "matcher": {"id": "byName", "options": "RX"},
                        "properties": [
                            {"id": "color", "value": {"mode": "fixed", "fixedColor": "blue"}},
                        ],
                    },
                    {
                        "matcher": {"id": "byName", "options": "TX"},
                        "properties": [
                            {"id": "color", "value": {"mode": "fixed", "fixedColor": "green"}},
                        ],
                    },
                ],
            },
            "options": {
                "orientation": "vertical",
                "xField": "Node",
                "xTickLabelRotation": 0,
                "xTickLabelSpacing": 0,
                "showValue": "always",
                "stacking": "none",
                "groupWidth": 0.75,
                "barWidth": 0.9,
                "barRadius": 0.05,
                "fullHighlight": False,
                "legend": {
                    "displayMode": "list",
                    "placement": "bottom",
                    "showLegend": True,
                    "calcs": [],
                },
                "tooltip": {"mode": "multi", "sort": "none"},
            },
        }

    def node_rx_tx_ts(pid, title, grid_pos, host, rx_item, tx_item):
        return {
            "id": pid,
            "type": "timeseries",
            "title": title,
            "datasource": {"type": ds_type, "uid": ds_uid},
            "gridPos": grid_pos,
            "targets": [
                ztarget("A", host, rx_item),
                ztarget("B", host, tx_item),
            ],
            "fieldConfig": {
                "defaults": {
                    "unit": "bps",
                    "min": 0,
                    "custom": {
                        "drawStyle": "line",
                        "lineInterpolation": "smooth",
                        "lineWidth": 2,
                        "fillOpacity": 15,
                        "showPoints": "never",
                        "spanNulls": True,
                    },
                },
                "overrides": [
                    {
                        "matcher": {"id": "byFrameRefID", "options": "A"},
                        "properties": [
                            {"id": "displayName", "value": "RX"},
                            {"id": "color", "value": {"mode": "fixed", "fixedColor": "blue"}},
                        ],
                    },
                    {
                        "matcher": {"id": "byFrameRefID", "options": "B"},
                        "properties": [
                            {"id": "displayName", "value": "TX"},
                            {"id": "color", "value": {"mode": "fixed", "fixedColor": "green"}},
                        ],
                    },
                ],
            },
            "options": {
                "legend": {
                    "displayMode": "list",
                    "placement": "bottom",
                    "showLegend": True,
                    "calcs": ["lastNotNull"],
                },
                "tooltip": {"mode": "multi", "sort": "none"},
            },
        }

    path1_labels = [
        ("m3001", "01_VM01"), ("m3002", "02_VM02"), ("m3003", "03_VM03"),
        ("m3004", "04_VM04"), ("m3008", "05_VM08"), ("m3012", "06_VM12"),
        ("m3016", "07_VM16"),
    ]
    path2_labels = [
        ("m3001", "01_VM01"), ("m3005", "02_VM05"), ("m3009", "03_VM09"),
        ("m3013", "04_VM13"), ("m3014", "05_VM14"), ("m3015", "06_VM15"),
        ("m3016", "07_VM16"),
    ]
    all16_labels = [(f"m30{i:02d}", f"VM{i:02d}") for i in range(1, 17)]

    # 7 panels across 24 columns (4+3+3+4+3+3+4 = 24)
    hop_widths = [4, 3, 3, 4, 3, 3, 4]

    path1_ts_panels = []
    cur_x = 0
    for idx, ((host, label), w) in enumerate(zip(path1_labels, hop_widths)):
        path1_ts_panels.append(
            node_rx_tx_ts(
                201 + idx,
                label,
                {"h": 5, "w": w, "x": cur_x, "y": 4},
                host,
                "BATS Path1 Rx (bps)",
                "BATS Path1 Tx (bps)",
            )
        )
        cur_x += w

    path2_ts_panels = []
    cur_x = 0
    for idx, ((host, label), w) in enumerate(zip(path2_labels, hop_widths)):
        path2_ts_panels.append(
            node_rx_tx_ts(
                221 + idx,
                label,
                {"h": 5, "w": w, "x": cur_x, "y": 10},
                host,
                "BATS Path2 Rx (bps)",
                "BATS Path2 Tx (bps)",
            )
        )
        cur_x += w

    # All 16 nodes arranged as a compact 4x4 physical mesh grid (4 rows x 4 cols, w=6, h=4)
    all16_ts_panels = []
    for idx, (host, label) in enumerate(all16_labels):
        r_idx = idx // 4
        c_idx = idx % 4
        all16_ts_panels.append(
            node_rx_tx_ts(
                241 + idx,
                label,
                {"h": 4, "w": 6, "x": c_idx * 6, "y": 16 + r_idx * 4},
                host,
                "BATS Mesh Total Rx (bps)",
                "BATS Mesh Total Tx (bps)",
            )
        )

    system_health_panels = [
        ts_panel(6, "VM CPU Utilization (%, 5s)", {"h": 7, "w": 12, "x": 0, "y": 33},
                 [ztarget("A", "$host", "/BATS CPU Utilization/")], unit="percent", min_val=0, max_val=100),
        ts_panel(9, "Mesh Data-Plane Packet Drops (enp6s19/20/21, 5s)", {"h": 7, "w": 12, "x": 12, "y": 33},
                 [ztarget("A", "$host", "/BATS NIC enp6s(19|20|21) Drops/")], unit="pps"),
    ]

    panels = [
        {
            "id": 1, "type": "stat", "title": "16 VM Status (m3001 - m3016)",
            "datasource": {"type": ds_type, "uid": ds_uid},
            "gridPos": {"h": 3, "w": 24, "x": 0, "y": 0},
            "targets": [ztarget("A", "/.*/", "Zabbix agent ping")],
            "fieldConfig": {
                "defaults": {
                    "mappings": [{"type": "value", "options": {
                        "1": {"text": "UP", "color": "green"},
                        "0": {"text": "DOWN", "color": "red"},
                    }}],
                    "thresholds": {"mode": "absolute", "steps": [
                        {"color": "red", "value": None}, {"color": "green", "value": 1}
                    ]},
                },
                "overrides": [],
            },
            "options": {
                "reduceOptions": {"values": False, "calcs": ["lastNotNull"], "fields": ""},
                "orientation": "auto", "textMode": "auto", "colorMode": "background",
                "graphMode": "none", "justifyMode": "center",
            },
        },
        {
            "id": 200, "type": "row",
            "title": "Path 1 (DSCP=10 / XY): VM01 → VM02 → VM03 → VM04 → VM08 → VM12 → VM16",
            "collapsed": False, "gridPos": {"h": 1, "w": 24, "x": 0, "y": 3}, "panels": [],
        },
        *path1_ts_panels,
        {
            "id": 220, "type": "row",
            "title": "Path 2 (DSCP=12 / YX): VM01 → VM05 → VM09 → VM13 → VM14 → VM15 → VM16",
            "collapsed": False, "gridPos": {"h": 1, "w": 24, "x": 0, "y": 9}, "panels": [],
        },
        *path2_ts_panels,
        {
            "id": 240, "type": "row",
            "title": "All 16 Nodes (VM01 - VM16, 4x4 Mesh [RX / TX])",
            "collapsed": False, "gridPos": {"h": 1, "w": 24, "x": 0, "y": 15}, "panels": [],
        },
        *all16_ts_panels,
        {
            "id": 100,
            "type": "row",
            "title": "System Health: CPU & Packet Drops (Click to Expand)",
            "collapsed": True,
            "gridPos": {"h": 1, "w": 24, "x": 0, "y": 32},
            "panels": system_health_panels,
        },
    ]

    dashboard = {
        "uid": DASH_UID,
        "title": "BATS-Mesh 16-VM Monitor (m3001-m3016)",
        "tags": ["bats-mesh", "zabbix"],
        "timezone": "browser",
        "schemaVersion": 39,
        "refresh": "5s",
        "time": {"from": "now-15m", "to": "now"},
        "templating": {
            "list": [{
                "name": "host", "label": "VM Node", "type": "query",
                "datasource": {"type": ds_type, "uid": ds_uid},
                "query": {
                    "application": "", "group": GROUP_NAME, "host": "/.*/",
                    "item": "", "itemTag": "", "queryType": "host", "showDisabledItems": False,
                },
                "refresh": 1, "includeAll": True, "allValue": None,
                "multi": True, "sort": 1,
                "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
            }]
        },
        "panels": panels,
    }

    res = gapi("/api/dashboards/db", method="POST", body={
        "dashboard": dashboard, "folderUid": fuid, "overwrite": True,
        "message": "Provisioned by ~/bats_lab/scripts/provision_zabbix_grafana.py",
    })
    print(f"GRAFANA OK: folder='{FOLDER_TITLE}'({fuid}), url='{res['url']}', version={res['version']}")


if __name__ == "__main__":
    ensure_zabbix()
    ensure_grafana()
