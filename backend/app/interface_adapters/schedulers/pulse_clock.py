from __future__ import annotations

import sys
from threading import Event, Thread


class PulseClock(Thread):
    """Calls ``session.pulse()`` on a fixed beat: re-checks open orders, take-profit and stop-loss, and strategy runs."""

    def __init__(self, session, seconds: float):
        super().__init__(daemon=True, name="pulse-clock")
        self.session, self.seconds, self.stop_event = session, seconds, Event()

    def run(self) -> None:
        while not self.stop_event.wait(self.seconds):
            try:
                self.session.pulse()
            except ValueError as exc:  # another server owns a stepped clock; stop rather than fight over it
                print(f"Live simulation stopped: {exc}", file=sys.stderr, flush=True)
                return
            except Exception as exc:  # keep going through a one-off failure
                print(f"Live simulation error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
