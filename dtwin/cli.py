"""Mininet CLI for the Digital Twin ('twin>' prompt).

Besides the standard Mininet CLI cmds, these commands show and control the twin:

    twin                           the twin's switches, hosts and links, and the sync state
    diff                           what differs now between the Physical and the Digital Twin
    traffic                        link load and host-pair traffic, PT and DT side by side
    pause                          stop syncing (what-if mode: change the twin freely)
    resume                         restart syncing; the twin goes back to the Physical Twin
    history [N]                    the last N operations the sync applied (default 20)

Every command holds the lock that the sync thread also takes, to prevent
the twin from changing while a command is running.
"""

from __future__ import annotations

import time
from typing import Any

from mininet.cli import CLI
from mininet.log import error, output

from .ryu_client import RyuClientError
from .sync import Synchronizer
from .traffic import Load, TrafficLoop, fmt_bps
from .twin import MininetTwin


class TwinCLI(CLI):
    prompt = 'twin> '

    def __init__(
        self,
        twin: MininetTwin,
        sync: Synchronizer,
        traffic: TrafficLoop | None = None,
        **kwargs: Any,
    ) -> None:
        self.traffic = traffic
        self.twin = twin
        self.sync = sync
        super().__init__(twin.net, **kwargs)  # Mininet's CLI starts its loop

    def onecmd(self, line: str) -> bool:
        """Every command typed at 'twin>' (e.g. pingall, ping) is executed here."""
        with self.sync.lock:
            try:
                return super().onecmd(line)
            except Exception as e:  # a failing command must never kill the twin
                error(f'*** command failed: {e}\n')
                return False

    def _sw_name(self, dpid: int) -> str:
        node = self.twin.switches.get(dpid)
        return node.name if node else str(dpid)

    def do_twin(self, _line: str) -> None:
        "twin: show the Digital Twin and how it maps to the Physical Twin."
        output(self.twin.describe() + '\n')
        state = 'PAUSED' if self.sync.paused else 'running'
        err = f', last error: {self.sync.last_error}' if self.sync.last_error else ''
        output(f'sync: {state}, {self.sync.cycles} cycles{err}\n')

    def do_diff(self, _line: str) -> None:
        "diff: list what differs between the Physical and the Digital Twin."
        try:
            ops = self.sync.pending()
        except RyuClientError as e:
            error(f'cannot read the Physical Twin right now: {e}\n')
            return
        output('\n'.join(str(op) for op in ops) + '\n' if ops else 'twins are identical\n')

    def do_traffic(self, _line: str) -> None:
        "traffic: link load and host-pair traffic in the PT vs the DT (bit/s)."
        report = self.traffic.report if self.traffic else None
        if report is None:
            output('no traffic measurements yet\n')
            return
        hosts = {mac: node.name for mac, node in self.twin.hosts.items()}

        def direction(load: Load | None, index: int) -> str:  # load = (a->b, b->a) or None
            return fmt_bps(load[index]) if load else '-'

        age = time.time() - report['time']
        output(
            f'Link load (measured {age:.0f} s ago)       PT a->b   DT a->b    PT b->a   DT b->a\n'
        )
        for (end_a, end_b), (pt, dt) in sorted(report['links'].items()):
            label = (
                f'{self._sw_name(end_a.dpid)}:{end_a.port} -> '
                f'{self._sw_name(end_b.dpid)}:{end_b.port}'
            )
            output(
                f'  {label:<32} {direction(pt, 0):>9} {direction(dt, 0):>9}  '
                f'{direction(pt, 1):>9} {direction(dt, 1):>9}\n'
            )
        output('Host-pair traffic                           PT        DT   replay\n')
        active = [
            (pair, rates)
            for pair, rates in report['flows'].items()
            if max(rate or 0 for rate in rates) >= 1e3
        ]
        running = self.traffic.replayer.running if self.traffic and self.traffic.replayer else {}
        for (src, dst), (pt_rate, dt_rate) in sorted(active):
            label = f'{hosts.get(src, src)} -> {hosts.get(dst, dst)}'
            replay = 'yes' if (src, dst) in running else 'no'
            output(f'  {label:<38} {fmt_bps(pt_rate):>9} {fmt_bps(dt_rate):>9}   {replay}\n')
        if not active:
            output('  (no host-pair traffic above 1 kbit/s)\n')

    def do_pause(self, _line: str) -> None:
        "pause: stop syncing (what-if mode: change the twin freely)."
        self.sync.pause()
        output('sync paused: the twin is now detached from the PT\n')

    def do_resume(self, _line: str) -> None:
        "resume: restart syncing; the twin goes back to the PT."
        self.sync.resume()
        output('sync resumed\n')

    def do_history(self, line: str) -> None:
        "history [N]: the last N operations the sync applied (default 20)."
        count = int(line) if line.strip().isdigit() else 20
        for when, op, err in list(self.sync.history)[-count:]:
            failed = f'  FAILED: {err}' if err else ''
            output(f'{time.strftime("%H:%M:%S", time.localtime(when))} {op}{failed}\n')
