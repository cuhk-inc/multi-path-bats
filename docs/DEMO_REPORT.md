# Multi-Path BATS 3-Way Live Video Demonstration: System Overview and User Guide

## Abstract

This document describes the design, deployment, working principles, parameter control interfaces, and demonstration scenarios of the Multi-Path BATS (Batched Sparse) Code live video demonstration system. Built on a 16-VM 4×4 Linux mesh testbed (`m3001`–`m3016`) managed by a control node (`be0`), the system streams an identical, continuously looped H.264 MPEG-TS video simultaneously over three 6-hop transport schemes: (1) uncoded Raw UDP, (2) Single-Path BATS with hop-by-hop recoding, and (3) Dual-Path BATS with batch-level striping across two node-disjoint paths. The system supports automated deployment via Shell and Ansible, profile-based initialization, and runtime adjustment of link packet loss, link capacity, and per-flow sender redundancy without restarting video playback.

---

## 1. Introduction

In multi-hop networks subject to link packet loss, the end-to-end loss probability accumulates across $H$ hops as $P_{\text{E2E}} = 1 - \prod_{i=1}^{H}(1 - p_i)$. For real-time video over uncoded UDP, even modest per-hop loss rapidly degrades frame integrity. Applying BATS coding with hop-by-hop linear recoding mitigates multi-hop loss accumulation by maintaining symbol rank across intermediate relays. However, a single-path BATS flow still experiences a decoding threshold once the end-to-end loss of its path exceeds the configured coding redundancy, or when a single link along the path becomes congested or impaired.

The purpose of this demonstration is to provide a reproducible, side-by-side comparison of Raw UDP, Single-Path BATS, and Dual-Path BATS under identical video bitrate, playout delay, and initial redundancy. In addition to displaying visual playback differences in real time, the system exposes controllable runtime parameters so that an operator or evaluator can inject asymmetric or symmetric loss, constrain individual link line rates, and adjust per-flow coding redundancy interactively while observing live telemetry.

---

## 2. Testbed Setup and Deployment

### 2.1 Network Topology and Routing Configuration

The testbed consists of 16 Ubuntu virtual machines (`m3001` through `m3016`) arranged in a $4 \times 4$ logical grid on Proxmox, where each node at row $r \in \{1..4\}$ and column $c \in \{1..4\}$ has index $\text{uid} = 4(r-1)+c$. Twelve VMs participate in the live video transfer between source `m3001` $(1,1)$ and destination `m3016` $(4,4)$ along two physically node-disjoint 6-hop paths:

- **Path A (XY routing, DSCP 10 / ToS `0x28`)**: `m3001 → m3002 → m3003 → m3004 → m3008 → m3012 → m3016` (links `A1`–`A6`).
- **Path B (YX routing, DSCP 12 / ToS `0x30`)**: `m3001 → m3005 → m3009 → m3013 → m3014 → m3015 → m3016` (links `B1`–`B6`).

Each VM is configured with four network interfaces and a loopback address: `enp6s18` (`10.10.10.(170+uid)`) carries out-of-band management, SSH, and control traffic from `be0` (`10.10.10.101`, lab-facing address `10.173.248.48`); `enp6s19` (`10.r.c.1`) serves as the data-plane egress interface toward eastern and southern neighbors; `enp6s20` (`10.(r-1).c.2`, for $r>1$) and `enp6s21` (`10.r.(c-1).3`, for $c>1$) serve as the north and west data-plane ingress interfaces, respectively; and `lo` (`10.255.0.uid/32`) identifies the node. At destination `m3016`, Path A traffic arrives exclusively on `enp6s20` and Path B traffic arrives exclusively on `enp6s21`.

Path isolation is enforced by the Ansible playbook `infra/ansible/playbooks/setup_mesh_dscp.yml`, which enables IPv4 forwarding (`ip_forward=1`), sets loose reverse-path filtering (`rp_filter=2`), installs two policy routing tables (`table 101` for XY routing and `table 102` for YX routing), and configures an `nftables` table (`mfrc_mesh`) that maps DSCP `10` (`0x28`) to `fwmark 101` and DSCP `12` (`0x30`) to `fwmark 102`. Table 1 summarizes the 12 active links and their traffic-control (`tc`) identifiers on each egress interface.

