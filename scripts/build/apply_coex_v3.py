#!/usr/bin/env python3
"""Apply stock-preserving Peach RXDMA_BUF 5 GHz coexistence snapshot
and NDI-only dp_tx_prepare_desc_single failure diagnostics to qca-wifi-host-cmn.
"""
import argparse
import sys
from pathlib import Path


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"[{label}] expected 1 occurrence, found {count}:\n{old!r}")
    return text.replace(old, new, 1)


def patch_dp_htt(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    old_fn = "int htt_h2t_rx_ring_cfg("
    new_fn = """extern bool hdd_awdl_mon_coexist_owned(void);
static bool awdl_saved_rxdma_valid;
static struct htt_rx_ring_tlv_filter awdl_saved_rxdma_filter;

bool dp_htt_get_saved_rxdma_filter(struct htt_rx_ring_tlv_filter *out)
{
\tif (!awdl_saved_rxdma_valid)
\t\treturn false;
\t*out = awdl_saved_rxdma_filter;
\treturn true;
}

int htt_h2t_rx_ring_cfg("""
    text = replace_once(text, old_fn, new_fn, "dp_htt.c:saved_rxdma_helper")

    old_case = """\tcase RXDMA_BUF:
\t\thtt_ring_id = HTT_RXDMA_HOST_BUF_RING;
\t\thtt_ring_type = HTT_SW_TO_HW_RING;
\t\tbreak;"""
    new_case = """\tcase RXDMA_BUF:
\t\thtt_ring_id = HTT_RXDMA_HOST_BUF_RING;
\t\thtt_ring_type = HTT_SW_TO_HW_RING;
\t\tif (!hdd_awdl_mon_coexist_owned()) {
\t\t\tawdl_saved_rxdma_filter = *htt_tlv_filter;
\t\t\tawdl_saved_rxdma_valid = true;
\t\t\tpr_info_once("AWDLCOEX: stock rxdma_buf fp=%u(m=0x%x c=0x%x d=0x%x) mo=%u md=%u off_v=%u pkt_off=%u hdr_pm=%u\\n",
\t\t\t\t     htt_tlv_filter->enable_fp,
\t\t\t\t     htt_tlv_filter->fp_mgmt_filter,
\t\t\t\t     htt_tlv_filter->fp_ctrl_filter,
\t\t\t\t     htt_tlv_filter->fp_data_filter,
\t\t\t\t     htt_tlv_filter->enable_mo,
\t\t\t\t     htt_tlv_filter->enable_md,
\t\t\t\t     htt_tlv_filter->offset_valid,
\t\t\t\t     htt_tlv_filter->rx_packet_offset,
\t\t\t\t     htt_tlv_filter->header_per_msdu);
\t\t}
\t\tbreak;"""
    text = replace_once(text, old_case, new_case, "dp_htt.c:snapshot_rxdma_buf")
    path.write_text(text, encoding="utf-8", newline="\n")


def patch_dp_mon_filter(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    old_ext = "extern bool hdd_awdl_mon_mo_data_rx(void);\n"
    new_ext = old_ext + "extern bool dp_htt_get_saved_rxdma_filter(struct htt_rx_ring_tlv_filter *out);\n"
    text = replace_once(text, old_ext, new_ext, "dp_mon_filter.c:extern_saved_filter")

    old_body = """\t/* Preserve wlan0 STA HOST_BUF RXDMA layout while enabling AWDL
\t * Action (PSF/MIF/ADDBA) and AWDL QoS Data delivery to awdlmon0.
\t */
\tqdf_mem_zero(filter, sizeof(*filter));"""
    new_body = """\t/* Preserve exact stock wlan0 STA RXDMA_BUF filter when available,
\t * and only OR in MO Action + Data delivery for awdlmon0.
\t */
\tif (dp_htt_get_saved_rxdma_filter(filter)) {
\t\tfilter->enable_mo = 1;
\t\tfilter->mo_mgmt_filter |= FILTER_MGMT_ACTION | FILTER_MGMT_ACT_NO_ACK;
\t\tif (hdd_awdl_mon_mo_data_rx())
\t\t\tfilter->mo_data_filter |= FILTER_DATA_UCAST |
\t\t\t\t\t\t  FILTER_DATA_MCAST |
\t\t\t\t\t\t  FILTER_DATA_DATA;
\t\tpr_info_once("AWDLCOEX: merged rxdma_buf fp=%u(d=0x%x) mo=%u(m=0x%x d=0x%x) md=%u\\n",
\t\t\t     filter->enable_fp, filter->fp_data_filter,
\t\t\t     filter->enable_mo, filter->mo_mgmt_filter,
\t\t\t     filter->mo_data_filter, filter->enable_md);
\t\treturn QDF_STATUS_SUCCESS;
\t}

\tqdf_mem_zero(filter, sizeof(*filter));"""
    text = replace_once(text, old_body, new_body, "dp_mon_filter.c:merge_stock_filter")

    old_rings = """static void
dp_update_num_mac_rings(struct dp_soc *soc, int *mon_mac_rings)
{
\tif (soc->cdp_soc.ol_ops->get_con_mode &&
\t    soc->cdp_soc.ol_ops->get_con_mode() ==
\t    QDF_GLOBAL_MISSION_MODE &&
\t    (QDF_MONITOR_FLAG_OTHER_BSS & soc->mon_flags)) {
\t\t*mon_mac_rings = 1;
\t} else {
\t\tdp_update_num_mac_rings_for_dbs(soc, mon_mac_rings);
\t}
}"""
    new_rings = """extern bool hdd_awdl_mon_coexist_owned(void);

static void
dp_update_num_mac_rings(struct dp_soc *soc, int *mon_mac_rings)
{
\tif (hdd_awdl_mon_coexist_owned()) {
\t\tdp_update_num_mac_rings_for_dbs(soc, mon_mac_rings);
\t\tpr_info_once("AWDLCOEX: dual-lmac mon_status rings=%d\\n",
\t\t\t     *mon_mac_rings);
\t\treturn;
\t}
\tif (soc->cdp_soc.ol_ops->get_con_mode &&
\t    soc->cdp_soc.ol_ops->get_con_mode() ==
\t    QDF_GLOBAL_MISSION_MODE &&
\t    (QDF_MONITOR_FLAG_OTHER_BSS & soc->mon_flags)) {
\t\t*mon_mac_rings = 1;
\t} else {
\t\tdp_update_num_mac_rings_for_dbs(soc, mon_mac_rings);
\t}
}"""
    text = replace_once(text, old_rings, new_rings, "dp_mon_filter.c:dual_lmac_mon_status")
    path.write_text(text, encoding="utf-8", newline="\n")


def patch_dp_tx(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    old_limit = """\tif (dp_tx_limit_check(vdev, nbuf))
\t\treturn NULL;"""
    new_limit = """\tif (dp_tx_limit_check(vdev, nbuf)) {
\t\tif (vdev->opmode == wlan_op_mode_ndi)
\t\t\tpr_err_ratelimited("AWDLDP: prepare_desc fail reason=limit_check pool=%u head=%u\\n",
\t\t\t\t\t   desc_pool_id, qdf_nbuf_headroom(nbuf));
\t\treturn NULL;
\t}"""
    # Only replace the first occurrence inside dp_tx_prepare_desc_single
    text = text.replace(old_limit, new_limit, 1)

    old_alloc = """\tif (qdf_unlikely(!tx_desc)) {
\t\tDP_STATS_INC(vdev,
\t\t\t     tx_i[xmit_type].dropped.desc_na.num, 1);
\t\tDP_STATS_INC(vdev,
\t\t\t     tx_i[xmit_type].dropped.desc_na_exc_alloc_fail.num,
\t\t\t     1);
\t\treturn NULL;
\t}"""
    new_alloc = """\tif (qdf_unlikely(!tx_desc)) {
\t\tif (vdev->opmode == wlan_op_mode_ndi)
\t\t\tpr_err_ratelimited("AWDLDP: prepare_desc fail reason=desc_alloc pool=%u head=%u\\n",
\t\t\t\t\t   desc_pool_id, qdf_nbuf_headroom(nbuf));
\t\tDP_STATS_INC(vdev,
\t\t\t     tx_i[xmit_type].dropped.desc_na.num, 1);
\t\tDP_STATS_INC(vdev,
\t\t\t     tx_i[xmit_type].dropped.desc_na_exc_alloc_fail.num,
\t\t\t     1);
\t\treturn NULL;
\t}"""
    text = replace_once(text, old_alloc, new_alloc, "dp_tx.c:diag_desc_alloc")

    old_htt = """\t\thtt_hdr_size = dp_tx_prepare_htt_metadata(vdev, nbuf,
\t\t\t\tmsdu_info);
\t\tif (htt_hdr_size == 0)
\t\t\tgoto failure;"""
    new_htt = """\t\thtt_hdr_size = dp_tx_prepare_htt_metadata(vdev, nbuf,
\t\t\t\tmsdu_info);
\t\tif (htt_hdr_size == 0) {
\t\t\tif (vdev->opmode == wlan_op_mode_ndi)
\t\t\t\tpr_err_ratelimited("AWDLDP: prepare_desc fail reason=htt_metadata pool=%u head=%u\\n",
\t\t\t\t\t\t   desc_pool_id, qdf_nbuf_headroom(nbuf));
\t\t\tgoto failure;
\t\t}"""
    text = replace_once(text, old_htt, new_htt, "dp_tx.c:diag_htt_meta")

    old_call = """\t/* Setup Tx descriptor for an MSDU, and MSDU extension descriptor */
\ttx_desc = dp_tx_prepare_desc_single(vdev, nbuf, tx_q->desc_pool_id,"""
    new_call = """\t/* On Peach (BE), NDI vdev may map to an unpopulated desc_pool_id (e.g. 2/3);
\t * redirect NDI DP TX to initialized pool 0 / TCL ring 0.
\t */
\tif (qdf_unlikely(vdev->opmode == wlan_op_mode_ndi)) {
\t\ttx_q->desc_pool_id = 0;
\t\ttx_q->ring_id = 0;
\t}

\t/* Setup Tx descriptor for an MSDU, and MSDU extension descriptor */
\ttx_desc = dp_tx_prepare_desc_single(vdev, nbuf, tx_q->desc_pool_id,"""
    text = replace_once(text, old_call, new_call, "dp_tx.c:ndi_pool0_redirect")

    old_exc_q = """\tdp_tx_override_flow_pool_id(soc, vdev, &msdu_info);

\tdp_tx_update_proto_stats(vdev, nbuf, msdu_info.tx_queue.desc_pool_id,
\t\t\t\t TX_EXCEPTION);"""
    new_exc_q = """\tdp_tx_override_flow_pool_id(soc, vdev, &msdu_info);
\tif (qdf_unlikely(vdev->opmode == wlan_op_mode_ndi)) {
\t\tmsdu_info.tx_queue.desc_pool_id = 0;
\t\tmsdu_info.tx_queue.ring_id = 0;
\t}

\tdp_tx_update_proto_stats(vdev, nbuf, msdu_info.tx_queue.desc_pool_id,
\t\t\t\t TX_EXCEPTION);"""
    text = replace_once(text, old_exc_q, new_exc_q, "dp_tx.c:ndi_pool0_exc")

    old_std_q = """\tdp_tx_override_flow_pool_id(soc, vdev, &msdu_info);

\tdp_tx_update_proto_stats(vdev, nbuf, msdu_info.tx_queue.desc_pool_id,
\t\t\t\t TX_RECV_FROM_STACK);"""
    new_std_q = """\tdp_tx_override_flow_pool_id(soc, vdev, &msdu_info);
\tif (qdf_unlikely(vdev->opmode == wlan_op_mode_ndi)) {
\t\tmsdu_info.tx_queue.desc_pool_id = 0;
\t\tmsdu_info.tx_queue.ring_id = 0;
\t}

\tdp_tx_update_proto_stats(vdev, nbuf, msdu_info.tx_queue.desc_pool_id,
\t\t\t\t TX_RECV_FROM_STACK);"""
    text = replace_once(text, old_std_q, new_std_q, "dp_tx.c:ndi_pool0_std")
    path.write_text(text, encoding="utf-8", newline="\n")


def patch_dp_be_tx(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    old_inc = '#include "dp_internal.h"\n'
    new_inc = old_inc + '#include "dp_peer.h"\n'
    text = replace_once(text, old_inc, new_inc, "dp_be_tx.c:include_dp_peer")

    old_enq = """\t\tdp_get_peer_from_tx_exc_meta(soc, (void *)cached_desc,
\t\t\t\t\t     tx_exc_metadata,
\t\t\t\t\t     &ast_idx, &ast_hash);
\t}

\thal_tx_desc_cached = (void *)cached_desc;"""
    new_enq = """\t\tdp_get_peer_from_tx_exc_meta(soc, (void *)cached_desc,
\t\t\t\t\t     tx_exc_metadata,
\t\t\t\t\t     &ast_idx, &ast_hash);
\t}

\t/* Phase 3 v6: resolve remote NDI peer AST entry for unicast RAW 802.11
\t * TX so BE TCL targets the iPhone peer instead of NDI self-peer.
\t */
\tif (qdf_unlikely(vdev->opmode == wlan_op_mode_ndi &&
\t\t\t tx_desc->tx_encap_type == htt_cmn_pkt_type_raw &&
\t\t\t tx_desc->nbuf &&
\t\t\t qdf_nbuf_len(tx_desc->nbuf) >= 24)) {
\t\tuint8_t *ra = (uint8_t *)qdf_nbuf_data(tx_desc->nbuf) + 4;

\t\tif (!(ra[0] & 1u)) {
\t\t\tstruct dp_peer *awdl_peer;

\t\t\tawdl_peer = dp_peer_find_hash_find(soc, ra, 0,
\t\t\t\t\t\t\t   vdev->vdev_id,
\t\t\t\t\t\t\t   DP_MOD_ID_TX);
\t\t\tif (awdl_peer && !awdl_peer->bss_peer) {
\t\t\t\tast_idx = awdl_peer->ast_idx;
\t\t\t\tast_hash = awdl_peer->ast_hash;
\t\t\t\thal_tx_desc_set_index_lookup_override(
\t\t\t\t\tsoc->hal_soc,
\t\t\t\t\t(void *)cached_desc, 0x1);
\t\t\t\tpr_info_once("AWDLDP: be_tx ndi peer=%pM ast_idx=%u ast_hash=0x%x bank=%u to_fw=%u\\n",
\t\t\t\t\t     ra, ast_idx, ast_hash,
\t\t\t\t\t     vdev->bank_id,
\t\t\t\t\t     !!(tx_desc->flags & DP_TX_DESC_FLAG_TO_FW));
\t\t\t}
\t\t\tif (awdl_peer)
\t\t\t\tdp_peer_unref_delete(awdl_peer, DP_MOD_ID_TX);
\t\t}
\t}

\thal_tx_desc_cached = (void *)cached_desc;"""
    text = replace_once(text, old_enq, new_enq, "dp_be_tx.c:ndi_peer_ast")
    path.write_text(text, encoding="utf-8", newline="\n")


def patch_dp_rx(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    old_fn = """QDF_STATUS dp_rx_deliver_to_stack(struct dp_soc *soc,
\t\t\t\t  struct dp_vdev *vdev,
\t\t\t\t  struct dp_txrx_peer *txrx_peer,
\t\t\t\t  qdf_nbuf_t nbuf_head,
\t\t\t\t  qdf_nbuf_t nbuf_tail)
{
\tif (dp_rx_validate_rx_callbacks(soc, vdev, txrx_peer, nbuf_head) !="""
    new_fn = """extern bool hdd_awdl_ndi_rx_bridge_deliver(qdf_nbuf_t nbuf_head,
\t\t\t\t\t   uint8_t rx_decap_type);

QDF_STATUS dp_rx_deliver_to_stack(struct dp_soc *soc,
\t\t\t\t  struct dp_vdev *vdev,
\t\t\t\t  struct dp_txrx_peer *txrx_peer,
\t\t\t\t  qdf_nbuf_t nbuf_head,
\t\t\t\t  qdf_nbuf_t nbuf_tail)
{
\t/* Phase 3 v8: bridge NDI hardware RX (REO A-MPDU + HW Block-Ack) directly
\t * to awdlmon0 before validate/osif_rsim_rx_decap (avoids NULL crash on RAW).
\t */
\tif (qdf_unlikely(vdev && vdev->opmode == wlan_op_mode_ndi &&
\t\t\t hdd_awdl_ndi_rx_bridge_deliver(nbuf_head,
\t\t\t\t\t\t\tvdev->rx_decap_type)))
\t\treturn QDF_STATUS_SUCCESS;

\tif (dp_rx_validate_rx_callbacks(soc, vdev, txrx_peer, nbuf_head) !="""
    text = replace_once(text, old_fn, new_fn, "dp_rx.c:ndi_rx_bridge")
    path.write_text(text, encoding="utf-8", newline="\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmn_dir", type=Path)
    args = ap.parse_args()
    cmn = args.cmn_dir.resolve()

    patch_dp_htt(cmn / "dp/wifi3.0/dp_htt.c")
    patch_dp_mon_filter(cmn / "dp/wifi3.0/monitor/dp_mon_filter.c")
    patch_dp_tx(cmn / "dp/wifi3.0/dp_tx.c")
    patch_dp_be_tx(cmn / "dp/wifi3.0/be/dp_be_tx.c")
    patch_dp_rx(cmn / "dp/wifi3.0/dp_rx.c")
    print("Coex v3 + DP TX diagnostics + BE NDI AST lookup + v8 NDI RX bridge applied cleanly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
