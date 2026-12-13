"""Traffic: measure it in both twins (ofctl_rest counters) and replay it in the DT.

Measurements are from:

- /stats/port/<dpid>  -> bytes per port -> link utilisation (per direction)
- /stats/flow/<dpid>  -> bytes per flow -> traffic per host pair

Rates are moving averages over a few seconds (RateMeter).

For every host pair with at least `min_bps` of traffic in the PT, the TrafficReplayer
runs a UDP iperf in the DT between the matching twin hosts at the same rate.

Flow of this module:
    'udpflow' in the PT -> TrafficMonitor measures it -> TrafficReplayer starts iperf in the twin
    -> 'traffic' cmd or dashboard compare both.

The replayed load keeps running while paused.
"""

from __future__ import annotations

import collections
import os
import signal
import threading
import time
from typing import Dict, Hashable, Iterable, Mapping, Tuple, TypedDict

from mininet.node import Host as MnHost

from . import get_logger
from .model import Host, Link, LinkKey, PortRef
from .ryu_client import RyuClient
from .sync import Synchronizer
from .twin import MininetTwin

log = get_logger('dtwin.traffic')


Sample = collections.namedtuple('Sample', 'time nbytes')  # one reading of a byte counter

Pair = Tuple[str, str]  # (src_mac, dst_mac)
Load = Tuple[float, float]  # (a->b, b->a) or (rx, tx), in bit/s
PortRates = Dict[PortRef, Load]
FlowRates = Dict[Pair, float]
LinkLoads = Dict[LinkKey, Load]


class TrafficReport(TypedDict):
    """What TrafficLoop.step() measured (read by 'traffic' and the dashboard)."""

    time: float
    links: dict[LinkKey, tuple[Load | None, Load | None]]  # (PT, DT)
    flows: dict[Pair, tuple[float | None, float | None]]  # (PT, DT)


def _interval_rate(older: Sample, newer: Sample) -> float:
    """bit/s between two Samples."""
    if newer.time <= older.time:
        return 0.0
    return (newer.nbytes - older.nbytes) * 8 / (newer.time - older.time)


class RateMeter:
    """Average rate (bit/s) of growing byte counters over the last 'window' seconds.
    """

    def __init__(self, window: float = 4.0) -> None:
        self.window = window
        self._history: dict[Hashable, collections.deque[Sample]] = {}  # counter key -> samples

    def update(self, key: Hashable, now: float, nbytes: int) -> float | None:
        history = self._history.setdefault(key, collections.deque())
        if history and nbytes < history[-1].nbytes:  # counter reset (flow re-installed)
            history.clear()
        history.append(Sample(now, nbytes))
        while now - history[0].time > self.window:  # forget samples older than the window
            history.popleft()
        if len(history) < 2:
            return None
        return _interval_rate(history[0], history[-1])


class TrafficMonitor:
    """Samples the counters of one controller and returns rates.

    For the twin, pass dpid_mask to map twin dpids back to physical ones, so the
    results of both twins can be compared key by key.
    """

    def __init__(self, client: RyuClient, dpid_mask: int | None = None) -> None:
        self.client = client
        self.dpid_mask = dpid_mask
        self._ports = RateMeter()
        self._flows = RateMeter()

    def _dpids(self) -> list[int]:
        return [int(switch['dpid'], 16) for switch in self.client.switches()]

    def _phys(self, dpid: int) -> int:
        return dpid & self.dpid_mask if self.dpid_mask else dpid

    def port_rates(self, dpids: Iterable[int] | None = None) -> PortRates:
        """{PortRef: (rx_bps, tx_bps)} for every port with two samples."""
        out: PortRates = {}
        for dpid in dpids if dpids is not None else self._dpids():
            now = time.time()
            for stats in self.client.port_stats(dpid):
                port = stats.get('port_no')
                if not isinstance(port, int):  # 'LOCAL'
                    continue
                ref = PortRef(self._phys(dpid), port)
                rx = self._ports.update((ref, 'rx'), now, stats.get('rx_bytes', 0))
                tx = self._ports.update((ref, 'tx'), now, stats.get('tx_bytes', 0))
                if rx is not None and tx is not None:
                    out[ref] = (rx, tx)
        return out

    def flow_rates(
        self, hosts: Mapping[str, Host], dpids: Iterable[int] | None = None
    ) -> FlowRates:
        """{(src_mac, dst_mac): bps} measured at the source host's ingress switch.

        'hosts' is {mac: Host} (from the PT): it tells which (dpid, port) each host is attached to.
        """
        ingress = {(host.attach.dpid, host.attach.port): mac for mac, host in hosts.items()}
        out: FlowRates = {}
        for dpid in dpids if dpids is not None else self._dpids():
            now = time.time()
            for flow in self.client.flow_stats(dpid):
                match = flow.get('match', {})
                src = match.get('dl_src', '').lower()
                dst = match.get('dl_dst', '').lower()
                in_port = match.get('in_port')
                if not src or not dst or in_port is None:
                    continue
                phys_dpid = self._phys(dpid)
                if ingress.get((phys_dpid, in_port)) != src:
                    continue  # transit switch: avoid double-counting
                key = (phys_dpid, in_port, src, dst)
                bps = self._flows.update(key, now, flow.get('byte_count', 0))
                if bps is not None:
                    out[(src, dst)] = out.get((src, dst), 0.0) + bps
        return out


