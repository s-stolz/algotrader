from datetime import time


def parse_clock_minute(value: object) -> int:
    """Parse a canonical HH:MM clock as minutes since midnight."""
    if not isinstance(value, str) or len(value) != 5:
        raise ValueError("Expected HH:MM")
    clock = time.fromisoformat(value)
    if clock.isoformat(timespec="minutes") != value:
        raise ValueError("Expected HH:MM")
    return clock.hour * 60 + clock.minute
