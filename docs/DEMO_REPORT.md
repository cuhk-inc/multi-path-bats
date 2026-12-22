# Multi-Path BATS 3-Way Live Video Demo Guide

This guide covers how to deploy, run, tune, and present the **Multi-Path BATS 3-Way Live Video Demo** on the 16-VM 4x4 Linux mesh testbed (`m3001`–`m3016`, controlled from `be0`).

## At a Glance

The demo streams the exact same looping H.264 MPEG-TS video (`640x360 @ 25 fps`, `1.67 Mbps`) across **6 hops** from `m3001` to `m3016` over three transports at the same time, with the same `480 ms` playout buffer and the same starting redundancy (`15.63%`):

1. **Raw UDP** — Uncoded baseline over Path A. Any packet loss shows up directly as video artifacts or drops.
2. **Single-Path BATS** — Hop-by-hop recoding (`bats_recode`) over Path A. Handles moderate multi-hop loss cleanly, until Path A loss exceeds its redundancy budget.
3. **Dual-Path BATS** — Same bitrate and redundancy as Single-Path, but stripes coded batches across two node-disjoint paths (Path A and Path B) and pools them at `m3016`. Survives heavy Path A loss or congestion without retransmissions or failover delay.

**Key Endpoints (when running):**
- **Web Control Panel & Live Stats:** `http://10.173.248.48:8088/`
- **VLC Network Streams (from any lab machine):**
  - Raw UDP: `http://10.173.248.48:8088/raw.ts`
  - Single-Path BATS: `http://10.173.248.48:8088/single.ts`
  - Dual-Path BATS: `http://10.173.248.48:8088/dual.ts`

---

## 1. Quick Start

Run everything through [`scripts/demo.sh`](../scripts/demo.sh). It expects passwordless SSH and `sudo` from `be0` to `m3001`–`m3016`, plus the sibling `cuhk-inc/bats` repo next to `multi-path-bats` (override with `-e bats_dir=...` if placed elsewhere).

### Run Directly on `be0`

```bash
cd /home/nclab/multi-path-bats

# Full setup + start (~30 s): configures 4x4 DSCP routing, compiles C binaries,
# deploys to 12 VMs, starts all 3 streams, Web UI, and local VLC windows
./scripts/demo.sh up --profile configs/demo_default.yaml

# Fast restart with another profile (~10 s; skips Ansible routing & binary deploy)
./scripts/demo.sh start --profile configs/demo_path_fault.yaml

# Check current per-link settings and 3-way reception/decode rates
./scripts/demo.sh status

# Clean shutdown: stops streams, Web UI, VLC, and clears all tc rules
./scripts/demo.sh stop
```

### Run From a Laptop

Add `--remote be0` to sync this repo (and sibling `bats/`) to `be0` via `rsync` and execute there:

```bash
./scripts/demo.sh --remote be0 up --profile configs/demo_default.yaml
```

### What `demo.sh up` Does Under the Hood

1. **Ansible Deployment (`infra/ansible/playbooks/deploy_demo.yml`):**
   - Applies 4x4 DSCP policy routing across all 16 VMs (skip with `--skip-mesh`; persist across reboots with `--persist-mesh`).
   - Compiles `bats_live_mp` and `raw_ts_hop` on `be0`.
   - Verifies `tc`, `ethtool`, and `python3` on the 12 active VMs and distributes binaries and media assets in parallel.
2. **Cluster Startup (`scripts/live_3way_demo.py start`):**
   - Sets up per-link `tc` queues on all forwarding nodes.
   - Starts the `m3016` HTTP broadcaster and 3 receivers, then all 10 intermediate relays.
   - Launches all 3 sources on `m3001` simultaneously so playback stays aligned.
   - Starts the Web control panel on `be0:8088` and opens 3 tiled VLC windows on `m3016` (if a desktop session is active).

---

## 2. Live Demo Playbook

Open the Web dashboard (`http://10.173.248.48:8088/`) alongside the 3 VLC windows. Because Single-Path and Dual-Path BATS start with the exact same bitrate and redundancy (`15.63%`, `N = 37`), any difference under Path A impairment comes purely from dual-path batch striping and cross-path decoding.

### Scenario 1: Clean Baseline
- **Action:** Start with `configs/demo_default.yaml` (all 12 links at `0%` loss, `100 Mbps`; both BATS flows at `15.63%` redundancy).
- **What you see:** All 3 videos play smoothly in sync at `100%` survival/decode rate in an endless loop. On the Dual-Path card, `Pkts A / B` shows traffic split evenly across both paths.

