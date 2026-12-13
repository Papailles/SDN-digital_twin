"""Model of an SDN network.

The same 'Topology' type describes both the PT and what the Digital Twin currently is,
so the two can be diffed.

The observer builds a Topology of the PT, and the twin keeps a Topology of itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Tuple


@dataclass(frozen=True, order=True)
class PortRef:
    """One switch port: (dpid, OpenFlow port number)."""

    dpid: int
    port: int

    def __str__(self) -> str:
        return f'dpid{self.dpid}:{self.port}'


LinkKey = Tuple[PortRef, PortRef]  # (a, b) of a Link


@dataclass
class Switch:
    dpid: int
    name: str  # physical name, ex: "s1"
    ports: dict[int, str] = field(default_factory=dict)  # port_no -> intf name

    def __str__(self) -> str:
        return f'{self.name}(dpid={self.dpid})'


@dataclass
class Link:
    """Switch-to-switch link, with endpoints kept in sorted ordered by dpid (a < b)."""

    a: PortRef
    b: PortRef
    up: bool = True

    @classmethod
    def between(cls, port1: PortRef, port2: PortRef, **fields: bool) -> Link:
        """Ryu lists each link once per direction: sorting gives both the same key."""
        low, high = sorted((port1, port2))
        return cls(low, high, **fields)

    @property
    def key(self) -> LinkKey:
        return (self.a, self.b)

    def __str__(self) -> str:
        state = 'up' if self.up else 'DOWN'
        return f'{self.a}<->{self.b} [{state}]'


@dataclass
class Host:
    mac: str
    ip: str
    attach: PortRef  # switch port the host is plugged into
    up: bool = True

    def __str__(self) -> str:
        down = '' if self.up else ' DOWN'
        return f'{self.ip}/{self.mac}@{self.attach}{down}'


@dataclass
class Topology:
    switches: dict[int, Switch] = field(default_factory=dict)  # dpid -> Switch
    links: dict[LinkKey, Link] = field(default_factory=dict)
    hosts: dict[str, Host] = field(default_factory=dict)  # mac -> Host

    def summary(self) -> str:
        down = sum(1 for link in self.links.values() if not link.up)
        down_txt = f' ({down} down)' if down else ''
        return (
            f'{len(self.switches)} switches, {len(self.links)} links{down_txt}, '
            f'{len(self.hosts)} hosts'
        )
