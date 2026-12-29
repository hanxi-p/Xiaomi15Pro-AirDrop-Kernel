#!/usr/bin/env bash
# Lightweight read-only upstream source audit for Phase 3 NDI Block-Ack / A-MPDU.
# Clones ONLY the 3 CLO WLAN repos (no kernel tree, no clang).
set -euo pipefail

WORK_DIR="${WORK_DIR:-$HOME/phase3-audit}"
OUT_DIR="${OUT_DIR:-$PWD/out-phase3-audit}"
mkdir -p "$WORK_DIR" "$OUT_DIR"

clone_tag() {
  local url="$1" tag="$2" dst="$3"
  if [[ ! -d "$dst/.git" ]]; then
    echo "Cloning $url @ $tag -> $dst"
    git clone --depth 1 --branch "$tag" "$url" "$dst"
  fi
}

clone_tag "https://git.codelinaro.org/clo/la/platform/vendor/qcom-opensource/wlan/qcacld-3.0.git" "WLAN.LA.1.0.r1-07500-pakala.0" "$WORK_DIR/qcacld-3.0"
clone_tag "https://git.codelinaro.org/clo/la/platform/vendor/qcom-opensource/wlan/fw-api.git" "WLAN.LA.1.0.r1-07500-pakala.0" "$WORK_DIR/fw-api"

if [[ ! -d "$WORK_DIR/qca-wifi-host-cmn/.git" ]]; then
  git clone --branch WLAN.LA.1.0.r1-07800-pakala.0 --shallow-since=2025-03-15 \
    "https://git.codelinaro.org/clo/la/platform/vendor/qcom-opensource/wlan/qca-wifi-host-cmn.git" \
    "$WORK_DIR/qca-wifi-host-cmn"
  git -C "$WORK_DIR/qca-wifi-host-cmn" checkout f0811a2862df2ccc098f8b6124d27a7bc502fb7b
fi

