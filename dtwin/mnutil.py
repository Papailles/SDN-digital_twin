"""Runtime Mininet helpers shared by the Physical and the Digital Twin.

Both twins need to change the network while it is running, which Mininet does not support,
so these helpers wrap addtionnal steps:

- attach a new interface to a running OVS bridge with a fixed OpenFlow port
  number ('ofport_request'), so that port numbers match between the twins

- detach the OVS port before deleting a link, so no stale ports are left behind;

- bringing a link up or down.
"""

from __future__ import annotations

from mininet.link import Intf, Link
from mininet.net import Mininet
from mininet.node import Node, OVSSwitch


def is_switch(node: Node) -> bool:
    return isinstance(node, OVSSwitch)


def attach_port(switch: OVSSwitch, intf: Intf, port: int) -> None:
    """Add 'intf' to the running OVS bridge 'switch' as OpenFlow port 'port'.

    Mininet's OVSSwitch.attach() lets OVS pick the port number, we dont use it
    to have the same port numbers in both twins.
    """
    switch.vsctl(
        'add-port',
        switch.name,
        intf.name,
        '--',
        'set',
        'Interface',
        intf.name,
        f'ofport_request={port}',
    )
    switch.cmd('ip link set dev', intf.name, 'up')


def add_link_runtime(
    net: Mininet,
    node1: Node,
    node2: Node,
    port1: int | None = None,
    port2: int | None = None,
) -> tuple[Link, int, int]:
    """Create a link between two nodes of a running network.

    Ports left as None get the next free number.
    """
    link = net.addLink(node1, node2, port1=port1, port2=port2)
    port1 = node1.ports[link.intf1]  # the numbers actually used by OVS
    port2 = node2.ports[link.intf2]
    if is_switch(node1):
        attach_port(node1, link.intf1, port1)
    if is_switch(node2):
        attach_port(node2, link.intf2, port2)
    return link, port1, port2


def remove_link(net: Mininet, link: Link) -> None:
    """Remove a link, OVS ports first."""
    for intf in (link.intf1, link.intf2):
        if is_switch(intf.node):
            intf.node.vsctl('--if-exists', 'del-port', intf.node.name, intf.name)
    net.delLink(link)


def links_of(net: Mininet, node: Node) -> list[Link]:
    return [link for link in net.links if node in (link.intf1.node, link.intf2.node)]


def links_between(net: Mininet, node1: Node, node2: Node) -> list[Link]:
    return [link for link in net.links if {link.intf1.node, link.intf2.node} == {node1, node2}]


def remove_node(net: Mininet, node: Node) -> None:
    """Remove a host or switch and every link attached to it."""
    for link in links_of(net, node):
        remove_link(net, link)
    node.stop(deleteIntfs=True)
    group = net.switches if is_switch(node) else net.hosts
    if node in group:
        group.remove(node)
    net.nameToNode.pop(node.name, None)


def set_link_state(link: Link, up: bool) -> None:
    """Bring both ends of a link up or down."""
    for intf in (link.intf1, link.intf2):
        intf.ifconfig('up' if up else 'down')