**Table 1. Data-plane link mapping across the 12 active VMs.**

| Link ID | Path (ToS) | Hop | Edge | Egress Node (Mgmt IP) | Next-Hop Data IP | `tc` Class / `netem` Handle (`enp6s19`) |
| :---: | :---: | :---: | :--- | :--- | :---: | :---: |
| `A1` | A (`0x28`) | 1 | `m3001 → m3002` | `m3001` (`10.10.10.171`) | `10.1.1.3` | `1:10` / `10:` (ToS `0x28` filter) |
| `A2` | A (`0x28`) | 2 | `m3002 → m3003` | `m3002` (`10.10.10.172`) | `10.1.2.3` | `1:10` / `10:` |
| `A3` | A (`0x28`) | 3 | `m3003 → m3004` | `m3003` (`10.10.10.173`) | `10.1.3.3` | `1:10` / `10:` |
| `A4` | A (`0x28`) | 4 | `m3004 → m3008` | `m3004` (`10.10.10.174`) | `10.1.4.2` | `1:10` / `10:` |
| `A5` | A (`0x28`) | 5 | `m3008 → m3012` | `m3008` (`10.10.10.178`) | `10.2.4.2` | `1:10` / `10:` |
| `A6` | A (`0x28`) | 6 | `m3012 → m3016` | `m3012` (`10.10.10.182`) | `10.3.4.2` | `1:10` / `10:` |
| `B1` | B (`0x30`) | 1 | `m3001 → m3005` | `m3001` (`10.10.10.171`) | `10.1.1.2` | `1:20` / `20:` (ToS `0x30` filter) |
| `B2` | B (`0x30`) | 2 | `m3005 → m3009` | `m3005` (`10.10.10.175`) | `10.2.1.2` | `1:10` / `10:` |
| `B3` | B (`0x30`) | 3 | `m3009 → m3013` | `m3009` (`10.10.10.179`) | `10.3.1.2` | `1:10` / `10:` |
| `B4` | B (`0x30`) | 4 | `m3013 → m3014` | `m3013` (`10.10.10.183`) | `10.4.1.3` | `1:10` / `10:` |
| `B5` | B (`0x30`) | 5 | `m3014 → m3015` | `m3014` (`10.10.10.184`) | `10.4.2.3` | `1:10` / `10:` |
| `B6` | B (`0x30`) | 6 | `m3015 → m3016` | `m3015` (`10.10.10.185`) | `10.4.3.3` | `1:10` / `10:` |

### 2.2 Software Components and Port Allocation

The data plane is implemented in C on top of the unmodified core BATS library (`cuhk-inc/bats`). Two binaries handle media forwarding: `src/bats_live_mp.c` implements the BATS source, intermediate recoding relay, and destination decoder with paced playout; `src/raw_ts_hop.c` implements the 6-hop uncoded UDP MPEG-TS baseline with matched buffering.

The orchestration and control plane is implemented in Python and Bash: `scripts/demo_config.py` loads YAML/JSON profiles, normalizes the network topology, and performs parameter conversions; `scripts/live_3way_demo.py` initializes `tc` queues across all forwarding nodes, launches the synchronized data-plane processes and destination HTTP broadcaster, and manages teardown; `scripts/demo_control.py` runs on `be0` to serve the Web dashboard, REST API, live parameter mutator/readback engine, and HTTP MPEG-TS proxy; and `scripts/demo.sh` provides a single command-line entry point combining Ansible deployment (`infra/ansible/playbooks/deploy_demo.yml`) and runtime control. Table 2 lists the network ports used across the cluster.

**Table 2. Process and port allocation across the testbed.**