OUT="$OUT_DIR/upstream_phase3_audit.txt"
{
  echo "================================================================="
  echo "1. FULL wma_nan_datapath.c"
  echo "================================================================="
  cat -n "$WORK_DIR/qcacld-3.0/core/wma/src/wma_nan_datapath.c" || true

  echo ""
  echo "================================================================="
  echo "2. wlan_hdd_nan_datapath.c: NDI init / start / netdev_ops / peer"
  echo "================================================================="
  grep -n -E "^(int|void|static|QDF_STATUS|struct)" "$WORK_DIR/qcacld-3.0/core/hdd/src/wlan_hdd_nan_datapath.c" | head -n 120 || true
  echo "--- hdd_init_nan_data_mode ---"
  grep -n -A 60 "hdd_init_nan_data_mode(" "$WORK_DIR/qcacld-3.0/core/hdd/src/wlan_hdd_nan_datapath.c" || true
  echo "--- hdd_ndi_start_bss ---"
  grep -n -A 90 "int hdd_ndi_start_bss(" "$WORK_DIR/qcacld-3.0/core/hdd/src/wlan_hdd_nan_datapath.c" || true
  echo "--- hdd_ndi_set_tx_rx_ops / net_device_ops / hard_start_xmit ---"
  grep -n -C 8 -E "net_device_ops|hard_start_xmit|tx_rx_ops|TX_ENCAP|RX_DECAP|cdp_tx" \
    "$WORK_DIR/qcacld-3.0/core/hdd/src/wlan_hdd_nan_datapath.c" || true
  echo "--- hdd_ndi channel / restart / vdev_restart ---"
  grep -n -C 6 -E "restart|ch_freq|channel|bw|bandwidth|dot11mode|phy_mode|nss" \
    "$WORK_DIR/qcacld-3.0/core/hdd/src/wlan_hdd_nan_datapath.c" | head -n 140 || true

  echo ""
  echo "================================================================="
  echo "3. wlan_hdd_tx_rx.c: hard_start_xmit & cdp_tx_send"
  echo "================================================================="
  grep -n -C 12 -E "QDF_NDI_MODE|cdp_tx_send|hdd_hard_start_xmit|wlan_hdd_hard_start_xmit" \
    "$WORK_DIR/qcacld-3.0/core/hdd/src/wlan_hdd_tx_rx.c" | head -n 200 || true

  echo ""
  echo "================================================================="
  echo "4. wma_dev_if.c: wma_add_peer, wma_remove_peer, wma_send_peer_assoc, ENCAP/DECAP"
  echo "================================================================="
  echo "--- wma_add_peer ---"
  grep -n -A 80 "^QDF_STATUS wma_add_peer(" "$WORK_DIR/qcacld-3.0/core/wma/src/wma_dev_if.c" || true
  echo "--- wma_remove_peer ---"
  grep -n -A 60 "^QDF_STATUS wma_remove_peer(" "$WORK_DIR/qcacld-3.0/core/wma/src/wma_dev_if.c" || true
  echo "--- wma_send_peer_assoc definition ---"
  grep -rn -A 90 "wma_send_peer_assoc(" "$WORK_DIR/qcacld-3.0/core/wma/src/" | head -n 140 || true
  echo "--- WMI_VDEV_PARAM_TX_ENCAP_TYPE / RX_DECAP_TYPE callers ---"
  grep -rn -C 5 -E "WMI_VDEV_PARAM_TX_ENCAP_TYPE|WMI_VDEV_PARAM_RX_DECAP_TYPE" \
    "$WORK_DIR/qcacld-3.0/core/wma" "$WORK_DIR/qca-wifi-host-cmn" | head -n 140 || true
  echo "--- wma_dev_if.c NDI / vdev_restart ---"
  grep -n -C 8 -E "WMI_VDEV_TYPE_NDI|NDI" "$WORK_DIR/qcacld-3.0/core/wma/src/wma_dev_if.c" | head -n 140 || true

  echo ""
  echo "================================================================="
  echo "5. dp/wifi3.0 (incl. Wi-Fi 7 BE / peach_v2): RAW 802.11 TX/RX support"
  echo "================================================================="
  echo "--- Files under dp/wifi3.0/be/ ---"
  ls -la "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/" || true
  echo "--- grep htt_cmn_pkt_type_raw / HTT_CMN_PKT_TYPE_RAW / tx_encap_type ---"
  grep -rn -C 5 -E "htt_cmn_pkt_type_raw|HTT_CMN_PKT_TYPE_RAW|tx_encap_type|rx_decap_type|QDF_TX_ENCAP" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/" | head -n 220 || true
  echo "--- dp_tx_send / dp_be_tx_send signature & encap handling ---"
  grep -rn -A 55 -E "^QDF_STATUS dp_tx_send\(|^qdf_nbuf_t dp_tx_send\(|dp_tx_send_exception|dp_tx_prepare_raw" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/" | head -n 220 || true

  echo ""
  echo "================================================================="
  echo "6. WMI_PEER_TYPE & NDI/NDP FW-API defs"
  echo "================================================================="
  grep -n -C 8 "WMI_PEER_TYPE_NAN_DATA" "$WORK_DIR/fw-api/fw/wmi_unified.h" || true
  grep -n -C 12 "enum htt_cmn_pkt_type" "$WORK_DIR/qca-wifi-host-cmn/" -r | head -n 45 || true

  echo ""
  echo "================================================================="
  echo "7. Exact headers, CDP encap params, cdp_tx_send_exc & wmi_vdev_param"
  echo "================================================================="
  echo "--- 7a. wma_data.c includes (first 90 lines) ---"
  head -n 90 "$WORK_DIR/qcacld-3.0/core/wma/src/wma_data.c" || true
  echo "--- 7b. tx_encap_type in dp/inc, dp_be.c, dp_main.c ---"
  grep -rn -C 6 "tx_encap_type" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/inc/" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be.c" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_main.c" | head -n 140 || true
  echo "--- 7c. tx_send_exc / cdp_tx_send wrappers ---"
  grep -rn -C 12 -E "tx_send_exc|cdp_tx_send\(" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/inc/" \
    "$WORK_DIR/qcacld-3.0/core/wma/" \
    "$WORK_DIR/qcacld-3.0/core/hdd/" | head -n 120 || true
  echo "--- 7d. vdev_param_tx_encap / vdev_param_rx_decap ---"
  grep -rn -C 4 -i -E "vdev_param_tx_encap|vdev_param_rx_decap" \
    "$WORK_DIR/qca-wifi-host-cmn/wmi/" \
    "$WORK_DIR/qcacld-3.0/core/wma/" | head -n 80 || true
  echo "--- 7e. CDP_TX_ENCAP / CDP_RX_DECAP / cdp_set_vdev_param ---"
  grep -rn -C 5 -E "CDP_TX_ENCAP|CDP_RX_DECAP|CDP_UPDATE_TDLS_FLAGS" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/inc/" | head -n 60 || true
  echo "--- 7f. wma_create_peer / wma_remove_peer prototypes in wma/inc ---"
  grep -rn -C 5 -E "wma_create_peer\(|wma_remove_peer\(" \
    "$WORK_DIR/qcacld-3.0/core/wma/inc/" | head -n 40 || true
} > "$OUT"

