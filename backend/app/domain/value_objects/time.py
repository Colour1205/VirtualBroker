from __future__ import annotations

from datetime import datetime, timezone
import time


class Time:
    def __init__(self, timestamp_ns: int):
        self._time = int(timestamp_ns)

    @staticmethod
    def now() -> Time:
        """Return a Time object representing the current UTC time in nanoseconds."""
        return Time(time.time_ns())

    @staticmethod
    def from_iso(iso_str: str) -> Time:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return Time(int(dt.timestamp() * 1_000_000_000))

    def to_iso(self) -> str:
        dt = datetime.fromtimestamp(self._time / 1_000_000_000, tz=timezone.utc)
        return dt.isoformat().replace("+00:00", "Z")

    def get(self) -> int:
        """Get the internal nanosecond timestamp."""
        return self._time

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Time):
            return self._time == other._time
        return False

    def __lt__(self, other: Time) -> bool:
        return self._time < other._time

    def __le__(self, other: Time) -> bool:
        return self._time <= other._time

    def __str__(self) -> str:
        return self.to_iso()

    def __repr__(self) -> str:
        return f"Time({self._time})"
