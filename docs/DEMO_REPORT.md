# Multi-Path BATS 3-Way Live Video Demonstration — Technical & Operational Report

| Field | Details |
| :--- | :--- |
| **System** | Multi-Path BATS (`multi-path-bats`) 3-Way Synchronized Live MPEG-TS Video Demo |
| **Testbed** | 16-VM 4×4 Proxmox Mesh (`m3001`–`m3016`, 12 active data-plane VMs) + Control Host (`be0`) |
| **Core Codec** | Unmodified `cuhk-inc/bats` over $\text{GF}(2^8)$, batch size $M=8$, hop-by-hop `bats_recode` |
| **Primary Entrypoint** | `./scripts/demo.sh up --profile configs/demo_default.yaml` (~30 s cold start) |
| **Control & Viewing UI** | `http://10.173.248.48:8088/` (Dashboard, Runtime Controls, Proxied `/raw.ts`, `/single.ts`, `/dual.ts`) |

---

## 1. Overview & Demonstration Objectives

In multi-hop wireless or tactical relay networks, even modest per-hop packet loss compounds exponentially over $H$ hops ($P_{\text{E2E}} = 1 - (1 - p)^H$). Uncoded UDP video degrades immediately into macroblock corruption, while traditional single-path forward error correction (FEC) or single-path BATS coding hits a sharp decoding cliff whenever path loss exceeds its fixed redundancy budget or a single intermediate link suffers a localized outage.

This demonstration runs on a real **12-VM, 6-hop, two-disjoint-path Linux mesh testbed** (`m3001 → m3016`) and streams an identical, continuously looped H.264 MPEG-TS video simultaneously across three transport schemes under matched bitrate, matched playout buffering (`480 ms`), and matched initial coding redundancy:

1. **Stream 1 — 6-Hop Raw UDP (Uncoded Baseline)**: Direct hop-by-hop UDP forwarding over Path A.
2. **Stream 2 — 6-Hop Single-Path BATS**: Real-time BATS encoding at `m3001`, hop-by-hop linear recoding (`bats_recode`) across 5 Path A relays, and decoding at `m3016`.
3. **Stream 3 — 6-Hop Dual-Path BATS**: Identical source bitrate and initial redundancy as Single-Path BATS, but with **batch-level striping** across disjoint Path A and Path B and unified cross-path rank pooling at `m3016`.

### Operational Capabilities Delivered

| Capability | Implementation | Verified Behavior |
| :--- | :--- | :--- |
| **1. Quick Automated Setup & Start** | [`demo.sh`](../scripts/demo.sh) + [`deploy_demo.yml`](../infra/ansible/playbooks/deploy_demo.yml) + [`live_3way_demo.py`](../scripts/live_3way_demo.py) | Full 16-VM DSCP routing, C compilation, 12-VM parallel binary deployment, stream launch, Web UI, and 3×VLC startup in **~30 s** (`start` re-launch in ~10 s). |
| **2. Profile-Driven Initialization** | [`demo_config.py`](../scripts/demo_config.py) + [`configs/*.yaml`](../configs/demo_default.yaml) | Zero-dependency YAML/JSON profiles initialize (a) channel error rate, (b) per-flow sender redundancy, (c) channel capacity/line rate, plus optional custom `(X nodes, Y paths, Z links)` topologies. |
| **3. Live Zero-Restart Runtime Controls** | [`demo_control.py`](../scripts/demo_control.py) (`be0:8088`) + UDP ctrl in [`bats_live_mp.c`](../src/bats_live_mp.c) | Web dashboard provides **up/down (`−`/`+`) buttons, range sliders, and editable numeric fields** for per-link or locked-all loss & capacity and per-flow redundancy, plus live kernel/source readback (`Update`), with zero playback restart. |
| **4. Seamless Continuous Video Loop** | `--loop` in [`bats_live_mp.c`](../src/bats_live_mp.c) & [`raw_ts_hop.c`](../src/raw_ts_hop.c) + $O(1)$ tail telemetry | Indefinite 188-byte-aligned MPEG-TS looping with flat CPU/memory usage for multi-hour unattended demos. |

---

## 2. Testbed Setup & System Architecture

### 2.1 4×4 Proxmox Mesh Topology & Dual-Path Routing Isolation

The testbed consists of **16 Ubuntu VMs (`m3001`–`m3016`)** arranged in a $4 \times 4$ grid (row $r \in \{1..4\}$, column $c \in \{1..4\}$, node index $\text{uid} = (r-1)\cdot 4 + c$), orchestrated by bastion/control host **`be0`**. Twelve VMs actively forward traffic along two **physically node-disjoint 6-hop paths** from `m3001 (1,1)` to `m3016 (4,4)`:

```text
         Path A (XY Routing, DSCP 10 / ToS 0x28 — Links A1..A6)
    m3001(1,1) ──[A1]──▶ m3002(1,2) ──[A2]──▶ m3003(1,3) ──[A3]──▶ m3004(1,4)
        │                                                              │
      [B1]                                                           [A4]
        ▼                                                              ▼
    m3005(2,1)           m3006(2,2)           m3007(2,3)           m3008(2,4)
        │                                                              │
      [B2]                                                           [A5]
        ▼                                                              ▼
    m3009(3,1)           m3010(3,2)           m3011(3,3)           m3012(3,4)
        │                                                              │
      [B3]                                                           [A6]
        ▼                                                              ▼
    m3013(4,1) ──[B4]──▶ m3014(4,2) ──[B5]──▶ m3015(4,3) ──[B6]──▶ m3016(4,4)
         Path B (YX Routing, DSCP 12 / ToS 0x30 — Links B1..B6)
```

#### VM Interface & Addressing Scheme

Each mesh VM exposes four virtual NICs plus a logical loopback identifier configured automatically by [`setup_mesh_dscp.yml`](../infra/ansible/playbooks/setup_mesh_dscp.yml):

