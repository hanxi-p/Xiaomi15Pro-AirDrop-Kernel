# Phase 3 Design: NDI Remote Firmware Peer & Hardware Block-Ack / A-MPDU Data Path

Target platform: **Xiaomi 15 Pro (`haotian`)**, SM8750 (`sun`), Qualcomm FastConnect 7900 (`peach_v2`, `qca_cld3_peach_v2.ko`), GKI `6.6.118-android15-8-gf72a02f47f4b-abogki551678766-4k`.

All source symbols, line numbers, and signatures below are verified directly against the extracted `haotian` / `qcacld-3.0` source tree in [`phase3_ndi_refs.txt`](../README.md) (captured from CI run `#52441460692`).

---

## 1. Architecture & Bottleneck Analysis

### Why Phase 1 / Phase 2 Plateau at ~8–15 MB/s
In Phase 1 and Phase 1.5/2, `awdlmon0` runs `owly` over a monitor-mode TX bridge:
- Even after Phase 2 advertises **2SS HT (`0x19ef / 0xffff`)** and **80 MHz VHT (`TLV 17`, IE `0xbf`, 2SS MCS 0–9)** and demand-hops from Ch 6 to Ch 44/149 (80 MHz), every frame sent from userspace still crosses `WMI_MGMT_TX` as a **single MPDU**.
- `WMI_MGMT_TX` bypasses the FastConnect 7900 hardware data-path scheduler (TCL/TQM/REO), so there is:
  - **No hardware ADDBA / Block-Ack session**,
  - **No A-MPDU aggregation** (single frame per airtime contention),
  - **Per-packet WMI command serialization and completion latency** (`tx_acc == tx_sub == tx_cmp`).

### What Phase 3 Unlocks (Target: 40–70+ MB/s)
Registering active AWDL peers as **NAN Data Interface (NDI)** firmware peers (`WMI_PEER_TYPE_NAN_DATA = 4`) on an internal `awdlndi0` vdev and submitting unicast QoS Data frames through `dp_tx_send()` moves bulk AirDrop traffic onto the hardware TCL/REO data plane:
- Hardware rate control tuned for HT/VHT 80 MHz 2SS (MCS 0–9, `0xfffa` map),
- Hardware ADDBA negotiation, Block-Ack windowing, and A-MPDU aggregation,
- Zero per-packet WMI command overhead on the TX hot path, while keeping discovery/sync Action frames (PSF/MIF) and broadcast/multicast frames on the existing proven `WMI_MGMT_TX` bridge.

```mermaid
flowchart LR
    OWLY["owly (userspace)"] -->|"PSF / MIF / multicast / fallback"| MON["awdlmon0 (WMI_MGMT_TX)"]
    OWLY -->|"unicast QoS Data (active peer)"| NDI["awdlndi0 (dp_tx_send, RAW 802.11)"]
    OWLY -->|"sysfs awdl_peer_add/del"| PEER["wma_create_peer + wma_send_peer_assoc"]
    PEER -->|"WMI_PEER_TYPE_NAN_DATA = 4"| FW["FastConnect 7900 FW (TCL/REO BA/A-MPDU)"]
    NDI --> FW
    MON --> FW
```

---

## 2. Exact Upstream Call Chain (`qcacld-3.0`)

Verified from `builds/haotian-phase2/phase3_ndi_refs.txt`:

### 2.1 Peer Creation (`wma_dev_if.c:2373`)
```c
QDF_STATUS wma_create_peer(tp_wma_handle wma,
                           uint8_t peer_addr[QDF_MAC_ADDR_SIZE],
                           tpAddStaParams sta_param,
                           uint32_t peer_type, uint8_t vdev_id,
                           uint8_t peer_mld_addr[QDF_MAC_ADDR_SIZE],
                           bool is_assoc_peer);
```
Internal sequence executed by `wma_create_peer()`:
1. `cds_get_context(QDF_MODULE_ID_SOC)` obtains `dp_soc`.
2. `wma_add_peer(wma, peer_addr, sta_param, WMI_PEER_TYPE_NAN_DATA, vdev_id, NULL, false)` sends `WMI_PEER_CREATE_CMDID` to firmware with **`WMI_PEER_TYPE_NAN_DATA = 4`** (`fw-api/fw/wmi_unified.h:20908`, matching `wma_nan_datapath.c:73`).
3. `wlan_objmgr_get_peer_by_mac(wma->psoc, peer_addr, WLAN_LEGACY_WMA_ID)` fetches the created `obj_peer`.
4. `wma_increment_peer_count(wma, vdev_id)`.
5. `wma_peer_setup_fill_info(wma->psoc, obj_peer, &peer_info)`.
6. `wma_peer_tbl_trans_add_entry(obj_peer, true, &peer_info)`.
7. `wma_cdp_peer_setup(dp_soc, vdev_id, obj_peer, &peer_info)` binds the peer into the CDP/DP3.0 hardware tables.
8. `wlan_objmgr_peer_release_ref(obj_peer, WLAN_LEGACY_WMA_ID)`.

### 2.2 Firmware Capability Association (`wma_dev_if.c:4882, 5286, 5426`)
```c
ret = wma_send_peer_assoc(wma, add_sta->nwType, add_sta);
```
Populate `tpAddStaParams add_sta` before invoking `wma_send_peer_assoc()`:
- `staMac`: peer AWDL MAC address (`peer_addr`), `smesessionId`: `ndi_vdev_id`.
- `nwType`: `eSIR_11A_NW_TYPE` for 5 GHz (Ch 44/149) or `eSIR_11G_NW_TYPE` for 2.4 GHz (Ch 6).
- **HT / VHT Capabilities**:
  - `htCapable = 1`, `vhtCapable = 1` (when `bw >= 80` and `freq >= 5000`).
  - `ch_width`: `CH_WIDTH_80MHZ` (5 GHz) / `CH_WIDTH_20MHZ` (2.4 GHz).
  - `supportedRates.vhtRxMCSMap = 0xfffa`, `vhtTxMCSMap = 0xfffa` (2SS MCS 0–9).
  - `nss = 2`, `ampdu_params` matching our advertised `0x1b` (64 KB max A-MPDU length exponent, 16 us MPDU spacing).
- **QoS / WMM**: `wmmEnabled = 1`, `uAPSD = 0` (avoid unnecessary power-save buffering), `encryptType = eSIR_ED_NONE` (AWDL transport is unencrypted at L2; AirDrop uses TLS 1.2/1.3 at L7).
- On failure, immediately roll back via `wma_remove_peer(wma, add_sta->staMac, ndi_vdev_id, false)` (matching upstream `wma_dev_if.c:5294`).

### 2.3 HDD & DP Peer Registration (`wlan_hdd_nan_datapath.c:1179`)
```c
int hdd_ndp_new_peer_handler(uint8_t vdev_id, uint16_t sta_id,
                             struct qdf_mac_addr *peer_mac_addr,
                             bool first_peer);
```
Executes:
1. `hdd_save_peer(sta_ctx, peer_mac_addr)` — reserves entry in the NDI peer table.
2. `hdd_roam_register_sta(link_info, &roam_info->bssid, false)` — registers the peer STA without 802.1X auth.
3. For `first_peer == true`:
   - Disables LRO/GRO when NAN concurrency is not supported (`hdd_disable_rx_ol_in_concurrency(true)`).
   - Starts DP bus-bandwidth voting (`ucfg_dp_bus_bw_compute_prev_txrx_stats`, `ucfg_dp_bus_bw_compute_timer_start`).
   - Transitions `sta_ctx->conn_info.conn_state = eConnectionState_NdiConnected`.
   - Connects WMM queues via `hdd_wmm_connect(adapter, roam_info, eCSR_BSS_TYPE_NDI)`.
   - Calls `wlan_hdd_netif_queue_control(adapter, WLAN_START_ALL_NETIF_QUEUE_N_CARRIER, WLAN_CONTROL_PATH)`.
   - Calls `hdd_indicate_active_ndp_cnt(hdd_ctx->psoc, vdev_id, 1)` (if `!NDI_CONCURRENCY_SUPPORTED`) and `hdd_send_obss_scan_req(hdd_ctx, true)`.

