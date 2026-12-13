"""Synchronizer: a loop to keep the DT in sync with the PT.

step is the main method, called by run() every interval seconds. It does:

- pt  = observer.snapshot()            # PT through Ryu REST
- ops = diff(pt, twin.state)           # diffs between PT and DT
- twin.apply(ops)                      # make the DT match

The loop runs every 'interval' seconds (default 0.5 s)

The fcts pause() / pending() / resume() are used for the what-if mode
"""

from __future__ import annotations

import collections
import threading
import time
from typing import List, Optional, Tuple

from . import get_logger
from .diff import Op, diff
from .model import Topology
from .observer import PhysicalObserver
from .ryu_client import RyuClientError
from .twin import MininetTwin

Result = Tuple[Op, Optional[Exception]]  # an applied Op and its error (None if it worked)
Results = List[Result]
HistoryEntry = Tuple[float, Op, Optional[Exception]]  # (time, op, error)

log = get_logger('dtwin.sync')


class Synchronizer(threading.Thread):
    def __init__(
        self,
        observer: PhysicalObserver,
        twin: MininetTwin,
        interval: float = 0.5,
        empty_grace: float = 15.0,
    ) -> None:
        super().__init__(name='dt-sync', daemon=True)
        self.observer = observer
        self.twin = twin
        self.interval = interval
        self.lock = threading.RLock()  # shared lock
        self.empty_grace = empty_grace  # seconds
        self.history: collections.deque[HistoryEntry] = collections.deque(maxlen=500)
        self.cycles = 0
        self.last_error: RyuClientError | None = None
        self._empty_since: float | None = None
        self._paused = threading.Event()
        self._halt = threading.Event()
        self.pt_state: Topology | None = None  # latest PT snapshot (used by traffic and dashboard)

    def step(self) -> Results:
        """Run one observe/diff/apply cycle and return [(op, err)].

        Raises RyuClientError if the controller cannot be reached.
        """
        pt = self.observer.snapshot()
        self.pt_state = pt
        self.cycles += 1
        # Only wipe the twin if the PT stays empty for `empty_grace` seconds.
        if not pt.switches and self.twin.state.switches:
            now = time.time()
            if self._empty_since is None:
                self._empty_since = now
            if now - self._empty_since < self.empty_grace:
                log.warning(
                    'PT looks empty for %.0f s, keeping twin (grace %.0f s)',
                    now - self._empty_since,
                    self.empty_grace,
                )
                return []
        else:
            self._empty_since = None

        with self.lock:
            # read the twin state again, in case it was modified by hand
            self.twin.refresh_state()
            ops = diff(pt, self.twin.state)
            if not ops:
                return []
            started = time.time()
            results = self.twin.apply(ops)
            elapsed = time.time() - started
        for op, err in results:
            self.history.append((time.time(), op, err))
            if err is None:
                log.info('sync  %s', op)
            else:
                log.error('FAIL  %s: %s', op, err)
        log.info(
            'applied %d op(s) in %.0f ms -> twin: %s',
            len(results),
            elapsed * 1000,
            self.twin.state.summary(),
        )
        return results

    def pending(self) -> list[Op]:
        """Return the list of ops that would be applied if step() were called now. 
        Used by diff command and dashboard."""
        pt = self.observer.snapshot()
        with self.lock:
            self.twin.refresh_state()
            return diff(pt, self.twin.state)

    # thread control
    def run(self) -> None:
        # halt() is set when the thread should stop
        while not self._halt.is_set():
            # pause = no apply, only snapshot
            if self._paused.is_set():
                try:
                    self.pt_state = self.observer.snapshot()
                except RyuClientError:
                    pass
                with self.lock:
                    self.twin.refresh_state()
            else:
                try:
                    self.step()
                    if self.last_error:
                        log.info('controller reachable again')
                    self.last_error = None
                except RyuClientError as e:
                    if str(e) != str(self.last_error):
                        log.warning('cannot read PT, twin kept as is: %s', e)
                    self.last_error = e
                except Exception:
                    log.exception('unexpected error in sync cycle')
            self._halt.wait(self.interval)

    def pause(self) -> None:
        """What-if mode: stop applying (but keep observing)."""
        self._paused.set()

    def resume(self) -> None:
        """Resume syncing: changes made by hand in the twin are rolled back."""
        with self.lock:
            self.twin.refresh_state()
        self._paused.clear()

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    def stop(self) -> None:
        self._halt.set()