| Role | Host(s) | Program | Protocol / Port(s) | Function |
| :--- | :--- | :--- | :--- | :--- |
| Data (Raw) | `m3001`, Path A relays, `m3016` | `raw_ts_hop` | UDP `19300` | 6-hop uncoded MPEG-TS forwarding |
| Data (Single) | `m3001`, Path A relays, `m3016` | `bats_live_mp` | UDP `19201` | Single-Path BATS transport (`--paths 1`) |
| Data (Dual) | `m3001`, Path A & B relays, `m3016` | `bats_live_mp` | UDP `19202` | Dual-Path BATS transport (`--paths 2`) |
| Source Control | `m3001` | `bats_live_mp` | UDP `19501`, `19502` | Live `SET`/`GET` redundancy control (Single / Dual) |
| Local Playout | `m3016` | VLC / HTTP server | UDP `18100`–`18102`, `18200`–`18202` | Local VLC playout and HTTP fan-out ingest |
| Dest Broadcaster | `m3016` | `/tmp/live3_http_server.py` | TCP `18088` | Multi-client `.ts` streaming and CSV telemetry |
| Control & UI | `be0` | `scripts/demo_control.py` | TCP `8088` | Web dashboard, REST API, and `.ts` reverse proxy |
| Monitoring *(opt.)* | `be0` | Zabbix 7.0 + Grafana 11 | TCP `3000`, `8080` | 16-VM 5-second NIC/CPU telemetry (`/d/bats-mesh-16vm/`) |

### 2.3 Automated Setup and Execution

Deployment and startup are executed from `be0` (where passwordless SSH and `sudo` access to `m3001`–`m3016` are configured). The sibling `cuhk-inc/bats` repository is expected alongside `multi-path-bats` (or supplied via `-e bats_dir=...`).

```bash
cd /home/nclab/multi-path-bats

# Full setup (4x4 DSCP routing + C compilation + 12-VM deployment) and demo startup
./scripts/demo.sh up --profile configs/demo_default.yaml

# Fast restart using a different profile (skips Ansible routing and binary deployment)
./scripts/demo.sh start --profile configs/demo_path_fault.yaml

# Query live per-link settings and 3-way reception/decoding rates
./scripts/demo.sh status

# Stop all streams, Web control server, VLC players, and remove tc rules
./scripts/demo.sh stop
```

If operated from an external workstation with SSH access to `be0`, passing `--remote be0` synchronizes the repository (and sibling `bats/` directory) to `be0` via `rsync` before invoking the same command remotely:

```bash
./scripts/demo.sh --remote be0 up --profile configs/demo_default.yaml
```

Internally, `demo.sh up` runs two stages: (1) `ansible-playbook playbooks/deploy_demo.yml` configures DSCP routing across all 16 VMs (optional via `--skip-mesh`; persistent across reboots via `--persist-mesh`), compiles `bats_live_mp` and `raw_ts_hop` on `be0`, verifies `tc`, `ethtool`, and `python3` on the 12 active nodes, and distributes the binaries in parallel; (2) `live_3way_demo.py start` builds the per-link `tc` hierarchies, starts the `m3016` receivers and HTTP broadcaster, starts all 10 relays, launches the three sources simultaneously on `m3001`, starts `demo_control.py` on `be0:8088`, and opens three tiled VLC windows on the `m3016` desktop if a graphical session is active.

Once running, the Web control panel is accessible at `http://10.173.248.48:8088/`, and the three live streams can be opened directly in VLC on any machine in the lab network via:
- `http://10.173.248.48:8088/raw.ts`
- `http://10.173.248.48:8088/single.ts`
- `http://10.173.248.48:8088/dual.ts`

---

## 3. Working Principles

### 3.1 Data Plane: Real-Time Video Transport over Dual-Path BATS

**Generation Framing and Encoding (`m3001`).** The source process `bats_live_mp` reads a constant-bitrate H.264 MPEG-TS file (`demo_3way_1600k_60s.ts`, 640×360 at 25 fps, 1,670 kbps) in fixed generations of $K = 256$ source symbols with symbol size $T = 376\text{ B}$ ($2 \times 188\text{ B}$ MPEG-TS packets). Each generation therefore carries $96{,}256\text{ B}$ (512 TS packets), corresponding to approximately $461\text{ ms}$ of video. For each generation, the sender computes an IEEE 802.3 CRC32 checksum over the raw payload and invokes `bats_encode` over $\text{GF}(2^8)$ using the 6-hop degree distribution (`psi_k256.txt`) and batch size $M = 8$, producing $N$ coded batches ($8N$ symbols). Generations are paced according to the configured video bitrate so that all three flows remain synchronized within the $480\text{ ms}$ playout buffer.