### Scenario 2: Single-Link Loss Bottleneck (`A3 = 20%`)
- **Action:** Click **`Bottleneck A3 (20% Loss)`** in the preset bar (or select link `A3` in the topology strip and set loss to `20%`). This impairs only `m3003 -> m3004`, giving Path A `20%` end-to-end loss while Path B stays at `0%`.
- **What you see:**
  - **Raw UDP:** Heavy macroblocking and corruption (`~80%` packet survival).
  - **Single-Path BATS:** Freezes because `20%` loss exceeds its `15.63%` redundancy.
  - **Dual-Path BATS:** Keeps playing at **`100%` decode rate**—intact batches from Path B combine with surviving batches from Path A to reach full rank.

### Scenario 3: Full 6-Hop Path A Fault (`5%/hop` on Path A, `0%` on Path B)
- **Action:** Click **`Path A Fault (5%/hop)`**. Across 6 hops, `5%` per hop compounds to **`26.5%` end-to-end loss** on Path A.
- **What you see:** Raw UDP breaks down (`~73%` survival) and Single-Path BATS drops near `0%`, while Dual-Path BATS continues playing at `100%` with zero retransmissions or failover pause.

### Scenario 4: Live Per-Flow Redundancy Recovery (No Restart)
- **Action:** While the Path A fault is still active, bump **Single-Path Flow** redundancy from `15.63%` (`N = 37`) up to `37.50%` (`N = 44`) using the `+` button or slider. Leave Dual-Path untouched at `15.63%`.
- **What you see:** Single-Path BATS recovers back to smooth playback within one generation (`~0.5 s`) without restarting VLC. This shows both live per-flow tuning and the overhead trade-off: Single-Path needs much higher redundancy to survive what Dual-Path handles at `15.63%`.

### Scenario 5: Symmetric Loss on Both Paths
- **Action:** Reset redundancy to `15.63%`, check **`Change all links (Lock all)`**, and raise loss on all 12 links to `4–5%/hop` (`21.7–26.5%` end-to-end on both paths).
- **What you see:** Once combined loss across both paths exceeds the fixed `15.63%` redundancy budget, both Single-Path and Dual-Path BATS degrade. Raising redundancy on both flows brings playback back immediately.

### Scenario 6: Link Capacity Bottleneck (`A3 = 2 Mbps`) + Live Readback
- **Action:** Clear loss to `0%`, then click **`Bottleneck A3 (2 Mbps)`** to cap link `A3` at `2 Mbps`.
- **What you see:** Path A carries Raw UDP + Single-Path BATS + half of Dual-Path BATS (`~4.6 Mbps` total), so `A3` saturates and drops packets. Dual-Path BATS shifts half of its traffic onto the uncongested `100 Mbps` Path B and stays resilient.
- **Verify & Reset:** Click **`Update (Read Live)`** to confirm the UI matches actual kernel `tc` rules and `m3001` batch counts, then click **`Reset to Profile Defaults`** to restore a clean state.

---

## 3. Runtime Controls & Configuration

You can tune three parameters either at startup (via YAML profiles or CLI flags) or live during playback (via Web UI, CLI, or REST API) without restarting the streams.

### Tunable Parameters

| Parameter | Profile / API Keys | Range & UI Controls | How It Maps to the System |
| :--- | :--- | :--- | :--- |
| **Channel Error / Loss** | Per-link: `link_loss_pct` (`A1`–`B6`, `ALL`, `PATH_A`, `PATH_B`)<br>Per-path: `path_a_total_error_pct`, `path_b_total_error_pct` | `0.0–100.0%`<br>Slider: `0.5%`, `±` step: `1%` | Path E2E loss from per-hop losses `p_i`:<br>`P_e2e = (1 - prod(1 - p_i/100)) * 100%`<br>Uniform split across 6 hops:<br>`p_hop = (1 - (1 - P_e2e/100)^(1/6)) * 100%` |
| **Sender Redundancy (Per Flow)** | `flow_single_redundancy_pct`, `flow_dual_redundancy_pct` | Slider: `0–100%`, Box: `0–200%`<br>Step: `±1 batch` (`±3.125%` at `K=256`) | Batch count (`M = 8` symbols/batch):<br>`N = clip(round(K * (1 + y/100) / 8), ceil(K/8), 512)`<br>Actual redundancy: `y_act = (8*N / K - 1) * 100%` |
| **Link Capacity / Line Rate** | Per-link: `link_capacity_mbps` (`A1`–`B6`, `ALL`, `PATH_A`, `PATH_B`)<br>Per-path: `path_a_capacity_mbps`, `path_b_capacity_mbps` | Slider: `1–300 Mbps`, Box: `0.5–500 Mbps`<br>Adaptive `±` step: `0.5` (`<10`), `5` (`<50`), `10` (`>=50`) | Path bottleneck is `min(C_i)` along the path.<br>Applied via HTB `rate`/`ceil` in `kbit` with rate-scaled `burst`/`cburst`. |