| Interface | Role | IP Formula (Grid Coordinate `(r, c)`, `uid = 4(r-1)+c`) |
| :--- | :--- | :--- |
| `enp6s18` | Management plane (SSH, Ansible, `tc` control, UDP ctrl, Zabbix) | `10.10.10.(170 + uid)` (`10.10.10.171` – `10.10.10.186`); `be0` is `10.10.10.101` (lab IP `10.173.248.48`) |
| `enp6s19` | Data-plane egress bridge (faces East `(r, c+1)` & South `(r+1, c)`) | `10.r.c.1` (all forwarding hops shape/impair egress traffic on `enp6s19`) |
| `enp6s20` | Data-plane North ingress (receives from `(r-1, c)`) | `10.(r-1).c.2` (for $r > 1$; `m3016` receives **Path A** exclusively on `enp6s20`) |
| `enp6s21` | Data-plane West ingress (receives from `(r, c-1)`) | `10.r.(c-1).3` (for $c > 1$; `m3016` receives **Path B** exclusively on `enp6s21`) |
| `lo` | Logical node ID | `10.255.0.uid/32` |

#### Strict Path Isolation Mechanism

To guarantee that Path A and Path B never cross or trigger asymmetric-route kernel drops:
* **Kernel forwarding & loose RPF**: `net.ipv4.ip_forward=1` and `rp_filter=2` on all mesh VMs.
* **DSCP Policy Routing + `nftables` (`table ip mfrc_mesh`)**: Packets marked `IP_TOS=0x28` (DSCP 10) receive `fwmark 101` and look up **`table 101` (XY routing)**; packets marked `IP_TOS=0x30` (DSCP 12) receive `fwmark 102` and look up **`table 102` (YX routing)**. Symmetric return traffic uses `conntrack` marks (`101 ↔ 102`) so reverse paths retrace the exact same hops.
* **Relay RX/TX Socket Decoupling**: Each intermediate relay binds its RX socket strictly to its ingress data IP (e.g., `10.1.1.3` on `m3002`), while leaving its TX socket unbound with `IP_TOS` set (`0x28` or `0x30`) so Linux routes egress cleanly out `enp6s19`.

#### Complete 12-Link Data-Plane & `tc` Handle Mapping

| Link ID | Path | Hop | Edge (`src → dst`) | Egress Node (Mgmt IP) | Next-Hop Data IP | `tc` Class / `netem` Handle (on `enp6s19`) |
| :---: | :---: | :---: | :--- | :--- | :---: | :---: |
| **A1** | A (`0x28`) | 1 | `m3001 → m3002` | `m3001` (`10.10.10.171`) | `10.1.1.3` | `1:10` / `10:` (filtered by ToS `0x28`) |
| **A2** | A (`0x28`) | 2 | `m3002 → m3003` | `m3002` (`10.10.10.172`) | `10.1.2.3` | `1:10` / `10:` |
| **A3** | A (`0x28`) | 3 | `m3003 → m3004` | `m3003` (`10.10.10.173`) | `10.1.3.3` | `1:10` / `10:` |
| **A4** | A (`0x28`) | 4 | `m3004 → m3008` | `m3004` (`10.10.10.174`) | `10.1.4.2` | `1:10` / `10:` |
| **A5** | A (`0x28`) | 5 | `m3008 → m3012` | `m3008` (`10.10.10.178`) | `10.2.4.2` | `1:10` / `10:` |
| **A6** | A (`0x28`) | 6 | `m3012 → m3016` | `m3012` (`10.10.10.182`) | `10.3.4.2` | `1:10` / `10:` |
| **B1** | B (`0x30`) | 1 | `m3001 → m3005` | `m3001` (`10.10.10.171`) | `10.1.1.2` | `1:20` / `20:` (filtered by ToS `0x30`) |
| **B2** | B (`0x30`) | 2 | `m3005 → m3009` | `m3005` (`10.10.10.175`) | `10.2.1.2` | `1:10` / `10:` |
| **B3** | B (`0x30`) | 3 | `m3009 → m3013` | `m3009` (`10.10.10.179`) | `10.3.1.2` | `1:10` / `10:` |
| **B4** | B (`0x30`) | 4 | `m3013 → m3014` | `m3013` (`10.10.10.183`) | `10.4.1.3` | `1:10` / `10:` |
| **B5** | B (`0x30`) | 5 | `m3014 → m3015` | `m3014` (`10.10.10.184`) | `10.4.2.3` | `1:10` / `10:` |
| **B6** | B (`0x30`) | 6 | `m3015 → m3016` | `m3015` (`10.10.10.185`) | `10.4.3.3` | `1:10` / `10:` |

---

### 2.2 End-to-End Software & Port Architecture