Each transmitted UDP datagram begins with a 40-byte big-endian header (`BlmpHdr`) containing magic number (`BLMP`), protocol version, packet type (`DATA` or `END`), `flow`, `gen`, `batch`, `K`, `T`, `n_batches`, `payload_bytes`, `pts_ms`, `crc32`, and the 8-byte $\text{GF}(2^8)$ transfer vector `coeff[0..7]`. Carrying `n_batches` in every header makes each generation self-describing: when the sender changes its redundancy at runtime, intermediate relays and the destination decoder adapt immediately without out-of-band signaling.

**Batch-Level Dual-Path Striping.** In dual-path mode (`--to` and `--to2`), `bats_live_mp` routes even `batch_id`s over Path A (`IP_TOS=0x28`) and odd `batch_id`s over Path B (`IP_TOS=0x30`), interleaving transmissions symbol-by-symbol ($j = 0 \dots 7$) across both paths. Striping at the batch level rather than the packet level is essential for BATS recoding: because hop-by-hop recoding forms random linear combinations within each $M=8$ batch, keeping all eight symbols of a batch on the same physical path preserves the full batch rank (up to 8) at every relay. Splitting a single batch across two paths would halve the rank available to each relay and degrade recoding efficiency.

**Hop-by-Hop Recoding (`m3002`–`m3015`).** Each intermediate relay binds its receive socket to its ingress data-plane IP while keeping its transmit socket unbound with `IP_TOS` set so that the kernel routes egress packets out `enp6s19`. Arriving symbols are grouped into buckets indexed by `(flow, gen, batch)`. Once a bucket receives $M = 8$ symbols—or after `flush_ms = 4 ms` have elapsed since the latest arrival, capped at `forwards < 2`—the relay calls `bats_recode` to generate 8 recoded linear combinations over $\text{GF}(2^8)$, updates `coeff[0..7]`, and forwards the batch to the next hop. Buckets older than a 32-generation sliding window are automatically freed.

**Cross-Path Decoding and Paced Playout (`m3016`).** At the destination, `bats_live_mp` pools all surviving symbols from Path A (`enp6s20`) and Path B (`enp6s21`) into the same generation decoder (`bats_decode`). When one path experiences heavy loss, intact full-rank batches from the healthy path combine with surviving batches from the degraded path; as long as the aggregate collected rank reaches $K = 256$, the generation decodes without retransmission or path-switching delay. Decoding is attempted once all $8N$ symbols arrive or after a `coalesce_ms = 8 ms` quiet period, with a final attempt at the generation's playout deadline (`delay_ms = 480 ms`). Every decoded generation must pass CRC32 verification before entering a dedicated `UdpPacer` thread, which emits standard $1{,}316\text{ B}$ ($7 \times 188\text{ B}$) MPEG-TS datagrams smoothly to local VLC (`127.0.0.1:1810x`) and the local HTTP broadcaster (`127.0.0.1:1820x`).

**Raw UDP Baseline (`raw_ts_hop`).** The baseline streamer transmits the same video file over Path A in $1{,}316\text{ B}$ UDP packets with a lightweight sequence header. Path A relays forward packets directly without coding, and the destination buffers incoming packets to the same $480\text{ ms}$ playout delay before forwarding them to VLC and the HTTP broadcaster while logging sliding-window packet survival rates.

### 3.2 Control Plane: Runtime Parameter Mutation and Live Readback

The control server (`scripts/demo_control.py` on `be0:8088`) mutates network impairments and coding redundancy at runtime without interrupting active streams:

