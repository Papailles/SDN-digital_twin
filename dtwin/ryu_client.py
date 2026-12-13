"""Small client for the Ryu northbound REST API."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Dict, List

Json = Any  # whatever json.loads returns
JsonDict = Dict[str, Any]  # one JSON object (a switch, a link, a port, a flow...)
JsonList = List[JsonDict]


class RyuClientError(Exception):
    """The controller could not be reached or returned something unusable."""


class RyuClient:
    def __init__(self, base_url: str = 'http://127.0.0.1:8080', timeout: float = 3.0) -> None:
        self.base_url: str = base_url.rstrip('/')
        self.timeout: float = timeout

    def get(self, path: str) -> Json:
        url = self.base_url + path
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as resp:
                body = resp.read().decode('utf-8')
        except (urllib.error.URLError, OSError) as e:
            raise RyuClientError(f'GET {url} failed: {e}') from e
        try:
            return json.loads(body) if body.strip() else None
        except ValueError as e:
            raise RyuClientError(f'GET {url}: invalid JSON') from e

    # Get topology from ryu.app.rest_topology
    def switches(self) -> JsonList:
        return self.get('/v1.0/topology/switches') or []

    def links(self) -> JsonList:
        return self.get('/v1.0/topology/links') or []

    def hosts(self) -> JsonList:
        return self.get('/v1.0/topology/hosts') or []

    # Get statistics from ryu.app.ofctl_rest
    def _per_dpid(self, kind: str, dpid: int) -> JsonList:
        data = self.get(f'/stats/{kind}/{dpid}') or {}
        return data.get(str(dpid), [])

    def port_desc(self, dpid: int) -> JsonList:  # port up/down
        return self._per_dpid('portdesc', dpid)

    def port_stats(self, dpid: int) -> JsonList:  # bytes per port, used for link load
        return self._per_dpid('port', dpid)

    def flow_stats(self, dpid: int) -> JsonList:  # bytes per flow, used for host-pair traffic
        return self._per_dpid('flow', dpid)

    def is_alive(self) -> bool:
        try:
            self.switches()
            return True
        except RyuClientError:
            return False
