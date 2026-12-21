# Multi-Path BATS (`multi-path-bats`)

Dual-path **BATS (Batched Sparse) Code** transport, real-time MPEG-TS video streaming, and 12-VM / 6-hop mesh evaluation suite.

Built on top of the unmodified core BATS codec ([`cuhk-inc/bats`](https://github.com/cuhk-inc/bats)) and circular buffer library ([`cuhk-inc/buffer-management-module`](https://github.com/cuhk-inc/buffer-management-module)).

## Topology (`m3001` → `m3016`, Two Disjoint 6-Hop Paths)

- **Path A (DSCP `0x28`, 5 relays / 6 hops)**:
  `m3001 (10.1.1.1)` → `m3002` → `m3003` → `m3004` → `m3008` → `m3012` → `m3016 (enp6s20)`
- **Path B (DSCP `0x30`, 5 relays / 6 hops)**:
  `m3001 (10.1.1.1)` → `m3005` → `m3009` → `m3013` → `m3014` → `m3015` → `m3016 (enp6s21)`

Every intermediate relay performs real hop-by-hop `bats_recode`; `m3001` runs `bats_encode` and `m3016` runs `bats_decode`.

## Key Design Highlights

1. **Batch-Level Dual-Path Striping**: Even `batch_id`s traverse Path A and odd `batch_id`s traverse Path B (interleaved packet-by-packet `j = 0..7` across both paths). Keeping all 8 symbols of a batch on the same path enables full-rank hop-by-hop `bats_recode` at every relay, while `m3016` pools batches from both paths into the same generation decoder (`bats_decode`) for natural single-path fault resilience without modifying the core BATS math.
2. **Multi-NIC Relay Decoupling & DSCP Path Control**: Relay RX binds only the ingress IP while TX stays unbound (or uses `--tx-bind`) with per-path `IP_TOS` (`0x28` / `0x30`), letting Linux route out `enp6s19` cleanly and enabling independent atomic per-path `tc netem` loss injection.
3. **Real-Time MPEG-TS Streaming (`bats_live_mp`)**: Packs CBR MPEG-TS into fixed `K × T` generations aligned to 188-byte TS packets, paces transmission smoothly, validates decoded generations with CRC32, and emits 1316-byte UDP TS chunks via a dedicated pacer thread to both local VLC and HTTP multi-client broadcasters.
4. **High-Precision 12-VM Telemetry (`node_telemetry`)**: Samples CPU, memory, per-NIC throughput/PPS/drops, and kernel UDP counters at 50 ms (20 Hz) across all 12 VMs.

## Repository Layout

```text
multi-path-bats/
├── Makefile             # Builds all 5 C binaries into build/
├── src/
│   ├── Makefile
│   ├── bats_multipath.c # Modular dual-path BATS bulk/file transport (bats_mp_*.c)
│   ├── bats_mp_*.{c,h}  # net, precode, source, relay, relay_io, dest modules
│   ├── bats_live_mp.c   # Dual-path real-time MPEG-TS video transport over BATS
│   ├── raw_dscp_xfer.c  # Raw DSCP TCP/UDP dual-path baseline for bulk benchmarks
│   ├── raw_ts_hop.c     # 6-hop Raw UDP MPEG-TS baseline for 3-way video comparison
│   ├── node_telemetry.c # 20 Hz per-VM resource & NIC telemetry collector
│   └── psi_*.{h,txt}    # Fitted 6-hop degree distributions (K=512, K=1024)
├── scripts/
│   ├── live_3way_demo.py            # 3-way synchronized live video demo (Raw | Single | Dual)
│   ├── live_video_demo.py           # Single-stream interactive single/dual live video demo
│   ├── run_bats_mesh_1_16.py        # Dual-path mesh smoke/throughput runner
│   ├── run_dscp_bats_compare.py     # Raw DSCP TCP/UDP vs BATS comparison
│   ├── run_dscp_bats_loss_sweep.py  # Multi-loss sweep wrapper
│   ├── run_full_benchmark.py        # Full 12-VM 50 ms telemetry benchmark suite
│   ├── run_single_vs_dual_bats.py   # Single-path vs Dual-path BATS comparison
│   ├── run_path1_fault_demo.py      # Asymmetric Path 1 fault benchmark
│   ├── run_cbr_video_demo.py        # 100 Mbps CBR video transport benchmark
│   ├── run_live_video_loss_trend.py # 0%–5% real H.264 video loss-trend benchmark
│   └── plot_*.py                    # SVG chart & HTML/Markdown report generators
├── infra/                           # 16-VM mesh networking, Ansible & Zabbix/Grafana setup
│   ├── README.md                    # Step-by-step mesh IP, DSCP routing & monitoring guide
│   ├── ansible/                     # 4x4 DSCP XY/YX policy routing & zabbix-agent2 playbooks
│   ├── scripts/                     # Zabbix+Grafana provisioner & DSCP/iperf verifiers
│   └── monitoring-stack/            # Docker Compose stack (PostgreSQL + Zabbix 7.0 + Grafana 11)
└── results/                         # Curated reports, CSV summaries & SVG charts
```

## Infrastructure Setup (4×4 Mesh Routing, Ansible & Zabbix/Grafana)

All 16-VM network/routing automation (loopback IPs, XY/YX DSCP policy routing tables `101`/`102`, `nftables` symmetric return paths, `systemd` persistence) and Zabbix 7.0 + Grafana 11 monitoring provisioning live under [`infra/`](infra/README.md). See **[`infra/README.md`](infra/README.md)** for the full topology, IP plan, and one-click deployment commands.

## Build

Clone sibling dependencies alongside this repository (or override `BATS_DIR` / `CB_DIR`):

```bash
# Expected sibling layout:
#   ../bats
#   ../buffer-management-module
#   ./multi-path-bats

make
```

This builds all 5 binaries into `build/`:
- `build/bats_multipath`
- `build/bats_live_mp`
- `build/raw_dscp_xfer`
- `build/raw_ts_hop`
- `build/node_telemetry`

## Quick Start: 3-Way Synchronized Live Video Demo

Streams the same looped 640×360@25fps 1.67 Mbps H.264 MPEG-TS video simultaneously across **(1) 6-hop Raw UDP**, **(2) Single-Path BATS**, and **(3) Dual-Path BATS**, with **profile-based initialization** and **zero-restart runtime control** over total channel error rate per path, sender redundancy per flow, and channel capacity per path.

### One-Click Automated Setup & Start (Recommended on `be0`)

```bash
# Full setup (4x4 DSCP mesh + compile + 12-VM Ansible deploy) AND auto-start demo
./scripts/demo.sh up --profile configs/demo_default.yaml

# Or run from a dev laptop (automatically rsyncs to be0 and executes there)
./scripts/demo.sh --remote be0 up --profile configs/demo_default.yaml

# Fast restart with another profile (skips rebuild/redeploy)
./scripts/demo.sh start --profile configs/demo_path_fault.yaml
./scripts/demo.sh start --profile configs/demo_low_capacity.yaml

# CLI runtime parameter adjustment (zero restart)
./scripts/demo.sh set --error-a 26.5 --error-b 0 --redundancy-single 25 --redundancy-dual 15.6 --cap-a 20 --cap-b 100

# Live terminal stats & cleanup
./scripts/demo.sh status
./scripts/demo.sh stop
```

- **Interactive Dashboard & Runtime Control UI** (sliders, up/down buttons, numeric readouts): `http://10.173.248.48:8088/`
- **Remote VLC Network Streams (Looping)**:
  - `http://10.173.248.48:8088/raw.ts`
  - `http://10.173.248.48:8088/single.ts`
  - `http://10.173.248.48:8088/dual.ts`

### Demo Config Profiles (`configs/`)

- [`configs/demo_default.yaml`](configs/demo_default.yaml): Clean 0%/0% error, 15.63% redundancy (`N=37`), 100 Mbps/path, loop enabled.
- [`configs/demo_path_fault.yaml`](configs/demo_path_fault.yaml): Asymmetric Path A fault (26.5% total error ≈ 5%/hop vs 0% on Path B).
- [`configs/demo_low_capacity.yaml`](configs/demo_low_capacity.yaml): Constrained 5 Mbps/path capacity with 10% total error and 25% redundancy.

- **Full Demo Report**: See [`docs/DEMO_REPORT.md`](docs/DEMO_REPORT.md) for the complete testbed setup, presentation scenarios, architecture walkthrough, parameter adjustment guide, and live verification summary.

## Curated Benchmark Results

- [Live Video Loss Trend (0% → 5%/hop, Single vs Dual Case 1 & Case 2)](results/live_video_loss_trend_0_5pct_final/results.md)
- [Full Telemetry 200 MB Benchmark (Raw DSCP TCP vs UDP vs Dual-Path BATS, K=1024)](results/full_telemetry_200m_k1024_50ms/results.md)
- [Single-Path vs Dual-Path BATS (200 MB, 50 ms Telemetry)](results/single_vs_dual_bats_200m_50ms/results.md)
- [Asymmetric Path 1 Fault Demo (300 Mbps Channel)](results/path1_fault_demo_300m_ch/results.md)
- [CBR 100 Mbps Video Transport Demo](results/cbr_100m_video_demo_300m_ch/results.md)
