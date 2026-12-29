# Xiaomi 15 Pro (`haotian`) AirDrop Kernel CI

Out-of-tree DDK build pipeline for `qca_cld3_peach_v2-awdl.ko` targeting:

- **Device**: Xiaomi 15 Pro (`haotian`, SM8750 / FastConnect 7900 `peach_v2`)
- **Kernel**: `6.6.118-android15-8-gf72a02f47f4b-abogki551678766-4k`
- **Stock Driver Version**: `5.2.1.119O` (verified 584/584 identical symbol versions and CRCs with `stock-artifacts/dada/stock_ko_abi.json`)

## Roadmap

- **Phase 1 (Current)**:
  - Runtime-tunable monitor bandwidth (`awdl_bw`: `20` / `40` / `80` MHz) with automatic `20 MHz` fallback on firmware rejection.
  - `11ac` VHT mode selection on 5 GHz (`freq >= 5000`) and automatic `bw_mask` (`BIT(3)` 40 MHz / `BIT(4)` 80 MHz) when `awdl_tx_bw_auto=1`.
  - Dedicated multicast/broadcast OFDM rate (`awdl_mcast_rate_mbps`, default `6` Mbps) decoupled from unicast HT/VHT MCS settings for rock-solid mDNS/ND discovery.
  - Fast-path TCP ACK bypass (`awdl_amsdu_min_bytes`, default `256` B) so small unicast frames skip `awdl_collect_timer` delay.
  - Raised `AWDL_AGG_HARD_MAX` from `5` to `8`.
  - Extended channel shortcuts (`36/40/48/153/157/161` in addition to `6/44/149`).
  - Added `ucast`, `mcast`, `fast_ack`, and `bw` telemetry in `awdl_status` / `awdl_tx_stats`.
- **Phase 2**: `owly` VHT 80 MHz capability advertisement and dynamic Ch 6 discovery -> 5 GHz data-channel hopping.
- **Phase 3**: Remote NDI firmware peer registration (`wma_create_peer` / `cdp_peer_register`) + hardware Block-Ack / A-MPDU data path (`dp_tx` / `dp_rx`).

## Credits

This project builds on the open-source concurrent AWDL kernel patches and DDK build scripts from:

- [`Th0rgal/qualcomm-airdrop`](https://github.com/Th0rgal/qualcomm-airdrop)
- [`DarkXonline/qualcomm-airdrop`](https://github.com/DarkXonline/qualcomm-airdrop)

## Safety

All custom `.ko` builds are intended strictly for RAM-only `insmod` testing with rollback to the stock driver. Do not flash to `/vendor` or `/boot`.