> **Redundancy quick reference (`K = 256, M = 8`):**
> `N = 32` is `0%` redundancy (minimum). Each extra batch adds `3.125%`: `N = 37` is `15.63%`, `N = 40` is `25.00%`, and `N = 44` is `37.50%`.

### Included Profiles (`configs/`)

Profiles are YAML or JSON files parsed by [`scripts/demo_config.py`](../scripts/demo_config.py) (uses PyYAML if available, with a built-in fallback parser).

| Profile | Path A / B Error | Single / Dual Redundancy | Path A / B Capacity | Use Case |
| :--- | :---: | :---: | :---: | :--- |
| [`demo_default.yaml`](../configs/demo_default.yaml) | `0.0% / 0.0%` | `15.63% / 15.63%` (`N=37`) | `100 / 100 Mbps` | Clean synchronized starting point |
| [`demo_path_fault.yaml`](../configs/demo_path_fault.yaml) | `26.5% / 0.0%` (`5%/hop` on A) | `15.63% / 15.63%` (`N=37`) | `100 / 100 Mbps` | Boot straight into a Path A outage |
| [`demo_low_capacity.yaml`](../configs/demo_low_capacity.yaml) | `10.0% / 10.0%` (`1.74%/hop`) | `25.0% / 25.0%` (`N=40`) | `5.0 / 5.0 Mbps` | Constrained-bandwidth test |

Example profile structure (optional `topology:` block can also override the default 12-VM layout):

```yaml
profile_name: "Default Balanced Demo (0% Error, 15.6% Redundancy, 100 Mbps)"

video:
  ts_file: /home/nclab/bats_multipath/demo_3way_1600k_60s.ts
  rate_kbps: 1670
  loop: true
  raw_mode: udp

bats:
  k: 256
  t: 376
  seed: "0xb1d2"
  psi_file: /home/nclab/bats_multipath/psi_k256.txt
  delay_ms: 480
  flush_ms: 4
  hops_per_path: 6

runtime_params:
  path_a_total_error_pct: 0.0
  path_b_total_error_pct: 0.0
  flow_single_redundancy_pct: 15.63
  flow_dual_redundancy_pct: 15.63
  path_a_capacity_mbps: 100.0
  path_b_capacity_mbps: 100.0
  # Optional per-link overrides at startup:
  # link_loss_pct: { A3: 20.0 }
  # link_capacity_mbps: { A3: 2.0 }

server:
  http_port: 8088
  m3016_http_port: 18088
  ctrl_port_single: 19501
  ctrl_port_dual: 19502
  launch_vlc: true
```

You can also override profile values right from the startup command:

```bash
./scripts/demo.sh start --profile configs/demo_default.yaml --error-a 26.5 --cap-a 20 --redundancy-single 25
```

### Using the Web Dashboard (`http://10.173.248.48:8088/`)

- **Live Telemetry Cards (Top):** Shows Raw UDP survival rate (10 s window), Single-Path and Dual-Path decode rates (last 20 generations), per-path packet counts (`Pkts A/B`), average decode latency, active batch count `N`, and stream URLs.
- **Topology Strip:** Clickable `A1`–`A6` and `B1`–`B6` badges displaying each link's current loss and capacity, plus each path's combined `E2E Loss` and `Min Cap`.
- **Link Loss & Capacity Controls:** Checked by default, **`Change all links (Lock all)`** applies changes uniformly across all 12 links. Uncheck it—or click any link in the topology strip—to edit just that single hop. Each control offers `−`/`+` buttons, a slider, and a direct numeric input.
- **Per-Flow Redundancy Controls:** Separate `−`/`+` (1-batch step), slider, and numeric box for **Single-Path Flow** and **Dual-Path Flow**, displaying both `N` and exact redundancy %.
- **Utility & Preset Buttons:** **`Update (Read Live)`** polls real kernel `tc` state and `m3001` UDP sockets; **`Reset to Profile Defaults`** restores initial profile values; one-click presets trigger `Clean`, `Bottleneck A3 (20% Loss)`, `Bottleneck A3 (2 Mbps)`, `Path A Fault (5%/hop)`, `All Links 3%/hop`, and `Restore 100 Mbps`.

