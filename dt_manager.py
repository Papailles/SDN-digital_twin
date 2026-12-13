#!/usr/bin/env python3
"""Digital Twin manager: generates the twin network and keeps it in sync.

    without start_all.sh: sudo ./dt_manager.py     # PT Ryu REST on :6653 (OpenFlow) / :8080 (REST);
    twin Ryu on :6654 (OpenFlow) / :8081 (REST)

Manager waits for the PT controller, reads the topology through the Ryu REST API,
builds the twin, and then keeps applying every change it sees.

main() generates the twin (first sync), then starts the Synchronizer, the
TrafficLoop, the Dashboard and the 'twin>' CLI.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mininet.log import setLogLevel

from dtwin import get_logger
from dtwin.cli import TwinCLI
from dtwin.observer import PhysicalObserver
from dtwin.ryu_client import RyuClient, RyuClientError
from dtwin.sync import Synchronizer
from dtwin.traffic import TrafficLoop, TrafficMonitor, TrafficReplayer
from dtwin.twin import MininetTwin
from dtwin.web import Dashboard

log = get_logger('dtwin')


def wait_for_controller(client: RyuClient, timeout: float) -> None:
    deadline = time.time() + timeout
    while True:
        if client.is_alive():
            return
        if time.time() > deadline:
            sys.exit(f'Ryu REST API not reachable at {client.base_url}')
        log.info('waiting for the PT controller at %s ...', client.base_url)
        time.sleep(2)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        '--ryu-url',
        default='http://127.0.0.1:8080',
        help='northbound REST API of the Physical Twin controller',
    )
    parser.add_argument(
        '--twin-ryu-url',
        default='http://127.0.0.1:8081',
        help="REST API of the twin controller (to measure the twin's own traffic)",
    )
    parser.add_argument(
        '--no-replay', action='store_true', help='measure traffic but do not replay it in the twin'
    )
    parser.add_argument(
        '--web-port',
        type=int,
        default=8082,
        help='web dashboard port (ComNetsEmu forwards 8082 to the host); 0 = off',
    )
    parser.add_argument('--log-file', default='dt_manager.log')
    args = parser.parse_args()
    if os.geteuid() != 0:
        sys.exit('Mininet needs root: run with sudo')

    # Configure only our own logger, so Mininet's messages are not duplicated.
    fmt = logging.Formatter('%(asctime)s %(levelname)-5s %(message)s', '%H:%M:%S')
    log.setLevel(logging.INFO)
    log.propagate = False
    for handler in (logging.FileHandler(args.log_file), logging.StreamHandler()):
        handler.setFormatter(fmt)
        log.addHandler(handler)

    client = RyuClient(args.ryu_url)
    wait_for_controller(client, timeout=60)
    observer = PhysicalObserver(client)

    setLogLevel('output')  # Mininet's own messages: CLI results
    twin = MininetTwin()  # its own controller: ryu #2 on openflow port 6654

    sync = Synchronizer(observer, twin)

    # Generation, empty twin
    started = time.time()
    try:
        results = sync.step()
    except RyuClientError as e:
        log.warning('first snapshot failed (%s); the sync loop will retry', e)
        results = []
    log.info(
        '=== Digital Twin generated in %.2f s (%d ops): %s ===',
        time.time() - started,
        len(results),
        twin.state.summary(),
    )

    # Starting the twin CLI, sync, traffic and web processes
    sync.start()
    twin_client = RyuClient(args.twin_ryu_url)
    replayer: TrafficReplayer | None = None
    if not args.no_replay:
        replayer = TrafficReplayer(twin)
    traffic = TrafficLoop(
        sync,
        TrafficMonitor(client),
        TrafficMonitor(twin_client, (1 << 56) - 1),
        replayer,
    )
    traffic.start()
    dashboard: Dashboard | None = None
    if args.web_port:
        dashboard = Dashboard(twin, sync, traffic, port=args.web_port)
        try:
            dashboard.start()
        except OSError as e:
            log.warning('dashboard not started (port %d): %s', args.web_port, e)
            dashboard = None
    try:
        TwinCLI(twin, sync, traffic=traffic)  # runs until 'exit' or Ctrl-D
    except KeyboardInterrupt:
        pass
    finally:
        if dashboard:
            dashboard.stop()
        traffic.stop()
        sync.stop()
        twin.stop()


if __name__ == '__main__':
    main()
