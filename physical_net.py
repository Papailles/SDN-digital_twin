#!/usr/bin/env python3
"""Physical Twin (PT): an SDN network emulated in Mininet and controlled by Ryu #1.

    without start_all.sh: sudo ./physical_net.py        # needs scripts/run_ryu.sh pt

Besides the standard Mininet CLI, these commands change the network at runtime
so the Digital Twin has something to follow (the 'physical>' prompt):

    addhost  NAME SWITCH [IP]      add a host (announces itself to Ryu)
    delhost  NAME                  remove a host
    addswitch NAME                 add a switch
    delswitch NAME                 remove a switch that has no links left
    addlink  N1 N2                 add a link
    dellink  N1 N2                 remove the link(s) between N1 and N2
    link     N1 N2 up|down         bring a link up/down (built in)
    udpflow  SRC DST MBPS [SECS]   start a background UDP flow (iperf)
    stopflows                      stop all flows started with udpflow
    announce                       make every host send one packet so Ryu learns it
"""

from __future__ import annotations

import argparse
import os
import re
import signal
import sys
import time
from typing import Any, Iterable

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mininet.cli import CLI
from mininet.log import error, info, output, setLogLevel
from mininet.net import Mininet
from mininet.node import Host, Node, OVSSwitch, RemoteController

from dtwin import mnutil


def build_topology(net: Mininet) -> None:
    """The demo network: 4 switches, 4 hosts, loop-free (simple_switch_13 has no STP).

    h1  h2
     \\/
      s1 ---- s2 ---- s3 -- h3
              |
              s4 -- h4
    """
    s1, s2, s3, s4 = (net.addSwitch(f's{i}') for i in range(1, 5))
    h1, h2, h3, h4 = (net.addHost(f'h{i}') for i in range(1, 5))
    net.addLink(s1, s2)
    net.addLink(s2, s3)
    net.addLink(s2, s4)
    net.addLink(h1, s1)
    net.addLink(h2, s1)
    net.addLink(h3, s3)
    net.addLink(h4, s4)


# Runtime-modification CLI (physical> prompt)


def announce(net: Mininet, hosts: Iterable[Host] | None = None) -> None:
    """Ryu's host discovery learn hosts with their IPv4 address.

    Ryu learns a host's IP only from ARP/IPv4 packets that reach the controller.
    Once simple_switch_13 has installed flows, ryu receives nothing.
    A ping to the subnet broadcast address always goes to the controller.
    """
    for host in hosts or net.hosts:
        broadcast = f"$(ip -4 -o addr show dev {host.defaultIntf()} | awk '{{print $6}}')"
        host.cmd(f'ping -b -c1 -W1 {broadcast} >/dev/null 2>&1 &')