```mermaid
flowchart LR
    subgraph Presenter["Presenter Browser & Video Players"]
        UI["Web Control Panel<br/>http://10.173.248.48:8088/"]
        VLC["3x VLC Players<br/>/raw.ts · /single.ts · /dual.ts"]
    end

    subgraph ControlNode["be0 Bastion & Control Host (10.173.248.48 / 10.10.10.101)"]
        Ctrl["demo_control.py (:8088)<br/>Web UI · REST API · Live Readback · TS Proxy"]
        Orch["demo.sh + Ansible + live_3way_demo.py<br/>Mesh Setup · C Build · 12-VM Orchestration"]
    end

    subgraph DataMesh["12-VM 6-Hop Disjoint Dual-Path Mesh"]
        Src["m3001 Source<br/>raw_ts_hop (:19300)<br/>bats_live_mp Single (:19201, ctrl :19501)<br/>bats_live_mp Dual (:19202, ctrl :19502)"]
        PA["Path A — 5 Relays (DSCP 0x28)<br/>m3002 → m3003 → m3004 → m3008 → m3012<br/>raw_ts_hop + 2x bats_live_mp + tc HTB/netem"]
        PB["Path B — 5 Relays (DSCP 0x30)<br/>m3005 → m3009 → m3013 → m3014 → m3015<br/>1x bats_live_mp + tc HTB/netem"]
        Dst["m3016 Destination<br/>3x Decoders + Smooth UDP Pacers<br/>Local 3x VLC (:18100–18102)<br/>HTTP Broadcaster & O(1) Stats (:18088)"]
    end

    UI <-->|"GET /status.json<br/>POST /api/params, /api/refresh, /api/reset"| Ctrl
    VLC <--|"Proxied HTTP MPEG-TS"| Ctrl
    Ctrl -->|"UDP SET/GET (<1 ms)"| Src
    Ctrl <-->|"SSH ControlMaster tc (~50 ms)"| Src
    Ctrl <-->|"SSH ControlMaster tc (~50 ms)"| PA
    Ctrl <-->|"SSH ControlMaster tc (~50 ms)"| PB
    Ctrl <--|"HTTP :18088 Streams & Telemetry"| Dst

    Src -->|"Raw + Single + Even Dual Batches"| PA
    Src -->|"Odd Dual Batches"| PB
    PA -->|"enp6s20"| Dst
    PB -->|"enp6s21"| Dst
```

#### Process & Port Allocation Table

| Plane | Host(s) | Process | Port(s) & Protocol | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| **Data** | `m3001`, Path A relays, `m3016` | `raw_ts_hop` | UDP `19300` | 6-hop uncoded MPEG-TS baseline stream |
| **Data** | `m3001`, Path A relays, `m3016` | `bats_live_mp` (Single) | UDP `19201` | Single-Path BATS stream (`--paths 1`) |
| **Data** | `m3001`, Path A & B relays, `m3016` | `bats_live_mp` (Dual) | UDP `19202` | Dual-Path BATS stream (`--paths 2`, even→A, odd→B) |
| **Control** | `m3001` | `bats_live_mp` (Single / Dual) | UDP `19501` / `19502` | Live zero-restart redundancy `SET`/`GET` control sockets |
| **Playout** | `m3016` | Local VLC / HTTP broadcaster | UDP `18100–18102` / `18200–18202` | Dual-output paced `1316 B` TS feeds (desktop VLC + HTTP fan-out) |
| **Telemetry** | `m3016` | `/tmp/live3_http_server.py` | TCP `18088` | Multi-client HTTP TS broadcaster & $O(1)$-tail CSV status JSON |
| **Web UI** | `be0` | `scripts/demo_control.py` | TCP `8088` | Unified presenter dashboard, REST API, `tc`/UDP mutator, TS proxy |
| **Infra** *(opt.)* | `be0` | Zabbix 7.0 + Grafana 11 | TCP `3000` / `8080` | 16-VM 5-second NIC/CPU/PPS telemetry dashboard (`/d/bats-mesh-16vm/`) |

---

### 2.3 Quick Automated Setup & Startup (~30 Seconds)

All orchestration is wrapped behind a single CLI script ([`scripts/demo.sh`](../scripts/demo.sh)) that runs directly on `be0` or remotely from a presenter laptop via `--remote be0`.

```bash
# 1) Full cold setup + auto-start directly on be0 (~30 seconds)
#    Runs Ansible (4x4 DSCP mesh + C compile + 12-VM deploy) then starts all streams + Web UI + VLC
cd /home/nclab/multi-path-bats
./scripts/demo.sh up --profile configs/demo_default.yaml

# 2) Or execute from a dev laptop (auto-rsyncs repo & sibling bats/ codec to be0, then runs there)
./scripts/demo.sh --remote be0 up --profile configs/demo_default.yaml

# 3) Fast profile switch / restart (~10 seconds; skips Ansible rebuild & binary deploy)
./scripts/demo.sh start --profile configs/demo_path_fault.yaml
./scripts/demo.sh start --profile configs/demo_low_capacity.yaml

# 4) Inspect live per-link status & 3-way decode rates, or perform clean teardown
./scripts/demo.sh status
./scripts/demo.sh stop
```

**What `./scripts/demo.sh up` automates step-by-step:**
1. **Mesh Routing (`setup_mesh_dscp.yml`)**: Ensures `lo` IPs, `table 101/102`, `ip rule`, and `nftables` DSCP rules are active across all 16 VMs (skippable via `--skip-mesh`, persistable across reboot via `--persist-mesh`).
2. **Compilation & Parallel Deployment (`deploy_demo.yml`)**: Locates sibling `cuhk-inc/bats`, compiles `bats_live_mp` and `raw_ts_hop` on `be0`, verifies `tc`/`ethtool`/`python3` on all 12 active VMs, and deploys binaries + assets (`psi_k256.txt`, `demo_3way_1600k_60s.ts`) in parallel (`forks=16`).
3. **Synchronized Launch (`live_3way_demo.py start`)**: Installs independent `tc` HTB + `netem` trees on all 11 forwarding VMs → starts `m3016` HTTP broadcaster and 3 receivers (waiting for `listening` readiness) → starts all 10 relays on Path A & Path B → launches all 3 sources simultaneously on `m3001` with live UDP control ports → starts `be0:8088` control server → launches 3 tiled VLC windows on `m3016` desktop (if GUI is active).

---

## 3. How It Works (Technical Design)

### 3.1 Data Plane: Real-Time MPEG-TS over Hop-by-Hop Recoded Dual-Path BATS