### CLI & REST API Control

Everything the Web UI does can also be scripted via `demo.sh set` or `curl`:

```bash
# Set per-path error, per-flow redundancy, and per-path capacity
./scripts/demo.sh set --error-a 26.5 --error-b 0 --redundancy-single 37.5 --cap-a 20 --cap-b 100

# Target a single link (A3)
./scripts/demo.sh set --link A3 --loss 20
./scripts/demo.sh set --link A3 --cap 2

# Direct REST API calls (be0:8088)
curl -s -X POST http://10.173.248.48:8088/api/params \
  -H 'Content-Type: application/json' \
  -d '{"link_loss_pct": {"ALL": 0, "PATH_A": 5}, "flow_single_redundancy_pct": 37.5}'

curl -s -X POST http://10.173.248.48:8088/api/refresh
curl -s -X POST http://10.173.248.48:8088/api/reset
curl -s http://10.173.248.48:8088/status.json
```

---

## 4. How It Works

### Mesh Topology & Path Isolation

The testbed is a 4x4 grid of 16 Ubuntu VMs (`m3001`–`m3016`) on Proxmox. Twelve VMs carry data along two physically node-disjoint 6-hop paths from `m3001` to `m3016`:

```text
         Path A (XY Routing, DSCP 10 / ToS 0x28 — Links A1..A6)
    m3001(1,1) ──[A1]──> m3002(1,2) ──[A2]──> m3003(1,3) ──[A3]──> m3004(1,4)
        │                                                              │
      [B1]                                                           [A4]
        v                                                              v
    m3005(2,1)           m3006(2,2)           m3007(2,3)           m3008(2,4)
        │                                                              │
      [B2]                                                           [A5]
        v                                                              v
    m3009(3,1)           m3010(3,2)           m3011(3,3)           m3012(3,4)
        │                                                              │
      [B3]                                                           [A6]
        v                                                              v
    m3013(4,1) ──[B4]──> m3014(4,2) ──[B5]──> m3015(4,3) ──[B6]──> m3016(4,4)
         Path B (YX Routing, DSCP 12 / ToS 0x30 — Links B1..B6)
```

- **Strict Path Separation (`infra/ansible/playbooks/setup_mesh_dscp.yml`):** Enables IPv4 forwarding (`ip_forward=1`) and loose reverse-path filtering (`rp_filter=2`), installs two policy routing tables (`table 101` for XY, `table 102` for YX), and uses `nftables` (`mfrc_mesh`) to mark DSCP `10` (`0x28`) -> `fwmark 101` and DSCP `12` (`0x30`) -> `fwmark 102`.
- **Clean Ingress/Egress Routing:** Each relay binds its RX socket to its ingress data IP while leaving its TX socket unbound with `IP_TOS` set so the kernel always sends egress traffic out `enp6s19`. At `m3016`, Path A always lands on `enp6s20` and Path B always lands on `enp6s21`.

### Data Plane (`src/bats_live_mp.c` & `src/raw_ts_hop.c`)

