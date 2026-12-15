# Live Video over BATS: Single-Path vs Dual-Path (0% -> 5% Per-Hop Loss Trend)

- **Topology**: 12-VM 6-Hop Disjoint Dual-Path Mesh (`m3001 -> m3016` on Proxmox)
- **Video Stream**: Real H.264 MPEG-TS (`2.58 Mbps` CBR, 854x480@30fps, 1s IDR keyframes, `18s`/run)
- **BATS Parameters**: `K=256`, `T=564 B` (3 TS pkts/symbol), `N=36` batches (`y=12.50%` redundancy, hop-by-hop `bats_recode`, identical for Single-Path & Dual-Path)
- **Grafana Window**: http://10.173.248.48:3000/d/bats-mesh-16vm/bats-mesh-16-vm-monitor-m3001-m3016?orgId=1&from=1797222447971&to=1797222953046

## Comparison Table (0% to 5% Per-Hop Loss)

| Loss/Hop (6-Hop E2E) | Single-Path Decode % (Freeze / Goodput) | Dual-Path Case 1: All Paths Vary (Freeze / Goodput) | Dual-Path Case 2: Path 1 Only Varies (Freeze / Goodput) |
| :--- | :--- | :--- | :--- |
| **0%** (0.0% E2E) | **100.0%** (0.00s / 2.60 Mbps) | **100.0%** (0.00s / 2.60 Mbps) | **100.0%** (0.00s / 2.60 Mbps) |
| **1%** (5.9% E2E) | **100.0%** (0.00s / 2.60 Mbps) | **100.0%** (0.00s / 2.60 Mbps) | **100.0%** (0.00s / 2.60 Mbps) |
| **2%** (11.4% E2E) | **100.0%** (0.00s / 2.60 Mbps) | **100.0%** (0.00s / 2.60 Mbps) | **100.0%** (0.00s / 2.60 Mbps) |
| **3%** (16.7% E2E) | **41.5%** (1.79s / 1.08 Mbps) | **39.0%** (4.03s / 1.01 Mbps) | **100.0%** (0.00s / 2.60 Mbps) |
| **4%** (21.7% E2E) | **0.0%** (18.38s / 0.00 Mbps) | **0.0%** (18.38s / 0.00 Mbps) | **100.0%** (0.00s / 2.60 Mbps) |
| **5%** (26.5% E2E) | **0.0%** (18.38s / 0.00 Mbps) | **0.0%** (18.38s / 0.00 Mbps) | **100.0%** (0.00s / 2.60 Mbps) |

## Key Takeaways
1. **Case 2 (Single-Path Fault / Asymmetric Loss, Path 1 = 0%→5%, Path 2 = 0%)**: At `5%/hop` (`26.5%` 6-hop E2E loss), Single-Path drops to **0.0%** decode rate (max continuous freeze **18.38s**, goodput **0.00 Mbps**), whereas Dual-Path pools full-rank batches from healthy Path 2 with degraded Path 1 batches and achieves **100.0%** decode rate (**0.00s** freeze, **2.60 Mbps**) using the **exact same total bitrate and redundancy**.
2. **Case 1 (All Paths Vary Together, Path 1 = Path 2 = 0%→5%)**: With identical fixed redundancy (`y=12.50%`) and uniform loss across both paths, Dual-Path tracks a similar decode trend to Single-Path (**0.0%** vs **0.0%** at 5%/hop) while cutting per-path relay traffic and per-NIC load in half (`~1.59 + 1.60 Mbps` vs `3.18 Mbps` on a single path).
3. **Saved Playable Video Clips (`videos/`)**: Decoded `.ts` recordings at 0%, 3%, and 5% are stored in `/home/su_caiyi/projects/multi-flow-rate-control/build/dscp_bats_compare/live_video_loss_trend_0_5pct_final/videos` for direct visual side-by-side playback in VLC.
