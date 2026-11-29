import time
import uuid


class Id:
    """Generates a unique, time-ordered identifier."""

    @staticmethod
    def generate() -> str:
        timestamp = int(time.time() * 1000)
        random_part = uuid.uuid4().hex[:6]
        return f"{timestamp}-{random_part}"