- **Generation Framing (`m3001`):** `bats_live_mp` packs the video into fixed generations of `K = 256` symbols, `T = 376 B` each (`2 x 188 B` TS packets), totaling `96,256 B` (`512` TS packets, `~461 ms` of video). Each generation gets an IEEE CRC32 checksum and is encoded with unmodified `cuhk-inc/bats` (`GF(2^8)`, 6-hop `psi_k256.txt`, batch size `M = 8`) into `N` batches (`8 * N` symbols).
- **Self-Describing Packets:** Every UDP packet carries a 40-byte big-endian `BlmpHdr` (`magic`, `ver`, `type`, `flow`, `gen`, `batch`, `K`, `T`, `n_batches`, `payload_bytes`, `pts_ms`, `crc32`, and the 8-byte transfer vector `coeff[0..7]`). Putting `n_batches` in every header means relays and the decoder pick up live redundancy changes automatically with no extra signaling.
- **Why Batch-Level Striping Matters:** In dual-path mode, even `batch_id`s go over Path A (`0x28`) and odd `batch_id`s go over Path B (`0x30`), interleaved symbol-by-symbol (`j = 0..7`). Keeping all 8 symbols of a batch together on one path lets every relay run full-rank hop-by-hop `bats_recode` (splitting one batch across two paths would cut per-relay rank in half).
- **Hop-by-Hop Recoding (`m3002`–`m3015`):** Relays group symbols by `(flow, gen, batch)`. Once a batch collects 8 symbols—or `flush_ms = 4 ms` passes after the last arrival (up to 2 forwards)—the relay runs `bats_recode` to emit 8 fresh linear combinations and forwards them to the next hop. Buckets older than 32 generations are freed automatically.
- **Cross-Path Decoding & Smooth Playout (`m3016`):** The destination throws surviving symbols from both Path A and Path B into the same `bats_decode` generation. Decoding runs when all `8 * N` symbols arrive, after `coalesce_ms = 8 ms` of quiet, or at the `480 ms` playout deadline. Only CRC32-verified generations are passed to a dedicated `UdpPacer` thread, which emits smooth `1,316 B` (`7 x 188 B`) TS datagrams to local VLC (`1810x`) and the HTTP broadcaster (`1820x`).
- **Raw UDP Baseline (`raw_ts_hop`):** Sends the same video over Path A in `1,316 B` packets with a thin sequence header, direct relay forwarding, and the same `480 ms` playout buffer.
- **Continuous Looping & Flat Telemetry:** With `--loop`, EOF rewinds cleanly to offset 0 while trimming any partial trailing bytes (`got -= got % 188`) to keep MPEG-TS alignment intact (with a consecutive-rewind guard if the file is unreadable). On `m3016`, the HTTP status server reads only the header and last `16 KB` of each CSV file so memory and CPU stay flat during long demos.

### Control Plane (`scripts/demo_control.py` & `scripts/demo_config.py`)

- **In-Place Link Loss & Rate Shaping (`tc`):** At startup, `tso` and `gso` are turned off on `enp6s19`, and each forwarding node gets a 2-level `tc` tree: a root HTB qdisc (`1:`) with rate-shaping classes (`1:10` on relays; `1:10` and `1:20` on `m3001`, matched by `u32` ToS filters) parenting `netem` qdiscs (`10:` / `20:`, `limit 10000`) for loss. Live changes diff the updated links and run `tc class change` / `tc qdisc change` only on affected nodes over multiplexed SSH (`ControlMaster`, `ControlPersist=180s`), taking `~50 ms` without dropping queued packets. HTB `burst`/`cburst` scales automatically with link speed (`16k` under `5 Mbps`, `32k` for `5–19.9 Mbps`, `128k` for `20–99.9 Mbps`, `512k` at `>= 100 Mbps`) so large token buckets don't mask low-rate bottlenecks.
- **Live Redundancy Updates (UDP):** Each `bats_live_mp` source listens on a non-blocking UDP port on `m3001` (`19501` for Single, `19502` for Dual), polled every `20 ms` while pacing generations. `SET batches <N>` or `SET redundancy <pct>` updates `n_batches` immediately and takes effect on the very next generation (`~461 ms`).
- **General Topology & Live Readback:** `demo_config.py` models the network generically as `(X nodes, Y paths, Z links)` from the active profile. Clicking **`Update (Read Live)`** (`POST /api/refresh`) queries `tc` across all nodes in parallel and sends UDP `GET` to both `m3001` sources so the UI always reflects actual kernel/sender state. Concurrent writes are serialized by a backend lock, and the browser uses a `160 ms` slider debounce plus a `2 s` active-edit guard to prevent jumpy controls.

---

## 5. Testbed Reference

### VM Interface Layout

For each node at grid row `r` (`1..4`), column `c` (`1..4`), with `uid = 4*(r-1) + c`:

| Interface | Role | Address Scheme |
| :--- | :--- | :--- |
| `enp6s18` | Management (SSH, Ansible, `tc`, UDP ctrl) | `10.10.10.(170 + uid)` (`be0` is `10.10.10.101`, lab IP `10.173.248.48`) |
| `enp6s19` | Data-plane egress (East & South) | `10.r.c.1` (all `tc` shaping/loss is applied here) |
| `enp6s20` | Data-plane North ingress (`r > 1`) | `10.(r-1).c.2` (`m3016` receives Path A here) |
| `enp6s21` | Data-plane West ingress (`c > 1`) | `10.r.(c-1).3` (`m3016` receives Path B here) |
| `lo` | Node loopback ID | `10.255.0.uid/32` |

### 12-Link Data-Plane & `tc` Mapping

| Link ID | Path (ToS) | Hop | Edge | Egress Node (Mgmt IP) | Next-Hop Data IP | `tc` Class / `netem` Handle (`enp6s19`) |
| :---: | :---: | :---: | :--- | :--- | :---: | :---: |
| `A1` | A (`0x28`) | 1 | `m3001 -> m3002` | `m3001` (`10.10.10.171`) | `10.1.1.3` | `1:10` / `10:` (ToS `0x28` filter) |
| `A2` | A (`0x28`) | 2 | `m3002 -> m3003` | `m3002` (`10.10.10.172`) | `10.1.2.3` | `1:10` / `10:` |
| `A3` | A (`0x28`) | 3 | `m3003 -> m3004` | `m3003` (`10.10.10.173`) | `10.1.3.3` | `1:10` / `10:` |
| `A4` | A (`0x28`) | 4 | `m3004 -> m3008` | `m3004` (`10.10.10.174`) | `10.1.4.2` | `1:10` / `10:` |
| `A5` | A (`0x28`) | 5 | `m3008 -> m3012` | `m3008` (`10.10.10.178`) | `10.2.4.2` | `1:10` / `10:` |
| `A6` | A (`0x28`) | 6 | `m3012 -> m3016` | `m3012` (`10.10.10.182`) | `10.3.4.2` | `1:10` / `10:` |
| `B1` | B (`0x30`) | 1 | `m3001 -> m3005` | `m3001` (`10.10.10.171`) | `10.1.1.2` | `1:20` / `20:` (ToS `0x30` filter) |
| `B2` | B (`0x30`) | 2 | `m3005 -> m3009` | `m3005` (`10.10.10.175`) | `10.2.1.2` | `1:10` / `10:` |
| `B3` | B (`0x30`) | 3 | `m3009 -> m3013` | `m3009` (`10.10.10.179`) | `10.3.1.2` | `1:10` / `10:` |
| `B4` | B (`0x30`) | 4 | `m3013 -> m3014` | `m3013` (`10.10.10.183`) | `10.4.1.3` | `1:10` / `10:` |
| `B5` | B (`0x30`) | 5 | `m3014 -> m3015` | `m3014` (`10.10.10.184`) | `10.4.2.3` | `1:10` / `10:` |
| `B6` | B (`0x30`) | 6 | `m3015 -> m3016` | `m3015` (`10.10.10.185`) | `10.4.3.3` | `1:10` / `10:` |

### Processes & Port Allocation

| Role | Host(s) | Program | Protocol / Port(s) | Function |
| :--- | :--- | :--- | :--- | :--- |
| Data (Raw) | `m3001`, Path A relays, `m3016` | `raw_ts_hop` | UDP `19300` | 6-hop uncoded MPEG-TS forwarding |
| Data (Single) | `m3001`, Path A relays, `m3016` | `bats_live_mp` | UDP `19201` | Single-Path BATS (`--paths 1`) |
| Data (Dual) | `m3001`, Path A & B relays, `m3016` | `bats_live_mp` | UDP `19202` | Dual-Path BATS (`--paths 2`) |
| Source Control | `m3001` | `bats_live_mp` | UDP `19501`, `19502` | Live `SET`/`GET` redundancy control (Single / Dual) |
| Local Playout | `m3016` | VLC / HTTP server | UDP `18100–18102`, `18200–18202` | Local VLC windows and HTTP fan-out ingest |
| Dest Broadcaster | `m3016` | `/tmp/live3_http_server.py` | TCP `18088` | Multi-client `.ts` streaming and CSV telemetry |
| Control & UI | `be0` | `scripts/demo_control.py` | TCP `8088` | Web dashboard, REST API, and `.ts` reverse proxy |
| Monitoring *(opt.)* | `be0` | Zabbix 7.0 + Grafana 11 | TCP `3000`, `8080` | 16-VM 5-second NIC/CPU telemetry (`/d/bats-mesh-16vm/`) |