1. **Atomic Link Error and Line-Rate Control via Linux `tc`.** During startup, `live_3way_demo.py` disables NIC segmentation offload (`tso off gso off`) on `enp6s19` of every forwarding node and establishes a two-level queueing discipline: a root HTB qdisc (`1:`) with per-link rate-shaping classes (`1:10` on relays; `1:10` and `1:20` on `m3001`, classified by `u32` filters matching ToS `0x28` and `0x30`), each parenting a `netem` qdisc (`10:` or `20:`, `limit 10000`) for packet loss injection. At runtime, `demo_control.py` computes the set of modified links and issues `tc class change` (capacity) and `tc qdisc change` (loss) only on affected nodes over persistent multiplexed SSH connections (`ControlMaster`, `ControlPersist=180s`). In-place `tc` updates preserve queued packets and complete across the mesh in approximately $50\text{ ms}$. Because oversized HTB token buckets can mask low-bandwidth bottlenecks, `burst` and `cburst` scale automatically with the configured rate (`16k` below $5\text{ Mbps}$, `32k` for $5\text{–}19.9\text{ Mbps}$, `128k` for $20\text{–}99.9\text{ Mbps}$, and `512k` at $\ge 100\text{ Mbps}$).
2. **Per-Flow Redundancy Control via UDP Socket.** Each `bats_live_mp` source opens a non-blocking UDP control socket on `m3001` (port `19501` for Single-Path, `19502` for Dual-Path) that is polled continuously in $20\text{ ms}$ slices during inter-generation pacing (`sleep_until_us_ctrl`). Receiving `SET batches <N>` or `SET redundancy <pct>` updates `n_batches` immediately and returns a JSON acknowledgment; the new batch count takes effect on the next generation boundary (within one generation period, $\approx 461\text{ ms}$).
3. **Topology Normalization and Live State Readback.** `demo_config.py` represents the network as a general $(X\text{ nodes}, Y\text{ paths}, Z\text{ links})$ structure derived from the active profile, so the control plane and Web UI are not restricted to a fixed 12-node topology. Invoking the live readback endpoint (`POST /api/refresh`, triggered by the **Update (Read Live)** button) queries `tc qdisc show` and `tc class show` across all topology nodes in parallel and sends UDP `GET` queries to both `m3001` sources, reconciling the UI against actual kernel and sender state. Concurrent requests are serialized by a backend lock (`apply_lock`), while the browser applies a $160\text{ ms}$ slider debounce and a $2\text{ s}$ active-edit guard to avoid display jitter while dragging.

### 3.3 Continuous Video Looping and Telemetry

Both `bats_live_mp` and `raw_ts_hop` accept `--loop`. Upon reaching end-of-file, the file stream is rewound (`clearerr` and `fseek` to offset 0) while truncating any incomplete trailing bytes (`got -= got % 188`) to maintain 188-byte MPEG-TS packet alignment across loop boundaries; a consecutive-rewind guard (`loop_restarts > 2`) prevents busy looping if the source file is unreadable or empty. On `m3016`, the HTTP status server reads only the header and trailing 16 KB of each receiver CSV file (`tail_csv_rows`), keeping telemetry overhead constant ($O(1)$) over extended continuous playback.

---

## 4. Parameter Configuration and Adjustment

### 4.1 Parameter Definitions and Mapping

The demonstration exposes three runtime parameter categories, each controllable either through initial profile files or dynamically at runtime.

**Table 3. Runtime parameter definitions, ranges, and system mappings.**

| Category | Profile / API Key(s) | Range & UI Step | Mathematical Mapping |
| :--- | :--- | :--- | :--- |
| **Channel Error Rate** | Per-link: `link_loss_pct` (`A1`–`B6`, `ALL`, `PATH_A`, `PATH_B`)<br>Per-path: `path_a_total_error_pct`, `path_b_total_error_pct` | `0.0`–`100.0%`<br>Slider `0.5%`, `±` button `1%` | Path E2E error from per-link losses $p_i$:<br>$P_{\text{E2E}} = \left(1 - \prod_{i=1}^{H}(1 - p_i/100)\right)\times 100\%$<br>Uniform per-hop allocation ($H=6$):<br>$p_{\text{hop}} = \left(1 - (1 - P_{\text{E2E}}/100)^{1/H}\right)\times 100\%$ |
| **Sender Redundancy (Per Flow)** | `flow_single_redundancy_pct`, `flow_dual_redundancy_pct` | Slider `0`–`100%`, Input `0`–`200%`<br>Step `±1 batch` (`±3.125%` at $K=256$) | Integer batch count ($M=8$):<br>$N = \operatorname{clip}\!\left(\operatorname{round}\!\left(\frac{K(1 + y/100)}{M}\right), \lceil K/M\rceil, 512\right)$<br>Realized redundancy:<br>$y_{\text{act}} = \left(\frac{MN}{K} - 1\right)\times 100\%$ |
| **Channel Capacity / Line Rate** | Per-link: `link_capacity_mbps` (`A1`–`B6`, `ALL`, `PATH_A`, `PATH_B`)<br>Per-path: `path_a_capacity_mbps`, `path_b_capacity_mbps` | Slider `1`–`300 Mbps`, Input `0.5`–`500 Mbps`<br>Adaptive `±` step: `0.5` ($<10$), `5` ($<50$), `10` ($\ge 50$) | Path bottleneck capacity:<br>$C_{\text{path}} = \min_{i \in \text{path}} C_i$<br>HTB class rate/ceil set in `kbit` with rate-scaled `burst`/`cburst` |

