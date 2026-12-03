"""Local trading terminal. Start with python -m backend.server."""
import argparse
import json
import re
from decimal import InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from backend.app.app_factory import build_trading_session
from backend.app.interface_adapters.schedulers.pulse_clock import PulseClock
from backend.app.interface_adapters.streaming.stream_hub import StreamHub
from backend.app.interface_adapters.streaming.websocket import OP_CLOSE, OP_PING, OP_TEXT, Connection, accept_key, read_message
from backend.app.session_builders import build_hub
from backend.app.use_cases.older_candles import LONG, STEP_SECONDS, older_candles
from backend.app.use_cases.session_hub import FixedHub

STEP_LOOKUP = set(LONG) | set(STEP_SECONDS)

LiveClock = PulseClock  # the name earlier scripts and tests use

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
ASSETS = {"/": ("index.html", "text/html; charset=utf-8"), "/terminal.css": ("terminal.css", "text/css"),
          "/terminal.js": ("terminal.js", "text/javascript"), "/chart.js": ("chart.js", "text/javascript"),
          "/performance.js": ("performance.js", "text/javascript"), "/tips.js": ("tips.js", "text/javascript"),
          "/sizing.js": ("sizing.js", "text/javascript"), "/stream.js": ("stream.js", "text/javascript"), "/lab.js": ("lab.js", "text/javascript"),
          "/indicators.js": ("indicators.js", "text/javascript"), "/backtest.js": ("backtest.js", "text/javascript"), "/options.js": ("options.js", "text/javascript"),
          "/favicon.svg": ("favicon.svg", "image/svg+xml")}
CSP = ("default-src 'self'; connect-src 'self' ws://127.0.0.1:* ws://localhost:*; "
       "frame-ancestors 'none'; object-src 'none'")


def Terminal(store, strategies_dir=None, *, feed=None, broker=None, mode="debug", gateway=None):  # noqa: N802
    """Compatibility entry point for scripts and tests: build a trading session the way they expect.
    Without ``feed`` it is a simulation stepped by hand."""
    return build_trading_session(store, mode=mode, feed=feed, broker=broker, strategies_dir=strategies_dir, gateway=gateway)


