"""Web dashboard available at http://localhost:8082 in the host's browser.

Endpoints:

    GET  /                  the main page (dtwin/static/index.html)
    GET  /api/state         raw json of the twin and physical states, diff, traffic load and history
    POST /api/pause         stop syncing (what-if mode)
    POST /api/resume        restart syncing
    POST /api/whatif/link   {"key": "<dpid>:<port>-<dpid>:<port>", "up": bool}
                            toggle a twin link, only while paused
"""

from __future__ import annotations

import copy
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict

from . import get_logger
from .diff import SET_LINK_STATE, Op, diff
from .model import Host, Link, LinkKey, PortRef, Topology
from .sync import Synchronizer
from .traffic import TrafficLoop
from .twin import MininetTwin

JsonDict = Dict[str, Any]  # a JSON object sent to or received from the page

log = get_logger('dtwin.web')

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')


def key_str(key: LinkKey) -> str:
    end_a, end_b = key
    return f'{end_a.dpid}:{end_a.port}-{end_b.dpid}:{end_b.port}'


def parse_key(text: str) -> LinkKey:
    text_a, text_b = text.split('-')
    port_a, port_b = (PortRef(*map(int, end.split(':'))) for end in (text_a, text_b))
    return Link.between(port_a, port_b).key


class Dashboard:
    def __init__(
        self,
        twin: MininetTwin,
        sync: Synchronizer,
        traffic: TrafficLoop | None = None,
        host: str = '0.0.0.0',
        port: int = 8082,
    ) -> None:
        self.twin = twin
        self.sync = sync
        self.traffic = traffic
        self.addr = (host, port)
        self._dt_cache = Topology()
        self._server: ThreadingHTTPServer | None = None

    def _twin_state(self) -> Topology:
        """Copy of the twin state.
        Used to avoid reading the twin state while it is being updated by the sync thread.
        """
        if self.sync.lock.acquire(timeout=0.3):
            try:
                self._dt_cache = copy.deepcopy(self.twin.state)
            finally:
                self.sync.lock.release()
        return self._dt_cache

    def _names(self) -> tuple[dict[int, str], dict[str, str]]:
        switches = {dpid: node.name for dpid, node in self.twin.switches.items()}
        hosts = {mac: node.name for mac, node in self.twin.hosts.items()}
        return switches, hosts

    @staticmethod
    def _topo_json(
        topo: Topology,
        sw_names: dict[int, str] | None = None,
        host_names: dict[str, str] | None = None,
        pt: bool = True,
    ) -> JsonDict:
        sw_names, host_names = sw_names or {}, host_names or {}

        def host_name(host: Host) -> str:
            # Ryu does not know host names: we format "h<last IP octet>" like in physical_net
            if not pt and host.mac in host_names:
                return host_names[host.mac]
            return ('h' if pt else 'th') + host.ip.split('.')[-1]

        return {
            'switches': [
                {
                    'id': f's{switch.dpid}',
                    'dpid': switch.dpid,
                    'name': switch.name if pt else sw_names.get(switch.dpid, 't' + switch.name),
                }
                for switch in topo.switches.values()
            ],
            'hosts': [
                {
                    'id': 'h' + host.mac,
                    'mac': host.mac,
                    'ip': host.ip,
                    'up': host.up,
                    'sw': f's{host.attach.dpid}',
                    'port': host.attach.port,
                    'name': host_name(host),
                }
                for host in topo.hosts.values()
            ],
            'links': [
                {
                    'key': key_str(key),
                    'a': f's{link.a.dpid}',
                    'b': f's{link.b.dpid}',
                    'pa': link.a.port,
                    'pb': link.b.port,
                    'up': link.up,
                }
                for key, link in topo.links.items()
            ],
        }

    def state(self) -> JsonDict:
        pt = self.sync.pt_state or Topology()
        dt = self._twin_state()
        sw_names, host_names = self._names()
        ops = diff(pt, dt) if self.sync.pt_state is not None else []
        report = self.traffic.report if self.traffic else None
        running = self.traffic.replayer.running if self.traffic and self.traffic.replayer else {}
        link_load: dict[str, JsonDict] = {}
        flows: list[JsonDict] = []
        if report:
            for key, (pt_load, dt_load) in report['links'].items():
                link_load[key_str(key)] = {'pt': pt_load, 'dt': dt_load}
            for (src, dst), (pt_rate, dt_rate) in report['flows'].items():
                if max(pt_rate or 0, dt_rate or 0) >= 1e3:
                    flows.append(
                        {
                            'src': host_names.get(src, src),
                            'dst': host_names.get(dst, dst),
                            'pt': pt_rate,
                            'dt': dt_rate,
                            'replayed': (src, dst) in running,
                        }
                    )
        return {
            'time': time.time(),
            'status': {
                'paused': self.sync.paused,
                'cycles': self.sync.cycles,
                'error': str(self.sync.last_error) if self.sync.last_error else None,
                'pt_summary': pt.summary(),
                'dt_summary': dt.summary(),
                'replays': len(running),
            },
            'pt': self._topo_json(pt),
            'dt': self._topo_json(dt, sw_names, host_names, pt=False),
            'diff': [{'kind': op.kind, 'text': str(op.target)} for op in ops],
            'load': link_load,
            'flows': sorted(flows, key=lambda flow: (flow['src'], flow['dst'])),
            'history': [
                {
                    't': when,
                    'kind': op.kind,
                    'text': str(op.target),
                    'error': str(err) if err else None,
                }
                for when, op, err in list(self.sync.history)[-30:]
            ][::-1],
        }

    def pause(self) -> JsonDict:
        self.sync.pause()
        return {'paused': True}

    def resume(self) -> JsonDict:
        self.sync.resume()
        return {'paused': False}

    def whatif_link(self, body: JsonDict) -> JsonDict:  # click on a twin link while paused
        if not self.sync.paused:
            raise ValueError('pause the sync first: what-if changes only the twin')
        key = parse_key(body['key'])
        with self.sync.lock:
            link = self.twin.state.links.get(key)
            if link is None:
                raise ValueError('no such link in the twin')
            target = copy.deepcopy(link)
            target.up = bool(body['up'])
            ((_, err),) = self.twin.apply([Op(SET_LINK_STATE, target)])
        if err:
            raise ValueError(str(err))
        # add it to history
        self.sync.history.append((time.time(), Op('WHATIF', target), None))
        log.info('what-if: twin link %s set %s', body['key'], 'up' if target.up else 'DOWN')
        return {'key': body['key'], 'up': target.up}

    # server
    def start(self) -> None:
        dash = self

        class Handler(BaseHTTPRequestHandler):
            def _send(
                self, code: int, body: bytes | JsonDict, ctype: str = 'application/json'
            ) -> None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                path = self.path.split('?')[0]
                if path in ('/', '/index.html'):
                    with open(os.path.join(STATIC, 'index.html'), 'rb') as page:
                        self._send(200, page.read(), 'text/html; charset=utf-8')
                elif path == '/api/state':
                    self._send(200, dash.state())
                else:
                    self._send(404, {'error': 'not found'})

            def do_POST(self) -> None:
                length = int(self.headers.get('Content-Length') or 0)
                try:
                    body = json.loads(self.rfile.read(length) or b'{}')
                    routes: dict[str, Callable[[], JsonDict]] = {
                        '/api/pause': lambda: dash.pause(),
                        '/api/resume': lambda: dash.resume(),
                        '/api/whatif/link': lambda: dash.whatif_link(body),
                    }
                    if self.path not in routes:
                        self._send(404, {'error': 'not found'})
                        return
                    self._send(200, routes[self.path]())
                except (ValueError, KeyError) as e:
                    self._send(400, {'error': str(e)})

            def log_message(self, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(self.addr, Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, name='dt-web', daemon=True).start()
        log.info('dashboard on http://%s:%d', *self._server.server_address[:2])

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