For the default codec configuration ($K = 256, M = 8$), the minimum zero-redundancy batch count is $N = 32$ ($y = 0\%$), and each additional batch increases redundancy by $8 / 256 = 3.125\%$ (for example, $N = 37$ corresponds to $15.63\%$, $N = 40$ to $25.00\%$, and $N = 44$ to $37.50\%$).

### 4.2 Initialization via Configuration Profiles

Initial settings are specified in YAML or JSON profile files located in `configs/` and parsed by `scripts/demo_config.py` (which uses PyYAML if installed and otherwise falls back to a built-in subset parser). Three standard profiles are provided, as summarized in Table 4.

**Table 4. Included configuration profiles under `configs/`.**

| Profile | Initial Path A / B Error | Initial Single / Dual Redundancy | Initial Path A / B Capacity | Purpose |
| :--- | :---: | :---: | :---: | :--- |
| `demo_default.yaml` | `0.0% / 0.0%` | `15.63% / 15.63%` ($N=37$) | `100 / 100 Mbps` | Clean synchronized baseline |
| `demo_path_fault.yaml` | `26.5% / 0.0%` ($5.0\%$/hop on A) | `15.63% / 15.63%` ($N=37$) | `100 / 100 Mbps` | Asymmetric Path A degradation |
| `demo_low_capacity.yaml` | `10.0% / 10.0%` ($1.74\%$/hop) | `25.0% / 25.0%` ($N=40$) | `5.0 / 5.0 Mbps` | Constrained line-rate operation |

A profile defines video settings, BATS codec parameters, initial runtime parameters, server ports, and an optional `topology:` section for custom node/link layouts:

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
  # Optional per-link initialization:
  # link_loss_pct: { A3: 20.0 }
  # link_capacity_mbps: { A3: 2.0 }

server:
  http_port: 8088
  m3016_http_port: 18088
  ctrl_port_single: 19501
  ctrl_port_dual: 19502
  launch_vlc: true
```

Individual fields can also be overridden at startup via CLI flags, for example:

```bash
./scripts/demo.sh start --profile configs/demo_default.yaml --error-a 26.5 --cap-a 20 --redundancy-single 25
```

### 4.3 Runtime Adjustment via Web Interface, CLI, and REST API

**Interactive Web Control Panel (`http://10.173.248.48:8088/`).** The dashboard displays three live telemetry cards (Raw UDP packet survival rate over the last 10 s, and Single-Path / Dual-Path BATS decoding rates over the last 20 generations, along with per-path packet counts `Pkts A/B`, average decoding latency, active batch count $N$, and stream URLs). Below the telemetry cards, the runtime control panel provides:

- **Topology Strip**: Displays all configured paths and clickable per-link indicators (`A1`–`A6`, `B1`–`B6`) showing each link's current loss rate and capacity, together with live aggregated `E2E Loss` and `Min Cap` per path.
- **Link / Node Parameter Controls**: A target-link selector paired with a **Change all links (Lock all)** checkbox. When locked (default), adjusting **Link Noise / Loss Rate** or **Link Capacity / Line Rate** applies uniformly to all links; unchecking the box (or clicking any link in the topology strip) isolates adjustments to that single link. Each parameter provides `−`/`+` step buttons, a range slider, and a direct numeric input box.
- **Per-Flow Sender Redundancy Controls**: Independent widget groups (`−`/`+` step buttons in 1-batch increments, range slider, and numeric input box) for the **Single-Path Flow** and **Dual-Path Flow**, accompanied by the exact batch count $N$ and realized redundancy percentage.
- **Utility and Preset Actions**: **Update (Read Live)** reconciles the UI with actual kernel `tc` and `m3001` UDP source state; **Reset to Profile Defaults** restores all parameters to the active profile's initial values; and a preset row triggers common demonstration states (`Clean`, `Bottleneck A3 (20% Loss)`, `Bottleneck A3 (2 Mbps)`, `Path A Fault (5%/hop)`, `All Links 3%/hop`, and `Restore 100 Mbps`).