#### 1. Generation Packing & Playout Synchronization (`m3001`)
* `bats_live_mp --role source` reads the CBR H.264 MPEG-TS file (`demo_3way_1600k_60s.ts`, `640×360 @ 25 fps`, `1,670 kbps`) into fixed generations of $K \times T = 256 \times 376 = 96{,}256\text{ bytes}$ — **exactly 512 MPEG-TS packets** (`376 B = 2 × 188 B`) representing **461 ms** of video.
* Each generation is checksummed with IEEE 802.3 CRC32 and encoded with `bats_encode` (using 6-hop degree distribution `psi_k256.txt` and fixed seed `0xb1d2`) into $N$ batches of $M = 8$ coded symbols over $\text{GF}(2^8)$.
* Generations are paced on a monotonic schedule (`gen_dur_us = 8 * gen_bytes / rate_kbps`), matching `raw_ts_hop` so all three streams remain temporally aligned within the `480 ms` receiver playout window.

#### 2. Self-Describing Wire Header (`BlmpHdr`, 40 Bytes)
Every coded symbol travels in a UDP datagram prefixed by a 40-byte big-endian header:

```text
 0                   1                   2                   3
 0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                    Magic = 'BLMP' (0x424C4D50)                |  0..3
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|  Ver (1)      |  Type (DATA/END) |         flow_id            |  4..7
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                         generation_id                         |  8..11
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|           batch_id            |               K               | 12..15
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|               T               |           n_batches           | 16..19
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                         payload_bytes                         | 20..23
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                            pts_ms                             | 24..27
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                         crc32 (IEEE)                          | 28..31
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|            GF(2^8) Transfer Vector coeff[0..7] (8 B)          | 32..39
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                  Coded Symbol Payload (T = 376 B)             | 40..415
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
```

> **Key design property**: Because `n_batches` is carried inside every packet header, intermediate relays and the destination decoder require **zero out-of-band reconfiguration** when the sender changes redundancy live on the fly.

#### 3. Why Batch-Level Dual-Path Striping Preserves Full BATS Rank
In dual-path mode (`--to` + `--to2`), `bats_live_mp` assigns **even `batch_id`s to Path A (`IP_TOS=0x28`)** and **odd `batch_id`s to Path B (`IP_TOS=0x30`)**, interleaving transmissions symbol-by-symbol ($j = 0 \dots 7$) across both paths to smooth burstiness:
* **Why batch-level rather than packet-level striping?** BATS hop-by-hop recoding performs random linear combinations within each $M=8$ batch at every relay. Keeping all 8 symbols of a given batch on the same physical path allows every relay to preserve the maximum possible batch rank ($\le 8$), whereas splitting one batch across two paths would cap each relay's rank at 4 and cripple recoding efficiency.
* **Cross-path fault resilience without retransmission**: At `m3016`, `bats_decode` pools surviving symbols from both Path A (`enp6s20`) and Path B (`enp6s21`) into the **same generation matrix**. When Path A suffers heavy loss (e.g., 26.5% E2E), full-rank odd batches arriving intact on Path B combine with surviving even batches from Path A so the total collected rank stays above $K = 256$ — yielding **100% smooth video with zero retransmission and zero path-switch latency**, using the unmodified core BATS codec.

#### 4. Hop-by-Hop Recoding at Relays (`m3002`–`m3015`)
Each intermediate relay collects arriving packets into buckets keyed by `(flow, gen, batch)`. As soon as a bucket reaches $M = 8$ symbols — or `flush_ms = 4 ms` elapses after the last arrival (bounded by `forwards < 2`) — the relay invokes `bats_recode` to generate 8 fresh linear combinations over $\text{GF}(2^8)$, updates `coeff[0..7]`, and forwards them to the next hop. Old buckets outside the 32-generation sliding window are automatically reclaimed.

#### 5. Deadline-Driven Decoding & Smooth Paced Playout (`m3016`)
* `bats_live_mp --role dest` attempts `bats_decode` as soon as a generation accumulates all `n_batches * 8` symbols or settles for `coalesce_ms = 8 ms`, with one final decoding attempt at its playout deadline (`playout_ms = base_local_ms + (pts_ms - base_pts_ms) + 480 ms`).
* Every decoded generation must pass **IEEE CRC32 validation** before release (preventing partial/corrupt bytes from ever reaching VLC).
* Validated payloads enter a dedicated **`UdpPacer` thread** that slices the 96,256-byte generation into standard `1,316 B` (`7 × 188 B`) UDP MPEG-TS datagrams paced evenly over the generation duration, emitting simultaneously to local desktop VLC (`127.0.0.1:1810x`) and the local HTTP multi-client broadcaster (`127.0.0.1:1820x`).

---

### 3.2 Control Plane: Zero-Restart Parameter Mutation & Live Kernel Readback

All three runtime parameter families modify the live testbed **without restarting any process, resetting generations, or dropping VLC connections**:

#### 1. Atomic Per-Link Channel Error & Line-Rate Shaping (`tc` HTB + `netem`)
At startup, `live_3way_demo.py` disables NIC segmentation offload (`ethtool -K enp6s19 tso off gso off`) and builds a two-level `tc` tree on every forwarding VM's egress interface `enp6s19`:

```text
Multi-egress node (m3001: links A1 & B1)          Single-egress relay (e.g., m3002..m3015)
root 1: htb (default 30)                          root 1: htb (default 10)
 ├── class 1:10 htb rate/ceil + adaptive burst     └── class 1:10 htb rate/ceil + adaptive burst
 │    ├── u32 filter: ip tos 0x28/0xfc                 └── qdisc 10: netem loss p_i% limit 10000
 │    └── qdisc 10: netem loss p_A1% limit 10000
 ├── class 1:20 htb rate/ceil + adaptive burst
 │    ├── u32 filter: ip tos 0x30/0xfc
 │    └── qdisc 20: netem loss p_B1% limit 10000
 └── class 1:30 htb (unmatched management/default)
```

