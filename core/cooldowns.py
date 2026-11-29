from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from core.modifiers import get_vip_cooldown_reduction, parse_iso_datetime

# Canonical base cooldown durations in seconds
BASE_COOLDOWNS: dict[str, int] = {
    "daily": 24 * 3600,
    "hourly": 3600,
    "work": 1800,       # 30m
    "crime": 2700,      # 45m
    "slut": 3600,       # 1h
    "steal": 7200,      # 2h
    "dig": 1800,        # 30m
    "dive": 2700,       # 45m
}

# Higher tier rods consistently mean faster fishing cooldowns
FISHING_COOLDOWN_BY_ROD: dict[str, int] = {
    "none": 360,        # 6m
    "wooden": 300,      # 5m
    "fiberglass": 240,  # 4m
    "carbon": 180,      # 3m
    "diamond": 120,     # 2m
}


def get_command_cooldown_seconds(
    command_key: str,
    user: dict[str, Any],
    *,
    now: datetime | None = None,
    min_seconds: int = 30,
) -> int:
    """Return effective cooldown in seconds with VIP reduction applied."""
    base_seconds = int(BASE_COOLDOWNS[command_key])
    reduction = get_vip_cooldown_reduction(user, now=now)
    return max(min_seconds, int(round(base_seconds * (1.0 - reduction))))


def get_fishing_cooldown_seconds(
    rod_level: str,
    user: dict[str, Any],
    *,
    now: datetime | None = None,
    min_seconds: int = 45,
) -> int:
    """Return effective fishing cooldown in seconds shared by /fish and /timers."""
    base_seconds = FISHING_COOLDOWN_BY_ROD.get(str(rod_level or "none"), 360)
    reduction = get_vip_cooldown_reduction(user, now=now)
    return max(min_seconds, int(round(base_seconds * (1.0 - reduction))))


def check_cooldown(
    user: dict[str, Any],
    timestamp_field: str,
    cooldown_seconds: int,
    *,
    now: datetime | None = None,
) -> tuple[bool, datetime | None, int]:
    """Return (is_ready, next_ready_dt, remaining_seconds) for a timestamp field."""
    current = now or datetime.now(timezone.utc)
    last_dt = parse_iso_datetime(user.get(timestamp_field))
    if last_dt is None:
        return True, None, 0

    next_ready = last_dt + timedelta(seconds=max(0, int(cooldown_seconds)))
    if current >= next_ready:
        return True, None, 0

    remaining = max(1, int((next_ready - current).total_seconds()))
    return False, next_ready, remaining


def check_command_cooldown(
    user: dict[str, Any],
    command_key: str,
    timestamp_field: str,
    *,
    now: datetime | None = None,
) -> tuple[bool, datetime | None, int]:
    """Check cooldown status using canonical BASE_COOLDOWNS and VIP reduction."""
    seconds = get_command_cooldown_seconds(command_key, user, now=now)
    return check_cooldown(user, timestamp_field, seconds, now=now)


def format_duration_short(seconds: int) -> str:
    """Format remaining seconds cleanly in Russian (ч/м/с)."""
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}ч {minutes}м" if minutes > 0 else f"{hours}ч"
    if minutes > 0:
        return f"{minutes}м {secs}с" if secs > 0 else f"{minutes}м"
    return f"{secs}с"
