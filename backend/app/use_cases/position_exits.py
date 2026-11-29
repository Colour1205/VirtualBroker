"""Take-profit and stop-loss levels attached to an open position, stored so they survive restarts."""
from __future__ import annotations


class PositionExits:
    def __init__(self, store):
        self.store = store
        doc = store.get_document("position_exits", "paper") or {"version": 0, "exits": {}}
        self.version, self.exits = doc["version"], doc["exits"]

    def _save(self):
        doc = {"_id": "paper", "version": self.version + 1, "exits": self.exits}
        if not self.store.compare_and_swap("position_exits", doc, self.version):
            raise ValueError("Another server changed these levels. Restart this server to reconnect.")
        self.version += 1

    def set(self, symbol, take_profit, stop_loss, last):
        """Replace the levels for a held symbol. ``None`` removes a level. Levels must sit on the right side of
        the current price, otherwise they would fire immediately."""
        levels = {}
        for key, value, side in (("tp", take_profit, "above"), ("sl", stop_loss, "below")):
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < 1e9:
                raise ValueError(f"{key.upper()} must be a positive price")
            if (side == "above" and value <= last) or (side == "below" and value >= last):
                raise ValueError(f"Take profit must be above the current price and stop loss below it")
            levels[key] = round(float(value), 2)
        if levels:
            self.exits[symbol] = levels
        else:
            self.exits.pop(symbol, None)
        self._save()
        return self.exits.get(symbol, {})

    def clear(self, symbol):
        if self.exits.pop(symbol, None) is not None:
            self._save()

    def triggered(self, symbol, last):
        """Which level, if any, the price has reached: ``"tp"``, ``"sl"`` or ``None``."""
        levels = self.exits.get(symbol, {})
        if levels.get("tp") is not None and last >= levels["tp"]:
            return "tp"
        if levels.get("sl") is not None and last <= levels["sl"]:
            return "sl"
        return None
