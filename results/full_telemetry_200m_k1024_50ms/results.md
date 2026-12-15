# DSCP Dual-Path Full High-Precision Benchmark (200.0 MiB, 50 ms / 20 Hz)

- **File Size**: `200.0 MiB` (`209,715,200 bytes`)
- **Link Shaping**: `Unthrottled (full VM wire speed)`
- **Telemetry Collector**: `node_telemetry` C daemon at `50 ms (20 Hz)` across all 12 VMs
- **BATS Parameters**: `K=1024, T=1370, --no-precode`, fitted 6-hop `Psi` per loss rate

| Case | Scheme | Loss/hop | y% | Time (s) | Goodput (Mbps) | Wire (Mbps) | Delivery | SHA-256 | Src CPU% | RelayA/B CPU% | Dst CPU% (SoftIRQ%) | Dst Peak RX | Dst kpps | Drops (Dst/All12) | Notes |
|---|---|---:|---:|---:|---:|---:|---:|:---:|---:|---:|---:|---:|---:|---:|---|
| `l0pct_raw_tcp` | Raw TCP | 0% | 0.0% | 0.44 | 3804.4 | 3913.1 | 100.00% | **PASS** | 52.5% | 16.2% / 32.0% | 49.3% (12.6%) | 12013.4 Mbps | 11.8 | 0 / 0 | OK |
| `l0pct_raw_udp` | Raw UDP | 0% | 0.0% | 1.19 | 1413.4 | 1481.5 | 100.00% | **PASS** | 72.8% | 19.7% / 20.4% | 47.2% (17.1%) | 2450.3 Mbps | 145.7 | 0 / 0 | OK |
| `l0pct_bats_b130` | BATS (y=1.56%) | 0% | 1.6% | 2.10 | 797.8 | 840.4 | 100.00% | **PASS** | 67.7% | 44.6% / 38.4% | 94.0% (3.9%) | 2289.6 Mbps | 8.2 | 0 / 0 | OK (150/150 gens) |
| `l1pct_raw_tcp` | Raw TCP | 1% | 0.0% | 62.41 | 26.9 | 28.1 | 100.00% | **PASS** | 29.3% | 13.1% / 11.2% | 5.3% (0.7%) | 271.2 Mbps | 2.4 | 0 / 0 | OK |
| `l1pct_raw_udp` | Raw UDP | 1% | 0.0% | 1.92 | 822.2 | 861.9 | 94.30% | **FAIL** | 76.8% | 19.7% / 16.0% | 24.4% (7.3%) | 1377.9 Mbps | 76.0 | 0 / 0 | INCOMPLETE (94.30% delivered, rc=0) |
| `l1pct_bats_b138` | BATS (y=7.81%) | 1% | 7.8% | 3.20 | 524.9 | 597.8 | 100.00% | **PASS** | 91.7% | 52.7% / 46.6% | 74.3% (6.7%) | 2064.8 Mbps | 102.5 | 0 / 0 | OK (150/150 gens) |
| `l2pct_raw_tcp` | Raw TCP | 2% | 0.0% | 277.75 | 6.0 | 6.3 | 100.00% | **PASS** | 24.2% | 12.8% / 11.1% | 4.8% (0.6%) | 54.5 Mbps | 0.7 | 0 / 0 | OK |
| `l2pct_raw_udp` | Raw UDP | 2% | 0.0% | 1.78 | 834.4 | 874.6 | 88.48% | **FAIL** | 71.5% | 20.7% / 19.7% | 23.4% (5.6%) | 1829.0 Mbps | 96.7 | 0 / 0 | INCOMPLETE (88.48% delivered, rc=0) |
| `l2pct_bats_b143` | BATS (y=11.72%) | 2% | 11.7% | 3.54 | 473.4 | 552.8 | 100.00% | **PASS** | 82.6% | 50.6% / 48.2% | 78.0% (7.8%) | 2132.5 Mbps | 99.0 | 0 / 0 | OK (150/150 gens) |
| `l5pct_raw_tcp` | Raw TCP | 5% | 0.0% | >120s (~2483s) | 0.7 | 0.7 | 4.83% | **FAIL** | 27.1% | 12.2% / 10.6% | 3.8% (0.4%) | 9.5 Mbps | 0.2 | 0 / 0 | CAPPED >120s (4.8% in 120s, est ~2483s) |
| `l5pct_raw_udp` | Raw UDP | 5% | 0.0% | 2.28 | 540.1 | 566.1 | 73.46% | **FAIL** | 80.5% | 17.1% / 16.9% | 24.7% (7.0%) | 1113.7 Mbps | 62.5 | 0 / 0 | INCOMPLETE (73.46% delivered, rc=0) |
| `l5pct_bats_b155` | BATS (y=21.09%) | 5% | 21.1% | 2.63 | 637.0 | 781.4 | 100.00% | **PASS** | 86.5% | 59.8% / 56.8% | 74.7% (7.7%) | 2679.6 Mbps | 110.4 | 0 / 0 | OK (150/150 gens) |