* **In-place atomic updates**: `demo_control.py` computes the exact diff of modified links and executes `tc class change` (for capacity) and `tc qdisc change` (for loss) **only on affected nodes**, preserving in-flight queues. Persistent `SSH ControlMaster` sockets (`ControlPersist=180s`) complete multi-node updates in **~50 ms**.
* **Adaptive HTB token-bucket burst**: Fixed large HTB bursts can mask low-bandwidth bottlenecks for hundreds of milliseconds. `demo_config.py` scales `burst`/`cburst` automatically with target rate: `16k` (`< 5 Mbps`), `32k` (`5–19.9 Mbps`), `128k` (`20–99.9 Mbps`), and `512k` (`≥ 100 Mbps`), making low-capacity bottlenecks (e.g., `2 Mbps`) take effect crisply.

#### 2. Sub-Millisecond Per-Flow Sender Redundancy Hot-Update (UDP Control Socket)
* Each `bats_live_mp --role source` process binds a non-blocking UDP control socket (`10.10.10.171:19501` for Single-Path, `:19502` for Dual-Path) continuously polled inside `sleep_until_us_ctrl()` via 20 ms `poll()` slices.
* Supported commands: `SET batches <N>`, `SET redundancy <pct>`, and `GET`. The sender responds immediately with a JSON ACK (`{"ok":true,"k":256,"batches":44,"redundancy_pct":37.50,"gen":...}`) and encodes the very next generation with the new batch count (~460 ms max reaction time, zero stream interruption).

#### 3. Topology-Agnostic Engine & True Kernel Readback (`POST /api/refresh`)
* `demo_config.py` normalizes any arbitrary `(X nodes, Y paths, Z links)` topology defined in a profile's `topology:` block — dynamically auto-allocating `tc` class/handle slots, building the Web UI topology strip, dropdown selector, and quick scenarios with zero hardcoded node assumptions.
* Clicking **`Update (Read Live)`** (`POST /api/refresh`) does **not** return cached server state: it actively runs `tc qdisc show` and `tc class show` across every topology node in parallel and sends UDP `GET` to both `m3001` sources, reconciling the UI with the actual live Linux kernel and BATS source parameters.
* Concurrency is protected by backend `apply_lock` serialization, frontend 160 ms slider debouncing, and 2-second per-control `dirtyUntil` guards to eliminate UI bounce-back while dragging.

---

### 3.3 Continuous Video Looping & Long-Run Stability

* **Aligned EOF rewind**: Both [`bats_live_mp.c`](../src/bats_live_mp.c) and [`raw_ts_hop.c`](../src/raw_ts_hop.c) handle `--loop` by calling `clearerr(fp)` + `fseek(fp, 0, SEEK_SET)` at EOF, trimming any partial trailing bytes (`got -= got % 188`) to preserve strict `0x47` MPEG-TS sync across loop boundaries, and bounding consecutive zero-read rewinds (`loop_restarts > 2`) to prevent CPU spin on corrupt files.
* **$O(1)$ Telemetry Tailing**: On `m3016`, `tail_csv_rows()` seeks directly to the trailing 16 KB of each stats CSV (`/tmp/live3_*.csv`), ensuring constant CPU and memory footprint even if the demo loops unattended for hours.

---

## 4. Configurable Parameters & How to Adjust Them

### 4.1 Parameter Model & Mathematical Mapping

| Parameter Group | Granularity & Keys | Range & UI Step | Exact System Mapping |
| :--- | :--- | :--- | :--- |
| **a) Channel Error Rate** | **Per-link**: `link_loss_pct.{A1..B6, ALL, PATH_A, PATH_B}`<br>**Per-path E2E**: `path_a_total_error_pct`, `path_b_total_error_pct` | `0.0 – 100.0%`<br>Slider `0.5%`, `±` button `1%` | Exact E2E path error across heterogeneous links:<br>$P_{\text{E2E}} = \left(1 - \prod_{i=1}^{H}(1 - p_i/100)\right)\times 100\%$<br>When setting path total error uniformly across $H=6$ hops:<br>$p_{\text{hop}} = \left(1 - (1 - P_{\text{E2E}}/100)^{1/H}\right)\times 100\%$<br>Applied via `tc qdisc change ... netem loss <p>% limit 10000`. |
| **b) Sender Redundancy (Per Flow)** | **Single-Path**: `flow_single_redundancy_pct`<br>**Dual-Path**: `flow_dual_redundancy_pct` | Slider `0 – 100%`<br>Input `0 – 200%`<br>Step `±1 batch` (`±3.125%` at $K=256$) | Quantized to integer BATS batch count ($M=8$):<br>$N = \operatorname{clip}\!\left(\operatorname{round}\!\left(\frac{K(1 + y/100)}{M}\right),\; \lceil K/M\rceil,\; 512\right)$<br>Actual redundancy: $y_{\text{act}} = \left(\frac{M \cdot N}{K} - 1\right)\times 100\%$<br>(For $K=256$: $N=32 \Rightarrow 0\%$, $N=37 \Rightarrow 15.63\%$, $N=44 \Rightarrow 37.50\%$).<br>Sent via UDP `SET batches <N>` to `m3001:19501` / `:19502`. |
| **c) Channel Capacity / Line Rate** | **Per-link**: `link_capacity_mbps.{A1..B6, ALL, PATH_A, PATH_B}`<br>**Per-path**: `path_a_capacity_mbps`, `path_b_capacity_mbps` | Slider `1 – 300 Mbps`<br>Input `0.5 – 500 Mbps`<br>Adaptive `±` step: `0.5` (`<10`), `5` (`<50`), `10` (`≥50`) | Effective path bottleneck capacity: $C_{\text{path}} = \min_{i \in \text{path}} C_i$.<br>Applied via `tc class change ... htb rate <R>kbit ceil <R>kbit` with adaptive `burst`/`cburst` (`16k`/`32k`/`128k`/`512k`). |

---

### 4.2 Method 1: Initial Settings via Config Profiles (`configs/*.yaml`)