**Command-Line and HTTP REST Interface.** For scripted experiments or terminal operation, the same backend API can be invoked via `demo.sh set` or `curl`:

```bash
# Adjust per-path total error, per-flow redundancy, and per-path capacity
./scripts/demo.sh set --error-a 26.5 --error-b 0 --redundancy-single 37.5 --cap-a 20 --cap-b 100

# Adjust an individual link (A3) or all links
./scripts/demo.sh set --link A3 --loss 20
./scripts/demo.sh set --link A3 --cap 2

# Direct HTTP REST API (POST /api/params, /api/refresh, /api/reset; GET /status.json)
curl -s -X POST http://10.173.248.48:8088/api/params \
  -H 'Content-Type: application/json' \
  -d '{"link_loss_pct": {"ALL": 0, "PATH_A": 5}, "flow_single_redundancy_pct": 37.5}'
curl -s -X POST http://10.173.248.48:8088/api/refresh
curl -s -X POST http://10.173.248.48:8088/api/reset
```

---

## 5. Demonstration Content and Reference Results

### 5.1 Comparison Methodology

During a live demonstration, three VLC windows display the decoded output of Raw UDP, Single-Path BATS, and Dual-Path BATS side by side while carrying the exact same looped 1.67 Mbps H.264 stream with a common 480 ms playout delay. Because Single-Path BATS and Dual-Path BATS start with identical redundancy ($15.63\%$, $N=37$) and identical total transmission rate, differences observed under Path A impairment isolate the effect of batch-level dual-path striping and cross-path rank pooling without confounding bandwidth advantages.

### 5.2 Live Demonstration Scenarios

1. **Clean Baseline (`demo_default.yaml`)**: With $0\%$ loss and $100\text{ Mbps}$ across all 12 links and $15.63\%$ redundancy on both BATS flows, all three video streams play synchronously in a continuous loop at $100\%$ survival/decoding rate. The Dual-Path telemetry card confirms balanced packet arrival across Path A and Path B.
2. **Single-Link Loss Bottleneck (`A3 = 20%`)**: Selecting link `A3` (or clicking `Bottleneck A3 (20% Loss)`) injects $20\%$ loss on a single relay hop (`m3003 → m3004`), giving Path A a $20.0\%$ end-to-end error rate while Path B remains clean. Raw UDP exhibits visible macroblock corruption ($\approx 80\%$ packet survival), Single-Path BATS freezes because loss exceeds its $15.63\%$ redundancy budget, and Dual-Path BATS continues playing at $100\%$ decoding rate by pooling full-rank Path B batches with surviving Path A batches.
3. **Asymmetric 6-Hop Path Fault (`Path A = 5%/hop`, `Path B = 0%`)**: Applying $5\%$ per-hop loss along `A1`–`A6` yields $26.5\%$ end-to-end loss on Path A. Raw UDP degrades severely ($\approx 73\%$ survival) and Single-Path BATS drops near $0\%$, whereas Dual-Path BATS maintains continuous $100\%$ playback with no retransmission or failover delay.
4. **Live Per-Flow Redundancy Recovery**: Keeping the Path A fault active, increasing **Single-Path Flow** redundancy from $15.63\%$ ($N=37$) to $37.50\%$ ($N=44$) via the UI slider or `+` button restores smooth playback on Single-Path BATS without restarting the stream, while Dual-Path BATS remains untouched at $15.63\%$ ($N=37$). This illustrates both per-flow runtime control and the redundancy overhead trade-off.
5. **Symmetric Multi-Path Loss**: Resetting redundancy to $15.63\%$, enabling **Lock all**, and raising loss on all 12 links to $4\text{–}5\%$/hop ($21.7\text{–}26.5\%$ E2E on both paths) causes both Single-Path and Dual-Path BATS to degrade once aggregate loss exceeds fixed redundancy. Increasing redundancy on both flows restores decoding immediately.
6. **Per-Link Capacity Bottleneck and Live Readback**: Clearing loss to $0\%$ and reducing link `A3` capacity to $2\text{ Mbps}$ creates congestion on Path A (which carries Raw UDP, Single-Path BATS, and half of Dual-Path BATS, totaling roughly $4.6\text{ Mbps}$), while Dual-Path BATS offloads half of its coded traffic onto the uncongested $100\text{ Mbps}$ Path B. Clicking **Update (Read Live)** verifies the kernel `tc` state directly from the nodes, and **Reset to Profile Defaults** returns the cluster to its initial clean configuration.