Symmetric teardown uses `hdd_ndp_peer_departed_handler(vdev_id, sta_id, peer_mac_addr, last_peer)` (`wlan_hdd_nan_datapath.c:1292`):
- `hdd_delete_peer()`, `ucfg_nan_clear_peer_mc_list()`, `ucfg_nan_remove_ndp_peer_mac_addr()`.
- When `last_peer == true`: `hdd_cleanup_ndi(link_info)`, `qdf_event_set(&adapter->peer_cleanup_done)`, `hdd_indicate_active_ndp_cnt(..., 0)`, `hdd_send_obss_scan_req(hdd_ctx, false)`.
- Followed by `wma_remove_peer(wma, peer_mac, ndi_vdev_id, false)`.

### 2.4 Encap / Decap & Hardware DP TX Fast Path
Verify RAW packet framing on `awdlndi0` so the hardware preserves the Apple `0x0017f2` LLC/SNAP and AWDL data header without Ethernet conversion:
- `WMI_VDEV_PARAM_TX_ENCAP_TYPE` (`0x30`, `fw-api/fw/wmi_unified.h:18375`) = `htt_cmn_pkt_type_raw`
- `WMI_VDEV_PARAM_RX_DECAP_TYPE` (`0x5b`, `fw-api/fw/wmi_unified.h:18560`) = `htt_cmn_pkt_type_raw`

Unicast QoS Data submission (matching `dp_rx.c:1296, 1346`):
```c
if (qdf_unlikely(qdf_nbuf_is_frag(nbuf))) {
    if (qdf_nbuf_linearize(nbuf) == -ENOMEM)
        goto fallback_mgmt_tx;
    nbuf = qdf_nbuf_unshare(nbuf);
    if (!nbuf)
        goto fallback_mgmt_tx;
}
if (!soc->is_tx_pause &&
    !dp_tx_send((struct cdp_soc_t *)soc, ndi_vdev_id, nbuf)) {
    /* Hardware TCL/REO owns nbuf now */
    peer->tx_dp_pkts++;
    return 0;
}
fallback_mgmt_tx:
/* Fall back transparently to existing WMI_MGMT_TX path */
```
Keep **all non-unicast and non-data frames** (PSF, MIF, broadcast/multicast, and unknown-DA unicast) on the existing `WMI_MGMT_TX` bridge.

---

## 3. Userspace / Kernel Sysfs ABI

Exposed under `/sys/module/qca_cld3_peach_v2/parameters/`:

| Parameter | Mode | Format | Description |
| :--- | :---: | :--- | :--- |
| `awdl_peer_add` | `0200` (W) | `"AA:BB:CC:DD:EE:FF [bw=80] [nss=2]"` | Creates NDI peer (`wma_create_peer` + `wma_send_peer_assoc` + `hdd_ndp_new_peer_handler`). Defaults: `bw=80` on 5 GHz / `20` on 2.4 GHz, `nss=2`. |
| `awdl_peer_del` | `0200` (W) | `"AA:BB:CC:DD:EE:FF"` or `"all"` | Removes one or all registered NDI peers cleanly (`hdd_ndp_peer_departed_handler` + `wma_remove_peer`). |
| `awdl_peers` | `0444` (R) | One line per peer: `<mac> sta=<id> bw=<MHz> nss=<n> tx_dp=<pkts> ba=<0|1>` | Read-only snapshot of active NDI peers and DP TX counters. |
| `awdl_dp_tx` | `0644` (RW) | `0` or `1` (default `0` during initial rollout) | Enables routing unicast QoS Data frames to `dp_tx_send()` when the destination MAC is registered in `awdl_peers`; falls back to `WMI_MGMT_TX` if peer is absent, `is_tx_pause` is set, or `dp_tx_send()` returns non-zero. |