def link_load(links: Mapping[LinkKey, Link], port_rates: PortRates) -> LinkLoads:
    """{LinkKey: (a->b bps, b->a bps)}, from the tx counters of each end."""
    out: LinkLoads = {}
    for key, link in links.items():
        if link.a in port_rates and link.b in port_rates:
            tx_a, tx_b = port_rates[link.a][1], port_rates[link.b][1]
            out[key] = (tx_a, tx_b)
    return out


def fmt_bps(bps: float | None) -> str:
    if bps is None:
        return '-'
    for unit, scale in (('G', 1e9), ('M', 1e6), ('k', 1e3)):
        if bps >= scale:
            return f'{bps / scale:.1f}{unit}'
    return f'{bps:.0f}'


class TrafficReplayer:
    """Keeps one UDP iperf per active PT host pair running in the DT.
    If the difference between the PT and DT rates exceeds 'tolerance' (20% default),
    the iperf is restarted at the new rate.
    """

    def __init__(self, twin: MininetTwin, min_bps: float = 50e3, tolerance: float = 0.2) -> None:
        self.twin = twin
        self.min_bps = min_bps
        self.tolerance = tolerance
        self.running: dict[Pair, tuple[int, float]] = {}  # pair -> (pid, launched_bps)
        self._servers: set[str] = set()  # macs with an iperf server running

    def _start(self, src_node: MnHost, dst_node: MnHost, dst_mac: str, bps: float) -> int:
        if dst_mac not in self._servers:
            dst_node.cmd('iperf -s -u > /dev/null 2>&1 &')
            self._servers.add(dst_mac)
        out = src_node.cmd(
            f'iperf -u -c {dst_node.IP()} -b {int(bps)} -t 86400 > /dev/null 2>&1 & echo $!'
        )
        return int(out.strip().split()[-1])

    @staticmethod
    def _kill(pid: int) -> None:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass

    def update(self, flow_rates: FlowRates) -> list[str]:
        """Bring the running replays in line with `flow_rates` ({(src,dst): bps})."""
        to_replay: FlowRates = {}
        for (src, dst), bps in flow_rates.items():
            if bps >= self.min_bps and src in self.twin.hosts and dst in self.twin.hosts:
                to_replay[(src, dst)] = bps
        changes: list[str] = []
        for pair, (pid, launched_bps) in list(self.running.items()):
            measured = to_replay.get(pair)
            if measured is None:  # the flow stopped or fell below min_bps
                self._kill(pid)
                del self.running[pair]
                changes.append('stop {}->{}'.format(*self._names(pair)))
            elif abs(measured - launched_bps) > self.tolerance * launched_bps:
                # kill the iperf and restart it at the new rate
                self._kill(pid)
                del self.running[pair]
        for pair, bps in to_replay.items():
            if pair in self.running:
                continue
            src_node, dst_node = self.twin.hosts[pair[0]], self.twin.hosts[pair[1]]
            pid = self._start(src_node, dst_node, pair[1], bps)
            self.running[pair] = (pid, bps)
            changes.append('replay %s->%s at %s' % (self._names(pair) + (fmt_bps(bps),)))
        # servers on hosts that left the twin are gone with them
        self._servers &= set(self.twin.hosts)
        for change in changes:
            log.info('traffic: %s', change)
        return changes

    def _names(self, pair: Pair) -> tuple[str, ...]:
        nodes = self.twin.hosts
        return tuple(nodes[mac].name if mac in nodes else mac for mac in pair)

    def stop_all(self) -> None:
        for pid, _ in self.running.values():
            self._kill(pid)
        self.running.clear()


class TrafficLoop:
    """Every 'period' secs, measure the PT and DT, then update the replay.

    'report' always holds the latest measurements for the CLI.
    """

    def __init__(
        self,
        sync: Synchronizer,
        pt_monitor: TrafficMonitor,
        dt_monitor: TrafficMonitor | None = None,
        replayer: TrafficReplayer | None = None,
        period: float = 1.0,
    ) -> None:
        self.sync = sync
        self.pt = pt_monitor
        self.dt = dt_monitor
        self.replayer = replayer
        self.period = period
        self.report: TrafficReport | None = None
        self._halt = threading.Event()
        self._thread = threading.Thread(target=self._run, name='dt-traffic', daemon=True)

    def step(self) -> None:
        topo = self.sync.pt_state
        if topo is None:
            return
        dpids = list(topo.switches)
        pt_ports = self.pt.port_rates(dpids)
        pt_flows = self.pt.flow_rates(topo.hosts, dpids)
        dt_ports: PortRates = {}
        dt_flows: FlowRates = {}
        if self.dt is not None:
            try:
                dt_ports = self.dt.port_rates()
                dt_flows = self.dt.flow_rates(topo.hosts)
            except Exception as e:
                log.debug('cannot read twin counters: %s', e)
        if self.replayer is not None:
            with self.sync.lock:
                self.replayer.update(pt_flows)
        pt_load = link_load(topo.links, pt_ports)
        dt_load = link_load(topo.links, dt_ports)
        self.report = {
            'time': time.time(),
            'links': {key: (pt_load.get(key), dt_load.get(key)) for key in topo.links},
            'flows': {
                pair: (pt_flows.get(pair), dt_flows.get(pair))
                for pair in set(pt_flows) | set(dt_flows)
            },
        }

    def _run(self) -> None:
        while not self._halt.is_set():
            try:
                self.step()
            except Exception as e:
                log.debug('traffic sampling failed: %s', e)
            self._halt.wait(self.period)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._halt.set()
        if self.replayer is not None:
            with self.sync.lock:
                self.replayer.stop_all()