OUT_COEX="$OUT_DIR/dp_mon_coex_audit.txt"
{
  echo "================================================================="
  echo "1. dp/wifi3.0/monitor/dp_mon_filter.c (ring cfg & filter setup)"
  echo "================================================================="
  grep -n -E "^(QDF_STATUS|void|int|static|bool)" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/dp_mon_filter.c" | head -n 100 || true
  echo "--- dp_mon_ht2_rx_ring_cfg ---"
  sed -n '280,460p' "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/dp_mon_filter.c" || true
  echo "--- dp_mon_filter_set_mon_mode_filters / update ---"
  grep -n -A 45 -E "dp_mon_filter_set_mon_mode_filters\(|dp_mon_filter_update\(|dp_mon_filter_setup_mon_mode\(|dp_mon_filter_reset_mon_mode\(" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/dp_mon_filter.c" || true

  echo ""
  echo "================================================================="
  echo "2. dp/wifi3.0/monitor/1.0/dp_mon_1.0.c & dp_mon_filter_1.0.c"
  echo "================================================================="
  ls -la "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/1.0/" || true
  grep -rn -n -C 8 -E "rxdma1_enable|rx_mac_buf_ring|dp_get_rxdma_ring|dp_mon_ht2_rx_ring_cfg|QDF_MONITOR_FLAG_OTHER_BSS|REO_DESTINATION_RING|rx_dest_ring" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/" | head -n 220 || true

  echo ""
  echo "================================================================="
  echo "3. dp/wifi3.0/dp_htt.c (HTT_RX_RING_SELECTION_CFG / rx_mon)"
  echo "================================================================="
  grep -n -A 55 -E "dp_htt_h2t_send_rx_ring_cfg_msg\(|dp_htt_rx_ring_cfg|htt_h2t_rx_ring_cfg" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_htt.c" | head -n 160 || true

  echo ""
  echo "================================================================="
  echo "4. TARGET_TYPE_PEACH / rx_dest_ring / rxdma / mon_vdev in dp/"
  echo "================================================================="
  grep -rn -C 5 -E "TARGET_TYPE_PEACH|mon_flags|OTHER_BSS|enable_fp|enable_mo|rxdma1_enable" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/dp_mon_filter.c" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/1.0/" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/" | head -n 220 || true

  echo ""
  echo "================================================================="
  echo "5. dp/wifi3.0/monitor/1.0/dp_rx_mon_dest_1.0.c (lmac / status / dest)"
  echo "================================================================="
  grep -n -E "^(QDF_STATUS|void|int|static|uint32_t)" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/1.0/dp_rx_mon_dest_1.0.c" | head -n 80 || true
  sed -n '1845,1930p' "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/1.0/dp_rx_mon_dest_1.0.c" || true

  echo ""
  echo "--- 6. dp_htt.c: dp_htt_rxdma_ring_wmask_cfg & HTT ring select enums ---"
  grep -rn -A 35 -E "dp_htt_rxdma_ring_wmask_cfg\(|enum htt_rx_filter_ring_selection|rx_pkt_tlv_size" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_htt.c" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/" | head -n 120 || true

  echo ""
  echo "================================================================="
  echo "7. dp_tx_send_msdu_single (Tx_desc prepare Fail) & dp_be_tx.c"
  echo "================================================================="
  grep -rn -B 20 -A 25 "Tx_desc prepare Fail" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/" || true
  echo "--- dp_tx_send_exc / dp_be_tx_send_exc ---"
  grep -rn -A 45 -E "dp_tx_send_exc\(|dp_tx_send_msdu_single\(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_tx.c" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_tx.c" 2>/dev/null | head -n 160 || true

  echo ""
  echo "================================================================="
  echo "8. dp_htt.c lines 1255-1450 & dp_mon_filter_1.0.c rx_mon_mode"
  echo "================================================================="
  sed -n '1255,1450p' "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_htt.c" || true
  echo "--- dp_mon_filter_1.0.c setup_rx_mon_mode & update ---"
  grep -n -A 55 -E "dp_mon_filter_setup_rx_mon_mode_1_0\(|dp_mon_filter_update_1_0\(|dp_mon_filter_set_rx_mon_mode" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/1.0/dp_mon_filter_1.0.c" || true

  echo ""
  echo "================================================================="
  echo "9. Exact dp_tx_prepare_desc_single + dp_tx_send_exc + dp_be_tx + RXDMA_BUF coex"
  echo "================================================================="
  echo "--- dp_tx.c: dp_tx_prepare_desc_single (lines 1270-1520) ---"
  sed -n '1270,1520p' "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_tx.c" || true
  echo "--- dp_tx.c: dp_tx_limit_check & dp_tx_desc_alloc ---"
  grep -n -A 35 -E "^(static )?.*dp_tx_limit_check\(|^(static )?.*dp_tx_desc_alloc\(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_tx.c" || true
  echo "--- dp_tx.c: dp_tx_send_exc full body ---"
  grep -n -A 120 "^qdf_nbuf_t dp_tx_send_exc(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_tx.c" || \
    grep -n -A 120 "dp_tx_send_exc(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_tx.c" | head -n 140 || true
  echo "--- dp_be_tx.c: dp_tx_hw_enqueue_be & raw handling ---"
  grep -n -A 80 "dp_tx_hw_enqueue_be(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_tx.c" 2>/dev/null | head -n 100 || true
  grep -n -C 8 -E "htt_cmn_pkt_type_raw|raw|RAW|encap" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_tx.c" 2>/dev/null | head -n 80 || true
  echo "--- dp_htt.c: dp_htt_rxdma_ring_wmask_cfg & dp_htt_rx_ring_rxdma_cfg ---"
  grep -n -A 90 -E "dp_htt_rxdma_ring_wmask_cfg\(|dp_htt_rx_ring_rxdma_cfg\(|dp_rxdma_ring_sel_cfg\(" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_htt.c" || true
  echo "--- dp_mon_filter.c: dp_mon_filter_setup_rx_mon_mode ---"
  grep -n -A 90 "dp_mon_filter_setup_rx_mon_mode(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/dp_mon_filter.c" || true
  echo "--- dp_rx.c & dp_be_rx.c: OTHER_BSS / rxdma1_enable / rx_mon ---"
  grep -n -C 12 -E "QDF_MONITOR_FLAG_OTHER_BSS|rxdma1_enable|rx_mon" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_rx.c" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_rx.c" 2>/dev/null | head -n 180 || true
  echo "--- dp_mon_filter.c: dp_mon_filter_reset_mon_mode / restore STA ---"
  grep -n -A 60 -E "dp_mon_filter_set_rx_mon_mode_filters|dp_mon_filter_setup_rx_mon_mode_1_0|dp_mon_ht2_rx_ring_cfg" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/dp_mon_filter.c" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/monitor/1.0/dp_mon_filter_1.0.c" 2>/dev/null | head -n 120 || true
  echo "--- dp_htt.c: dp_htt_h2t_send_rx_ring_cfg_msg & HTT_RX_RING_SELECTION_CFG ---"
  grep -n -A 80 "dp_htt_rx_ring_cfg_tlv_type\|dp_htt_h2t_rx_ring_cfg\|htt_rx_ring_selection_cfg" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_htt.c" 2>/dev/null | head -n 140 || true
} > "$OUT_COEX"

ls -lh "$OUT" "$OUT_COEX"
wc -l "$OUT" "$OUT_COEX"