---

## 4. Concurrency, Safety, SSR & Teardown

### 4.1 Locking Discipline
- **`awdl_peer_lock` (`struct mutex`)**: Serializes all control-path mutations (`awdl_peer_add`, `awdl_peer_del`, `awdl_bridge_disable`, SSR cleanup). Never acquired in atomic TX/RX context.
- **RCU Peer Lookup Table**: Small fixed-size array (`AWDL_MAX_PEERS = 8`) with RCU-protected pointer/generation slot read under `rcu_read_lock()` in the TX path. Teardown clears the RCU pointer and calls `synchronize_rcu()` before releasing `sta_id` / calling `wma_remove_peer()`.
- No double-free on `nbuf`: ownership transfers to `dp_tx_send()` only when it returns `0`; non-zero return keeps ownership for `WMI_MGMT_TX` fallback or explicit `qdf_nbuf_free()`.

### 4.2 Automatic Teardown & SSR Recovery
Full `awdl_peer_del_all()` MUST run automatically in all three paths:
1. `awdl_bridge_disable()` (when `awdl_enable` transitions `1 -> 0` or `owly` shuts down).
2. `hdd_close()` on `awdlndi0` or `awdlmon0`.
3. Subsystem Restart (SSR) / FW recovery teardown callback before `psoc`/`dp_soc` contexts are freed.

### 4.3 VDEV Coexistence Check
- Verify simultaneous active vdev budget on FastConnect 7900 (`peach_v2`): `wlan0` (STA) + `awdlmon0` (`mon_vdev=1`) + `awdlndi0` (`ndi_vdev=1`).
- Ensure `awdl_peer_add` refuses creation with `-ENODEV` if `ndi_vdev` is unavailable or `wlan0` is disconnected on an incompatible DFS channel.
- Check `WMI_VDEV_PARAM_TX_ENCAP_TYPE` / `RX_DECAP_TYPE` change does **not** alter `wlan0` (STA vdev).

### 4.4 RAM-Only Staged Validation Checklist
NEVER flash `/vendor`, `/vendor_dlkm`, or `/boot`. Validate exclusively via RAM `insmod` with stock `.ko` rollback:
1. **Step 3a (Peer lifecycle only, `awdl_dp_tx=0`)**:
   - `echo "42:f8:65:11:67:bc bw=80 nss=2" > awdl_peer_add` -> verify `awdl_peers` lists the peer and `dmesg` shows clean `wma_create_peer` + `wma_send_peer_assoc` with zero FW assert.
   - `echo "all" > awdl_peer_del` -> verify `awdl_peers` is empty and `wlan0` stays connected.
   - Repeat 20x add/del cycle and confirm zero peer-count or memory leak.
2. **Step 3b (Single-peer `dp_tx_send`, `awdl_dp_tx=1`)**:
   - Confirm unicast QoS Data increments `tx_dp` in `awdl_peers` while PSF/MIF stay on `tx_acc`/`tx_cmp`.
   - Verify automatic fallback to `WMI_MGMT_TX` when sending to an unregistered MAC or disabling `awdl_dp_tx=0`.
   - Confirm `dmesg` / firmware logs show ADDBA Request/Response negotiation (`ba=1`).
3. **Step 3c (Real iPhone AirDrop benchmark)**:
   - Transfer a 500 MB video file between `haotian` and iPhone over Ch 44/149 80 MHz VHT 2SS.
   - Compare throughput vs Phase 2 (`WMI_MGMT_TX`) baseline and confirm `tx_drop=0`, zero kernel warnings/oops, and clean `rmmod` / stock `.ko` restore.

---

## 5. Implementation Status & Live Hardware Verification (2026-12-29)