Three ready-to-use YAML profiles ship under `configs/`:

| Profile File | Initial Error (Path A / Path B) | Initial Redundancy (Single / Dual) | Initial Capacity (Path A / Path B) | Intended Use |
| :--- | :---: | :---: | :---: | :--- |
| [`demo_default.yaml`](../configs/demo_default.yaml) | `0.0% / 0.0%` | `15.63% / 15.63%` (`N=37`) | `100 / 100 Mbps` | Clean synchronized baseline for live walkthrough |
| [`demo_path_fault.yaml`](../configs/demo_path_fault.yaml) | `26.5% / 0.0%` (`5.0%/hop` on A) | `15.63% / 15.63%` (`N=37`) | `100 / 100 Mbps` | Immediate asymmetric Path A fault showcase |
| [`demo_low_capacity.yaml`](../configs/demo_low_capacity.yaml) | `10.0% / 10.0%` (`1.74%/hop`) | `25.0% / 25.0%` (`N=40`) | `5.0 / 5.0 Mbps` | Constrained line-rate & overhead trade-off demo |

**Profile Schema Example** (supports both path-level defaults and optional per-link overrides or custom `topology:` definitions):

```yaml
profile_name: "Default Balanced Demo (0% Error, 15.6% Redundancy, 100 Mbps)"

video:
  ts_file: /home/nclab/bats_multipath/demo_3way_1600k_60s.ts
  rate_kbps: 1670
  loop: true
  raw_mode: udp          # udp = 6-hop Raw UDP baseline; ref = lossless reference

bats:
  k: 256
  t: 376                 # 2 x 188 B MPEG-TS packets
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
  # Optional per-link overrides (e.g., to start with a single degraded link):
  # link_loss_pct: { A3: 20.0 }
  # link_capacity_mbps: { A3: 2.0 }

server:
  http_port: 8088
  m3016_http_port: 18088
  ctrl_port_single: 19501
  ctrl_port_dual: 19502
  launch_vlc: true
```

Any initial profile value can also be overridden on the command line at startup:
```bash
./scripts/demo.sh start --profile configs/demo_default.yaml --error-a 26.5 --redundancy-single 25 --cap-a 20
```

---

### 4.3 Method 2: Interactive Web Control Panel (`http://10.173.248.48:8088/`)

The unified `be0:8088` Web interface is organized into three vertical bands:

1. **Header & Action Bar**: Displays active profile name, live topology summary (`12 Nodes · 2 Paths · 12 Links`), `Video Loop: ON`, codec parameters (`K=256, T=376B | 1670 kbps H.264`), stream health badge (`Streams: LIVE`), last mutation latency (`Applied (48.2 ms)`), **`Update (Read Live)`** button (pulls live kernel `tc` + `m3001` UDP `GET`), and **`Reset to Profile Defaults`** button.
2. **3-Way Live Telemetry Cards**: Real-time cards for **RAW (UDP)**, **SINGLE-PATH BATS**, and **DUAL-PATH BATS** showing copyable `.ts` URLs, rolling survival/decode percentage (last 20 windows/generations), received MB, per-path packet counts (`Pkts A/B`), average decode latency, active batch count badge (`N=37 (15.6%)`), and a 20-bar color-coded history strip.
3. **Zero-Restart Runtime Control Panel**:
   * **Interactive Topology Strip**: Renders every path (`Path A`, `Path B`) with clickable per-link pills (`A1..A6`, `B1..B6`) showing live `loss% · capM` and color-coding degraded (`amber` / `red`) or rate-limited (`blue`) links, alongside real-time aggregated **`E2E Loss`** and **`Min Cap`** per path.
   * **Section a) Link / Node Parameters (Individual or All Locked)**:
     * **Target Link dropdown** (`A1..A6`, `B1..B6`) + **`Change all links (Lock all)` checkbox** (checked by default for synchronized global edits; uncheck or click any pill in the topology strip to edit an individual link without affecting others).
     * **Link Noise / Loss Rate**: `−` / `+` buttons (`±1%`), range slider (`0–100%`, step `0.5%`), numeric input box, and live path E2E summary readout.
     * **Link Capacity / Line Rate**: `−` / `+` buttons (adaptive `±0.5 / ±5 / ±10 Mbps`), range slider (`1–300 Mbps`), numeric input box (`0.5–500 Mbps`), and live path bottleneck readout.
   * **Section b) Sender Redundancy (Per Flow)**:
     * Independent widget rows for **Single-Path Flow** and **Dual-Path Flow**, each with `−` / `+` buttons (`±1 batch = ±3.125%`), range slider (`0–100%`), numeric input box (`0–200%`), and live derived batch count (`N=XX batches`).
   * **Quick Scenarios Bar**: Dynamically generated one-click buttons for live presentations — `Clean (All 12 Links 0%)`, `Bottleneck A3 (20% Loss)`, `Bottleneck A3 (2 Mbps)`, `Path A Fault (5%/hop)`, `All Links 3%/hop`, and `Restore 100 Mbps (All)`.

---

### 4.4 Method 3: CLI & HTTP REST API (Scriptable Control)

All parameters can also be mutated or queried programmatically via `./scripts/demo.sh` or HTTP JSON APIs on `be0:8088`:

```bash
# Per-path total error, per-flow redundancy, and per-path capacity
./scripts/demo.sh set --error-a 26.5 --error-b 0 --redundancy-single 37.5 --redundancy-dual 15.63 --cap-a 20 --cap-b 100

# Per-link targeting (individual link A3, entire PATH_A, or ALL links)
./scripts/demo.sh set --link A3 --loss 20
./scripts/demo.sh set --link A3 --cap 2
./scripts/demo.sh set --link ALL --loss 0 --cap 100

# Direct REST API calls (supports both path-level and link-level keys in one atomic POST)
curl -s -X POST http://10.173.248.48:8088/api/params \
  -H 'Content-Type: application/json' \
  -d '{"link_loss_pct": {"ALL": 0, "PATH_A": 5}, "flow_single_redundancy_pct": 37.5, "link_capacity_mbps": {"A3": 20}}'

# Live readback directly from kernel tc & m3001 BATS sources
curl -s -X POST http://10.173.248.48:8088/api/refresh

# Restore active profile initial defaults / query live status JSON
curl -s -X POST http://10.173.248.48:8088/api/reset
curl -s http://10.173.248.48:8088/status.json
```

