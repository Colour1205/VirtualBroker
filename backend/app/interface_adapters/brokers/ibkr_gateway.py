from __future__ import annotations

import asyncio
import importlib
import queue
import threading
import time
from typing import Any, Callable, Optional, TypeVar

T = TypeVar("T")


def load_ib_module() -> Any:
    """Import ib_async, falling back to ib_insync (same API); both are optional dependencies."""
    for name in ("ib_async", "ib_insync"):
        try:
            return importlib.import_module(name)
        except ImportError:
            continue
    raise ImportError("Neither ib_async nor ib_insync is installed (pip install ib_async)")


class _Job:
    def __init__(self, fn: Callable[[Any], Any]):
        self.fn = fn
        self.done = threading.Event()
        self.result: Any = None
        self.error: Optional[BaseException] = None
        self.abandoned = False

    def fail(self, error: BaseException) -> None:
        self.error = error
        self.done.set()


class IbkrGateway:
    """Owns the only thread that touches ib_insync, because its IB object is bound to one asyncio loop."""

    def __init__(self, host: str = "127.0.0.1", port: int = 7496, client_id: int = 17, readonly: bool = True,
                 market_data_type: int = 3, module: Any = None, connect_timeout: float = 10):
        self.host = host
        self.port = port
        self.client_id = client_id
        self.readonly = readonly
        self.market_data_type = market_data_type
        self.connect_timeout = connect_timeout
        self._module = module
        self._jobs: queue.Queue[_Job] = queue.Queue()
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ib: Any = None
        self._connected = False
        self._account_id: Optional[str] = None
        self._error: Optional[BaseException] = None

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def account_id(self) -> Optional[str]:
        return self._account_id

    @property
    def module(self) -> Any:
        """The ib namespace in use; only resolved once start() has run unless one was injected."""
        return self._module

    def start(self) -> None:
        """Connect on the IB thread and block until ready; raises ConnectionError with a fix-it hint."""
        if self._connected:
            return
        if self._thread is not None and self._thread.is_alive():
            raise ConnectionError("IBKR gateway is already starting")
        self._wanted = True
        self._ready.clear()
        self._stop.clear()
        self._error = None
        self._thread = threading.Thread(target=self._run, name="ibkr-gateway", daemon=True)
        self._thread.start()
        if not self._ready.wait(self.connect_timeout + 5):
            self._stop.set()
            raise ConnectionError(self._explain(TimeoutError()))
        if self._error is not None:
            self._thread.join(timeout=5)
            raise ConnectionError(self._explain(self._error)) from self._error

    def stop(self) -> None:
        self._wanted = False
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
        self._connected = False

    def call(self, fn: Callable[[Any], T], timeout: float = 15) -> T:
        """Run ``fn(ib)`` on the IB thread; returns its result or re-raises its exception."""
        if threading.current_thread() is self._thread and self._connected:
            return fn(self._ib)
        if not self._connected:
            self._reconnect()
        job = _Job(fn)
        with self._lock:
            if not self._connected:
                raise ConnectionError("TWS is not connected")
            self._jobs.put(job)
        if not job.done.wait(timeout):
            job.abandoned = True
            raise ConnectionError(f"TWS did not answer within {timeout:g} s")
        if job.error is not None:
            raise job.error
        return job.result

    def _reconnect(self) -> None:
        """TWS restarts or drops the socket now and then; once connected, the next request quietly connects again."""
        if not getattr(self, "_wanted", False) or (self._thread is not None and self._thread.is_alive()):
            return
        if time.monotonic() - getattr(self, "_last_attempt", 0.0) < 3:
            return
        self._last_attempt = time.monotonic()
        try:
            self.start()
        except ConnectionError:
            pass

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        ib = None
        try:
            try:
                self._module = self._module or load_ib_module()
                ib = self._module.IB()
                ib.connect(self.host, self.port, clientId=self.client_id, readonly=self.readonly,
                           timeout=self.connect_timeout)
                ib.reqMarketDataType(self.market_data_type)
                accounts = list(ib.managedAccounts())
            except BaseException as exc:
                self._error = exc
                self._ready.set()
                return
            with self._lock:
                self._ib = ib
                self._account_id = accounts[0] if accounts else None
                self._connected = True
            self._ready.set()
            while not self._stop.is_set() and ib.isConnected():
                try:
                    job = self._jobs.get_nowait()
                except queue.Empty:
                    ib.sleep(0.05)
                    continue
                if job.abandoned:
                    continue
                try:
                    job.result = job.fn(ib)
                except BaseException as exc:
                    job.error = exc
                job.done.set()
        finally:
            with self._lock:
                self._connected = False
                while True:
                    try:
                        self._jobs.get_nowait().fail(ConnectionError("TWS is not connected"))
                    except queue.Empty:
                        break
            if ib is not None:
                try:
                    ib.disconnect()
                except Exception:
                    pass
            loop.close()

    def _explain(self, error: BaseException) -> str:
        where = f"{self.host}:{self.port}"
        api = "Enable it under Edit > Global Configuration > API > Settings > 'Enable ActiveX and Socket Clients'."
        if isinstance(error, ImportError):
            return str(error)
        if isinstance(error, ConnectionRefusedError):
            return (f"Could not connect to TWS at {where}. Check that TWS or IB Gateway is running and logged in, "
                    f"and that the API socket port matches. {api}")
        if isinstance(error, TimeoutError):
            return (f"Timed out connecting to TWS at {where}. TWS may be starting up, the API sockets may be "
                    f"disabled ({api}), a login or API-permission dialog may be waiting for you, or client id "
                    f"{self.client_id} may already be in use.")
        text = str(error)
        if isinstance(error, ConnectionError) or "already in use" in text.lower() or "peer closed" in text.lower():
            return (f"TWS at {where} closed the connection ({text or type(error).__name__}). Client id "
                    f"{self.client_id} may already be in use by another API application, or the API is "
                    f"disabled. {api}")
        return f"Could not connect to TWS at {where}: {type(error).__name__}: {text}"
