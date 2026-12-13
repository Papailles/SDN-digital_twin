"""diff(pt, dt) returns an ordered list of Ops
that turn the twin (`dt`) into a copy of the PT (`pt`).

Ops order: everything is deleted first, then added, then modified.

Every change the twin makes starts as an Op computed here: in the twin's log,
each "sync  ADD_LINK ..." line is one Op.
"""

from __future__ import annotations

from dataclasses import dataclass

from .model import Host, Link, Switch, Topology

# list of available ops
DEL_LINK = 'DEL_LINK'
DEL_HOST = 'DEL_HOST'
DEL_SWITCH = 'DEL_SWITCH'
ADD_SWITCH = 'ADD_SWITCH'
ADD_LINK = 'ADD_LINK'
ADD_HOST = 'ADD_HOST'
# switch - switch links
SET_LINK_STATE = 'SET_LINK_STATE'
# host - switch links
SET_HOST_STATE = 'SET_HOST_STATE'


@dataclass
class Op:
    kind: str
    target: Switch | Link | Host  # the PT's one for ADD/SET

    def __str__(self) -> str:
        return f'{self.kind:<14} {self.target}'


def diff(pt: Topology, dt: Topology) -> list[Op]:
    """Both arguments are Topology objects: 'pt' as observed, 'dt' as the twin is now."""
    ops: list[Op] = []

    def host_moved(pt_host: Host, dt_host: Host) -> bool:
        return pt_host.attach != dt_host.attach or pt_host.ip != dt_host.ip

    # deletions: in the twin but not (or no longer the same) in the PT
    for key, link in dt.links.items():
        if key not in pt.links:
            ops.append(Op(DEL_LINK, link))
    for mac, host in dt.hosts.items():
        pt_host = pt.hosts.get(mac)
        if pt_host is None or host_moved(pt_host, host):
            ops.append(Op(DEL_HOST, host))
    for dpid, switch in dt.switches.items():
        if dpid not in pt.switches:
            ops.append(Op(DEL_SWITCH, switch))

    # additions: in the PT but not in the twin
    for dpid, switch in pt.switches.items():
        if dpid not in dt.switches:
            ops.append(Op(ADD_SWITCH, switch))
    for key, link in pt.links.items():
        if key not in dt.links:
            ops.append(Op(ADD_LINK, link))
    for mac, host in pt.hosts.items():
        dt_host = dt.hosts.get(mac)
        if dt_host is None or host_moved(host, dt_host):
            ops.append(Op(ADD_HOST, host))

    # modifications: in both, but up/down differs
    for key, link in pt.links.items():
        dt_link = dt.links.get(key)
        if dt_link is not None and dt_link.up != link.up:
            ops.append(Op(SET_LINK_STATE, link))
    for mac, host in pt.hosts.items():
        dt_host = dt.hosts.get(mac)
        if dt_host is not None and not host_moved(host, dt_host) and dt_host.up != host.up:
            ops.append(Op(SET_HOST_STATE, host))
    return ops
