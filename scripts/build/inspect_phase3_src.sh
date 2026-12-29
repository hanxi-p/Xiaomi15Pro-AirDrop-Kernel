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

OUT_V6="$OUT_DIR/phase3_v6_audit.txt"
{
  echo "================================================================="
  echo "1. enum cdp_vdev_param_type (identify exact param IDs 31 & 32)"
  echo "================================================================="
  grep -rn -n -A 120 "enum cdp_vdev_param_type" "$WORK_DIR/qca-wifi-host-cmn/dp/inc/" || true
  echo "--- grep CDP_TX_ENCAP_TYPE / CDP_ENABLE_CIPHER across dp/inc & dp/wifi3.0/be ---"
  grep -rn -C 3 -E "CDP_TX_ENCAP_TYPE|CDP_ENABLE_CIPHER|CDP_RX_DECAP_TYPE" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/inc/" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/" || true

  echo ""
  echo "================================================================="
  echo "2. dp/wifi3.0/be/dp_be.c: full dp_txrx_set_vdev_param_be()"
  echo "================================================================="
  grep -n -A 120 "dp_txrx_set_vdev_param_be(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be.c" || \
    sed -n '3320,3420p' "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be.c" || true

  echo ""
  echo "================================================================="
  echo "3. dp/wifi3.0/dp_tx.c: full dp_tx_send_exception() body"
  echo "================================================================="
  sed -n '4155,4360p' "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_tx.c" || true
  echo "--- dp_tx_send_msdu_single() calls to dp_tx_prepare_raw ---"
  grep -n -C 15 "dp_tx_prepare_raw(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_tx.c" || true

  echo ""
  echo "================================================================="
  echo "4. dp/wifi3.0/be/dp_be_tx.c: dp_get_peer_from_tx_exc_meta & bank config"
  echo "================================================================="
  grep -n -A 60 "dp_get_peer_from_tx_exc_meta(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_tx.c" || true
  echo "--- dp_tx_get_vdev_bank_config & dp_tx_update_bank_profile ---"
  grep -n -A 90 "dp_tx_get_vdev_bank_config(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_tx.c" || true
  grep -n -A 90 "dp_tx_update_bank_profile(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_tx.c" || true
  echo "--- grep tx_exc_metadata in dp_be_tx.c ---"
  grep -n -C 8 "tx_exc_metadata" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_tx.c" || true

  echo ""
  echo "================================================================="
  echo "5. cdp_txrx_peer_ops.h & cdp_txrx_ctrl.h: peer_id lookup helpers"
  echo "================================================================="
  grep -rn -n -C 4 -E "get_peer_id|find_peer_exist|peer_get_peer_mac|dp_peer_find_hash_find|peer_id_from" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/inc/cdp_txrx_peer_ops.h" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/inc/cdp_txrx_ctrl.h" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/inc/cdp_txrx_misc.h" || true
  echo "--- cdp_peer_find / dp_find_peer_id implementations ---"
  grep -rn -n -A 25 -E "^(static )?.*dp_get_peer_id|^QDF_STATUS dp_peer_find|cdp_find_peer_exist_on_vdev\(" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_peer.c" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/inc/cdp_txrx_peer_ops.h" | head -n 140 || true

  echo ""
  echo "================================================================="
  echo "6. HW RX Block-Ack setup (addba_requestprocess / set_addba_response / ba_win_size)"
  echo "================================================================="
  grep -rn -n -E "^(QDF_STATUS|void|int|static).*dp_addba_requestprocess_wifi3|^.*dp_set_addba_response|^.*dp_rx_tid_update_ba_win_size|^.*dp_addba_responsesetup_wifi3" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/" || true
  for fn in dp_addba_requestprocess_wifi3 dp_set_addba_response dp_rx_tid_update_ba_win_size dp_addba_responsesetup_wifi3 dp_rx_tid_setup_wifi3; do
    echo "--- $fn ---"
    grep -rn -A 70 "${fn}(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/" | head -n 90 || true
  done

  echo ""
  echo "================================================================="
  echo "7. wma_dev_if.c: wma_send_peer_assoc & NDI vdev_start_rsp/restart"
  echo "================================================================="
  grep -rn -n -E "^(static )?(QDF_STATUS|int) wma_send_peer_assoc\(" "$WORK_DIR/qcacld-3.0/core/wma/" || true
  grep -rn -A 140 "^QDF_STATUS wma_send_peer_assoc(\|^static QDF_STATUS wma_send_peer_assoc(\|^int wma_send_peer_assoc(" \
    "$WORK_DIR/qcacld-3.0/core/wma/src/" | head -n 160 || true
  echo "--- wma_vdev_start_rsp / wma_vdev_restart for NDI ---"
  grep -n -C 12 -E "wma_vdev_start_rsp|wma_vdev_restart|WMI_VDEV_TYPE_NDI" \
    "$WORK_DIR/qcacld-3.0/core/wma/src/wma_dev_if.c" | grep -E -C 5 "NDI|restart|start_rsp" | head -n 140 || true
  echo "--- wma_set_peer_assoc_params / vht / bw / 80MHz ---"
  grep -rn -n -E "wma_send_peer_assoc|wma_populate_peer_assoc|peer_flags.*VHT|chwidth.*80|PHY_MODE_11AC_VHT80" \
    "$WORK_DIR/qcacld-3.0/core/wma/src/" | head -n 100 || true

  echo ""
  echo "================================================================="
  echo "8. wlan_hdd_nan_datapath.c: full hdd_ndp_new_peer_handler()"
  echo "================================================================="
  sed -n '1175,1260p' "$WORK_DIR/qcacld-3.0/core/hdd/src/wlan_hdd_nan_datapath.c" || true
  echo "--- grep rx_cb / register_rx / addba / NDI in wlan_hdd_nan_datapath.c ---"
  grep -n -C 5 -E "rx_cb|register_txrx|register_rx|osif_rx|hdd_register_wext|hdd_vdev_create|dp_peer|set_peer" \
    "$WORK_DIR/qcacld-3.0/core/hdd/src/wlan_hdd_nan_datapath.c" || true
  echo "--- grep NDI RX path in wlan_hdd_tx_rx.c ---"
  grep -n -C 8 -E "QDF_NDI_MODE|NDI" "$WORK_DIR/qcacld-3.0/core/hdd/src/wlan_hdd_tx_rx.c" || true

  echo ""
  echo "================================================================="
  echo "9. Exact signatures for v6 patches (dp_tx_get_queue, dp_tx_send_msdu_multiple, dp_peer_find_hash_find, addba_requestprocess, wma_send_peer_assoc VHT)"
  echo "================================================================="
  echo "--- 9a. dp_tx.c: dp_tx_get_queue ---"
  grep -n -A 45 -E "^(static )?.*dp_tx_get_queue\(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_tx.c" | head -n 60 || true
  echo "--- 9b. dp_tx.c: dp_tx_send_msdu_multiple ---"
  grep -n -A 50 -E "^(static )?.*dp_tx_send_msdu_multiple\(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_tx.c" | head -n 65 || true
  echo "--- 9c. dp_peer_find_hash_find prototype & callers in dp_be_tx.c ---"
  grep -rn -n -A 10 "dp_peer_find_hash_find(" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_internal.h" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_peer.h" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_tx.c" 2>/dev/null | head -n 80 || true
  echo "--- 9d. dp/inc addba_requestprocess ---"
  grep -rn -n -A 15 "addba_requestprocess" "$WORK_DIR/qca-wifi-host-cmn/dp/inc/" || true
  echo "--- 9e. wma_mgmt.c: lines 1770-1890 of wma_send_peer_assoc ---"
  sed -n '1770,1890p' "$WORK_DIR/qcacld-3.0/core/wma/src/wma_mgmt.c" || true
  echo "--- 9f. dp_be_tx.c: includes (first 50 lines) ---"
  head -n 50 "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_tx.c" || true
  echo "--- 9g. STA_ENTRY enum & hal_tx_desc_set_index_lookup_override ---"
  grep -rn -n -C 8 "STA_ENTRY_TDLS_PEER" "$WORK_DIR/qcacld-3.0/core/mac/inc/" | head -n 45 || true
  grep -rn -n -C 4 "hal_tx_desc_set_index_lookup_override" "$WORK_DIR/qca-wifi-host-cmn/hal/" | head -n 35 || true
  echo "--- 9h. dp_be_tx.c: check dp_tx_prepare_raw / dp_peer_find_hash_find ---"
  grep -rn -n -C 3 "dp_be_tx.c" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_tx.c" | head -n 10 || true
  grep -n -C 3 "dp_peer_get_ref\|dp_peer_find\|#include" "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_tx.c" | head -n 60 || true
} > "$OUT_V6"