Implemented in [`scripts/build/apply_phase3_ndi.py`](../scripts/build/apply_phase3_ndi.py) using the exact CLO APIs verified via [`scripts/build/inspect_phase3_src.sh`](../scripts/build/inspect_phase3_src.sh) (run `#52445415135`):
- **Upstream APIs used (100% matched to `WLAN.LA.1.0.r1-07500-pakala.0` / `f0811a28`)**:
  - `wma_create_peer(wma, mac, NULL, WMI_PEER_TYPE_NAN_DATA, id, NULL, false)` + `cdp_peer_state_update(soc, mac, OL_TXRX_PEER_STATE_CONN)` (exact `wma_nan_datapath.c:72,94` pattern).
  - `wma_remove_peer(wma, mac, id, false)` with `peer_count > 0` and `cdp_find_peer_exist_on_vdev()` guards.
  - `wma_vdev_set_param(..., wmi_vdev_param_tx_encap_type, encap)` + `cdp_txrx_set_vdev_param(soc, id, CDP_TX_ENCAP_TYPE, val)` + `CDP_ENABLE_CIPHER` (triggers `dp_tx_update_bank_profile()` on Wi-Fi 7 BE `peach_v2`, `dp_be.c:3361`). `rx_decap_type` is intentionally left untouched so AWDL RX stays on `awdlmon0`.
  - Unicast QoS Data fast path via `cdp_tx_send_exc(dp_soc, id, dp_nbuf, &tx_exc)` (`cdp_txrx_cmn.h:2906`, `#include <cdp_txrx_ctrl.h>`), with transparent fallback to `WMI_MGMT_TX` on any non-NULL return.
  - Strict deadlock-free lock order: `awdl_bridge_lifecycle -> awdl_peer_mutex -> awdl_bridge_lock`.
  - Safe defaults: `awdl_dp_tx=0`, `awdl_ndi_raw_encap=0`, full automatic cleanup inside `wma_awdl_bridge_stop()`.

- **Build & ABI Verification (CI run `#52446753915`, commit `0c8faa7`)**:
  - `qca_cld3_peach_v2-awdl.ko`: `19,737,208` B, SHA256 `23f2bdabb7a4675b997c97c9eb8484fbffa38dbb68a550be6e65231d15ec6da3`.
  - `awdl_abi_report.json`: **13/13 checks `PASS`**, exact `haotian` vermagic (`6.6.118-android15-8-gf72a02f47f4b-abogki551678766-4k`), 0 CRC mismatches, 0 CFI violations, 0 unknown symbols.

- **Live RAM-Only Verification on Xiaomi 15 Pro (`dfc063ef`)**:
  - **Stage 3.0 (default OFF)**: **PASS** — `dp_tx=N`, `raw_encap=0`, `peers=[]`, `wlan0=YES`, `tx_acc=tx_sub=tx_cmp=150`, `tx_drop=0`, `rx_flt=1/1(1)`, zero kernel warnings/oops.
  - **Stage 3a (NDI peer lifecycle)**: **PASS** — `awdl_peer_add` / duplicate idempotency / `awdl_peer_del` / 5× add-del cycle / automatic removal on `airdropctl stop` (`AWDLPEER: removed 42:f8:65:11:67:bc from ndi_vdev=2` before `AWDL: disabled`), zero FW asserts or `QDF_BUG`.
  - **Stage 3b (`awdl_ndi_raw_encap=1` + `awdl_dp_tx=1`)**:
    - `AWDLENCAP: vdev=2 tx_encap=RAW (0)` and restore `AWDLENCAP: vdev=2 tx_encap=ETHERNET (2)` both succeeded cleanly with zero FW assert or crash.
    - During the idle desk probe (`42:f8:65:11:67:bc`, `4e:0b:59:a5:26:c8` both advertising `5g=None` without an active AirDrop transfer session), `owly` did not drain unicast QoS Data frames (`ucast` remained `0->0` / `2->2` during `ping6` & `browse`), so `cdp_tx_send_exc()` live air transmission (`dp_ok > 0`) awaits an active iPhone AirDrop transfer test (`Step 3c`).
  - **Final safe state**: `awdl_dp_tx=0`, `awdl_ndi_raw_encap=0`, `restore-stock -> load -> start ask` round-trip **PASS** (`tx_drop=0`, zero kernel warnings/oops).

