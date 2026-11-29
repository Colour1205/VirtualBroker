"""Optional pre-trade risk checks applied to every order the terminal or a strategy run wants to place.

Every limit is off (``None``) until the user sets it, in every mode. Nothing here restricts a trade the user did not
choose to restrict. Buys are checked; sells are always allowed because they reduce exposure. Only limits the user
saved are stored as theirs, so changing a default later never resurrects an old one.
"""
from __future__ import annotations

LIMIT_FIELDS = ("portfolio_share_pct", "daily_loss_limit")
LIMIT_BOUNDS = {"portfolio_share_pct": (1, 100), "daily_loss_limit": (1, 1e9)}
BASE_DEFAULTS = {"portfolio_share_pct": None, "daily_loss_limit": None, "halted": False}
# portfolio_share_pct is how much of the account a strategy run can see and use; the strategy decides its own order sizes.


class RiskRejected(ValueError):
    """The order breaks a risk limit. The message is shown to the user."""


class PreTradeRisk:
    def __init__(self, store, equity, defaults=None):
        """``equity`` returns the account's current value in dollars. ``defaults`` lets a mode (live trading)
        start with stricter limits than the unrestricted paper default."""
        self.store, self.equity = store, equity
        self.defaults = {**BASE_DEFAULTS, **(defaults or {})}
        doc = store.get_document("risk_limits", "paper") or {}
        self.version = doc.get("version", 0)
        self.user_set = set(doc.get("user_set", []))  # documents saved before this field existed carry no user choices
        self.limits = {**self.defaults, **{k: doc[k] for k in self.user_set if k in doc and k in self.defaults}}
        self.day, self.day_start = doc.get("day"), doc.get("day_start")

    def _save(self):
        doc = {"_id": "paper", "version": self.version + 1, **self.limits, "user_set": sorted(self.user_set),
               "day": self.day, "day_start": self.day_start}
        if not self.store.compare_and_swap("risk_limits", doc, self.version):
            raise ValueError("Another server changed the risk limits. Restart this server to reconnect.")
        self.version += 1

    def _roll_day(self, clock):
        today = clock // 86400
        if self.day != today:
            self.day, self.day_start = today, self.equity()
            self._save()

    def status(self, clock):
        self._roll_day(clock)
        loss = max(0.0, self.day_start - self.equity())
        return {**self.limits, "day_loss": loss, "day_start_equity": self.day_start}

    def update(self, data):
        for key in LIMIT_FIELDS:
            if key not in data:
                continue
            value = data[key]
            if value is None or value == "":  # blank means no limit
                self.limits[key] = None
            elif isinstance(value, bool) or not isinstance(value, (int, float)) or not LIMIT_BOUNDS[key][0] <= value <= LIMIT_BOUNDS[key][1]:
                low, high = LIMIT_BOUNDS[key]
                raise ValueError(f"{key} must be blank (no limit) or a number between {low:,g} and {high:,g}")
            else:
                self.limits[key] = float(value)
            self.user_set.add(key)
        if "halted" in data:
            if not isinstance(data["halted"], bool):
                raise ValueError("halted must be true or false")
            self.limits["halted"] = data["halted"]
            self.user_set.add("halted")
        self._save()
        return self.limits

    def check(self, symbol, side, quantity, price, held_quantity, tick, clock):
        """Raise RiskRejected if this order is not allowed. ``held_quantity`` is the account's current shares."""
        if side == "buy":
            self._roll_day(clock)
            limits, notional = self.limits, float(quantity) * price
            if limits["halted"]:
                raise RiskRejected("Trading is halted. Turn the halt off in Risk limits to place buys.")
            if limits["daily_loss_limit"] is not None and self.day_start - self.equity() >= limits["daily_loss_limit"]:
                raise RiskRejected(f"Daily loss limit of ${limits['daily_loss_limit']:,.0f} reached. Buying is paused until the next simulated day.")