OUT_V8="$OUT_DIR/phase3_v8_rx_audit.txt"
{
  echo "================================================================="
  echo "1. dp_rx_deliver_raw() & dp_rx_deliver_to_stack() (dp_rx.c / dp_be_rx.c)"
  echo "================================================================="
  grep -rn -n -A 90 -E "^(static )?(QDF_STATUS|void|int|bool).*dp_rx_deliver_raw\(" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/" || true
  echo "--- dp_rx_deliver_to_stack ---"
  grep -rn -n -A 90 -E "^(static )?(QDF_STATUS|void|int|bool).*dp_rx_deliver_to_stack\(" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/" || true
  echo "--- opmode == wlan_op_mode_ndi / htt_cmn_pkt_type_raw in dp_rx*.c ---"
  grep -rn -n -C 8 -E "wlan_op_mode_ndi|htt_cmn_pkt_type_raw|rx_decap_type" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_rx.c" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_rx.c" | head -n 220 || true

  echo ""
  echo "================================================================="
  echo "2. CDP_RX_DECAP_TYPE / rx_decap_type / wmi_vdev_param_rx_decap_type"
  echo "================================================================="
  grep -rn -n -C 8 -E "CDP_RX_DECAP_TYPE|rx_decap_type|wmi_vdev_param_rx_decap_type|WMI_VDEV_PARAM_RX_DECAP_TYPE" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be.c" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_main.c" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/dp_rx.c" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_rx.c" | head -n 260 || true

  echo ""
  echo "================================================================="
  echo "3. dp_rx_process_be() around osif_rx / deliver_raw / raw / mcast"
  echo "================================================================="
  grep -n -C 15 -E "osif_rx|dp_rx_deliver_raw|htt_cmn_pkt_type_raw|dp_rx_msdu_is_wlan_mcast|dp_rx_deliver_to_stack" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_rx.c" | head -n 280 || true

  echo ""
  echo "================================================================="
  echo "4. hdd_rx_packet_cbk() & NDI vdev register_txrx / osif_rx"
  echo "================================================================="
  grep -n -A 90 -E "^(QDF_STATUS|void|int|static).*hdd_rx_packet_cbk\(" \
    "$WORK_DIR/qcacld-3.0/core/hdd/src/wlan_hdd_tx_rx.c" | head -n 140 || true
  echo "--- NDI cdp_vdev_register / osif_rx / hdd_ndi_register ---"
  grep -n -C 10 -E "cdp_vdev_register|osif_rx|rx_cb|hdd_rx_packet_cbk|txrx_ops" \
    "$WORK_DIR/qcacld-3.0/core/hdd/src/wlan_hdd_nan_datapath.c" | head -n 180 || true

  echo ""
  echo "================================================================="
  echo "5. Monitor delivery (hdd_mon_rx_packet_cbk / mon_deliver / radiotap)"
  echo "================================================================="
  grep -rn -n -A 70 -E "hdd_mon_rx_packet_cbk|hdd_rx_mon_packet_cbk|mon_deliver" \
    "$WORK_DIR/qcacld-3.0/core/hdd/src/" | head -n 200 || true
  echo "--- dp_rx_mon / osif_mon_rx / dp_rx_raw_to_mon ---"
  grep -rn -n -C 6 -E "osif_mon_rx|rx_mon_deliver|raw_deliver|dp_rx_mon_deliver" \
    "$WORK_DIR/qca-wifi-host-cmn/dp/wifi3.0/" | head -n 140 || true
} > "$OUT_V8"

ls -lh "$OUT" "$OUT_COEX" "$OUT_V6" "$OUT_V8"
wc -l "$OUT" "$OUT_COEX" "$OUT_V6" "$OUT_V8"
