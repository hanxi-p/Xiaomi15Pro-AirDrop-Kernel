#!/usr/bin/env python3
"""Apply Phase 1 Turbo AWDL upgrades on top of post-0001 qcacld-3.0 tree.

Asserts every exact anchor match so upstream drift fails loudly instead of
silently producing a broken patch. Optionally writes `git diff` to --patch-out.
"""
import argparse
import subprocess
import sys
from pathlib import Path


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"[{label}] expected 1 occurrence of anchor, found {count}:\n{old!r}")
    return text.replace(old, new, 1)


def patch_awdl_api(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    old = "int wma_awdl_bridge_set_freq(uint16_t freq);\n"
    new = (
        "int wma_awdl_bridge_set_freq(uint16_t freq);\n"
        "int wma_awdl_bridge_set_bw(uint16_t bw_mhz);\n"
    )
    text = replace_once(text, old, new, "wlan_awdl_api.h:set_bw")
    path.write_text(text, encoding="utf-8", newline="\n")


def patch_hdd_awdl(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    # 1. Add hdd_awdl_bw_mhz runtime state (defaults to safe 20 MHz)
    old = (
        "static uint32_t hdd_awdl_freq_mhz = 2437; "
        "/* Default AWDL social channel 6 (2.4 GHz DBS with 5 GHz STA) */\n"
    )
    new = old + "static uint32_t hdd_awdl_bw_mhz = 20; /* Runtime monitor BW: 20/40/80 MHz */\n"
    text = replace_once(text, old, new, "wlan_hdd_awdl.h:bw_state")

    # 2. Extend channel shortcuts and add BW resolver + apply helper with 20 MHz fallback
    old = """static uint32_t hdd_awdl_normalize_freq(uint32_t val)
{
\tswitch (val) {
\tcase 6:   return 2437;
\tcase 44:  return 5220;
\tcase 149: return 5745;
\tdefault:
\t\tif ((val >= 2412 && val <= 2484) ||
\t\t    (val >= 5180 && val <= 5885))
\t\t\treturn val;
\t\treturn 0;
\t}
}"""
    new = """static uint32_t hdd_awdl_normalize_freq(uint32_t val)
{
\tswitch (val) {
\tcase 6:   return 2437;
\tcase 36:  return 5180;
\tcase 40:  return 5200;
\tcase 44:  return 5220;
\tcase 48:  return 5240;
\tcase 149: return 5745;
\tcase 153: return 5765;
\tcase 157: return 5785;
\tcase 161: return 5805;
\tdefault:
\t\tif ((val >= 2412 && val <= 2484) ||
\t\t    (val >= 5180 && val <= 5885))
\t\t\treturn val;
\t\treturn 0;
\t}
}

static void hdd_awdl_resolve_bw(uint32_t freq, uint32_t req_bw,
\t\t\t\tenum phy_ch_width *out_width,
\t\t\t\tuint16_t *out_bw_mhz)
{
\tif (freq < 3000) {
\t\tif (req_bw >= 40) {
\t\t\t*out_width = CH_WIDTH_40MHZ;
\t\t\t*out_bw_mhz = 40;
\t\t} else {
\t\t\t*out_width = CH_WIDTH_20MHZ;
\t\t\t*out_bw_mhz = 20;
\t\t}
\t} else if (freq >= 5000) {
\t\tif (req_bw >= 80) {
\t\t\t*out_width = CH_WIDTH_80MHZ;
\t\t\t*out_bw_mhz = 80;
\t\t} else if (req_bw >= 40) {
\t\t\t*out_width = CH_WIDTH_40MHZ;
\t\t\t*out_bw_mhz = 40;
\t\t} else {
\t\t\t*out_width = CH_WIDTH_20MHZ;
\t\t\t*out_bw_mhz = 20;
\t\t}
\t} else {
\t\t*out_width = CH_WIDTH_20MHZ;
\t\t*out_bw_mhz = 20;
\t}
}

static int hdd_awdl_apply_mon_chan(struct hdd_adapter *mon,
\t\t\t\t   uint32_t freq, uint32_t req_bw)
{
\tstruct hdd_monitor_ctx *ctx;
\tstruct wlan_channel *des_chan;
\tenum phy_ch_width width;
\tuint16_t eff_bw;
\tint ret;

\tif (!mon)
\t\treturn -ENODEV;
\tctx = WLAN_HDD_GET_MONITOR_CTX_PTR(mon->deflink);
\tif (!ctx)
\t\treturn -ENODEV;

\thdd_awdl_resolve_bw(freq, req_bw, &width, &eff_bw);

\t/* Avoid Qualcomm stock wlan_hdd_set_mon_chan() bug: when (freq, bw) is
\t * already active, the loop hits `continue` with status=QDF_STATUS_E_INVAL
\t * (-22), falsely triggering our 20 MHz fallback.
\t */
\tif (mon->deflink->vdev &&
\t    QDF_IS_STATUS_SUCCESS(wlan_vdev_is_up_active_state(mon->deflink->vdev))) {
\t\tdes_chan = wlan_vdev_mlme_get_des_chan(mon->deflink->vdev);
\t\tif (des_chan && des_chan->ch_freq == freq &&
\t\t    des_chan->ch_width == width) {
\t\t\tctx->freq = freq;
\t\t\tctx->bandwidth = width;
\t\t\tctx->phy_mode = hdd_cfg_xlate_to_csr_phy_mode(
\t\t\t\tfreq >= 5000 ? eHDD_DOT11_MODE_11ac : eHDD_DOT11_MODE_11n);
\t\t\tWRITE_ONCE(hdd_awdl_freq_mhz, freq);
\t\t\tWRITE_ONCE(hdd_awdl_bw_mhz, eff_bw);
\t\t\twma_awdl_bridge_set_freq((uint16_t)freq);
\t\t\twma_awdl_bridge_set_bw(eff_bw);
\t\t\treturn 0;
\t\t}
\t}

\tctx->freq = freq;
\tctx->bandwidth = width;
\tctx->phy_mode = hdd_cfg_xlate_to_csr_phy_mode(
\t\tfreq >= 5000 ? eHDD_DOT11_MODE_11ac : eHDD_DOT11_MODE_11n);
\tret = wlan_hdd_set_mon_chan(mon);
\tif (ret && eff_bw > 20) {
\t\tpr_warn("AWDL: set_mon_chan freq=%u bw=%u failed (%d), falling back to 20MHz\\n",
\t\t\tfreq, eff_bw, ret);
\t\tctx->bandwidth = CH_WIDTH_20MHZ;
\t\teff_bw = 20;
\t\tret = wlan_hdd_set_mon_chan(mon);
\t}
\tif (!ret) {
\t\tWRITE_ONCE(hdd_awdl_freq_mhz, freq);
\t\tWRITE_ONCE(hdd_awdl_bw_mhz, eff_bw);
\t\twma_awdl_bridge_set_bw(eff_bw);
\t\tpr_info("AWDL: applied mon chan freq=%u bw=%u phy=%s\\n",
\t\t\tfreq, eff_bw, freq >= 5000 ? "11ac" : "11n");
\t}
\treturn ret;
}"""
    text = replace_once(text, old, new, "wlan_hdd_awdl.h:helpers")

    # 3. Use hdd_awdl_apply_mon_chan in hdd_awdl_on_mon_open
    old = """\tctx = WLAN_HDD_GET_MONITOR_CTX_PTR(adapter->deflink);
\tif (ctx) {
\t\tctx->freq = freq;
\t\tctx->bandwidth = CH_WIDTH_20MHZ;
\t\tctx->phy_mode = hdd_cfg_xlate_to_csr_phy_mode(eHDD_DOT11_MODE_11n);
\t\tret = wlan_hdd_set_mon_chan(adapter);
\t\tif (ret)
\t\t\tpr_err("AWDL: initial set_mon_chan freq=%u failed (%d)\\n",
\t\t\t       freq, ret);
\t}"""
    new = """\tctx = WLAN_HDD_GET_MONITOR_CTX_PTR(adapter->deflink);
\tif (ctx) {
\t\tret = hdd_awdl_apply_mon_chan(adapter, freq,
\t\t\t\t\t      READ_ONCE(hdd_awdl_bw_mhz));
\t\tif (ret)
\t\t\tpr_err("AWDL: initial set_mon_chan freq=%u failed (%d)\\n",
\t\t\t       freq, ret);
\t}"""
    text = replace_once(text, old, new, "wlan_hdd_awdl.h:on_mon_open")

    # 4. Use hdd_awdl_apply_mon_chan in hdd_awdl_freq_set
    old = """\tstruct hdd_monitor_ctx *ctx;
\tstruct osif_vdev_sync *sync;
\tint ret;"""
    new = """\tstruct osif_vdev_sync *sync;
\tint ret;"""
    text = replace_once(text, old, new, "wlan_hdd_awdl.h:freq_set_vars")

    old = """\t\tif (!ret) {
\t\t\tctx = WLAN_HDD_GET_MONITOR_CTX_PTR(mon->deflink);
\t\t\tif (ctx) {
\t\t\t\tctx->freq = freq;
\t\t\t\tctx->bandwidth = CH_WIDTH_20MHZ;
\t\t\t\tret = wlan_hdd_set_mon_chan(mon);
\t\t\t}
\t\t\tosif_vdev_sync_trans_stop(sync);
\t\t}"""
    new = """\t\tif (!ret) {
\t\t\tret = hdd_awdl_apply_mon_chan(mon, freq,
\t\t\t\t\t\t      READ_ONCE(hdd_awdl_bw_mhz));
\t\t\tosif_vdev_sync_trans_stop(sync);
\t\t}"""
    text = replace_once(text, old, new, "wlan_hdd_awdl.h:freq_set_body")

    # 5. Add awdl_bw module parameter right after awdl_freq
    old = """module_param_cb(awdl_freq, &hdd_awdl_freq_ops, NULL, 0644);
MODULE_PARM_DESC(awdl_freq, "AWDL operating frequency in MHz (or social channel 6/44/149, default 5745)");"""
    new = """module_param_cb(awdl_freq, &hdd_awdl_freq_ops, NULL, 0644);
MODULE_PARM_DESC(awdl_freq, "AWDL operating frequency in MHz (or channel 6/36/40/44/48/149/153/157/161)");

/* Module parameter: awdl_bw (20/40/80 MHz) */
static int hdd_awdl_bw_set(const char *val, const struct kernel_param *kp)
{
\tunsigned int bw;
\tstruct hdd_adapter *mon;
\tstruct osif_vdev_sync *sync;
\tint ret = 0;

\t(void)kp;
\tret = kstrtouint(val, 0, &bw);
\tif (ret)
\t\treturn ret;
\tif (bw != 20 && bw != 40 && bw != 80)
\t\treturn -EINVAL;

\tmutex_lock(&hdd_awdl_lock);
\tWRITE_ONCE(hdd_awdl_bw_mhz, bw);
\tmon = hdd_awdl_mon_adapter;
\tif (mon && test_bit(DEVICE_IFACE_OPENED, &mon->event_flags)) {
\t\tret = osif_vdev_sync_trans_start_wait(mon->dev, &sync);
\t\tif (!ret) {
\t\t\tret = hdd_awdl_apply_mon_chan(mon,
\t\t\t\t\t\t      READ_ONCE(hdd_awdl_freq_mhz),
\t\t\t\t\t\t      bw);
\t\t\tosif_vdev_sync_trans_stop(sync);
\t\t}
\t} else {
\t\twma_awdl_bridge_set_bw((uint16_t)bw);
\t}
\tmutex_unlock(&hdd_awdl_lock);
\treturn ret;
}

static int hdd_awdl_bw_get(char *buf, const struct kernel_param *kp)
{
\t(void)kp;
\treturn scnprintf(buf, 16, "%u\\n", READ_ONCE(hdd_awdl_bw_mhz));
}
static const struct kernel_param_ops hdd_awdl_bw_ops = {
\t.set = hdd_awdl_bw_set, .get = hdd_awdl_bw_get,
};
module_param_cb(awdl_bw, &hdd_awdl_bw_ops, NULL, 0644);
MODULE_PARM_DESC(awdl_bw, "AWDL monitor bandwidth in MHz (20/40/80, default 20; auto-fallback to 20)");

/* Module parameter: awdl_chan_bw ("<freq_or_ch> <bw>") for atomic single-WMI switch */
static int hdd_awdl_chan_bw_set(const char *val, const struct kernel_param *kp)
{
\tunsigned int raw_freq = 0, bw = 20;
\tuint32_t freq;
\tstruct hdd_adapter *mon;
\tstruct osif_vdev_sync *sync;
\tint n, ret = 0;

\t(void)kp;
\tn = sscanf(val, "%u %u", &raw_freq, &bw);
\tif (n < 1)
\t\treturn -EINVAL;
\tif (n == 1)
\t\tbw = READ_ONCE(hdd_awdl_bw_mhz);
\tif (bw != 20 && bw != 40 && bw != 80)
\t\treturn -EINVAL;
\tfreq = hdd_awdl_normalize_freq(raw_freq);
\tif (!freq)
\t\treturn -EINVAL;

\tmutex_lock(&hdd_awdl_lock);
\tmon = hdd_awdl_mon_adapter;
\tif (mon && test_bit(DEVICE_IFACE_OPENED, &mon->event_flags)) {
\t\tret = osif_vdev_sync_trans_start_wait(mon->dev, &sync);
\t\tif (!ret) {
\t\t\tret = hdd_awdl_apply_mon_chan(mon, freq, bw);
\t\t\tosif_vdev_sync_trans_stop(sync);
\t\t}
\t} else {
\t\tWRITE_ONCE(hdd_awdl_freq_mhz, freq);
\t\tWRITE_ONCE(hdd_awdl_bw_mhz, bw);
\t\twma_awdl_bridge_set_freq((uint16_t)freq);
\t\twma_awdl_bridge_set_bw((uint16_t)bw);
\t}
\tmutex_unlock(&hdd_awdl_lock);
\treturn ret;
}

static int hdd_awdl_chan_bw_get(char *buf, const struct kernel_param *kp)
{
\t(void)kp;
\treturn scnprintf(buf, 32, "%u %u\\n",
\t\t\t READ_ONCE(hdd_awdl_freq_mhz),
\t\t\t READ_ONCE(hdd_awdl_bw_mhz));
}
static const struct kernel_param_ops hdd_awdl_chan_bw_ops = {
\t.set = hdd_awdl_chan_bw_set, .get = hdd_awdl_chan_bw_get,
};
module_param_cb(awdl_chan_bw, &hdd_awdl_chan_bw_ops, NULL, 0644);
MODULE_PARM_DESC(awdl_chan_bw, "Atomic AWDL channel and bandwidth switch: '<freq_or_ch> <20|40|80>'");"""
    text = replace_once(text, old, new, "wlan_hdd_awdl.h:awdl_bw")

    # 6. Extend awdl_status buffer and include bw=%u
    old = """static int hdd_awdl_status_get(char *buf, const struct kernel_param *kp)
{
\tchar stats[224];"""
    new = """static int hdd_awdl_status_get(char *buf, const struct kernel_param *kp)
{
\tchar stats[320];"""
    text = replace_once(text, old, new, "wlan_hdd_awdl.h:status_buf")

    old = """\treturn scnprintf(buf, 512,
\t\t\t "enabled=%u mon=%s up=%u mon_vdev=%d ndi_vdev=%d freq=%u mac=%pM %s\\n",
\t\t\t READ_ONCE(hdd_awdl_enabled) ? 1 : 0,
\t\t\t mon_name, mon_up ? 1 : 0, mon_vdev, ndi_vdev,
\t\t\t READ_ONCE(hdd_awdl_freq_mhz), hdd_awdl_mac_addr, stats);"""
    new = """\treturn scnprintf(buf, 512,
\t\t\t "enabled=%u mon=%s up=%u mon_vdev=%d ndi_vdev=%d freq=%u bw=%u mac=%pM %s\\n",
\t\t\t READ_ONCE(hdd_awdl_enabled) ? 1 : 0,
\t\t\t mon_name, mon_up ? 1 : 0, mon_vdev, ndi_vdev,
\t\t\t READ_ONCE(hdd_awdl_freq_mhz), READ_ONCE(hdd_awdl_bw_mhz),
\t\t\t hdd_awdl_mac_addr, stats);"""
    text = replace_once(text, old, new, "wlan_hdd_awdl.h:status_fmt")

    path.write_text(text, encoding="utf-8", newline="\n")


def patch_wma_bridge(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    # 1. Raise hard A-MSDU cap from 5 to 8
    text = replace_once(
        text,
        "#define AWDL_AGG_HARD_MAX\t5u\n",
        "#define AWDL_AGG_HARD_MAX\t8u\n",
        "wma_awdl_bridge.h:agg_max",
    )

    # 2. Add new runtime parameters
    old = "static unsigned int awdl_rate_mbps = 6;\n"
    new = (
        "static unsigned int awdl_rate_mbps = 6;\n"
        "static unsigned int awdl_mcast_rate_mbps = 6;\n"
        "static unsigned int awdl_amsdu_min_bytes = 256;\n"
        "static bool awdl_tx_bw_auto = true;\n"
    )
    text = replace_once(text, old, new, "wma_awdl_bridge.h:params_decl")

    old = 'MODULE_PARM_DESC(awdl_rate_mbps, "AWDL QoS Data OFDM rate (6..54 Mbps, default 6)");\n'
    new = (
        'MODULE_PARM_DESC(awdl_rate_mbps, "AWDL unicast QoS Data OFDM rate (6..54 Mbps, default 6)");\n'
        "module_param_cb(awdl_mcast_rate_mbps, &awdl_rate_ops, &awdl_mcast_rate_mbps, 0644);\n"
        'MODULE_PARM_DESC(awdl_mcast_rate_mbps, "AWDL multicast/broadcast QoS Data OFDM rate (6..54 Mbps, default 6)");\n'
        "module_param(awdl_amsdu_min_bytes, uint, 0644);\n"
        'MODULE_PARM_DESC(awdl_amsdu_min_bytes, "Min MSDU bytes eligible for A-MSDU collect window (default 256)");\n'
        "module_param(awdl_tx_bw_auto, bool, 0644);\n"
        'MODULE_PARM_DESC(awdl_tx_bw_auto, "Auto-select 40/80 MHz TX bw_mask matching monitor bandwidth (default 1)");\n'
    )
    text = replace_once(text, old, new, "wma_awdl_bridge.h:params_reg")

    # 3. Update A-MSDU max description to reflect 1..8
    text = replace_once(
        text,
        'MODULE_PARM_DESC(awdl_amsdu_max, "AWDL A-MSDU max subframes (1..5)");',
        'MODULE_PARM_DESC(awdl_amsdu_max, "AWDL A-MSDU max subframes (1..8)");',
        "wma_awdl_bridge.h:amsdu_max_desc",
    )

    # 4. Generalize rateid helper for both unicast & multicast rates
    old = """static enum rateid awdl_rate_id(void)
{
\tswitch (READ_ONCE(awdl_rate_mbps)) {
\tcase 9:  return RATEID_9MBPS;
\tcase 12: return RATEID_12MBPS;
\tcase 18: return RATEID_18MBPS;
\tcase 24: return RATEID_24MBPS;
\tcase 36: return RATEID_36MBPS;
\tcase 48: return RATEID_48MBPS;
\tcase 54: return RATEID_54MBPS;
\tdefault: return RATEID_6MBPS;
\t}
}"""
    new = """static enum rateid awdl_rate_id_from_mbps(unsigned int mbps)
{
\tswitch (mbps) {
\tcase 9:  return RATEID_9MBPS;
\tcase 12: return RATEID_12MBPS;
\tcase 18: return RATEID_18MBPS;
\tcase 24: return RATEID_24MBPS;
\tcase 36: return RATEID_36MBPS;
\tcase 48: return RATEID_48MBPS;
\tcase 54: return RATEID_54MBPS;
\tdefault: return RATEID_6MBPS;
\t}
}

static enum rateid awdl_rate_id(void)
{
\treturn awdl_rate_id_from_mbps(READ_ONCE(awdl_rate_mbps));
}"""
    text = replace_once(text, old, new, "wma_awdl_bridge.h:rate_helper")

    # 5. Add awdl_bridge_bw_mhz and new atomic counters
    old = "static uint16_t awdl_bridge_freq;\n"
    new = (
        "static uint16_t awdl_bridge_freq;\n"
        "static uint16_t awdl_bridge_bw_mhz = 20;\n"
    )
    text = replace_once(text, old, new, "wma_awdl_bridge.h:bw_state")

    old = "static atomic64_t awdl_tx_last_status = ATOMIC64_INIT(-1);\n"
    new = (
        "static atomic64_t awdl_tx_last_status = ATOMIC64_INIT(-1);\n"
        "static atomic64_t awdl_tx_ucast = ATOMIC64_INIT(0);\n"
        "static atomic64_t awdl_tx_mcast = ATOMIC64_INIT(0);\n"
        "static atomic64_t awdl_tx_fast_ack = ATOMIC64_INIT(0);\n"
    )
    text = replace_once(text, old, new, "wma_awdl_bridge.h:counters")

    # 6. Split unicast vs multicast TX rate/PHY and apply auto BW mask
    old = """\t\tif (data[0] == 0x88 && data[1] == 0x00) {
\t\t\tunsigned int phy = READ_ONCE(awdl_phy);

\t\t\tmgmt.tx_params_valid = true;
\t\t\twma_update_tx_send_params(&mgmt.tx_param, awdl_rate_id());
\t\t\tmgmt.tx_param.frame_type = WMA_TX_SEND_DATA_TYPE;
\t\t\tmgmt.tx_param.retry_limit = item->attempts;
\t\t\tmgmt.tx_param.bw_mask = BIT(2); /* 20 MHz */
\t\t\tif (phy) {
\t\t\t\tmgmt.tx_param.preamble_type = BIT(phy);
\t\t\t\tmgmt.tx_param.mcs_mask = BIT(READ_ONCE(awdl_mcs));
\t\t\t\tmgmt.tx_param.nss_mask =
\t\t\t\t\tBIT(READ_ONCE(awdl_nss) == 2 ? 1 : 0);
\t\t\t}
\t\t}"""
    new = """\t\tif (data[0] == 0x88 && data[1] == 0x00) {
\t\t\tbool is_ucast = !(data[4] & 1u);

\t\t\tmgmt.tx_params_valid = true;
\t\t\tif (is_ucast) {
\t\t\t\tunsigned int phy = READ_ONCE(awdl_phy);
\t\t\t\tuint16_t bw = READ_ONCE(awdl_bridge_bw_mhz);

\t\t\t\tatomic64_inc(&awdl_tx_ucast);
\t\t\t\twma_update_tx_send_params(&mgmt.tx_param, awdl_rate_id());
\t\t\t\tmgmt.tx_param.frame_type = WMA_TX_SEND_DATA_TYPE;
\t\t\t\tmgmt.tx_param.retry_limit = item->attempts;
\t\t\t\tmgmt.tx_param.bw_mask = BIT(2); /* 20 MHz */
\t\t\t\tif (phy) {
\t\t\t\t\tmgmt.tx_param.preamble_type = BIT(phy);
\t\t\t\t\tmgmt.tx_param.mcs_mask = BIT(READ_ONCE(awdl_mcs));
\t\t\t\t\tmgmt.tx_param.nss_mask =
\t\t\t\t\t\tBIT(READ_ONCE(awdl_nss) == 2 ? 1 : 0);
\t\t\t\t\tif (READ_ONCE(awdl_tx_bw_auto)) {
\t\t\t\t\t\tif (phy == 3 && item->freq >= 5000 && bw >= 80)
\t\t\t\t\t\t\tmgmt.tx_param.bw_mask = BIT(4); /* 80 MHz */
\t\t\t\t\t\telse if (bw >= 40)
\t\t\t\t\t\t\tmgmt.tx_param.bw_mask = BIT(3); /* 40 MHz */
\t\t\t\t\t}
\t\t\t\t}
\t\t\t} else {
\t\t\t\tatomic64_inc(&awdl_tx_mcast);
\t\t\t\twma_update_tx_send_params(
\t\t\t\t\t&mgmt.tx_param,
\t\t\t\t\tawdl_rate_id_from_mbps(READ_ONCE(awdl_mcast_rate_mbps)));
\t\t\t\tmgmt.tx_param.frame_type = WMA_TX_SEND_DATA_TYPE;
\t\t\t\tmgmt.tx_param.retry_limit = item->attempts;
\t\t\t\tmgmt.tx_param.bw_mask = BIT(2); /* 20 MHz OFDM */
\t\t\t}
\t\t}"""
    text = replace_once(text, old, new, "wma_awdl_bridge.h:tx_split")

    # 7. Add wma_awdl_bridge_set_bw right after wma_awdl_bridge_set_freq
    old = """int wma_awdl_bridge_set_freq(uint16_t freq)
{
\tunsigned long flags;

\tif (!freq)
\t\treturn -EINVAL;
\tspin_lock_irqsave(&awdl_bridge_lock, flags);
\tawdl_bridge_freq = freq;
\tspin_unlock_irqrestore(&awdl_bridge_lock, flags);
\treturn 0;
}"""
    new = old + """

int wma_awdl_bridge_set_bw(uint16_t bw_mhz)
{
\tif (bw_mhz != 20 && bw_mhz != 40 && bw_mhz != 80)
\t\treturn -EINVAL;
\tWRITE_ONCE(awdl_bridge_bw_mhz, bw_mhz);
\treturn 0;
}"""
    text = replace_once(text, old, new, "wma_awdl_bridge.h:set_bw_fn")

    # 8. Fast-ACK bypass for small unicast MSDUs in wma_awdl_bridge_xmit
    old = """\tif (is_qos_data && is_unicast &&
\t    (len - AWDL_AGG_QOS_HDR) <= AWDL_AGG_MAX_MSDU) {
\t\titem->agg.eligible = 1;
\t\tmemcpy(item->agg.ra, hdr + 4, 6);
\t\tmemcpy(item->agg.ta, hdr + 10, 6);
\t\titem->agg.qos[0] = hdr[24];
\t\titem->agg.qos[1] = hdr[25];
\t\titem->agg.msdu_len = (uint16_t)(len - AWDL_AGG_QOS_HDR);
\t}"""
    new = """\tif (is_qos_data && is_unicast &&
\t    (len - AWDL_AGG_QOS_HDR) <= AWDL_AGG_MAX_MSDU) {
\t\tunsigned int mlen = len - AWDL_AGG_QOS_HDR;

\t\tif (mlen >= READ_ONCE(awdl_amsdu_min_bytes)) {
\t\t\titem->agg.eligible = 1;
\t\t\tmemcpy(item->agg.ra, hdr + 4, 6);
\t\t\tmemcpy(item->agg.ta, hdr + 10, 6);
\t\t\titem->agg.qos[0] = hdr[24];
\t\t\titem->agg.qos[1] = hdr[25];
\t\t\titem->agg.msdu_len = (uint16_t)mlen;
\t\t} else {
\t\t\tatomic64_inc(&awdl_tx_fast_ack);
\t\t}
\t}"""
    text = replace_once(text, old, new, "wma_awdl_bridge.h:fast_ack")

    # 9. Print new telemetry counters in stats and enlarge buffer
    old = """\tscnprintf(buf, len,
\t\t  "tx_acc=%lld tx_sub=%lld tx_cmp=%lld tx_drop=%lld tx_pend=%lld tx_amsdu=%lld tx_st=%lld rx_flt=%u/%u(%d)",
\t\t  (long long)atomic64_read(&awdl_tx_accepted),
\t\t  (long long)atomic64_read(&awdl_tx_submitted),
\t\t  (long long)atomic64_read(&awdl_tx_completed),
\t\t  (long long)atomic64_read(&awdl_tx_dropped),
\t\t  (long long)atomic64_read(&awdl_tx_pending),
\t\t  (long long)atomic64_read(&awdl_tx_amsdu_frames),
\t\t  (long long)atomic64_read(&awdl_tx_last_status),
\t\t  rx_armed, rx_active, rx_reply);
}

static int awdl_tx_stats_get(char *buf, const struct kernel_param *kp)
{
\tchar tmp[224];

\t(void)kp;
\twma_awdl_bridge_get_stats(tmp, sizeof(tmp));
\treturn scnprintf(buf, 256, "%s\\n", tmp);
}"""
    new = """\tscnprintf(buf, len,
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
    text = replace_once(text, old, new, "wma_awdl_bridge.h:stats")

    path.write_text(text, encoding="utf-8", newline="\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("qcacld_dir", type=Path)
    ap.add_argument("--patch-out", type=Path)
    args = ap.parse_args()

    qcacld = args.qcacld_dir.resolve()
    patch_awdl_api(qcacld / "core/hdd/inc/wlan_awdl_api.h")
    patch_hdd_awdl(qcacld / "core/hdd/src/wlan_hdd_awdl.h")
    patch_wma_bridge(qcacld / "core/wma/src/wma_awdl_bridge.h")
    print("Phase 1 Turbo patches applied cleanly.")

    if args.patch_out:
        args.patch_out.parent.mkdir(parents=True, exist_ok=True)
        # Include newly added files (from patch 0001) only via diff of modified files vs clean 0001 state
        res = subprocess.run(
            ["git", "-C", str(qcacld), "diff", "--no-color",
             "--",
             "core/hdd/inc/wlan_awdl_api.h",
             "core/hdd/src/wlan_hdd_awdl.h",
             "core/wma/src/wma_awdl_bridge.h"],
            capture_output=True, text=True, check=False,
        )
        # Because those 3 files are untracked (created by patch 0001), git diff won't list them unless intent-to-add
        if not res.stdout.strip():
            # Fallback: write a note if untracked
            args.patch_out.write_text(
                "# Phase 1 Turbo files were untracked in git; re-run with git add -N if diff desired.\n",
                encoding="utf-8", newline="\n",
            )
        else:
            args.patch_out.write_text(res.stdout, encoding="utf-8", newline="\n")
        print(f"Wrote patch to {args.patch_out} ({args.patch_out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