### 5.3 Reference Quantitative Results and System Verification

Tables 5 and 6 present quantitative measurements collected on the same 12-VM 6-hop testbed to provide numerical context for the live visual behavior.

**Table 5. Real H.264 video loss sweep (`2.58 Mbps` CBR, $K=256, T=564\text{ B}$, fixed redundancy $y=12.50\%$, $N=36$, 18 s/run; `results/live_video_loss_trend_0_5pct_final/results.md`).**

| Per-Hop Loss (6-Hop E2E) | Single-Path BATS<br>Decode % (Max Freeze / Goodput) | Dual-Path (Both Paths Degrade)<br>Decode % (Max Freeze / Goodput) | Dual-Path (Path A Only Degrades)<br>Decode % (Max Freeze / Goodput) |
| :---: | :---: | :---: | :---: |
| 0% (0.0% E2E) | 100.0% (0.00 s / 2.60 Mbps) | 100.0% (0.00 s / 2.60 Mbps) | 100.0% (0.00 s / 2.60 Mbps) |
| 1% (5.9% E2E) | 100.0% (0.00 s / 2.60 Mbps) | 100.0% (0.00 s / 2.60 Mbps) | 100.0% (0.00 s / 2.60 Mbps) |
| 2% (11.4% E2E) | 100.0% (0.00 s / 2.60 Mbps) | 100.0% (0.00 s / 2.60 Mbps) | 100.0% (0.00 s / 2.60 Mbps) |
| 3% (16.7% E2E) | 41.5% (1.79 s / 1.08 Mbps) | 39.0% (4.03 s / 1.01 Mbps) | 100.0% (0.00 s / 2.60 Mbps) |
| 4% (21.7% E2E) | 0.0% (18.38 s / 0.00 Mbps) | 0.0% (18.38 s / 0.00 Mbps) | 100.0% (0.00 s / 2.60 Mbps) |
| 5% (26.5% E2E) | 0.0% (18.38 s / 0.00 Mbps) | 0.0% (18.38 s / 0.00 Mbps) | 100.0% (0.00 s / 2.60 Mbps) |

**Table 6. High-bitrate mid-transfer Path A fault (`100 Mbps` CBR video, `300 Mbps/path`, 150 generations, $y=20.31\%$, fault injected during $t=5\text{–}11\text{ s}$ with Path B at $0\%$; `results/path1_fault_demo_300m_ch/results.md`).**

| Path A Fault (6-Hop E2E) | Transport Mode | Decoded Generations | Frame Survival | Goodput | Dest RX (Path A / B) | SHA-256 |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: |
| 8%/hop (39.4%) | Single-Path BATS | 91 / 150 | 60.7% | 60.3 Mbps | 123.6 / 0.0 Mbps | Fail |
| 8%/hop (39.4%) | Dual-Path BATS | 150 / 150 | 100.0% | 99.4 Mbps | 61.8 / 63.8 Mbps | Pass |
| 10%/hop (46.9%) | Single-Path BATS | 89 / 150 | 59.3% | 59.0 Mbps | 122.3 / 0.0 Mbps | Fail |
| 10%/hop (46.9%) | Dual-Path BATS | 150 / 150 | 100.0% | 99.5 Mbps | 61.4 / 63.8 Mbps | Pass |

End-to-end verification on the live cluster confirmed the following operational timings: full automated setup and startup (`demo.sh up`) completes in approximately $30\text{ s}$ (fast profile restart in $\approx 10\text{ s}$); multi-node atomic `tc` loss and capacity mutations complete in $46\text{–}52\text{ ms}$; per-flow UDP redundancy updates apply in $< 1\text{ ms}$ at `m3001` ($\approx 290\text{ ms}$ HTTP API round-trip including state persistence) with verified independent batch counts at `m3016`; profile reset (`POST /api/reset`) completes in $\approx 209\text{ ms}$; and `demo.sh stop` cleanly terminates all processes and removes `tc` rules across all 12 VMs.
