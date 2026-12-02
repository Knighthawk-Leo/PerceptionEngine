"""Time slots for baselines. Statistics are looked up at the most specific level that has enough history:
weekday/weekend x hour -> hour -> part of day -> any time."""
from __future__ import annotations

from datetime import datetime

DAY_PARTS = ((0, 6, "night"), (6, 12, "morning"), (12, 18, "afternoon"), (18, 24, "evening"))


def day_type(local: datetime) -> str:
    return "weekend" if local.weekday() >= 5 else "weekday"


def day_part(hour: int) -> str:
    return next(name for lo, hi, name in DAY_PARTS if lo <= hour < hi)


def slot_key(local: datetime) -> str:
    return f"{day_type(local)}-{local.hour:02d}"


def levels(local: datetime) -> list[tuple[str, str]]:
    """(level name, human description) from most to least specific."""
    dt, h, dp = day_type(local), local.hour, day_part(local.hour)
    return [
        (f"{dt}-{h:02d}", f"{dt}s around {h:02d}:00"),
        (f"h-{h:02d}", f"around {h:02d}:00"),
        (f"{dt}-{dp}", f"{dt} {dp}s"),
        (dp, f"{dp}s"),
        ("all", "any time"),
    ]


def keys_for(local: datetime) -> set[str]:
    return {k for k, _ in levels(local)}
