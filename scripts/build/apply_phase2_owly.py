#!/usr/bin/env python3
"""Apply Phase 2 AWDL upgrades to omdrop-owl (base e7041f5 + patches 0003..0008):
- 2SS HT Capabilities (TLV 7: 0x19ef, rx_mcs 0xffff)
- 80 MHz VHT Capabilities (TLV 17 IEEE 802.11 Container wrapping IE 0xbf, 2SS MCS 0-9)
- PeerInfo::preferred_5g_channel (dominant 5 GHz channel + slot count from peer sequence)
- Node::switch_channel / active_channel / data_activity
- Driver Demand-Hop controller (Ch 6 discovery -> peer 5 GHz 80 MHz during transfer,
  2.5 s no-RX fallback with 15 s cooldown, 8 s idle return to Ch 6)
- standalone `--hop-5ghz` flag writing atomic `awdl_chan_bw` + `awdl_phy/mcs/nss`
"""
import argparse
import sys
from pathlib import Path


def replace_once(text: str, old: str, new: str, label: str) -> str:
    n = text.count(old)
    if n != 1:
        raise RuntimeError(f"[{label}] expected 1 occurrence, found {n}:\n{old!r}")
    return text.replace(old, new, 1)


def patch_tlv(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    old = """    /// One spatial stream, all its MCS: what a node here announces.
    pub const ONE_STREAM: HtCapabilities = HtCapabilities {
        capabilities: 0x11ce,
        ampdu_params: 0x1b,
        rx_mcs: 0xff,
    };"""
    new = old + """

    /// Two spatial streams (MCS 0..15), 40 MHz, SGI20/SGI40, LDPC, max A-MSDU 7935.
    pub const TWO_STREAM: HtCapabilities = HtCapabilities {
        capabilities: 0x19ef,
        ampdu_params: 0x1b,
        rx_mcs: 0xffff,
    };"""
    text = replace_once(text, old, new, "tlv.rs:TWO_STREAM")

    old = """    pub election: &'a crate::election::Election,
    pub ht: Option<HtCapabilities>,
}"""
    new = """    pub election: &'a crate::election::Election,
    pub ht: Option<HtCapabilities>,
    /// Emit IEEE 802.11 VHT Capabilities IE (0xbf, 80 MHz 2SS MCS 0-9) in TLV 17.
    pub vht_80mhz: bool,
}"""
    text = replace_once(text, old, new, "tlv.rs:Own.vht_80mhz")

    old = """pub fn put_ht_capabilities(out: &mut Vec<u8>, ht: &HtCapabilities) {
    tlv(out, kind::HT_CAPABILITIES, |v| {
        v.le16(0);
        v.le16(ht.capabilities);
        v.u8(ht.ampdu_params);
        v.u8(ht.rx_mcs as u8);
        v.le16(0);
    });
}"""
    new = """pub fn put_ht_capabilities(out: &mut Vec<u8>, ht: &HtCapabilities) {
    tlv(out, kind::HT_CAPABILITIES, |v| {
        v.le16(0);
        v.le16(ht.capabilities);
        v.u8(ht.ampdu_params);
        if ht.rx_mcs > 0xff {
            v.u8(ht.rx_mcs as u8);
            v.u8((ht.rx_mcs >> 8) as u8);
        } else {
            v.u8(ht.rx_mcs as u8);
        }
        v.le16(0);
    });
}

/// Emit TLV 17 (IEEE80211_CONTAINER) carrying an 802.11ac VHT Capabilities IE
/// (Element ID 0xbf, length 12): 11454-byte max MPDU, 80 MHz, SGI80, RX LDPC,
/// 2 spatial streams MCS 0-9 (0xfffa for both RX and TX MCS maps).
pub fn put_vht_capabilities(out: &mut Vec<u8>) {
    // VHT Cap Info LE32: max_mpdu=2 (11454 B), sup_ch_width=0 (80 MHz),
    // rx_ldpc=1 (bit 4), sgi80=1 (bit 5), su_bfmer/ee disabled for broad interop.
    const VHT_CAP_INFO: u32 = 0x0000_0032;
    // MCS map for 2SS MCS 0-9 (ss1=0b10, ss2=0b10, ss3..8=0b11): 0xfffa
    const MCS_MAP_2SS_0_9: u16 = 0xfffa;
    tlv(out, kind::IEEE80211_CONTAINER, |v| {
        v.u8(0xbf); // VHT Capabilities Element ID
        v.u8(12);   // Element Length
        v.le32(VHT_CAP_INFO);
        v.le16(MCS_MAP_2SS_0_9); // RX MCS Map
        v.le16(0x0000);          // RX Highest Supported Long GI Data Rate
        v.le16(MCS_MAP_2SS_0_9); // TX MCS Map
        v.le16(0x0000);          // TX Highest Supported Long GI Data Rate
    });
}"""
    text = replace_once(text, old, new, "tlv.rs:put_vht_capabilities")

    old = """    if let Some(ht) = &own.ht {
        put_ht_capabilities(out, ht);
    }
    if mif {"""
    new = """    if let Some(ht) = &own.ht {
        put_ht_capabilities(out, ht);
    }
    if own.vht_80mhz {
        put_vht_capabilities(out);
    }
    if mif {"""
    text = replace_once(text, old, new, "tlv.rs:put_all")

    # Parse Channel Sequence embedded in TLV 4 (SYNC_PARAMS, offset 33) when TLV 18 is absent
    old = """                kind::SYNC_PARAMS => a.sync = Some(SyncParams::parse(value)?),"""
    new = """                kind::SYNC_PARAMS => {
                    a.sync = Some(SyncParams::parse(value)?);
                    if a.sequence.is_none() && value.len() >= 39 {
                        if let Ok(seq) = Sequence::parse(&value[33..]) {
                            a.sequence = Some(seq);
                        }
                    }
                }"""
    text = replace_once(text, old, new, "tlv.rs:sync_params_seq")

    # Update test initializer in tlv.rs so `cargo test -p owly-awdl` passes
    old = """            sequence: &seq,
            election: &e,
            ht: Some(HtCapabilities::ONE_STREAM),
        };"""
    new = """            sequence: &seq,
            election: &e,
            ht: Some(HtCapabilities::ONE_STREAM),
            vht_80mhz: false,
        };"""
    text = replace_once(text, old, new, "tlv.rs:test_own")

    path.write_text(text, encoding="utf-8", newline="\n")


def patch_peer(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    old = """pub struct PeerInfo {
    pub mac: MacAddr,
    pub name: String,
    pub devclass: u8,
    pub rssi: Option<i8>,
}"""
    new = """pub struct PeerInfo {
    pub mac: MacAddr,
    pub name: String,
    pub devclass: u8,
    pub rssi: Option<i8>,
    /// Whether the peer has advertised a Channel Sequence (TLV 18).
    pub has_sequence: bool,
    /// Dominant 5 GHz channel (>= 36) and its slot count (out of 16) in the peer's sequence.
    pub preferred_5g_channel: Option<(u8, usize)>,
}"""
    text = replace_once(text, old, new, "peer.rs:PeerInfo")

    old = """    pub fn info(&self) -> PeerInfo {
        PeerInfo {
            mac: self.mac,
            name: self.name.clone(),
            devclass: self.devclass,
            rssi: self.rssi,
        }
    }"""
    new = """    pub fn preferred_5g_channel(&self) -> Option<(u8, usize)> {
        let seq = self.sequence?;
        let mut counts = [0usize; 256];
        for i in 0..crate::channel::SLOTS {
            let c = seq.channel(i);
            if c >= 36 {
                counts[c as usize] += 1;
            }
        }
        let mut best_ch = 0u8;
        let mut best_n = 0usize;
        for (c, &n) in counts.iter().enumerate().skip(36) {
            if n > best_n {
                best_ch = c as u8;
                best_n = n;
            }
        }
        (best_n > 0).then_some((best_ch, best_n))
    }

    pub fn info(&self) -> PeerInfo {
        PeerInfo {
            mac: self.mac,
            name: self.name.clone(),
            devclass: self.devclass,
            rssi: self.rssi,
            has_sequence: self.sequence.is_some(),
            preferred_5g_channel: self.preferred_5g_channel(),
        }
    }"""
    text = replace_once(text, old, new, "peer.rs:info")

    path.write_text(text, encoding="utf-8", newline="\n")


def patch_node(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    old = """pub const UNICAST_QUEUE: usize = 128;"""
    new = """pub const UNICAST_QUEUE: usize = 512;"""
    text = replace_once(text, old, new, "node.rs:UNICAST_QUEUE")

    old = """    fn multicast_wait(&self, now: Time) -> u64 {
        let guard = if self.fixed() {
            UNICAST_GUARD_US
        } else {
            MULTICAST_GUARD_US
        };
        let wait = self.clock.edge_wait(now, guard);
        if wait > 0 || self.fixed() || matches!(self.clock.slot(now), 0 | 10) {
            return wait;
        }
        self.clock.next_slot_us(now) + guard
    }"""
    new = """    fn multicast_wait(&self, now: Time) -> u64 {
        let guard = if self.fixed() {
            UNICAST_GUARD_US
        } else {
            MULTICAST_GUARD_US
        };
        let wait = self.clock.edge_wait(now, guard);
        if wait > 0 {
            return wait;
        }
        if self.fixed() {
            let own = self.cfg.radio.channel.0;
            let any_overlap = self.peers.values().any(|p| {
                p.valid
                    && p.sequence.is_some_and(|s| {
                        (0..crate::channel::SLOTS).any(|slot| s.channel(slot) == own)
                    })
            });
            if !any_overlap || self.peers.values().any(|p| p.valid && self.same_channel(p, now)) {
                return 0;
            }
            return self.clock.next_slot_us(now) + guard;
        }
        if matches!(self.clock.slot(now), 0 | 10) {
            return 0;
        }
        self.clock.next_slot_us(now) + guard
    }"""
    text = replace_once(text, old, new, "node.rs:multicast_wait")

    old = """    /// Accept PSF-only peers (e.g. Broadcom firmware-native `omdrop-awdl`,
    /// which emits PSFs with Election v2 + Channel Sequence + Version TLVs
    /// without separate MIFs) as valid peers.
    pub accept_psf_peers: bool,"""
    new = old + """
    /// Advertise 2SS HT Capabilities (MCS 0-15) and VHT 80 MHz Capabilities (TLV 17).
    pub two_stream_vht: bool,"""
    text = replace_once(text, old, new, "node.rs:Config.two_stream_vht")

    old = """            accept_psf_peers: false,
            unicast_groups: false,"""
    new = """            accept_psf_peers: false,
            two_stream_vht: false,
            unicast_groups: false,"""
    text = replace_once(text, old, new, "node.rs:Config::new")

    old = """    /// While the radio shares its channel and the sync master's sequence has
    /// no slot on it: the master, and the channel it's on most. The node
    /// keeps advertising what it had meanwhile.
    pub fn no_overlap(&self) -> Option<(MacAddr, u8)> {
        self.no_overlap
    }"""
    new = old + """

    /// Currently active radio channel.
    pub fn active_channel(&self) -> Channel {
        self.cfg.radio.channel
    }

    /// Monotonic counter of unicast TX + data RX frames (drives demand 5 GHz hop).
    pub fn data_activity(&self) -> u64 {
        self.stats.tx_unicast.saturating_add(self.stats.rx_data)
    }

    /// Switch the advertised/operating AWDL channel at runtime and trigger an immediate MIF.
    pub fn switch_channel(&mut self, channel: Channel, now: Time) {
        if self.cfg.radio.channel == channel {
            return;
        }
        self.cfg.radio.channel = channel;
        self.adopt_sequence();
        self.next_mif = now;
    }"""
    text = replace_once(text, old, new, "node.rs:helpers")

    old = """            election: &self.election,
            ht: Some(HT),
        };"""
    new = """            election: &self.election,
            ht: Some(if self.cfg.two_stream_vht {
                HtCapabilities::TWO_STREAM
            } else {
                HT
            }),
            vht_80mhz: self.cfg.two_stream_vht,
        };"""
    text = replace_once(text, old, new, "node.rs:action_frame")

    path.write_text(text, encoding="utf-8", newline="\n")


def patch_driver(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    old = """pub fn spawn<A, N, F>(
    cfg: Config,
    open: F,
    peers: watch::Sender<Vec<PeerInfo>>,
) -> io::Result<Running>
where
    A: Air + 'static,
    N: Netif + 'static,
    F: FnOnce() -> io::Result<(A, N)> + Send + 'static,
{"""
    new = """/// Optional runtime channel-hop callback: `(target_channel, bandwidth_mhz) -> ok`.
pub type HopCallback = alloc::boxed::Box<dyn FnMut(u8, u16) -> bool + Send + 'static>;

pub fn spawn<A, N, F>(
    cfg: Config,
    open: F,
    peers: watch::Sender<Vec<PeerInfo>>,
) -> io::Result<Running>
where
    A: Air + 'static,
    N: Netif + 'static,
    F: FnOnce() -> io::Result<(A, N)> + Send + 'static,
{
    spawn_with_hop(cfg, open, peers, None)
}

pub fn spawn_with_hop<A, N, F>(
    cfg: Config,
    open: F,
    peers: watch::Sender<Vec<PeerInfo>>,
    on_hop: Option<HopCallback>,
) -> io::Result<Running>
where
    A: Air + 'static,
    N: Netif + 'static,
    F: FnOnce() -> io::Result<(A, N)> + Send + 'static,
{"""
    text = replace_once(text, old, new, "driver.rs:spawn_with_hop")

    old = """                timer: Time(1),
                lateness: Lateness::default(),
            }));"""
    new = """                timer: Time(1),
                lateness: Lateness::default(),
                on_hop,
                hop_state: HopState::new(home_ch),
            }));"""
    text = replace_once(text, old, new, "driver.rs:init_hop")

    old = """    let result = rt.block_on(run(Driver {"""
    new = """            let home_ch = cfg.radio.channel.0;
            let result = rt.block_on(run(Driver {"""
    text = replace_once(text, old, new, "driver.rs:home_ch")

    old = """    timer: Time,
    lateness: Lateness,
}"""
    new = """    timer: Time,
    lateness: Lateness,
    on_hop: Option<HopCallback>,
    hop_state: HopState,
}

struct HopState {
    home_ch: u8,
    on_5g: bool,
    hopped_at: Option<Instant>,
    hop_rx_base: u64,
    last_activity: u64,
    last_activity_at: Instant,
    burst_base: u64,
    burst_since: Instant,
    cooldown_until: Option<Instant>,
}

impl HopState {
    fn new(home_ch: u8) -> Self {
        let now = Instant::now();
        Self {
            home_ch,
            on_5g: false,
            hopped_at: None,
            hop_rx_base: 0,
            last_activity: 0,
            last_activity_at: now,
            burst_base: 0,
            burst_since: now,
            cooldown_until: None,
        }
    }
}"""
    text = replace_once(text, old, new, "driver.rs:HopState")

    old = """    fn log_stats(&mut self) {"""
    new = """    fn check_hop(&mut self) {
        if self.hop_state.home_ch != 6 || self.on_hop.is_none() {
            return;
        }
        let now_inst = Instant::now();
        let activity = self.node.data_activity();
        let rx_total = self.node.stats().rx_action.saturating_add(self.node.stats().rx_data);
        if activity != self.hop_state.last_activity {
            self.hop_state.last_activity = activity;
            self.hop_state.last_activity_at = now_inst;
        }

        if self.hop_state.on_5g {
            let cur_ch = self.node.active_channel().0;
            // Safety fallback: if zero frames arrive within 2.5 s after hop, return to Ch 6.
            if let Some(t) = self.hop_state.hopped_at
                && now_inst.duration_since(t) >= Duration::from_millis(2500)
                && rx_total == self.hop_state.hop_rx_base
            {
                let cb = self.on_hop.as_mut().unwrap();
                let _ = cb(self.hop_state.home_ch, 20);
                self.node.switch_channel(crate::Channel(self.hop_state.home_ch), self.now());
                self.hop_state.on_5g = false;
                self.hop_state.hopped_at = None;
                self.hop_state.cooldown_until = Some(now_inst + Duration::from_secs(10));
                tracing::warn!("[HOP] fallback ch {cur_ch} -> ch {} (no RX in 2.5s, cooldown 10s)", self.hop_state.home_ch);
                return;
            }
            // Idle return: after 12 s without unicast/data activity or zero valid peers, return to Ch 6.
            let any_peer = self.node.peers().any(|p| p.valid);
            if !any_peer || now_inst.duration_since(self.hop_state.last_activity_at) >= Duration::from_secs(12) {
                let cb = self.on_hop.as_mut().unwrap();
                let _ = cb(self.hop_state.home_ch, 20);
                self.node.switch_channel(crate::Channel(self.hop_state.home_ch), self.now());
                self.hop_state.on_5g = false;
                self.hop_state.hopped_at = None;
                tracing::info!("[HOP] idle return ch {cur_ch} -> ch {}", self.hop_state.home_ch);
            }
            return;
        }

        // On home Ch 6: check cooldown and demand burst (>= 4 unicast/data frames within 2.5 s).
        if let Some(until) = self.hop_state.cooldown_until
            && now_inst < until
        {
            return;
        }
        let delta = activity.saturating_sub(self.hop_state.burst_base);
        if delta < 4 {
            if now_inst.duration_since(self.hop_state.burst_since) >= Duration::from_millis(2500) {
                self.hop_state.burst_base = activity;
                self.hop_state.burst_since = now_inst;
            }
            return;
        }
        let target = self
            .node
            .peers()
            .filter(|p| p.valid && p.devclass != crate::tlv::devclass::TVOS)
            .filter_map(|p| p.preferred_5g_channel())
            .filter(|(ch, slots)| matches!(*ch, 36 | 40 | 44 | 48 | 149 | 153 | 157 | 161) && *slots >= 2)
            .max_by_key(|(_, slots)| *slots);
        if let Some((ch5g, slots)) = target {
            let cb = self.on_hop.as_mut().unwrap();
            if cb(ch5g, 80) {
                self.node.switch_channel(crate::Channel(ch5g), self.now());
                self.hop_state.on_5g = true;
                self.hop_state.hopped_at = Some(now_inst);
                self.hop_state.hop_rx_base = rx_total;
                self.hop_state.last_activity_at = now_inst;
                self.hop_state.burst_base = activity;
                self.hop_state.burst_since = now_inst;
                tracing::info!("[HOP] ch {} -> ch {ch5g} (80MHz VHT 2SS, slots={slots}/16)", self.hop_state.home_ch);
            }
        }
    }

    fn log_stats(&mut self) {"""
    text = replace_once(text, old, new, "driver.rs:check_hop")

    old = """    let mut stats = tokio::time::interval(STATS_EVERY);
    let mut peers = tokio::time::interval(Duration::from_secs(1));"""
    new = """    let mut stats = tokio::time::interval(STATS_EVERY);
    let mut peers = tokio::time::interval(Duration::from_secs(1));
    let mut hop_tick = tokio::time::interval(Duration::from_millis(250));"""
    text = replace_once(text, old, new, "driver.rs:hop_tick_decl")

    old = """            _ = stats.tick() => d.log_stats(),
            _ = peers.tick() => d.publish_peers(),
        }"""
    new = """            _ = stats.tick() => d.log_stats(),
            _ = peers.tick() => d.publish_peers(),
            _ = hop_tick.tick() => d.check_hop(),
        }"""
    text = replace_once(text, old, new, "driver.rs:hop_tick_arm")

    path.write_text(text, encoding="utf-8", newline="\n")


def patch_native(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    old = """use owly_awdl::driver::{self, Air, Netif, Received, Running};"""
    new = """use owly_awdl::driver::{self, Air, HopCallback, Netif, Received, Running};"""
    text = replace_once(text, old, new, "native.rs:import")

    old = """    pub fn start(
        monitor: &str,
        tap: &str,
        cfg: Config,
        peers: watch::Sender<Vec<PeerInfo>>,
    ) -> io::Result<Native> {"""
    new = """    pub fn start(
        monitor: &str,
        tap: &str,
        cfg: Config,
        peers: watch::Sender<Vec<PeerInfo>>,
    ) -> io::Result<Native> {
        Self::start_with_hop(monitor, tap, cfg, peers, None)
    }

    pub fn start_with_hop(
        monitor: &str,
        tap: &str,
        cfg: Config,
        peers: watch::Sender<Vec<PeerInfo>>,
        on_hop: Option<HopCallback>,
    ) -> io::Result<Native> {"""
    text = replace_once(text, old, new, "native.rs:start_with_hop")

    old = """        let running = driver::spawn(
            cfg,
            move || {"""
    new = """        let running = driver::spawn_with_hop(
            cfg,
            move || {"""
    text = replace_once(text, old, new, "native.rs:spawn_with_hop_call")

    old = """            peers,
        )?;"""
    new = """            peers,
            on_hop,
        )?;"""
    text = replace_once(text, old, new, "native.rs:pass_on_hop")

    path.write_text(text, encoding="utf-8", newline="\n")


def patch_sender(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    old = "pub struct Sender {\n"
    new = "#[derive(Clone)]\npub struct Sender {\n"
    text = replace_once(text, old, new, "sender.rs:derive_clone")
    path.write_text(text, encoding="utf-8", newline="\n")


def patch_airdrop_cli(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    old = """async fn knock_ports(
    sender: &Sender,
    ip: Ipv6Addr,
    scope_id: u32,
    limit: Duration,
) -> io::Result<Option<(SocketAddrV6, sender::Receiver)>> {
    let deadline = tokio::time::Instant::now() + limit;
    let mut said = false;
    let mut last_err: Option<io::Error> = None;
    loop {
        for port in AIRDROP_PORTS {
            let addr = SocketAddrV6::new(ip, port, 0, scope_id);
            let rem = deadline
                .saturating_duration_since(tokio::time::Instant::now())
                .min(Duration::from_secs(3));
            if rem.is_zero() {
                break;
            }
            match tokio::time::timeout(rem, sender.discover(addr)).await {
                Ok(Ok(Some(r))) => return Ok(Some((addr, r))),
                Ok(Ok(None)) => return Ok(None),
                Ok(Err(e)) => last_err = Some(e),
                Err(_) => {}
            }
        }
        if tokio::time::Instant::now() >= deadline {
            return Err(last_err.unwrap_or_else(|| {
                io::Error::new(
                    io::ErrorKind::TimedOut,
                    format!("the receiver didn't open its port within {limit:?}"),
                )
            }));
        }
        if !said {
            if let Some(e) = &last_err {
                eprintln!("waiting for the receiver to open its port ({e})");
            }
            said = true;
        }
        tokio::time::sleep(Duration::from_millis(400)).await;
    }
}"""
    new = """async fn race_discover_ports(
    sender: &Sender,
    ip: Ipv6Addr,
    scope_id: u32,
    per_attempt: Duration,
) -> Result<Option<(SocketAddrV6, sender::Receiver)>, Option<io::Error>> {
    if per_attempt.is_zero() {
        return Err(None);
    }
    let mut set = tokio::task::JoinSet::new();
    for port in AIRDROP_PORTS {
        let addr = SocketAddrV6::new(ip, port, 0, scope_id);
        let s = sender.clone();
        set.spawn(async move {
            (addr, tokio::time::timeout(per_attempt, s.discover(addr)).await)
        });
    }
    let mut last_err: Option<io::Error> = None;
    let mut saw_none = false;
    while let Some(res) = set.join_next().await {
        match res {
            Ok((addr, Ok(Ok(Some(r))))) => {
                set.abort_all();
                return Ok(Some((addr, r)));
            }
            Ok((_addr, Ok(Ok(None)))) => saw_none = true,
            Ok((_addr, Ok(Err(e)))) => last_err = Some(e),
            Ok((_addr, Err(_))) => {}
            Err(_) => {}
        }
    }
    if saw_none && last_err.is_none() {
        Ok(None)
    } else {
        Err(last_err)
    }
}

async fn knock_ports(
    sender: &Sender,
    ip: Ipv6Addr,
    scope_id: u32,
    limit: Duration,
) -> io::Result<Option<(SocketAddrV6, sender::Receiver)>> {
    let deadline = tokio::time::Instant::now() + limit;
    let mut said = false;
    let mut last_err: Option<io::Error> = None;
    loop {
        let rem = deadline
            .saturating_duration_since(tokio::time::Instant::now())
            .min(Duration::from_millis(2000));
        match race_discover_ports(sender, ip, scope_id, rem).await {
            Ok(found) => return Ok(found),
            Err(err) => {
                if let Some(e) = err {
                    last_err = Some(e);
                }
            }
        }
        if tokio::time::Instant::now() >= deadline {
            return Err(last_err.unwrap_or_else(|| {
                io::Error::new(
                    io::ErrorKind::TimedOut,
                    format!("the receiver didn't open its port within {limit:?}"),
                )
            }));
        }
        if !said {
            if let Some(e) = &last_err {
                eprintln!("waiting for the receiver to open its port ({e})");
            }
            said = true;
        }
        tokio::time::sleep(Duration::from_millis(250)).await;
    }
}"""
    text = replace_once(text, old, new, "airdrop.rs:knock_ports")

    old = """async fn discover_peers(
    iface: &Interface,
    sender: &Sender,
    lease: &Lease,
    deadline: tokio::time::Instant,
    mut on_listed: impl FnMut(Listed) -> bool,
) {
    let mut tried = std::collections::HashSet::new();
    let mut answered = std::collections::HashSet::new();
    while tokio::time::Instant::now() < deadline {
        for mac in lease.peers().await {
            if answered.contains(&mac) {
                continue;
            }
            if tried.insert(mac) {
                eprintln!("trying AWDL peer {mac}");
            }
            for port in AIRDROP_PORTS {
                let addr = SocketAddrV6::new(mac.link_local(), port, 0, iface.index);
                // A peer that refuses fails at once; one that's silent mustn't
                // hold up the others for long.
                let wait = deadline
                    .saturating_duration_since(tokio::time::Instant::now())
                    .min(Duration::from_secs(3));
                let Ok(Ok(Some(receiver))) = tokio::time::timeout(wait, sender.discover(addr)).await
                else {
                    continue;
                };
                answered.insert(mac);
                let listed = Listed {
                    instance: mac.to_string(),
                    name: receiver.computer_name,
                    addr,
                    // UP-1b: no TXT to say, and Apple receivers take DVZip.
                    flags: RECEIVER_FLAGS | SUPPORTS_DVZIP,
                };
                if on_listed(listed) {
                    return;
                }
                break;
            }
        }
        tokio::time::sleep(Duration::from_millis(500)).await;
    }
}"""
    new = """async fn discover_peers(
    iface: &Interface,
    sender: &Sender,
    lease: &Lease,
    deadline: tokio::time::Instant,
    mut on_listed: impl FnMut(Listed) -> bool,
) {
    let mut tried = std::collections::HashSet::<MacAddr>::new();
    let mut answered = std::collections::HashSet::<MacAddr>::new();
    let mut in_flight = std::collections::HashSet::<MacAddr>::new();
    let mut next_retry = std::collections::HashMap::<MacAddr, tokio::time::Instant>::new();
    let mut probes = tokio::task::JoinSet::<(MacAddr, Option<Listed>)>::new();
    let mut poll = tokio::time::interval(Duration::from_millis(250));
    let scope_id = iface.index;

    loop {
        let now = tokio::time::Instant::now();
        if now >= deadline {
            probes.abort_all();
            return;
        }
        tokio::select! {
            () = tokio::time::sleep_until(deadline) => {
                probes.abort_all();
                return;
            }
            _ = poll.tick() => {
                let now = tokio::time::Instant::now();
                let rem = deadline
                    .saturating_duration_since(now)
                    .min(Duration::from_millis(2000));
                if rem.is_zero() {
                    probes.abort_all();
                    return;
                }
                for mac in lease.peers().await {
                    if answered.contains(&mac) || in_flight.contains(&mac) {
                        continue;
                    }
                    if next_retry.get(&mac).is_some_and(|&t| now < t) {
                        continue;
                    }
                    if tried.insert(mac) {
                        eprintln!("trying AWDL peer {mac}");
                    }
                    in_flight.insert(mac);
                    let s = sender.clone();
                    let ip = mac.link_local();
                    probes.spawn(async move {
                        match race_discover_ports(&s, ip, scope_id, rem).await {
                            Ok(Some((addr, receiver))) => (
                                mac,
                                Some(Listed {
                                    instance: mac.to_string(),
                                    name: receiver.computer_name,
                                    addr,
                                    // UP-1b: no TXT to say, and Apple receivers take DVZip.
                                    flags: RECEIVER_FLAGS | SUPPORTS_DVZIP,
                                }),
                            ),
                            _ => (mac, None),
                        }
                    });
                }
            }
            Some(joined) = probes.join_next(), if !probes.is_empty() => {
                let Ok((mac, outcome)) = joined else {
                    continue;
                };
                in_flight.remove(&mac);
                if let Some(listed) = outcome {
                    answered.insert(mac);
                    if on_listed(listed) {
                        probes.abort_all();
                        return;
                    }
                } else {
                    next_retry.insert(mac, tokio::time::Instant::now() + Duration::from_millis(350));
                }
            }
        }
    }
}"""
    text = replace_once(text, old, new, "airdrop.rs:discover_peers")

    path.write_text(text, encoding="utf-8", newline="\n")


def patch_standalone(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    old = """    /// Stop automatically after this many seconds (0 = until Ctrl-C / SIGTERM).
    #[arg(long = "for", value_name = "SECONDS", default_value_t = 0)]
    pub duration: u64,
}"""
    new = """    /// Demand-hop from Ch 6 discovery to peer's 5 GHz 80 MHz channel during transfers.
    #[arg(long, default_value_t = true, action = clap::ArgAction::Set)]
    pub hop_5ghz: bool,
    /// Accept incoming 802.11 Block-Ack (ADDBA) requests (default false).
    #[arg(long, default_value_t = false)]
    pub accept_addba: bool,
    /// Stop automatically after this many seconds (0 = until Ctrl-C / SIGTERM).
    #[arg(long = "for", value_name = "SECONDS", default_value_t = 0)]
    pub duration: u64,
}"""
    text = replace_once(text, old, new, "standalone.rs:hop_flag")

    old = """fn write_peers_file(path: &PathBuf, peers: &[PeerInfo]) {
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let tmp = path.with_extension("tmp");
    let mut body = String::new();
    for p in peers {
        body.push_str(&format!("{}\\n", p.mac));
    }
    if std::fs::write(&tmp, body).is_ok() {
        let _ = std::fs::rename(&tmp, path);
    }
}"""
    new = """fn write_peers_file(path: &PathBuf, peers: &[PeerInfo]) {
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let mut sorted: Vec<&PeerInfo> = peers.iter().collect();
    sorted.sort_by_key(|p| (!p.has_sequence, std::cmp::Reverse(p.rssi.unwrap_or(-127)), p.mac));

    let tmp = path.with_extension("tmp");
    let mut body = String::new();
    for p in &sorted {
        if p.has_sequence && p.devclass != 8 {
            body.push_str(&format!("{}\\n", p.mac));
        }
    }
    if std::fs::write(&tmp, body).is_ok() {
        let _ = std::fs::rename(&tmp, path);
    }

    let meta_path = path
        .parent()
        .map(|d| d.join("peers_meta.tsv"))
        .unwrap_or_else(|| path.with_file_name("peers_meta.tsv"));
    let meta_tmp = meta_path.with_extension("tmp");
    let mut meta = String::new();
    for p in &sorted {
        let rssi_s = p.rssi.map(|r| r.to_string()).unwrap_or_default();
        let clean_name = p.name.replace(['\\t', '\\r', '\\n'], " ");
        let seq_flag = if p.has_sequence { 1 } else { 0 };
        let (ch5, slots5) = p.preferred_5g_channel.unwrap_or((0, 0));
        meta.push_str(&format!(
            "{}\\t{}\\t{}\\t{}\\t{}\\t{}\\t{}\\n",
            p.mac, rssi_s, clean_name, seq_flag, ch5, slots5, p.devclass
        ));
    }
    if std::fs::write(&meta_tmp, meta).is_ok() {
        let _ = std::fs::rename(&meta_tmp, meta_path);
    }
}"""
    text = replace_once(text, old, new, "standalone.rs:write_peers_file")

    old = """    cfg.qos_data = true;
    cfg.accept_psf_peers = true;

    let (peers_tx, mut peers_rx) = watch::channel::<Vec<PeerInfo>>(Vec::new());
    write_peers_file(&args.peers_file, &[]);

    let node = Native::start(&args.monitor, &args.tap, cfg, peers_tx)"""
    new = """    cfg.qos_data = true;
    cfg.accept_psf_peers = true;
    cfg.two_stream_vht = true;
    cfg.accept_addba = args.accept_addba;

    let on_hop: Option<owly_awdl::driver::HopCallback> =
        if args.hop_5ghz && channel.0 == 6 && std::path::Path::new("/sys/module/qca_cld3_peach_v2/parameters/awdl_chan_bw").exists() {
            Some(Box::new(|ch: u8, bw: u16| {
                let freq = match Channel(ch).freq_mhz() {
                    Some(f) => f,
                    None => return false,
                };
                let base = "/sys/module/qca_cld3_peach_v2/parameters";
                if std::fs::write(format!("{base}/awdl_chan_bw"), format!("{freq} {bw}\\n")).is_err() {
                    return false;
                }
                if freq >= 5000 && bw >= 80 {
                    let _ = std::fs::write(format!("{base}/awdl_phy"), "3\\n");
                    let _ = std::fs::write(format!("{base}/awdl_mcs"), "7\\n");
                    let _ = std::fs::write(format!("{base}/awdl_nss"), "2\\n");
                    let _ = std::fs::write(format!("{base}/awdl_amsdu"), "2\\n");
                    let _ = std::fs::write(format!("{base}/awdl_amsdu_bytes"), "11454\\n");
                    let _ = std::fs::write(format!("{base}/awdl_amsdu_max"), "8\\n");
                    let _ = std::fs::write(format!("{base}/awdl_collect_us"), "250\\n");
                } else {
                    let _ = std::fs::write(format!("{base}/awdl_phy"), "2\\n");
                    let _ = std::fs::write(format!("{base}/awdl_mcs"), "7\\n");
                    let _ = std::fs::write(format!("{base}/awdl_nss"), "1\\n");
                    let _ = std::fs::write(format!("{base}/awdl_amsdu"), "2\\n");
                    let _ = std::fs::write(format!("{base}/awdl_amsdu_bytes"), "7935\\n");
                    let _ = std::fs::write(format!("{base}/awdl_amsdu_max"), "8\\n");
                    let _ = std::fs::write(format!("{base}/awdl_collect_us"), "250\\n");
                }
                eprintln!("[HOP] kernel switched to ch {ch} ({freq} MHz, bw={bw} MHz)");
                true
            }))
        } else {
            None
        };

    let (peers_tx, mut peers_rx) = watch::channel::<Vec<PeerInfo>>(Vec::new());
    write_peers_file(&args.peers_file, &[]);

    let node = Native::start_with_hop(&args.monitor, &args.tap, cfg, peers_tx, on_hop)"""
    text = replace_once(text, old, new, "standalone.rs:hop_cb")

    old = """                            format!(
                                "{} ({}%{}, name={:?}, rssi={:?})",
                                p.mac,
                                p.mac.link_local(),
                                args.tap,
                                p.name,
                                p.rssi
                            )"""
    new = """                            format!(
                                "{} ({}%{}, name={:?}, rssi={:?}, 5g={:?}, dc={})",
                                p.mac,
                                p.mac.link_local(),
                                args.tap,
                                p.name,
                                p.rssi,
                                p.preferred_5g_channel,
                                p.devclass
                            )"""
    text = replace_once(text, old, new, "standalone.rs:log_5g")

    path.write_text(text, encoding="utf-8", newline="\n")


def patch_fake_radio(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    old = """            .map(|mac| PeerInfo {
                mac,
                name: String::new(),
                devclass: 0,
                rssi: None,
            })"""
    new = """            .map(|mac| PeerInfo {
                mac,
                name: String::new(),
                devclass: 0,
                rssi: None,
                has_sequence: true,
                preferred_5g_channel: None,
            })"""
    text = replace_once(text, old, new, "fake.rs:PeerInfo")
    path.write_text(text, encoding="utf-8", newline="\n")


def patch_injection_test(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    old = """            let phone = PeerInfo {
                mac: PHONE.parse().unwrap(),
                name: "iPhone".into(),
                devclass: 2,
                rssi: None,
            };"""
    new = """            let phone = PeerInfo {
                mac: PHONE.parse().unwrap(),
                name: "iPhone".into(),
                devclass: 2,
                rssi: None,
                has_sequence: true,
                preferred_5g_channel: None,
            };"""
    text = replace_once(text, old, new, "tests/injection.rs:PeerInfo")
    path.write_text(text, encoding="utf-8", newline="\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("omdrop_dir", type=Path)
    args = ap.parse_args()
    root = args.omdrop_dir.resolve()

    patch_tlv(root / "crates/owly-awdl/src/tlv.rs")
    patch_peer(root / "crates/owly-awdl/src/peer.rs")
    patch_node(root / "crates/owly-awdl/src/node.rs")
    patch_driver(root / "crates/owly-awdl/src/driver.rs")
    patch_native(root / "crates/owly-radio/src/native.rs")
    patch_sender(root / "crates/owly-airdrop/src/driver/sender.rs")
    patch_airdrop_cli(root / "crates/owly-cli/src/airdrop.rs")
    patch_standalone(root / "crates/owly-cli/src/standalone.rs")
    patch_fake_radio(root / "crates/owly-radio/src/fake.rs")
    patch_injection_test(root / "crates/owly-radio/tests/injection.rs")
    print("Phase 2.5 owly patches applied cleanly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
