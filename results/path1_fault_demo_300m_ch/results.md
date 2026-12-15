# Live Mid-Transfer Path 1 Loss-Injection Demo (Single-Path vs Dual-Path BATS)

- **Channel**: `300 Mbps/path` | **Raw Video**: `100 Mbps` (`200.0 MiB`, ~17s, 150 gens) | **BATS Redundancy**: `y = 20.31%`
- **Live Fault Window**: Path 1 suffers sudden per-hop loss during `t = 5s .. 11s`; **Path 2 stays 0% loss throughout**.

| Case | Path 1 Fault (6-hop E2E) | Mode | Decoded Gens | Frame Survival | Goodput | Dest Path 1 / 2 RX | SHA-256 | Outcome |
|---|---|---|---:|---:|---:|---:|:---:|---|
| `fault8pct_single` | 8%/hop (39.4%) | Single-Path | **91/150** (lost 59) | **60.7%** | **60.3 Mbps** | 123.6 / 0.0 Mbps | **FAIL** | VIDEO FREEZE (59/150 gens LOST during fault!) |
| `fault8pct_dual` | 8%/hop (39.4%) | Dual-Path | **150/150** (lost 0) | **100.0%** | **99.4 Mbps** | 61.8 / 63.8 Mbps | **PASS** | SEAMLESS (150/150 gens, 0 freezes) |
| `fault10pct_single` | 10%/hop (46.9%) | Single-Path | **89/150** (lost 61) | **59.3%** | **59.0 Mbps** | 122.3 / 0.0 Mbps | **FAIL** | VIDEO FREEZE (61/150 gens LOST during fault!) |
| `fault10pct_dual` | 10%/hop (46.9%) | Dual-Path | **150/150** (lost 0) | **100.0%** | **99.5 Mbps** | 61.4 / 63.8 Mbps | **PASS** | SEAMLESS (150/150 gens, 0 freezes) |
