#!/usr/bin/env python3
"""Apply Phase 3 NDI Remote Firmware Peer + BE Raw Encap + cdp_tx_send_exc DP TX
on top of Phase 1.5 (apply_phase1_turbo.py) in qcacld-3.0.

Safe defaults:
- awdl_dp_tx = 0 (off)
- awdl_ndi_raw_encap = 0 (ethernet; never touches rx_decap_type)
- Full automatic teardown of encap & peers inside wma_awdl_bridge_stop()
  BEFORE hdd_awdl_ndi_destroy().

Lock hierarchy (strictly enforced, deadlock-free):
  awdl_bridge_lifecycle -> awdl_peer_mutex -> awdl_bridge_lock (spinlock)
"""
import argparse
import sys
from pathlib import Path


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"[{label}] expected 1 occurrence of anchor, found {count}:\n{old!r}")
    return text.replace(old, new, 1)


def patch_awdl_api(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    old = "int wma_awdl_bridge_set_bw(uint16_t bw_mhz);\n"
    new = (
        old
        + "void wma_awdl_peer_del_all(void);\n"
        + "struct sk_buff;\n"
        + "bool hdd_awdl_ndi_rx_bridge_deliver(struct sk_buff *nbuf_head,\n"
        + "\t\t\t\t    uint8_t rx_decap_type);\n"
    )
    text = replace_once(text, old, new, "wlan_awdl_api.h:peer_del_all")
    path.write_text(text, encoding="utf-8", newline="\n")


def patch_hdd_awdl(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    old_inc = "#include <linux/rtnetlink.h>\n"
    new_inc = old_inc + "#include <linux/rcupdate.h>\n"
    text = replace_once(text, old_inc, new_inc, "wlan_hdd_awdl.h:include_rcupdate")

    old_state = "static bool hdd_awdl_mo_data_rx = true;\n"
    new_state = old_state + """
/* Phase 3 v8: NDI hardware RX data-ring bridge to awdlmon0 */
static struct net_device __rcu *awdl_mon_rx_dev;
static unsigned int awdl_ndi_rx_bridge;
static atomic64_t awdl_ndi_rx_ok = ATOMIC64_INIT(0);
static atomic64_t awdl_ndi_rx_drop = ATOMIC64_INIT(0);

module_param(awdl_ndi_rx_bridge, uint, 0644);
MODULE_PARM_DESC(awdl_ndi_rx_bridge, "Bridge NDI hardware RX frames directly into awdlmon0 (0/1, default 0)");

bool hdd_awdl_ndi_rx_bridge_deliver(struct sk_buff *nbuf_head,
\t\t\t\t    uint8_t rx_decap_type)
{
\tstatic const uint8_t rtap[8] = {
\t\t0x00, 0x00, 0x08, 0x00, 0x00, 0x00, 0x00, 0x00
\t};
\tstruct net_device *mon_dev;
\tstruct sk_buff *skb, *next;

\tif (!READ_ONCE(awdl_ndi_rx_bridge))
\t\treturn false;

\trcu_read_lock();
\tmon_dev = rcu_dereference(awdl_mon_rx_dev);
\tif (!mon_dev || !(mon_dev->flags & IFF_UP)) {
\t\trcu_read_unlock();
\t\treturn false;
\t}

\tfor (skb = nbuf_head; skb; skb = next) {
\t\tnext = skb->next;
\t\tskb->next = NULL;

\t\tpr_info_once("AWDLRX: ndi_rx decap=%u len=%u hdr=%*ph\\n",
\t\t\t     rx_decap_type, skb->len,
\t\t\t     min_t(int, skb->len, 32), skb->data);

\t\tif (skb_cow_head(skb, sizeof(rtap)) < 0) {
\t\t\tatomic64_inc(&awdl_ndi_rx_drop);
\t\t\tdev_kfree_skb_any(skb);
\t\t\tcontinue;
\t\t}
\t\tmemcpy(skb_push(skb, sizeof(rtap)), rtap, sizeof(rtap));
\t\tskb->dev = mon_dev;
\t\tskb->protocol = htons(ETH_P_802_2);
\t\tskb->pkt_type = PACKET_OTHERHOST;
\t\tskb_reset_mac_header(skb);
\t\tskb_reset_network_header(skb);
\t\tnetif_rx(skb);
\t\tatomic64_inc(&awdl_ndi_rx_ok);
\t}
\trcu_read_unlock();
\treturn true;
}
"""
    text = replace_once(text, old_state, new_state, "wlan_hdd_awdl.h:ndi_rx_bridge_fn")

    old_arm = """\tret = wma_awdl_rx_filter_arm(ndi_vdev_id, mon_adapter->mac_addr.bytes,
\t\t\t\t     (uint16_t)freq);
\tif (ret)
\t\tpr_warn("AWDL: rx mac filter arm returned %d (continuing)\\n", ret);
\treturn 0;"""
    new_arm = """\trcu_assign_pointer(awdl_mon_rx_dev, mon_adapter->dev);

\tret = wma_awdl_rx_filter_arm(ndi_vdev_id, mon_adapter->mac_addr.bytes,
\t\t\t\t     (uint16_t)freq);
\tif (ret)
\t\tpr_warn("AWDL: rx mac filter arm returned %d (continuing)\\n", ret);
\treturn 0;"""
    text = replace_once(text, old_arm, new_arm, "wlan_hdd_awdl.h:arm_mon_rx_dev")

    old_stop = """\twma_awdl_bridge_stop();
\tpr_info("AWDL: %s stopped\\n", adapter->dev->name);"""
    new_stop = """\trcu_assign_pointer(awdl_mon_rx_dev, NULL);
\tsynchronize_rcu();
\twma_awdl_bridge_stop();
\tpr_info("AWDL: %s stopped\\n", adapter->dev->name);"""
    text = replace_once(text, old_stop, new_stop, "wlan_hdd_awdl.h:stop_clear_mon_rx_dev")

    old_td = """\twma_awdl_bridge_stop();

\tif (mon) {"""
    new_td = """\trcu_assign_pointer(awdl_mon_rx_dev, NULL);
\tsynchronize_rcu();
\twma_awdl_bridge_stop();

\tif (mon) {"""
    text = replace_once(text, old_td, new_td, "wlan_hdd_awdl.h:teardown_clear_mon_rx_dev")

    old_buf = "\tchar stats[320];"
    new_buf = "\tchar stats[384];"
    text = replace_once(text, old_buf, new_buf, "wlan_hdd_awdl.h:status_buf_384")

    old_fmt = """\treturn scnprintf(buf, 512,
\t\t\t "enabled=%u mon=%s up=%u mon_vdev=%d ndi_vdev=%d freq=%u bw=%u mac=%pM %s\\n",
\t\t\t READ_ONCE(hdd_awdl_enabled) ? 1 : 0,
\t\t\t mon_name, mon_up ? 1 : 0, mon_vdev, ndi_vdev,
\t\t\t READ_ONCE(hdd_awdl_freq_mhz), READ_ONCE(hdd_awdl_bw_mhz),
\t\t\t hdd_awdl_mac_addr, stats);"""
    new_fmt = """\treturn scnprintf(buf, 512,
\t\t\t "enabled=%u mon=%s up=%u mon_vdev=%d ndi_vdev=%d freq=%u bw=%u mac=%pM %s ndi_rx=%lld/%lld\\n",
\t\t\t READ_ONCE(hdd_awdl_enabled) ? 1 : 0,
\t\t\t mon_name, mon_up ? 1 : 0, mon_vdev, ndi_vdev,
\t\t\t READ_ONCE(hdd_awdl_freq_mhz), READ_ONCE(hdd_awdl_bw_mhz),
\t\t\t hdd_awdl_mac_addr, stats,
\t\t\t (long long)atomic64_read(&awdl_ndi_rx_ok),
\t\t\t (long long)atomic64_read(&awdl_ndi_rx_drop));"""
    text = replace_once(text, old_fmt, new_fmt, "wlan_hdd_awdl.h:status_ndi_rx")
    path.write_text(text, encoding="utf-8", newline="\n")


def patch_wma_bridge(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    # 0. Include cdp_txrx_ctrl.h for cdp_txrx_set_vdev_param()
    old = "#include <linux/netdevice.h>\n"
    new = old + "#include <cdp_txrx_ctrl.h>\n"
    text = replace_once(text, old, new, "wma_awdl_bridge.h:include_cdp_ctrl")

    # 1. Add Phase 3 peer table, mutex, params, and counters after awdl_tx_fast_ack
    old = "static atomic64_t awdl_tx_fast_ack = ATOMIC64_INIT(0);\n"
    new = old + """
/*
 * Phase 3: NDI remote firmware peers + BE raw TX encap + cdp_tx_send_exc().
 * Safe defaults: awdl_dp_tx=0, awdl_ndi_raw_encap=0.
 * Lock order: awdl_bridge_lifecycle -> awdl_peer_mutex -> awdl_bridge_lock.
 */
#define AWDL_MAX_PEERS\t8u

struct awdl_ndi_peer {
\tbool valid;
\tuint8_t vdev_id;
\tuint8_t mac[ETH_ALEN];
\tatomic64_t tx_dp_ok;
\tatomic64_t tx_dp_fail;
};

static DEFINE_MUTEX(awdl_peer_mutex);
static struct awdl_ndi_peer awdl_peers[AWDL_MAX_PEERS];
static unsigned int awdl_dp_tx;
static unsigned int awdl_peer_assoc;
static unsigned int awdl_auto_peer;
static unsigned long awdl_auto_peer_fail_until;
static bool awdl_ndi_raw_encap_active;
static bool awdl_ndi_raw_rx_active;
static atomic64_t awdl_tx_dp_ok = ATOMIC64_INIT(0);
static atomic64_t awdl_tx_dp_fail = ATOMIC64_INIT(0);

static int awdl_dp_tx_set(const char *val, const struct kernel_param *kp)
{
\tunsigned int mode;
\tint rc;

\t(void)kp;
\trc = kstrtouint(val, 0, &mode);
\tif (rc)
\t\treturn rc;
\tif (mode > 1) {
\t\tpr_warn("AWDLDP: rejecting awdl_dp_tx=%u (mode 2 removed for TQM safety; use 0 or 1)\\n",
\t\t\tmode);
\t\treturn -EINVAL;
\t}
\tWRITE_ONCE(awdl_dp_tx, mode);
\treturn 0;
}

static int awdl_dp_tx_get(char *buf, const struct kernel_param *kp)
{
\t(void)kp;
\treturn scnprintf(buf, 16, "%u\\n", READ_ONCE(awdl_dp_tx));
}

static const struct kernel_param_ops awdl_dp_tx_ops = {
\t.set = awdl_dp_tx_set,
\t.get = awdl_dp_tx_get,
};
module_param_cb(awdl_dp_tx, &awdl_dp_tx_ops, NULL, 0644);
MODULE_PARM_DESC(awdl_dp_tx, "Route unicast QoS Data to NDI peers (0=off, 1=cdp_tx_send_exc q0; mode 2 removed for TQM safety)");
module_param(awdl_peer_assoc, uint, 0644);
MODULE_PARM_DESC(awdl_peer_assoc, "Send WMI peer_assoc with HT/VHT 80MHz caps on awdl_peer_add (0/1, default 0)");
module_param(awdl_auto_peer, uint, 0644);
MODULE_PARM_DESC(awdl_auto_peer, "Auto-register remote NDI peer + optional peer_assoc + REO ADDBA win=64 on unicast QoS Data (0/1, default 0)");

static struct awdl_ndi_peer *awdl_peer_find_locked(uint8_t vdev_id,
\t\t\t\t\t\t   const uint8_t *mac)
{
\tunsigned int i;

\tfor (i = 0; i < AWDL_MAX_PEERS; i++) {
\t\tif (awdl_peers[i].valid &&
\t\t    awdl_peers[i].vdev_id == vdev_id &&
\t\t    !memcmp(awdl_peers[i].mac, mac, ETH_ALEN))
\t\t\treturn &awdl_peers[i];
\t}
\treturn NULL;
}

static int wma_awdl_ndi_set_raw_encap_locked(bool enable)
{
\ttp_wma_handle wma = cds_get_context(QDF_MODULE_ID_WMA);
\tvoid *soc = cds_get_context(QDF_MODULE_ID_SOC);
\tcdp_config_param_type val = { 0 };
\tunsigned long flags;
\tuint8_t id;
\tuint32_t encap;
\tQDF_STATUS status;

\tspin_lock_irqsave(&awdl_bridge_lock, flags);
\tid = awdl_bridge_id;
\tspin_unlock_irqrestore(&awdl_bridge_lock, flags);

\tif (!wma || !wma->wmi_handle || !soc || id >= wma->max_bssid ||
\t    wma->interfaces[id].type != WMI_VDEV_TYPE_NDI) {
\t\tif (!enable) {
\t\t\tWRITE_ONCE(awdl_ndi_raw_encap_active, false);
\t\t\treturn 0;
\t\t}
\t\treturn -ENODEV;
\t}

\tif (enable == READ_ONCE(awdl_ndi_raw_encap_active))
\t\treturn 0;

\tencap = enable ? htt_cmn_pkt_type_raw : htt_cmn_pkt_type_ethernet;
\tstatus = wma_vdev_set_param(wma->wmi_handle, id,
\t\t\t\t    wmi_vdev_param_tx_encap_type, encap);
\tif (QDF_IS_STATUS_ERROR(status)) {
\t\tpr_err("AWDLENCAP: wma_vdev_set_param(tx_encap=%u) vdev=%u failed status=%d\\n",
\t\t       encap, id, status);
\t\treturn -EIO;
\t}

\tval.cdp_vdev_param_tx_encap = encap;
\tstatus = cdp_txrx_set_vdev_param(soc, id, CDP_TX_ENCAP_TYPE, val);
\tif (QDF_IS_STATUS_ERROR(status))
\t\tpr_warn("AWDLENCAP: CDP_TX_ENCAP_TYPE=%u vdev=%u returned %d\\n",
\t\t\tencap, id, status);

\t/* Trigger dp_tx_update_bank_profile() on Wi-Fi 7 BE (peach_v2) TCL bank */
\tmemset(&val, 0, sizeof(val));
\tval.cdp_vdev_param_cipher_en = cdp_sec_type_none;
\tstatus = cdp_txrx_set_vdev_param(soc, id, CDP_ENABLE_CIPHER, val);
\tif (QDF_IS_STATUS_ERROR(status))
\t\tpr_warn("AWDLENCAP: CDP_ENABLE_CIPHER(none) vdev=%u returned %d\\n",
\t\t\tid, status);

\tWRITE_ONCE(awdl_ndi_raw_encap_active, enable);
\tpr_info("AWDLENCAP: vdev=%u tx_encap=%s (%u)\\n",
\t\tid, enable ? "RAW" : "ETHERNET", encap);
\treturn 0;
}

static int wma_awdl_peer_add_mac(const uint8_t *mac)
{
\ttp_wma_handle wma = cds_get_context(QDF_MODULE_ID_WMA);
\tvoid *soc = cds_get_context(QDF_MODULE_ID_SOC);
\tunsigned long flags;
\tuint8_t id;
\tunsigned int i;
\tint slot = -1;
\tQDF_STATUS status;
\tbool accepting;

\tif (!mac || !is_valid_ether_addr(mac))
\t\treturn -EINVAL;

\tmutex_lock(&awdl_peer_mutex);
\tspin_lock_irqsave(&awdl_bridge_lock, flags);
\tid = awdl_bridge_id;
\taccepting = awdl_bridge_accepting;
\tspin_unlock_irqrestore(&awdl_bridge_lock, flags);

\tif (!accepting || !wma || !soc || id >= wma->max_bssid ||
\t    wma->interfaces[id].type != WMI_VDEV_TYPE_NDI ||
\t    cds_is_driver_recovering()) {
\t\tmutex_unlock(&awdl_peer_mutex);
\t\treturn -ENODEV;
\t}

\tspin_lock_irqsave(&awdl_bridge_lock, flags);
\tif (awdl_peer_find_locked(id, mac)) {
\t\tspin_unlock_irqrestore(&awdl_bridge_lock, flags);
\t\tmutex_unlock(&awdl_peer_mutex);
\t\treturn 0;
\t}
\tfor (i = 0; i < AWDL_MAX_PEERS; i++) {
\t\tif (!awdl_peers[i].valid) {
\t\t\tslot = (int)i;
\t\t\tbreak;
\t\t}
\t}
\tspin_unlock_irqrestore(&awdl_bridge_lock, flags);

\tif (slot < 0) {
\t\tmutex_unlock(&awdl_peer_mutex);
\t\treturn -ENOSPC;
\t}

\tif (cdp_find_peer_exist_on_vdev(soc, id, (uint8_t *)mac) ||
\t    cdp_find_peer_exist(soc, WMI_PDEV_ID_SOC, (uint8_t *)mac)) {
\t\tpr_warn("AWDLPEER: %pM already exists in CDP (refusing duplicate)\\n", mac);
\t\tmutex_unlock(&awdl_peer_mutex);
\t\treturn -EEXIST;
\t}

\tstatus = wma_create_peer(wma, (uint8_t *)mac, NULL,
\t\t\t\t WMI_PEER_TYPE_NAN_DATA, id, NULL, false);
\tif (QDF_IS_STATUS_ERROR(status)) {
\t\tpr_err("AWDLPEER: wma_create_peer(%pM, vdev=%u) failed status=%d\\n",
\t\t       mac, id, status);
\t\tmutex_unlock(&awdl_peer_mutex);
\t\treturn -EIO;
\t}

\tif (!cdp_find_peer_exist_on_vdev(soc, id, (uint8_t *)mac)) {
\t\tpr_err("AWDLPEER: CDP peer missing after create for %pM vdev=%u\\n",
\t\t       mac, id);
\t\twma_remove_peer(wma, (uint8_t *)mac, id, false);
\t\tmutex_unlock(&awdl_peer_mutex);
\t\treturn -EIO;
\t}

\tcdp_peer_state_update(soc, (uint8_t *)mac, OL_TXRX_PEER_STATE_CONN);

\tif (READ_ONCE(awdl_peer_assoc)) {
\t\tstatic const uint8_t lla_rates[8] = {
\t\t\t0x0c, 0x12, 0x18, 0x24, 0x30, 0x48, 0x60, 0x6c
\t\t};
\t\tstatic const uint8_t llb_rates[4] = {
\t\t\t0x02, 0x04, 0x0b, 0x16
\t\t};
\t\ttpAddStaParams sta = kzalloc(sizeof(*sta), GFP_KERNEL);

\t\tif (sta) {
\t\t\tuint16_t freq, bw;
\t\t\ttSirNwType nw_type;
\t\t\tQDF_STATUS ast;

\t\t\tspin_lock_irqsave(&awdl_bridge_lock, flags);
\t\t\tfreq = awdl_bridge_freq;
\t\t\tspin_unlock_irqrestore(&awdl_bridge_lock, flags);
\t\t\tbw = READ_ONCE(awdl_bridge_bw_mhz);

\t\t\tsta->smesessionId = id;
\t\t\tmemcpy(sta->staMac, mac, ETH_ALEN);
\t\t\tmemcpy(sta->bssId, mac, ETH_ALEN);
\t\t\tsta->staType = STA_ENTRY_PEER;
\t\t\tsta->assocId = 1;
\t\t\tsta->listenInterval = 10;
\t\t\tsta->wmmEnabled = 1;
\t\t\tsta->htCapable = 1;
\t\t\tsta->fShortGI20Mhz = 1;
\t\t\tsta->fShortGI40Mhz = (bw >= 40);
\t\t\tsta->htLdpcCapable = 1;
\t\t\tsta->stbc_capable = 1;
\t\t\tsta->mimoPS = eSIR_HT_MIMO_PS_NO_LIMIT;
\t\t\tsta->supportedRates.supportedMCSSet[0] = 0xff;
\t\t\tsta->supportedRates.supportedMCSSet[1] = 0xff;
\t\t\tmemcpy(sta->supportedRates.llaRates, lla_rates,
\t\t\t       sizeof(lla_rates));
\t\t\tif (freq >= 5000) {
\t\t\t\tsta->vhtCapable = 1;
\t\t\t\tsta->vhtLdpcCapable = 1;
\t\t\t\tif (bw >= 80)
\t\t\t\t\tsta->ch_width = CH_WIDTH_80MHZ;
\t\t\t\telse if (bw >= 40)
\t\t\t\t\tsta->ch_width = CH_WIDTH_40MHZ;
\t\t\t\telse
\t\t\t\t\tsta->ch_width = CH_WIDTH_20MHZ;
\t\t\t\tnw_type = eSIR_11A_NW_TYPE;
\t\t\t} else {
\t\t\t\tmemcpy(sta->supportedRates.llbRates, llb_rates,
\t\t\t\t       sizeof(llb_rates));
\t\t\t\tsta->ch_width = (bw >= 40) ?
\t\t\t\t\tCH_WIDTH_40MHZ : CH_WIDTH_20MHZ;
\t\t\t\tnw_type = eSIR_11G_NW_TYPE;
\t\t\t}
\t\t\tast = wma_send_peer_assoc(wma, nw_type, sta);
\t\t\tpr_info("AWDLPEER: peer_assoc %pM freq=%u bw=%u status=%d\\n",
\t\t\t\tmac, freq, bw, ast);
\t\t\tkfree(sta);
\t\t}
\t}

\tspin_lock_irqsave(&awdl_bridge_lock, flags);
\tawdl_peers[slot].valid = true;
\tawdl_peers[slot].vdev_id = id;
\tmemcpy(awdl_peers[slot].mac, mac, ETH_ALEN);
\tatomic64_set(&awdl_peers[slot].tx_dp_ok, 0);
\tatomic64_set(&awdl_peers[slot].tx_dp_fail, 0);
\tspin_unlock_irqrestore(&awdl_bridge_lock, flags);

\tpr_info("AWDLPEER: added %pM on ndi_vdev=%u\\n", mac, id);
\tmutex_unlock(&awdl_peer_mutex);
\treturn 0;
}

static void wma_awdl_remove_peer_entry(uint8_t id, uint8_t *mac)
{
\ttp_wma_handle wma = cds_get_context(QDF_MODULE_ID_WMA);
\tvoid *soc = cds_get_context(QDF_MODULE_ID_SOC);

\tif (!wma || !soc || id >= wma->max_bssid)
\t\treturn;
\tif (wma->interfaces[id].peer_count > 0 &&
\t    cdp_find_peer_exist_on_vdev(soc, id, mac)) {
\t\twma_remove_peer(wma, mac, id, false);
\t\tpr_info("AWDLPEER: removed %pM from ndi_vdev=%u\\n", mac, id);
\t}
}

static int wma_awdl_peer_del_mac(const uint8_t *mac)
{
\tunsigned long flags;
\tuint8_t id = WLAN_INVALID_VDEV_ID;
\tuint8_t copy[ETH_ALEN];
\tbool found = false;
\tunsigned int i;

\tif (!mac || !is_valid_ether_addr(mac))
\t\treturn -EINVAL;

\tmutex_lock(&awdl_peer_mutex);
\tspin_lock_irqsave(&awdl_bridge_lock, flags);
\tfor (i = 0; i < AWDL_MAX_PEERS; i++) {
\t\tif (awdl_peers[i].valid && !memcmp(awdl_peers[i].mac, mac, ETH_ALEN)) {
\t\t\tawdl_peers[i].valid = false;
\t\t\tid = awdl_peers[i].vdev_id;
\t\t\tmemcpy(copy, awdl_peers[i].mac, ETH_ALEN);
\t\t\tfound = true;
\t\t\tbreak;
\t\t}
\t}
\tspin_unlock_irqrestore(&awdl_bridge_lock, flags);

\tif (found)
\t\twma_awdl_remove_peer_entry(id, copy);
\tmutex_unlock(&awdl_peer_mutex);
\treturn 0;
}

void wma_awdl_peer_del_all(void)
{
\tuint8_t ids[AWDL_MAX_PEERS];
\tuint8_t macs[AWDL_MAX_PEERS][ETH_ALEN];
\tunsigned long flags;
\tunsigned int i, n = 0;

\tmutex_lock(&awdl_peer_mutex);
\tspin_lock_irqsave(&awdl_bridge_lock, flags);
\tfor (i = 0; i < AWDL_MAX_PEERS; i++) {
\t\tif (awdl_peers[i].valid) {
\t\t\tids[n] = awdl_peers[i].vdev_id;
\t\t\tmemcpy(macs[n], awdl_peers[i].mac, ETH_ALEN);
\t\t\tawdl_peers[i].valid = false;
\t\t\tn++;
\t\t}
\t}
\tspin_unlock_irqrestore(&awdl_bridge_lock, flags);

\tfor (i = 0; i < n; i++)
\t\twma_awdl_remove_peer_entry(ids[i], macs[i]);
\tmutex_unlock(&awdl_peer_mutex);
}

static int awdl_peer_add_set(const char *val, const struct kernel_param *kp)
{
\tuint8_t mac[ETH_ALEN];
\tchar tmp[32];

\t(void)kp;
\tstrscpy(tmp, val, sizeof(tmp));
\tif (!mac_pton(strim(tmp), mac))
\t\treturn -EINVAL;
\treturn wma_awdl_peer_add_mac(mac);
}
static const struct kernel_param_ops awdl_peer_add_ops = {
\t.set = awdl_peer_add_set,
};
module_param_cb(awdl_peer_add, &awdl_peer_add_ops, NULL, 0200);
MODULE_PARM_DESC(awdl_peer_add, "Register remote AWDL peer as NDI firmware peer (AA:BB:CC:DD:EE:FF)");

static int awdl_peer_del_set(const char *val, const struct kernel_param *kp)
{
\tuint8_t mac[ETH_ALEN];
\tchar tmp[32], *s;

\t(void)kp;
\tstrscpy(tmp, val, sizeof(tmp));
\ts = strim(tmp);
\tif (!strcmp(s, "all")) {
\t\twma_awdl_peer_del_all();
\t\treturn 0;
\t}
\tif (!mac_pton(s, mac))
\t\treturn -EINVAL;
\treturn wma_awdl_peer_del_mac(mac);
}
static const struct kernel_param_ops awdl_peer_del_ops = {
\t.set = awdl_peer_del_set,
};
module_param_cb(awdl_peer_del, &awdl_peer_del_ops, NULL, 0200);
MODULE_PARM_DESC(awdl_peer_del, "Remove NDI firmware peer (AA:BB:CC:DD:EE:FF or 'all')");

static int awdl_peer_addba_set(const char *val, const struct kernel_param *kp)
{
\ttp_wma_handle wma = cds_get_context(QDF_MODULE_ID_WMA);
\tvoid *soc = cds_get_context(QDF_MODULE_ID_SOC);
\tuint8_t mac[ETH_ALEN];
\tchar tmp[64], mac_str[32];
\tunsigned int tid = 0, win_size = 64;
\tunsigned long flags;
\tuint8_t id;
\tint n, rc;

\t(void)kp;
\tstrscpy(tmp, val, sizeof(tmp));
\tn = sscanf(strim(tmp), "%31s %u %u", mac_str, &tid, &win_size);
\tif (n < 1 || !mac_pton(mac_str, mac) || !is_valid_ether_addr(mac))
\t\treturn -EINVAL;
\tif (tid > 7)
\t\treturn -EINVAL;
\tif (win_size < 1 || win_size > 256)
\t\treturn -EINVAL;

\tmutex_lock(&awdl_peer_mutex);
\tspin_lock_irqsave(&awdl_bridge_lock, flags);
\tid = awdl_bridge_id;
\tspin_unlock_irqrestore(&awdl_bridge_lock, flags);

\tif (!wma || !soc || id >= wma->max_bssid ||
\t    wma->interfaces[id].type != WMI_VDEV_TYPE_NDI ||
\t    !cdp_find_peer_exist_on_vdev(soc, id, mac)) {
\t\tmutex_unlock(&awdl_peer_mutex);
\t\treturn -ENOENT;
\t}

\trc = cdp_addba_requestprocess(soc, mac, id, 1, (uint16_t)tid,
\t\t\t\t      0, (uint16_t)win_size, 0);
\tpr_info("AWDLPEER: addba %pM vdev=%u tid=%u win=%u rc=%d\\n",
\t\tmac, id, tid, win_size, rc);
\tmutex_unlock(&awdl_peer_mutex);
\treturn rc;
}
static const struct kernel_param_ops awdl_peer_addba_ops = {
\t.set = awdl_peer_addba_set,
};
module_param_cb(awdl_peer_addba, &awdl_peer_addba_ops, NULL, 0200);
MODULE_PARM_DESC(awdl_peer_addba, "Trigger HW RX Block-Ack setup on NDI peer: '<MAC> <tid> <win_size>'");

static int awdl_peers_get(char *buf, const struct kernel_param *kp)
{
\tunsigned long flags;
\tunsigned int i;
\tint off = 0;

\t(void)kp;
\tspin_lock_irqsave(&awdl_bridge_lock, flags);
\tfor (i = 0; i < AWDL_MAX_PEERS && off < 900; i++) {
\t\tif (!awdl_peers[i].valid)
\t\t\tcontinue;
\t\toff += scnprintf(buf + off, 1024 - off,
\t\t\t\t "%pM vdev=%u dp_ok=%lld dp_fail=%lld\\n",
\t\t\t\t awdl_peers[i].mac, awdl_peers[i].vdev_id,
\t\t\t\t (long long)atomic64_read(&awdl_peers[i].tx_dp_ok),
\t\t\t\t (long long)atomic64_read(&awdl_peers[i].tx_dp_fail));
\t}
\tspin_unlock_irqrestore(&awdl_bridge_lock, flags);
\treturn off;
}
static const struct kernel_param_ops awdl_peers_ops = {
\t.get = awdl_peers_get,
};
module_param_cb(awdl_peers, &awdl_peers_ops, NULL, 0444);
MODULE_PARM_DESC(awdl_peers, "Registered NDI firmware peers and DP TX counters");

static int awdl_ndi_raw_encap_set(const char *val, const struct kernel_param *kp)
{
\tbool enable;
\tint rc;

\t(void)kp;
\trc = kstrtobool(val, &enable);
\tif (rc)
\t\treturn rc;
\tmutex_lock(&awdl_peer_mutex);
\trc = wma_awdl_ndi_set_raw_encap_locked(enable);
\tmutex_unlock(&awdl_peer_mutex);
\treturn rc;
}

static int awdl_ndi_raw_encap_get(char *buf, const struct kernel_param *kp)
{
\t(void)kp;
\treturn scnprintf(buf, 16, "%u\\n",
\t\t\t READ_ONCE(awdl_ndi_raw_encap_active) ? 1 : 0);
}
static const struct kernel_param_ops awdl_ndi_raw_encap_ops = {
\t.set = awdl_ndi_raw_encap_set,
\t.get = awdl_ndi_raw_encap_get,
};
module_param_cb(awdl_ndi_raw_encap, &awdl_ndi_raw_encap_ops, NULL, 0644);
MODULE_PARM_DESC(awdl_ndi_raw_encap, "Switch NDI vdev TX encap to RAW 802.11 (0/1, default 0)");

static int wma_awdl_ndi_set_raw_rx_locked(bool enable)
{
\ttp_wma_handle wma = cds_get_context(QDF_MODULE_ID_WMA);
\tvoid *soc = cds_get_context(QDF_MODULE_ID_SOC);
\tcdp_config_param_type val = { 0 };
\tunsigned long flags;
\tuint8_t id;
\tuint32_t decap;
\tQDF_STATUS status;

\tspin_lock_irqsave(&awdl_bridge_lock, flags);
\tid = awdl_bridge_id;
\tspin_unlock_irqrestore(&awdl_bridge_lock, flags);

\tif (!wma || !wma->wmi_handle || !soc || id >= wma->max_bssid ||
\t    wma->interfaces[id].type != WMI_VDEV_TYPE_NDI) {
\t\tif (!enable) {
\t\t\tWRITE_ONCE(awdl_ndi_raw_rx_active, false);
\t\t\treturn 0;
\t\t}
\t\treturn -ENODEV;
\t}

\tif (enable == READ_ONCE(awdl_ndi_raw_rx_active))
\t\treturn 0;

\tdecap = enable ? htt_cmn_pkt_type_raw : htt_cmn_pkt_type_ethernet;
\tstatus = wma_vdev_set_param(wma->wmi_handle, id,
\t\t\t\t    wmi_vdev_param_rx_decap_type, decap);
\tif (QDF_IS_STATUS_ERROR(status)) {
\t\tpr_err("AWDLRX: wma_vdev_set_param(rx_decap=%u) vdev=%u failed status=%d\\n",
\t\t       decap, id, status);
\t\treturn -EIO;
\t}

\tval.cdp_vdev_param_rx_decap = decap;
\tstatus = cdp_txrx_set_vdev_param(soc, id, CDP_RX_DECAP_TYPE, val);
\tif (QDF_IS_STATUS_ERROR(status))
\t\tpr_warn("AWDLRX: CDP_RX_DECAP_TYPE=%u vdev=%u returned %d\\n",
\t\t\tdecap, id, status);

\tWRITE_ONCE(awdl_ndi_raw_rx_active, enable);
\tpr_info("AWDLRX: vdev=%u rx_decap=%s (%u)\\n",
\t\tid, enable ? "RAW" : "ETHERNET", decap);
\treturn 0;
}

static int awdl_ndi_raw_rx_set(const char *val, const struct kernel_param *kp)
{
\tbool enable;
\tint rc;

\t(void)kp;
\trc = kstrtobool(val, &enable);
\tif (rc)
\t\treturn rc;
\tmutex_lock(&awdl_peer_mutex);
\trc = wma_awdl_ndi_set_raw_rx_locked(enable);
\tmutex_unlock(&awdl_peer_mutex);
\treturn rc;
}

static int awdl_ndi_raw_rx_get(char *buf, const struct kernel_param *kp)
{
\t(void)kp;
\treturn scnprintf(buf, 16, "%u\\n",
\t\t\t READ_ONCE(awdl_ndi_raw_rx_active) ? 1 : 0);
}
static const struct kernel_param_ops awdl_ndi_raw_rx_ops = {
\t.set = awdl_ndi_raw_rx_set,
\t.get = awdl_ndi_raw_rx_get,
};
module_param_cb(awdl_ndi_raw_rx, &awdl_ndi_raw_rx_ops, NULL, 0644);
MODULE_PARM_DESC(awdl_ndi_raw_rx, "Switch NDI vdev RX decap to RAW 802.11 (0/1, default 0)");
"""
    text = replace_once(text, old, new, "wma_awdl_bridge.h:phase3_block")

    # 2. Optional auto-peer registration + safe DP TX fast-path in awdl_bridge_worker() before WMI_MGMT_TX
    old = """\t\tpeer = awdl_get_ndi_self_peer(wma, item->vdev);"""
    new = """\t\t/* Phase 3 v7: zero-touch auto-registration of remote NDI peer
\t\t * (+ optional wma_send_peer_assoc if awdl_peer_assoc=1) + REO
\t\t * HW RX Block-Ack (tid=0 win=64) on unicast QoS Data frames.
\t\t */
\t\tif (READ_ONCE(awdl_auto_peer) &&
\t\t    data[0] == 0x88 && data[1] == 0x00 && !(data[4] & 1u)) {
\t\t\tstruct awdl_ndi_peer *ap_slot;

\t\t\tspin_lock_irqsave(&awdl_bridge_lock, flags);
\t\t\tap_slot = awdl_peer_find_locked(id, data + 4);
\t\t\tspin_unlock_irqrestore(&awdl_bridge_lock, flags);

\t\t\tif (!ap_slot &&
\t\t\t    time_after_eq(jiffies,
\t\t\t\t\t  READ_ONCE(awdl_auto_peer_fail_until))) {
\t\t\t\tint arc = wma_awdl_peer_add_mac(data + 4);

\t\t\t\tif (arc == 0) {
\t\t\t\t\tvoid *ap_soc = cds_get_context(QDF_MODULE_ID_SOC);
\t\t\t\t\tint brc = ap_soc ?
\t\t\t\t\t\tcdp_addba_requestprocess(ap_soc,
\t\t\t\t\t\t\t\t\t data + 4,
\t\t\t\t\t\t\t\t\t id, 1,
\t\t\t\t\t\t\t\t\t 0, 0,
\t\t\t\t\t\t\t\t\t 64, 0) :
\t\t\t\t\t\t-ENODEV;

\t\t\t\t\tpr_info("AWDLPEER: auto-registered %pM vdev=%u assoc=%u addba_rc=%d\\n",
\t\t\t\t\t\tdata + 4, id,
\t\t\t\t\t\tREAD_ONCE(awdl_peer_assoc), brc);
\t\t\t\t} else if (arc != -EEXIST) {
\t\t\t\t\tWRITE_ONCE(awdl_auto_peer_fail_until,
\t\t\t\t\t\t   jiffies + 5 * HZ);
\t\t\t\t}
\t\t\t}
\t\t}

\t\t/* Phase 3 fast path: submit unicast QoS Data via cdp_tx_send_exc()
\t\t * (to_fw=1) when explicitly enabled AND NDI TX encap is RAW 802.11.
\t\t * Mode 2 (cdp_tx_send, to_fw=0) removed after live TQM SSR proof.
\t\t * Falls back transparently to WMI_MGMT_TX on any failure.
\t\t */
\t\tif (READ_ONCE(awdl_dp_tx) &&
\t\t    READ_ONCE(awdl_ndi_raw_encap_active) &&
\t\t    data[0] == 0x88 && data[1] == 0x00 && !(data[4] & 1u)) {
\t\t\tstruct awdl_ndi_peer *p_slot;
\t\t\tvoid *dp_soc = cds_get_context(QDF_MODULE_ID_SOC);

\t\t\tspin_lock_irqsave(&awdl_bridge_lock, flags);
\t\t\tp_slot = awdl_peer_find_locked(id, data + 4);
\t\t\tspin_unlock_irqrestore(&awdl_bridge_lock, flags);

\t\t\tif (p_slot && dp_soc &&
\t\t\t    cdp_find_peer_exist_on_vdev(dp_soc, id, data + 4)) {
\t\t\t\tqdf_nbuf_t dp_nbuf =
\t\t\t\t\tqdf_nbuf_alloc(NULL, len + 256, 128, 4, false);

\t\t\t\tif (dp_nbuf) {
\t\t\t\t\tstruct cdp_tx_exception_metadata tx_exc = { 0 };
\t\t\t\t\tqdf_nbuf_t rem = NULL;

\t\t\t\t\tmemcpy(qdf_nbuf_put_tail(dp_nbuf, len),
\t\t\t\t\t       data, len);
\t\t\t\t\tskb_set_queue_mapping(dp_nbuf, 0);

\t\t\t\t\ttx_exc.peer_id = CDP_INVALID_PEER;
\t\t\t\t\ttx_exc.tid = 0;
\t\t\t\t\ttx_exc.tx_encap_type = htt_cmn_pkt_type_raw;
\t\t\t\t\ttx_exc.sec_type = cdp_sec_type_none;
\t\t\t\t\trem = cdp_tx_send_exc(dp_soc, id, dp_nbuf,
\t\t\t\t\t\t\t      &tx_exc);
\t\t\t\t\tif (!rem) {
\t\t\t\t\t\tcds_packet_free(buf);
\t\t\t\t\t\tatomic64_inc(&awdl_tx_dp_ok);
\t\t\t\t\t\tatomic64_inc(&p_slot->tx_dp_ok);
\t\t\t\t\t\tatomic64_inc(&awdl_tx_submitted);
\t\t\t\t\t\tatomic64_inc(&awdl_tx_completed);
\t\t\t\t\t\tif (nfol) {
\t\t\t\t\t\t\tatomic64_inc(&awdl_tx_amsdu_frames);
\t\t\t\t\t\t\tawdl_agg_settle(fol, nfol, true);
\t\t\t\t\t\t}
\t\t\t\t\t\tconsume_skb(item->skb);
\t\t\t\t\t\twlan_objmgr_vdev_release_ref(item->vdev,
\t\t\t\t\t\t\t\t\t    WLAN_MGMT_NB_ID);
\t\t\t\t\t\tkfree(item);
\t\t\t\t\t\tawdl_bridge_done();
\t\t\t\t\t\tcontinue;
\t\t\t\t\t}
\t\t\t\t\tqdf_nbuf_free(rem);
\t\t\t\t\tatomic64_inc(&awdl_tx_dp_fail);
\t\t\t\t\tatomic64_inc(&p_slot->tx_dp_fail);
\t\t\t\t}
\t\t\t}
\t\t}

\t\tpeer = awdl_get_ndi_self_peer(wma, item->vdev);"""
    text = replace_once(text, old, new, "wma_awdl_bridge.h:dp_tx_fast_path")

    # 3. Clean up RAW encap & all NDI peers in wma_awdl_bridge_stop() BEFORE NDI destroy
    old = """\twma_awdl_rx_filter_clear(id);

\tspin_lock_irqsave(&awdl_bridge_lock, flags);"""
    new = """\twma_awdl_rx_filter_clear(id);
\tmutex_lock(&awdl_peer_mutex);
\twma_awdl_ndi_set_raw_encap_locked(false);
\twma_awdl_ndi_set_raw_rx_locked(false);
\tmutex_unlock(&awdl_peer_mutex);
\twma_awdl_peer_del_all();

\tspin_lock_irqsave(&awdl_bridge_lock, flags);"""
    text = replace_once(text, old, new, "wma_awdl_bridge.h:stop_cleanup")

    # 4. Add dp_ok/dp_fail telemetry and enlarge buffers
    old = """\tscnprintf(buf, len,
\t\t  "tx_acc=%lld tx_sub=%lld tx_cmp=%lld tx_drop=%lld tx_pend=%lld tx_amsdu=%lld ucast=%lld mcast=%lld fast_ack=%lld tx_st=%lld rx_flt=%u/%u(%d)",
\t\t  (long long)atomic64_read(&awdl_tx_accepted),
\t\t  (long long)atomic64_read(&awdl_tx_submitted),
\t\t  (long long)atomic64_read(&awdl_tx_completed),
\t\t  (long long)atomic64_read(&awdl_tx_dropped),
\t\t  (long long)atomic64_read(&awdl_tx_pending),
\t\t  (long long)atomic64_read(&awdl_tx_amsdu_frames),
\t\t  (long long)atomic64_read(&awdl_tx_ucast),
\t\t  (long long)atomic64_read(&awdl_tx_mcast),
\t\t  (long long)atomic64_read(&awdl_tx_fast_ack),
\t\t  (long long)atomic64_read(&awdl_tx_last_status),
\t\t  rx_armed, rx_active, rx_reply);
}

static int awdl_tx_stats_get(char *buf, const struct kernel_param *kp)
{
\tchar tmp[320];

\t(void)kp;
\twma_awdl_bridge_get_stats(tmp, sizeof(tmp));
\treturn scnprintf(buf, 384, "%s\\n", tmp);
}"""
    new = """\tscnprintf(buf, len,
\t\t  "tx_acc=%lld tx_sub=%lld tx_cmp=%lld tx_drop=%lld tx_pend=%lld tx_amsdu=%lld ucast=%lld mcast=%lld fast_ack=%lld dp_ok=%lld dp_fail=%lld tx_st=%lld rx_flt=%u/%u(%d)",
\t\t  (long long)atomic64_read(&awdl_tx_accepted),
\t\t  (long long)atomic64_read(&awdl_tx_submitted),
\t\t  (long long)atomic64_read(&awdl_tx_completed),
\t\t  (long long)atomic64_read(&awdl_tx_dropped),
\t\t  (long long)atomic64_read(&awdl_tx_pending),
\t\t  (long long)atomic64_read(&awdl_tx_amsdu_frames),
\t\t  (long long)atomic64_read(&awdl_tx_ucast),
\t\t  (long long)atomic64_read(&awdl_tx_mcast),
\t\t  (long long)atomic64_read(&awdl_tx_fast_ack),
\t\t  (long long)atomic64_read(&awdl_tx_dp_ok),
\t\t  (long long)atomic64_read(&awdl_tx_dp_fail),
\t\t  (long long)atomic64_read(&awdl_tx_last_status),
\t\t  rx_armed, rx_active, rx_reply);
}

static int awdl_tx_stats_get(char *buf, const struct kernel_param *kp)
{
\tchar tmp[448];

\t(void)kp;
\twma_awdl_bridge_get_stats(tmp, sizeof(tmp));
\treturn scnprintf(buf, 512, "%s\\n", tmp);
}"""
    text = replace_once(text, old, new, "wma_awdl_bridge.h:stats_dp")

    path.write_text(text, encoding="utf-8", newline="\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("qcacld_dir", type=Path)
    args = ap.parse_args()
    qcacld = args.qcacld_dir.resolve()

    patch_awdl_api(qcacld / "core/hdd/inc/wlan_awdl_api.h")
    patch_hdd_awdl(qcacld / "core/hdd/src/wlan_hdd_awdl.h")
    patch_wma_bridge(qcacld / "core/wma/src/wma_awdl_bridge.h")
    print("Phase 3 NDI peer & DP TX patches applied cleanly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