| Endpoint | Method | Description |
| :--- | :---: | :--- |
| `/` | `GET` | Interactive HTML Dashboard & Runtime Control UI |
| `/raw.ts`, `/single.ts`, `/dual.ts` | `GET` | Proxied live looping `video/mp2t` streams for VLC |
| `/status.json` | `GET` | Full state, topology, active parameters, and 3-way telemetry |
| `/api/params` | `GET` / `POST` | Read current/default parameters or apply atomic runtime updates |
| `/api/refresh` | `GET` / `POST` | Actively poll `tc` across all nodes + UDP `GET` from `m3001` |
| `/api/reset` | `POST` | Force-reapply the active profile's initial defaults across all nodes & flows |

---

## 5. What the Demo Shows — Live Walkthrough & Quantitative Evidence

### 5.1 Fair Side-by-Side Comparison Design

All three VLC windows play the exact same H.264 stream (`demo_3way_1600k_60s.ts`, `1.67 Mbps`) with identical `480 ms` playout buffering. Because Single-Path BATS and Dual-Path BATS start with the **exact same total redundancy (`15.63%`, $N=37$)** and **exact same total transmitted packet rate**, any resilience improvement seen on Dual-Path BATS comes purely from **disjoint dual-path batch striping + cross-path rank pooling**, not from extra bandwidth or retransmission.

### 5.2 Recommended Live Presentation Script (6 Scenarios, ~8–10 Minutes)

| Step | Action (Web UI `be0:8088`) | Visual & Telemetry Outcome | Takeaway for Audience |
| :--- | :--- | :--- | :--- |
| **1. Clean Baseline** | Launch `demo_default.yaml` (`0%` all links, `100 Mbps`, `15.63%` redundancy) | All 3 VLC players loop smoothly in sync; all 3 cards read **100%**. `Dual` shows balanced `Pkts A/B`. | Confirms fair synchronized baseline and seamless video looping. |
| **2. Single-Link Fault (`A3`)** | Click **`Bottleneck A3 (20% Loss)`** (or uncheck *Lock all*, click pill `A3`, slide Loss to `20%`) | `A3` pill turns red (`Path A E2E: 20.0%`). **Raw UDP** shows heavy visual corruption (~80% survival); **Single-Path BATS** freezes/drops (20% > 15.63% budget); **Dual-Path BATS** stays **100% smooth**. | A single impaired relay breaks uncoded UDP and fixed single-path BATS, while Dual-Path absorbs it seamlessly. |
| **3. Multi-Hop Path A Fault** | Click **`Path A Fault (5%/hop)`** (`A1..A6 = 5%` → `Path A E2E = 26.5%`, `Path B = 0%`) | `A1..A6` pills turn amber; **Raw** heavily garbled (~73%), **Single-Path** drops sharply toward 0%, **Dual-Path** remains **100% smooth** with zero failover delay. | Demonstrates multi-hop loss compounding and zero-retransmission single-path fault tolerance. |
| **4. Live Per-Flow Redundancy Recovery** | Keep Path A fault; increase **Single-Path Flow** redundancy via `+` button or slider (`15.6% → 37.5%`, `N=37 → 44`); keep Dual-Path at `15.6%` (`N=37`) | Single-Path card badge updates to `N=44 (37.5%)` with **zero restart**; Single-Path VLC immediately recovers to smooth playback while Dual-Path keeps running at lower overhead. | Demonstrates real-time per-flow sender redundancy control and the coding-overhead vs. resilience trade-off. |
| **5. Symmetric Dual-Path Loss** | Reset Single-Path to `15.6%`, check **`Lock all`**, slide all 12 links to **`4%–5%/hop`** (`21.7%–26.5%` E2E on both paths) | Both Single-Path and Dual-Path degrade once combined loss exceeds fixed `15.6%` redundancy; raising redundancy recovers both flows. | Demonstrates the fixed-redundancy decoding boundary under symmetric loss and immediate live recovery via redundancy adjustment. |
| **6. Capacity Bottleneck & Live Readback** | Click **`Clean (All 12 Links 0%)`**, then **`Bottleneck A3 (2 Mbps)`**; click **`Update (Read Live)`**; finish with **`Reset to Profile Defaults`** | `A3` pill turns blue (`2M`); Path A carries `Raw + Single + ½ Dual ≈ 4.6 Mbps > 2 Mbps` causing congestion on Path A while Dual-Path offloads half its traffic to Path B. `Update` confirms real kernel `tc` values; `Reset` restores clean state in ~200 ms. | Demonstrates crisp per-link HTB line-rate control, load-splitting benefits, and verified kernel readback. |

### 5.3 Quantitative Benchmark Evidence (Same 12-VM 6-Hop Mesh)

To complement the live visual walkthrough, two controlled measurement campaigns were executed on this exact 12-VM testbed:

#### Experiment A — Real H.264 Video Loss Sweep (`0% → 5%` Per-Hop Loss)
*Config*: `2.58 Mbps` CBR H.264 MPEG-TS (`854×480 @ 30 fps`), $K=256, T=564\text{ B}$, fixed redundancy $y = 12.50\%$ ($N=36$), 18 s per run ([full report](../results/live_video_loss_trend_0_5pct_final/results.md)).

