"""The strategy lab as the web layer sees it: resolve a period, start a long run as a background job, follow or cancel
it, and keep named parameter sets. The maths lives in ``backtesting``; this class only coordinates it."""
from __future__ import annotations

from typing import Callable

from backend.app.backtesting.jobs import JobManager
from backend.app.backtesting.lab import StrategyLab
from backend.app.backtesting.profiles import ProfileStore
from backend.app.backtesting.windows import interval_minutes, resolve_window
from backend.app.use_cases.strategy_registry_interface import StrategyRegistryInterface

KINDS = ("backtest", "auto_backtest", "train", "auto_train")


class StrategyLabService:
    def __init__(self, lab: StrategyLab, jobs: JobManager, profiles: ProfileStore, registry: StrategyRegistryInterface,
                 now: Callable[[], float]):
        self.lab, self.jobs, self.profiles, self.registry, self.now = lab, jobs, profiles, registry, now

    def window(self, data: dict) -> dict:
        """Fill in whichever of start, end and duration is missing, with the limits applied."""
        interval = data.get("interval")
        interval_minutes(interval)
        pool = data.get("pool") is True  # a pool of history to draw slices from is never loaded whole, so it has no bar limit
        return resolve_window(data.get("start"), data.get("end"), data.get("duration"), interval=interval, now=self.now(),
                              **({"max_bars": None} if pool else {}))

    def run(self, data: dict) -> dict:
        kind = data.get("kind")
        if kind not in KINDS:
            raise ValueError("Choose one of: " + ", ".join(KINDS))
        request = {key: value for key, value in data.items() if key != "kind"}
        method = getattr(self.lab, kind)
        return {"job": self.jobs.submit(kind, lambda progress, cancel: method(request, progress, cancel))}

    def job(self, job_id: str) -> dict:
        found = self.jobs.get(job_id)
        if found is None:
            raise ValueError("That run is no longer available")
        return found

    def cancel(self, job_id: str) -> dict:
        return {"cancelled": self.jobs.cancel(job_id)}

    def list_profiles(self, strategy: str | None) -> dict:
        return {"profiles": self.profiles.list(strategy or None)}

    def save_profile(self, data: dict) -> dict:
        try:
            return self.profiles.save_validated(
                self.registry, data["strategy"], data.get("name"), data.get("params") or {}, data["symbol"],
                data["interval"], data.get("window") or {}, data.get("metrics") or {}, data.get("objective") or "sharpe",
                "manual")
        except KeyError as exc:
            raise ValueError(f"Missing {exc.args[0]}") from exc

    def delete_profile(self, profile_id: str) -> dict:
        return {"deleted": self.profiles.delete(profile_id)}