class PhysicalCLI(CLI):
    prompt = 'physical> '

    def __init__(self, mininet: Mininet, **kwargs: Any) -> None:
        # Mininet hosts share the VM's PID namespace: pkill/pgrep inside a host
        # would also hit the Digital Twin's iperfs. So we track our own PIDs.
        self._servers: set[str] = set()  # names of hosts running an iperf server
        self._flow_pids: list[int] = []
        super().__init__(mininet, **kwargs)  # Mininet's CLI starts its loop

    def onecmd(self, line: str) -> bool:
        """Run one command, a failing command never stop the whole network.

        Without this fct, any exception ends the CLI loop, then main(),
        then the Physical Twin goes down.
        """
        try:
            return super().onecmd(line)
        except Exception as e:
            error(f'*** command failed: {e}\n')
            return False

    def _is_host(self, node: Node) -> bool:
        return node in self.mn.hosts

    def _is_switch(self, node: Node) -> bool:
        return node in self.mn.switches

    def _nodes(self, line: str, count: int) -> list[Any] | None:
        """Split a command 'line' into 'count' Mininet nodes and the rest as strings.
        For ex: addlink h1 s1 test foo -> [h1, s1, 'test', 'foo'].
        """
        args = line.split()
        if len(args) < count:
            error(f'expected {count} argument(s)\n')
            return None
        try:
            return [self.mn[name] for name in args[:count]] + args[count:]
        except KeyError as e:
            error(f'unknown node {e}\n')
            return None

    def do_addhost(self, line: str) -> None:
        "addhost NAME SWITCH [IP]: add a host to a switch at runtime."
        args = line.split()
        if len(args) < 2:
            error('usage: addhost NAME SWITCH [IP]\n')
            return
        name, swname = args[0], args[1]
        if name in self.mn or swname not in self.mn:
            error('bad name(s)\n')
            return
        # num: replaces everything that is not a digit in the name with '' and converts to int
        # h5 -> 5
        num = int(re.sub(r'\D', '', name) or len(self.mn.hosts) + 1)
        ip = args[2] if len(args) > 2 else f'10.0.0.{num}'
        mac = f'00:00:00:00:{(num >> 8) & 0xFF:02x}:{num & 0xFF:02x}'
        host = self.mn.addHost(name, ip=f'{ip}/8', mac=mac)
        _, _, port = mnutil.add_link_runtime(self.mn, host, self.mn[swname])
        host.configDefault()
        announce(self.mn, [host])
        output(f'added {name} ({ip}, {mac}) on {swname} port {port}\n')

    def do_delhost(self, line: str) -> None:
        "delhost NAME: remove a host."
        nodes = self._nodes(line, 1)
        if nodes and not self._is_host(nodes[0]):
            error(f'{nodes[0]} is not a host\n')
        elif nodes:
            mnutil.remove_node(self.mn, nodes[0])
            output(f'removed {nodes[0].name}\n')

    def do_addswitch(self, line: str) -> None:
        "addswitch NAME: add a switch (connect it with addlink)."
        name = line.strip()
        if not name or name in self.mn:
            error('usage: addswitch NAME (new name)\n')
            return
        # Mininet derives the dpid from the first number in the name (s5 -> 5)
        numbers = re.findall(r'\d+', name)
        if not numbers:
            error('a switch name needs a number, e.g. s5: Mininet derives the dpid from it\n')
            return
        dpid = int(numbers[0])
        if any(int(other.dpid, 16) == dpid for other in self.mn.switches):
            error(f'dpid {dpid} is already used by another switch: pick another number\n')
            return
        switch = self.mn.addSwitch(name, cls=OVSSwitch, protocols='OpenFlow13')
        switch.start(self.mn.controllers)
        output(f'added switch {name} (dpid {switch.dpid})\n')

    def do_delswitch(self, line: str) -> None:
        "delswitch NAME: remove a switch; it must have no links left."
        nodes = self._nodes(line, 1)
        if not nodes:
            return
        switch = nodes[0]
        if not self._is_switch(switch):
            error(f'{switch} is not a switch\n')
            return
        links = mnutil.links_of(self.mn, switch)
        if links:
            peers = sorted(
                {
                    link.intf2.node.name if link.intf1.node is switch else link.intf1.node.name
                    for link in links
                }
            )
            error(
                f'{switch} still has {len(links)} link(s), to {", ".join(peers)}: '
                f'remove them first with dellink (or delhost)\n'
            )
            return
        mnutil.remove_node(self.mn, switch)
        output(f'removed switch {switch.name}\n')

    def do_addlink(self, line: str) -> None:
        "addlink N1 N2: add a link at runtime."
        nodes = self._nodes(line, 2)
        if not nodes:
            return
        node1, node2 = nodes[:2]
        if node1 is node2:
            error('a node cannot be linked to itself\n')
            return
        for node in (node1, node2):
            if not (self._is_host(node) or self._is_switch(node)):
                error(f'{node} is neither a host nor a switch\n')
                return
        if self._is_host(node1) and self._is_host(node2):
            # the controller never sees host-to-host links
            error(
                'a link needs at least one switch: host-to-host links are invisible '
                'to the controller\n'
            )
            return
        for node in (node1, node2):
            if self._is_host(node) and mnutil.links_of(self.mn, node):
                # One host = one port on one switch.
                error(f'{node} is already connected: remove its link first (dellink)\n')
                return
        _, port1, port2 = mnutil.add_link_runtime(self.mn, node1, node2)
        for node in (node1, node2):
            if not mnutil.is_switch(node):
                node.configDefault()
                announce(self.mn, [node])
        output(f'added link {node1}:{port1} <-> {node2}:{port2}\n')

    def do_dellink(self, line: str) -> None:
        "dellink N1 N2: remove the link(s) between two nodes."
        nodes = self._nodes(line, 2)
        if nodes:
            links = mnutil.links_between(self.mn, nodes[0], nodes[1])
            for link in links:
                mnutil.remove_link(self.mn, link)
            output(f'removed {len(links)} link(s)\n')
            for node in nodes[:2]:
                if links and self._is_host(node) and not mnutil.links_of(self.mn, node):
                    output(
                        f'note: {node} is now unplugged, so the controller (and the '
                        f'twin) can no longer see it; `addlink {node} <switch>` brings '
                        'it back\n'
                    )

    def do_udpflow(self, line: str) -> None:
        "udpflow SRC DST MBPS [SECONDS]: background UDP iperf flow (default 300 s)."
        nodes = self._nodes(line, 2)
        if not nodes or len(nodes) < 3:
            error('usage: udpflow SRC DST MBPS [SECONDS]\n')
            return
        src, dst, mbps = nodes[0], nodes[1], float(nodes[2])
        secs = int(nodes[3]) if len(nodes) > 3 else 300
        if dst.name not in self._servers:
            # start the iperf server on the destination host
            dst.cmd('iperf -s -u > /dev/null 2>&1 &')
            self._servers.add(dst.name)
        out = src.cmd(
            f'iperf -u -c {dst.IP()} -b {int(mbps * 1000)}K -t {secs} > /dev/null 2>&1 & echo $!'
        )
        pid = int(out.strip().split()[-1])
        self._flow_pids.append(pid)
        output(f'UDP {src} -> {dst} at {mbps:.1f} Mbit/s for {secs} s (pid {pid})\n')

    def do_stopflows(self, _line: str) -> None:
        "stopflows: stop all iperf flows started with udpflow."
        for pid in self._flow_pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        output(f'{len(self._flow_pids)} flow(s) stopped\n')
        self._flow_pids.clear()

    def do_announce(self, _line: str) -> None:
        "announce: every host sends one ping to the bc addr so the controller learns it."
        announce(self.mn)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.parse_args()

    setLogLevel('info')
    net = Mininet(controller=None, autoSetMacs=True, switch=OVSSwitch, build=False)
    net.addController(
        'c0', controller=RemoteController, ip='127.0.0.1', port=6653
    )  # Ryu #1 (scripts/run_ryu.sh pt)
    build_topology(net)
    for switch in net.switches:
        switch.protocols = 'OpenFlow13'
    net.build()
    net.start()
    info('*** Waiting for switches to connect to the controller\n')
    net.waitConnected(timeout=15)
    time.sleep(2)  # let Ryu fetch port descriptions first
    info('*** Announcing hosts to the controller\n')
    announce(net)
    try:
        PhysicalCLI(net)  # runs until 'exit'
    finally:
        net.stop()


if __name__ == '__main__':
    main()