def make_server(port, source):
    """``source`` is a Terminal, or a Hub that can switch between trading modes."""
    hub = source if hasattr(source, "switch") else FixedHub(source)
    stream = StreamHub(hub)
    stream.start()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, value, mime="application/json"):
            body = value if isinstance(value, bytes) else json.dumps(value, allow_nan=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(body)

        def local(self):
            port = self.server.server_port
            return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

        def do_GET(self):
            if not self.local():
                return self.reply(403, {"error": "Local access only"})
            url = urlsplit(self.path)
            if url.path in ASSETS:
                filename, mime = ASSETS[url.path]
                return self.reply(200, (FRONTEND / filename).read_bytes(), mime)
            try:
                if url.path == "/ws" and self.headers.get("Upgrade", "").lower() == "websocket":
                    return self.websocket()
                self.route_get(hub.terminal, url)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                pass  # the browser went away mid-request (a reload or a symbol switch); nobody is left to answer
            except ConnectionError as exc:
                self.reply(503, {"error": str(exc)})
            except ValueError as exc:
                self.reply(400, {"error": str(exc)})

        def route_get(self, terminal, url):
            query = parse_qs(url.query)
            if url.path == "/api/workspace":
                with terminal.lock:
                    return self.reply(200, terminal.snapshot(
                        query.get("symbol", ["NVDA"])[0], query.get("interval", ["1m"])[0], query.get("period", ["1D"])[0],
                        query.get("at", [None])[0], query.get("bars", ["1"])[0] != "0"))
            if url.path == "/api/candles":  # older candles for a chart that was scrolled back
                try:
                    before, have = int(query.get("before", ["0"])[0]), int(query.get("have", ["0"])[0])
                except ValueError:
                    raise ValueError("before and have must be whole numbers")
                interval = query.get("interval", ["1m"])[0]
                if interval not in STEP_LOOKUP:
                    raise ValueError(f"Unsupported interval {interval!r}")
                bars = older_candles(terminal.feed, query.get("symbol", ["NVDA"])[0].upper(), interval, before, have)
                return self.reply(200, {"bars": bars})
            if url.path in ("/api/options", "/api/options/history", "/api/options/levels"):
                provider = getattr(terminal, "options", None)
                if provider is None:
                    return self.reply(404, {"error": "Option chains are not available in this mode"})
                symbol = query.get("symbol", ["NVDA"])[0].upper()
                if url.path == "/api/options/levels":
                    return self.reply(200, provider.levels(symbol, int(query.get("expiries", ["4"])[0]), float(query.get("width", ["0.12"])[0]),
                                                           fresh=query.get("fresh", ["0"])[0] == "1"))
                if url.path == "/api/options/history":
                    start, end = int(query.get("start", ["0"])[0]), int(query.get("end", [str(2 ** 40)])[0])
                    return self.reply(200, {"symbol": symbol, "points": provider.history(symbol, start, end)})
                return self.reply(200, provider.chain(symbol, query.get("expiry", [None])[0], float(query.get("width", ["0.12"])[0]),
                                                  fresh=query.get("fresh", ["0"])[0] == "1"))
            if url.path == "/api/option-book":
                if getattr(terminal, "option_book", None) is None:
                    return self.reply(404, {"error": "There is no simulated option account in this mode"})
                return self.reply(200, terminal.option_book.view())
            if url.path == "/api/strategies":
                return self.reply(200, terminal.registry.describe())
            if match := re.fullmatch(r"/api/strategies/([a-z0-9_]+)/source", url.path):
                try:
                    return self.reply(200, {"source": terminal.registry.source(match[1])})
                except ValueError as exc:
                    return self.reply(404, {"error": str(exc)})
            if url.path == "/api/history/status":
                filler = getattr(terminal, "pregenerator", None) or getattr(terminal, "backfiller", None)
                return self.reply(200, filler.status() if filler is not None else {})
            if url.path == "/api/lab/profiles":
                return self.reply(200, terminal.lab.list_profiles(query.get("strategy", [None])[0]))
            if match := re.fullmatch(r"/api/lab/jobs/([a-f0-9]{12})", url.path):
                return self.reply(200, terminal.lab.job(match[1]))
            if url.path == "/api/clock":
                return self.reply(200, {"clock": terminal.feed.clock, "mode": terminal.mode, "epoch": hub.epoch})
            if url.path == "/api/mode":
                return self.reply(200, hub.status())
            if url.path == "/api/risk":
                with terminal.lock:
                    return self.reply(200, terminal.risk.status(terminal.feed.clock))
            if url.path == "/api/runs":
                with terminal.lock:
                    return self.reply(200, terminal.runner.describe())
            if url.path == "/api/instruments":
                found = terminal.feed.find(query.get("q", [""])[0])
                return self.reply(200, [s.to_document() for s in found])
            self.reply(404, {"error": "Resource not found"})

        def websocket(self):
            origin, key = self.headers.get("Origin"), self.headers.get("Sec-WebSocket-Key")
            if not key or (origin is not None and origin != "http://" + self.headers["Host"]):
                return self.reply(403, {"error": "Local access only"})
            self.send_response(101, "Switching Protocols")
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept_key(key))
            self.end_headers()
            self.close_connection = True
            connection = Connection(self.connection)
            stream.register(connection)
            try:
                while connection.alive:
                    opcode, payload = read_message(self.rfile)
                    if opcode == OP_CLOSE:
                        break
                    if opcode == OP_PING:
                        connection.send_pong(payload)
                    elif opcode == OP_TEXT:
                        self.on_message(connection, payload)
            except (ConnectionError, OSError):
                pass
            finally:
                stream.unregister(connection)
                connection.close()

        def on_message(self, connection, payload):
            try:
                message = json.loads(payload)
                if isinstance(message, dict) and message.get("type") == "subscribe":
                    stream.subscribe(connection, message.get("symbol"), message.get("interval"))
            except (ValueError, ConnectionError, TypeError) as exc:
                connection.send_text(json.dumps({"type": "error", "message": str(exc)}))

        def do_POST(self):
            origin = self.headers.get("Origin")
            if not self.local() or (origin is not None and origin != "http://" + self.headers["Host"]):
                return self.reply(403, {"error": "Local access only"})
            if self.headers.get_content_type() != "application/json":
                return self.reply(415, {"error": "Send application/json"})
            try:
                path = urlsplit(self.path).path
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= (150_000 if path == "/api/strategies/import" else 8192):
                    return self.reply(400, {"error": "Invalid request size"})
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError("Expected a JSON object")
                if path == "/api/mode":
                    return self.reply(200, hub.switch(data.get("mode")))
                self.route_post(hub.terminal, path, data)
            except ConnectionError as exc:
                self.reply(503, {"error": str(exc)})
            except (ValueError, InvalidOperation, TypeError) as exc:
                self.reply(400, {"error": str(exc)})

        def route_post(self, terminal, path, data):
            if path == "/api/lab/window":
                return self.reply(200, terminal.lab.window(data))
            if path == "/api/lab/run":  # long runs go to a background job and never touch the account
                return self.reply(200, terminal.lab.run(data))
            if path == "/api/lab/profiles":
                return self.reply(200, terminal.lab.save_profile(data))
            if match := re.fullmatch(r"/api/lab/jobs/([a-f0-9]{12})/cancel", path):
                return self.reply(200, terminal.lab.cancel(match[1]))
            if match := re.fullmatch(r"/api/lab/profiles/([a-f0-9]{12})/delete", path):
                return self.reply(200, terminal.lab.delete_profile(match[1]))
            if path == "/api/backtests":  # read-only on the account, so it runs outside the order lock
                return self.reply(200, terminal.backtest(data))
            if path == "/api/strategies/import":
                return self.reply(200, terminal.registry.import_source(
                    data.get("filename"), data.get("source"), data.get("overwrite") is True))
            if path == "/api/risk":
                with terminal.lock:
                    terminal.risk.update(data)
                    return self.reply(200, terminal.risk.status(terminal.feed.clock))
            if path == "/api/strategies/reload":
                terminal.registry.reload()
                return self.reply(200, terminal.registry.describe())
            if path.startswith("/api/option-"):
                book = getattr(terminal, "option_book", None)
                if book is None:
                    return self.reply(404, {"error": "There is no simulated option account in this mode"})
                if path == "/api/option-orders":
                    return self.reply(200, {"order": book.place(data)})
                if match := re.fullmatch(r"/api/option-orders/([a-f0-9]{12})/cancel", path):
                    return self.reply(200, {"order": book.cancel(match[1])})
                if match := re.fullmatch(r"/api/option-positions/([a-f0-9]{12})/close", path):
                    return self.reply(200, {"order": book.close_position(match[1], str(data.get("request_id", "")))})
                return self.reply(404, {"error": "Resource not found"})
            with terminal.lock:
                if path == "/api/orders":
                    result = terminal.submit(data)
                elif path == "/api/ticks":
                    result = terminal.advance()
                elif match := re.fullmatch(r"/api/positions/([A-Z0-9]{1,12})/(exits|close)", path):
                    result = (terminal.set_exits(match[1], data) if match[2] == "exits"
                              else terminal.close_position(match[1]))
                elif path == "/api/runs":
                    result = terminal.runner.start(data)
                elif path == "/api/runs/kill":
                    result = terminal.runner.kill(data.get("close_positions") is True)
                elif match := re.fullmatch(r"/api/runs/([a-f0-9]{8})/(stop|resume|remove|swap)", path):
                    action = match[2]
                    result = (terminal.runner.swap(match[1], data) if action == "swap"
                              else getattr(terminal.runner, action)(match[1]))
                elif match := re.fullmatch(r"/api/orders/([a-f0-9]{32})/cancel", path):
                    terminal.broker.cancel_order(match[1])
                    result = {"cancelled": match[1]}
                else:
                    return self.reply(404, {"error": "Resource not found"})
            self.reply(200, result)

    class Server(ThreadingHTTPServer):
        # Every request opens a new connection and a page loads about ten files at once while polling, so the default
        # backlog of 5 overflows and the browser sees "connection refused" for a file mid-load.
        request_queue_size = 128

        def server_close(self):
            stream.stop()
            super().server_close()

    return Server(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description="VirtualBroker local trading terminal")
    parser.add_argument("--pulse-seconds", type=float, default=0.25,
                        help="how often open orders, take-profit/stop-loss levels and strategy runs are checked")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--price-model", default=None, help="developer option: name of the simulated price generator")
    parser.add_argument("--data-dir", default="data/terminal")
    args = parser.parse_args()
    hub = build_hub(args.data_dir, pulse_seconds=args.pulse_seconds, price_model=args.price_model)
    hub.start()
    with make_server(args.port, hub) as server:
        print(f"VirtualBroker is running at http://127.0.0.1:{server.server_port}/ in {hub.terminal.mode} mode", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            hub.close()


if __name__ == "__main__":
    main()
