"""Turns the Ryu REST view of the PT into a Topology object.

Ryu removes a link from /v1.0/topology/links as soon as one of its ports goes
down.
The observer remembers every link it has seen and, when one disappears, decides:

- both ports still exist on their switches  -> the link is down
                                                and its state is read from /stats/portdesc;

- a port or switch has gone -> the link was deleted.

Hosts are remembered in the same way.
"""

from __future__ import annotations

from typing import Iterable

from .model import Host, Link, LinkKey, PortRef, Switch, Topology
from .ryu_client import RyuClient, RyuClientError

# Same test as Ryu's own Port.is_down()
OFPPS_LINK_DOWN = 1  # ofp_port_state
OFPPC_PORT_DOWN = 1  # ofp_port_config


def _hex(value: str) -> int:
    """dpid and port_no are sent from ryu as hex strings ("0000000000000001")."""
    return int(value, 16)


def _switch_name(dpid: int, ports: dict[int, str]) -> str:
    """get name 'sX' from port names like 'sX-eth1'. Fall back to 's<dpid>'."""
    prefixes = {name.split('-')[0] for name in ports.values() if '-' in name}
    # if there is more than one prefix in port names, fallback to 's<dpid>'
    if len(prefixes) == 1:
        return prefixes.pop()
    return f's{dpid}'


class PhysicalObserver:
    def __init__(self, client: RyuClient) -> None:
        self.client = client
        self._known_links: dict[LinkKey, Link] = {}
        self._down_cache: dict[int, set[PortRef]] = {}  # last port states per switch
        self._known_hosts: dict[str, Host] = {}

    def _ports_down(self, dpids: Iterable[int]) -> set[PortRef]:
        """Set of PortRef that are down."""
        down: set[PortRef] = set()
        for dpid in dpids:
            try:
                ports = self.client.port_desc(dpid)
            except RyuClientError:
                # We use the switch last known state if known, otherwise empty set.
                down |= self._down_cache.get(dpid, set())
                continue
            sw_down: set[PortRef] = set()
            for port in ports:
                port_no = port.get('port_no')
                if not isinstance(port_no, int):  # port 'LOCAL'
                    continue
                link_down = port.get('state', 0) & OFPPS_LINK_DOWN
                admin_down = port.get('config', 0) & OFPPC_PORT_DOWN
                if link_down or admin_down:
                    sw_down.add(PortRef(dpid, port_no))
            self._down_cache[dpid] = sw_down
            down |= sw_down
        return down

    def snapshot(self) -> Topology:
        """Return the current Topology of the PT.

        Raises RyuClientError if the controller cannot be read.
        Used to keep the twin as it is rather than interpreting it as an empty network.
        """
        sw_json = self.client.switches()
        link_json = self.client.links()
        host_json = self.client.hosts()

        topo = Topology()
        for switch in sw_json:
            dpid = _hex(switch['dpid'])
            ports = {
                _hex(port['port_no']): port.get('name', '') for port in switch.get('ports', [])
            }
            topo.switches[dpid] = Switch(dpid, _switch_name(dpid, ports), ports)

        # Memory of which ports are already used
        used: set[PortRef] = set()

        def port_exists(ref: PortRef) -> bool:
            switch = topo.switches.get(ref.dpid)
            return switch is not None and ref.port in switch.ports

        def is_free(ref: PortRef) -> bool:
            return port_exists(ref) and ref not in used

        # Links seen by Ryu, kept in the twin, sorted with between()
        for entry in link_json:
            src = PortRef(_hex(entry['src']['dpid']), _hex(entry['src']['port_no']))
            dst = PortRef(_hex(entry['dst']['dpid']), _hex(entry['dst']['port_no']))
            if port_exists(src) and port_exists(dst):
                link = Link.between(src, dst)
                topo.links[link.key] = link
                used.update(link.key)

        # Remembered links that Ryu no longer lists. Ryu removes it even if the link is down,
        # but we need to keep it and change the link's state instead
        for key in self._known_links:
            end_a, end_b = key
            if key not in topo.links and is_free(end_a) and is_free(end_b):
                topo.links[key] = Link(end_a, end_b)
                used.update(key)

        down = self._ports_down(topo.switches)
        for link in topo.links.values():
            link.up = link.a not in down and link.b not in down

        # Hosts seen by Ryu, needs an IPv4 and not used port, added to the twin
        for entry in sorted(host_json, key=lambda entry: entry.get('mac', '')):
            ips = [ip for ip in entry.get('ipv4', []) if ip and ip != '0.0.0.0']
            ref = PortRef(_hex(entry['port']['dpid']), _hex(entry['port']['port_no']))
            if ips and is_free(ref):
                mac = entry['mac'].lower()
                topo.hosts[mac] = Host(mac, sorted(ips)[0], ref, up=ref not in down)
                used.add(ref)

        # Remembered hosts that Ryu no longer lists, when a switch - host link is down
        # we keep a remembered host as long as its port is still free and exists.
        for mac, old in self._known_hosts.items():
            if mac not in topo.hosts and is_free(old.attach):
                topo.hosts[mac] = Host(mac, old.ip, old.attach, up=old.attach not in down)
                used.add(old.attach)

        # we replace last cycle memory with this cycle's state
        if topo.switches:
            self._known_links = dict(topo.links)
            self._known_hosts = dict(topo.hosts)
        return topo
