"""Second, emulated Mininet network with its own controller, driven by the Ops computed by diff.py.

'state' is what the twin currently is. An Op is committed to 'state' only after
it has been applied successfully, if it fails, the next sync cycle produces it
again.

Each `_do_<kind>` method applies one Op kind from diff.py.
"""

from __future__ import annotations

import copy
from typing import Iterable

from mininet.link import Link as MnLink
from mininet.net import Mininet
from mininet.node import Host as MnHost
from mininet.node import OVSSwitch, RemoteController

from . import mnutil
from .diff import (
    ADD_HOST,
    ADD_LINK,
    ADD_SWITCH,
    DEL_HOST,
    DEL_LINK,
    DEL_SWITCH,
    SET_HOST_STATE,
    SET_LINK_STATE,
    Op,
)
from .model import Host, Link, LinkKey, Switch, Topology

PREFIX = 't'  # twin names: s1 -> ts1, h3 -> th3
HOST_PREFIX_LEN = 8  # netmask of twin hosts (Ryu reports IPs without it), as in physical_net


class MininetTwin:
    """A second emulated network, driven entirely by Ops.

    Naming: physical s1 -> twin "ts1", host 10.0.0.7 -> "th7".
    dpid:   twin dpid = DPID_TAG << 56 | physical dpid
    to avoid duplicates (both twins share one OVS).
    """

    DPID_TAG = 0xDD

    def __init__(self, ctrl_ip: str = '127.0.0.1', ctrl_port: int = 6654) -> None:
        self.state = Topology()  # what the twin currently is, updated by _commit
        self.net = Mininet(
            topo=None,
            controller=None,
            switch=OVSSwitch,
            autoSetMacs=False,
            build=False,
        )
        self.net.addController(
            f'{PREFIX}c0', controller=RemoteController, ip=ctrl_ip, port=ctrl_port
        )
        self.net.build()
        self.net.start()
        self.switches: dict[int, OVSSwitch] = {}  # phys dpid -> Mininet switch
        self.hosts: dict[str, MnHost] = {}  # mac -> Mininet host
        self.links: dict[LinkKey, MnLink] = {}  # Mininet link (switch-switch)
        self.host_links: dict[str, MnLink] = {}  # mac -> Mininet link (host-switch)

    # applying Ops
    def apply(self, ops: Iterable[Op]) -> list[tuple[Op, Exception | None]]:
        """Apply ops in order; return a list of (op, error_or_None)."""
        results: list[tuple[Op, Exception | None]] = []
        for op in ops:
            try:
                getattr(self, '_do_' + op.kind.lower())(op.target)
                self._commit(op)
                results.append((op, None))
            except Exception as e:  # retry next cycle
                results.append((op, e))
        return results

    def _commit(self, op: Op) -> None:
        target, state = op.target, self.state
        # update twin's state
        if isinstance(target, Link):
            if op.kind == DEL_LINK:
                state.links.pop(target.key, None)
            elif op.kind == ADD_LINK:
                # deepcopy is used to separate the twin and the PT snapshot's Link objects
                state.links[target.key] = copy.deepcopy(target)
            elif op.kind == SET_LINK_STATE:
                state.links[target.key].up = target.up
        elif isinstance(target, Host):
            if op.kind == DEL_HOST:
                state.hosts.pop(target.mac, None)
            elif op.kind == ADD_HOST:
                # deepcopy is used to separate the twin and the PT snapshot's Host objects
                state.hosts[target.mac] = copy.deepcopy(target)
            elif op.kind == SET_HOST_STATE:
                state.hosts[target.mac].up = target.up
        elif op.kind == DEL_SWITCH:
            state.switches.pop(target.dpid, None)
            # whatever was still attached to the switch is gone with it
            for key in self._links_of_switch(state.links, target.dpid):
                del state.links[key]
            for mac in self._hosts_of_switch(target.dpid):
                del state.hosts[mac]
        elif op.kind == ADD_SWITCH:
            # deepcopy is used to separate the twin and the PT snapshot's Switch objects
            state.switches[target.dpid] = copy.deepcopy(target)

    # helpers
    def _unique(self, name: str) -> str:
        candidate, counter = name, 1
        while candidate in self.net.nameToNode:
            counter += 1
            candidate = f'{name}_{counter}'
        return candidate

    @staticmethod
    def _links_of_switch(links: Iterable[LinkKey], dpid: int) -> list[LinkKey]:
        return [key for key in links if dpid in (key[0].dpid, key[1].dpid)]

    def _hosts_of_switch(self, dpid: int) -> list[str]:
        return [mac for mac, host in self.state.hosts.items() if host.attach.dpid == dpid]

    def twin_dpid(self, dpid: int) -> str:
        """Same dpid with a 0xdd prefix, so both twins can live on one OVS."""
        return f'{(self.DPID_TAG << 56) | dpid:016x}'

    # switches related commands
    def _do_add_switch(self, switch: Switch) -> None:
        name = self._unique(PREFIX + switch.name)
        node = self.net.addSwitch(
            name, cls=OVSSwitch, dpid=self.twin_dpid(switch.dpid), protocols='OpenFlow13'
        )
        node.start(self.net.controllers)
        self.switches[switch.dpid] = node

    def _do_del_switch(self, switch: Switch) -> None:
        node = self.switches.pop(switch.dpid)
        for key in self._links_of_switch(self.links, switch.dpid):
            self.links.pop(key)
        for mac in self._hosts_of_switch(switch.dpid):
            self.host_links.pop(mac, None)
            mnutil.remove_node(self.net, self.hosts.pop(mac))
        mnutil.remove_node(self.net, node)

    # links related commands
    # 'link' is the model Link from the Op, 'mn_link' the Mininet object.
    def _do_add_link(self, link: Link) -> None:  # same port numbers on both ends
        mn_link, _, _ = mnutil.add_link_runtime(
            self.net,
            self.switches[link.a.dpid],
            self.switches[link.b.dpid],
            port1=link.a.port,
            port2=link.b.port,
        )
        self.links[link.key] = mn_link
        if not link.up:
            mnutil.set_link_state(mn_link, False)

    def _do_del_link(self, link: Link) -> None:
        mn_link = self.links.pop(link.key, None)
        if mn_link is not None:
            mnutil.remove_link(self.net, mn_link)

    def _do_set_link_state(self, link: Link) -> None:
        mnutil.set_link_state(self.links[link.key], link.up)

    # hosts related commands
    # 'host' is the model Host from the Op, 'node' the Mininet host.
    def _do_add_host(self, host: Host) -> None:  # same MAC, IP and switch port
        name = self._unique(f'{PREFIX}h{host.ip.split(".")[-1]}')
        node = self.net.addHost(name, ip=f'{host.ip}/{HOST_PREFIX_LEN}', mac=host.mac)
        try:
            mn_link, _, _ = mnutil.add_link_runtime(
                self.net, node, self.switches[host.attach.dpid], port2=host.attach.port
            )
        except Exception:
            mnutil.remove_node(self.net, node)
            raise
        node.configDefault()
        self.hosts[host.mac] = node
        self.host_links[host.mac] = mn_link
        if not host.up:
            mnutil.set_link_state(mn_link, False)

    def _do_del_host(self, host: Host) -> None:
        self.host_links.pop(host.mac, None)
        node = self.hosts.pop(host.mac, None)
        if node is not None:
            mnutil.remove_node(self.net, node)

    def _do_set_host_state(self, host: Host) -> None:
        mnutil.set_link_state(self.host_links[host.mac], host.up)

    def refresh_state(self) -> None:
        """Read each link's real up/down state from its interfaces.
        """

        def is_up(mn_link: MnLink) -> bool:
            return mn_link.intf1.isUp() and mn_link.intf2.isUp()

        for key, mn_link in self.links.items():
            if key in self.state.links:
                self.state.links[key].up = is_up(mn_link)
        for mac, mn_link in self.host_links.items():
            if mac in self.state.hosts:
                self.state.hosts[mac].up = is_up(mn_link)

    def describe(self) -> str:
        """Text for the CLI 'twin' command."""
        lines = ['Digital Twin: ' + self.state.summary()]
        for dpid, node in sorted(self.switches.items()):
            lines.append(f'  {node.name:<6} <- phys dpid {dpid} (twin dpid {node.dpid})')
        for mac, node in sorted(self.hosts.items(), key=lambda item: item[1].name):
            host = self.state.hosts[mac]
            switch_name = self.switches[host.attach.dpid].name
            lines.append(f'  {node.name:<6} {host.ip} {mac} on {switch_name}:{host.attach.port}')
        name = {dpid: node.name for dpid, node in self.switches.items()}
        for (end_a, end_b), link in sorted(self.state.links.items()):
            state = 'up' if link.up else 'DOWN'
            lines.append(
                f'  {name[end_a.dpid]}:{end_a.port} <-> {name[end_b.dpid]}:{end_b.port} {state}'
            )
        return '\n'.join(lines)

    def stop(self) -> None:
        self.net.stop()