---

## 6. Reference Benchmarks & Verified Timings

These benchmark numbers were collected on the same 12-VM 6-hop testbed and match what you see visually during the live demo.

### Real H.264 Video Loss Sweep (0% to 5% per Hop)

Source: [`results/live_video_loss_trend_0_5pct_final/results.md`](../results/live_video_loss_trend_0_5pct_final/results.md) (`2.58 Mbps` CBR, `K = 256`, `T = 564 B`, fixed `12.50%` redundancy / `N = 36`, 18 s per run).

| Per-Hop Loss (6-Hop E2E) | Single-Path BATS<br>Decode % (Max Freeze / Goodput) | Dual-Path (Both Paths Degrade)<br>Decode % (Max Freeze / Goodput) | Dual-Path (Path A Only Degrades)<br>Decode % (Max Freeze / Goodput) |
| :---: | :---: | :---: | :---: |
| 0% (0.0% E2E) | 100.0% (0.00 s / 2.60 Mbps) | 100.0% (0.00 s / 2.60 Mbps) | 100.0% (0.00 s / 2.60 Mbps) |
| 1% (5.9% E2E) | 100.0% (0.00 s / 2.60 Mbps) | 100.0% (0.00 s / 2.60 Mbps) | 100.0% (0.00 s / 2.60 Mbps) |
| 2% (11.4% E2E) | 100.0% (0.00 s / 2.60 Mbps) | 100.0% (0.00 s / 2.60 Mbps) | 100.0% (0.00 s / 2.60 Mbps) |
| 3% (16.7% E2E) | 41.5% (1.79 s / 1.08 Mbps) | 39.0% (4.03 s / 1.01 Mbps) | **100.0% (0.00 s / 2.60 Mbps)** |
| 4% (21.7% E2E) | 0.0% (18.38 s / 0.00 Mbps) | 0.0% (18.38 s / 0.00 Mbps) | **100.0% (0.00 s / 2.60 Mbps)** |
| 5% (26.5% E2E) | 0.0% (18.38 s / 0.00 Mbps) | 0.0% (18.38 s / 0.00 Mbps) | **100.0% (0.00 s / 2.60 Mbps)** |

> **Takeaway:** At `3–5%/hop` on Path A, Single-Path hits its redundancy cliff and stalls completely, while Dual-Path keeps `100%` decode rate and `0.00 s` freeze time at the exact same `12.50%` redundancy.

### High-Bitrate Mid-Transfer Path A Fault (100 Mbps CBR)

Source: [`results/path1_fault_demo_300m_ch/results.md`](../results/path1_fault_demo_300m_ch/results.md) (`100 Mbps` CBR video, `300 Mbps/path`, 150 generations, `20.31%` redundancy, Path A fault injected from `t = 5–11 s` with Path B at `0%`).

| Path A Fault (6-Hop E2E) | Transport Mode | Decoded Gens | Frame Survival | Goodput | Dest RX (Path A / B) | SHA-256 |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: |
| 8%/hop (39.4%) | Single-Path BATS | 91 / 150 | 60.7% | 60.3 Mbps | 123.6 / 0.0 Mbps | Fail |
| 8%/hop (39.4%) | Dual-Path BATS | **150 / 150** | **100.0%** | **99.4 Mbps** | 61.8 / 63.8 Mbps | **Pass** |
| 10%/hop (46.9%) | Single-Path BATS | 89 / 150 | 59.3% | 59.0 Mbps | 122.3 / 0.0 Mbps | Fail |
| 10%/hop (46.9%) | Dual-Path BATS | **150 / 150** | **100.0%** | **99.5 Mbps** | 61.4 / 63.8 Mbps | **Pass** |

### Verified Operational Timings (Live Cluster)

- **Cold setup & start (`demo.sh up`):** `~30 s`
- **Fast profile restart (`demo.sh start`):** `~10 s`
- **Multi-node atomic `tc` loss/capacity update:** `46–52 ms`
- **Live per-flow redundancy update:** `< 1 ms` at `m3001` (`~290 ms` full HTTP API round-trip including state save), active on next generation
- **Profile reset (`POST /api/reset`):** `~209 ms`
- **Clean shutdown (`demo.sh stop`):** stops all processes and clears `tc` rules across all 12 VMs