| Per-Hop Loss (6-Hop E2E) | Single-Path BATS<br>Decode % (Max Freeze / Goodput) | Dual-Path Case 1: Both Paths Degrade<br>Decode % (Max Freeze / Goodput) | Dual-Path Case 2: Path A Only Degrades<br>Decode % (Max Freeze / Goodput) |
| :---: | :---: | :---: | :---: |
| **0%** (0.0% E2E) | **100.0%** (0.00 s / 2.60 Mbps) | **100.0%** (0.00 s / 2.60 Mbps) | **100.0%** (0.00 s / 2.60 Mbps) |
| **1%** (5.9% E2E) | **100.0%** (0.00 s / 2.60 Mbps) | **100.0%** (0.00 s / 2.60 Mbps) | **100.0%** (0.00 s / 2.60 Mbps) |
| **2%** (11.4% E2E) | **100.0%** (0.00 s / 2.60 Mbps) | **100.0%** (0.00 s / 2.60 Mbps) | **100.0%** (0.00 s / 2.60 Mbps) |
| **3%** (16.7% E2E) | **41.5%** (1.79 s / 1.08 Mbps) | **39.0%** (4.03 s / 1.01 Mbps) | **100.0%** (0.00 s / 2.60 Mbps) |
| **4%** (21.7% E2E) | **0.0%** (18.38 s / 0.00 Mbps) | **0.0%** (18.38 s / 0.00 Mbps) | **100.0%** (0.00 s / 2.60 Mbps) |
| **5%** (26.5% E2E) | **0.0%** (18.38 s / 0.00 Mbps) | **0.0%** (18.38 s / 0.00 Mbps) | **100.0%** (0.00 s / 2.60 Mbps) |

#### Experiment B — High-Bitrate (`100 Mbps`) Mid-Transfer Sudden Path 1 Fault
*Config*: `300 Mbps/path` channel, `100 Mbps` CBR video (`200 MiB`, 150 generations), $y = 20.31\%$, sudden Path 1 fault injected during $t = 5\text{–}11\text{ s}$ while Path 2 stays at `0%` ([full report](../results/path1_fault_demo_300m_ch/results.md)).

| Fault Severity (6-Hop E2E) | Mode | Decoded Gens | Frame Survival | Goodput | Dest RX (Path A / B) | SHA-256 | Outcome |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **8%/hop** (39.4%) | Single-Path | 91 / 150 | 60.7% | 60.3 Mbps | 123.6 / 0.0 Mbps | FAIL | 59 gens lost (video freeze) |
| **8%/hop** (39.4%) | **Dual-Path** | **150 / 150** | **100.0%** | **99.4 Mbps** | 61.8 / 63.8 Mbps | **PASS** | **Seamless (0 freezes)** |
| **10%/hop** (46.9%) | Single-Path | 89 / 150 | 59.3% | 59.0 Mbps | 122.3 / 0.0 Mbps | FAIL | 61 gens lost (video freeze) |
| **10%/hop** (46.9%) | **Dual-Path** | **150 / 150** | **100.0%** | **99.5 Mbps** | 61.4 / 63.8 Mbps | **PASS** | **Seamless (0 freezes)** |

---

## 6. End-to-End Verification & Operational Checklist

### 6.1 Live Cluster Verification Results

| Check | Command / Action | Measured Result |
| :--- | :--- | :--- |
| **Cold Automated Setup & Start** | `./scripts/demo.sh up --profile configs/demo_default.yaml` | **30 s** total across 16-VM routing + C build + 12-VM deploy + 3-way launch + 3×VLC + `be0:8088`; 0 host errors |
| **Synchronized 3-Way Streams** | `GET /status.json`, `/raw.ts`, `/single.ts`, `/dual.ts` | Raw `100.0%`, Single `100.0% (N=37)`, Dual `100.0% (N=37)`; all 3 HTTP streams verified `0x47`-aligned MPEG-TS |
| **Atomic Per-Path / Per-Link Loss** | `POST /api/params` (`26.5% / 0%` Path A fault) | Applied in **51.8 ms** (`5.002%/hop`); Single dropped to `40.0%`, Dual stayed **`100.0%`** |
| **Live Per-Flow Redundancy Update** | `POST /api/params` (`Single → 37.5%`, Dual unchanged) | Applied in **291.5 ms** (UDP `<1 ms`, zero restart); `m3016` verified `single_batches=44`, `dual_batches=37` independently |
| **Atomic Per-Path Capacity Shaping** | `POST /api/params` (`20 / 50 Mbps`) | Applied across all 11 forwarding nodes in **46.6 ms**; kernel verified `1:10 → 20Mbit burst 128Kb`, `1:20 → 50Mbit burst 128Kb` |
| **Profile Reset & Clean Teardown** | `POST /api/reset` / `./scripts/demo.sh stop` | Reset in **208.8 ms**; `stop` cleanly terminated all streams, Web UI, VLC players, and removed `tc` qdiscs on all 12 VMs |

### 6.2 Pre-Demo & Post-Demo Checklist

1. **Network Access**: Confirm VPN / lab network reachability to `be0` (`10.173.248.48`).
2. **Start**: Run `cd /home/nclab/multi-path-bats && ./scripts/demo.sh up --profile configs/demo_default.yaml` on `be0`.
3. **Health Check**: Open `http://10.173.248.48:8088/`, verify **`Streams: LIVE`** and **`100%`** on all 3 cards, and optionally click **`Update (Read Live)`** to confirm kernel `tc` synchronization.
4. **Video Players**: View the 3 auto-tiled VLC windows on `m3016` desktop, or open `/raw.ts`, `/single.ts`, and `/dual.ts` in 3 VLC windows on the presenter laptop (recommended VLC network caching: `400 ms`).
5. **Cleanup**: After the demo, run `./scripts/demo.sh stop` so all 12 VMs return to default unshaped queues with no background streams.
