"""Owns the active trading mode and swaps it on request. It knows nothing about how a mode is built: that is the job of
the ``SessionBuilderInterface`` objects it is given."""
from __future__ import annotations

import json
from pathlib import Path
from threading import RLock
from typing import Sequence

from backend.app.use_cases.session_builder_interface import SessionBuilderInterface

DEFAULT_MODE = "debug"
SAFE_RESTART_MODE = "paper"


class FixedHub:
    """A single session that cannot change mode. Used by tests and embedding."""
    epoch = 0

    def __init__(self, session):
        self.terminal = session

    def status(self) -> dict:
        return {"mode": self.terminal.mode, "modes": [self.terminal.mode], "switchable": False, "connected": True, "account": None}

    def switch(self, mode: str) -> dict:
        raise ValueError("Switching mode is not available here")

    def close(self) -> None:
        self.terminal.close()


class Hub:
    def __init__(self, data_dir, builders: Sequence[SessionBuilderInterface]):
        self.data_dir = Path(data_dir)
        self.builders = {builder.mode: builder for builder in builders}
        self.lock = RLock()
        self.terminal = None  # the active TradingSession
        self.epoch = 0  # bumps on every switch so connected browsers know to start over

    # ---- lifecycle ----
    def start(self) -> None:
        """Open the last mode used. A restart never re-enters live trading on its own: it falls back to paper."""
        mode = self._saved_mode()
        if mode == "live":
            mode = SAFE_RESTART_MODE
        self.terminal = self._open(mode, strict=False) or self._open(DEFAULT_MODE, strict=True)

    def switch(self, mode: str) -> dict:
        if mode not in self.builders:
            raise ValueError("Choose " + ", ".join(self.builders))
        with self.lock:
            if self.terminal is not None and self.terminal.mode == mode:
                return self.status()
            fresh = self._open(mode, strict=True)  # a failed connection raises and leaves the current mode untouched
            previous, self.terminal = self.terminal, fresh
            self.epoch += 1
            if previous is not None:
                previous.close()
            self._save_mode(mode)
            return self.status()

    def close(self) -> None:
        with self.lock:
            if self.terminal is not None:
                self.terminal.close()

    def status(self) -> dict:
        session = self.terminal
        gateway = session.gateway
        return {"mode": session.mode, "modes": list(self.builders), "switchable": True,
                "connected": True if gateway is None else bool(gateway.connected),
                "account": None if gateway is None else gateway.account_id}

    # ---- helpers ----
    def _open(self, mode: str, strict: bool):
        try:
            session = self.builders[mode].build()
        except ConnectionError:
            if strict:
                raise
            return None
        for thread in session.threads:
            thread.start()
        return session

    def _saved_mode(self) -> str:
        try:
            mode = json.loads((self.data_dir / "mode.json").read_text())["mode"]
            return mode if mode in self.builders else DEFAULT_MODE
        except (OSError, ValueError, KeyError):
            return DEFAULT_MODE

    def _save_mode(self, mode: str) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "mode.json").write_text(json.dumps({"mode": mode}))
