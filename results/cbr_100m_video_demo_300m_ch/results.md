# 100 Mbps CBR Video-Rate Demo in 300 Mbps/Path Channel (y=20.31%, 50 ms Telemetry)

- **Channel Capacity**: `300 Mbps/path` via `tc HTB` on every hop
- **Target Raw Video Rate**: `100 Mbps` (`200.0 MiB` -> ~16.8 s steady stream)
- **BATS Coding**: `K=1024, T=1370, N=154 (y=20.31%)`, source UDP pace = `124 Mbps`

| Case | Loss/hop | Mode | Time (s) | Decoded Goodput | Src TX Avg | Path A Relays Avg TX | Path B Relays Avg TX | Dest Path A RX | Dest Path B RX | Dest Total RX | Path A / B Util (of 300M) | Src/rA/rB/Dst CPU% | SHA-256 | Drops |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---:|---:|
| `cbr100m_l0pct_single` | 0% | Single | 16.88 | **99.39 Mbps** | 127.5 Mbps | 127.5 Mbps | 0.0 Mbps | 127.5 Mbps | 0.0 Mbps | 127.5 Mbps | 42.5% / 0.0% | 28% / 27% / 10% / 18% | **PASS** | 0 |
| `cbr100m_l0pct_dual` | 0% | Dual | 16.89 | **99.31 Mbps** | 127.4 Mbps | 63.7 Mbps | 63.7 Mbps | 63.7 Mbps | 63.7 Mbps | 127.4 Mbps | 21.2% / 21.2% | 26% / 19% / 15% / 19% | **PASS** | 0 |
| `cbr100m_l2pct_single` | 2% | Single | 17.22 | **97.42 Mbps** | 122.5 Mbps | 122.5 Mbps | 0.0 Mbps | 122.5 Mbps | 0.0 Mbps | 122.5 Mbps | 40.8% / 0.0% | 27% / 28% / 10% / 22% | **PASS** | 0 |
| `cbr100m_l2pct_dual` | 2% | Dual | 17.27 | **97.16 Mbps** | 122.2 Mbps | 61.1 Mbps | 61.1 Mbps | 61.1 Mbps | 61.0 Mbps | 122.2 Mbps | 20.4% / 20.3% | 27% / 18% / 15% / 19% | **PASS** | 0 |
