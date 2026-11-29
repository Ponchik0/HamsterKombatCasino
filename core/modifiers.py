from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from core.config import get_vip_level


def parse_iso_datetime(value: Any) -> datetime | None:
    """Parse an ISO-8601 datetime string into a UTC-aware datetime object."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def get_effective_vip_level(user: dict[str, Any], *, now: datetime | None = None) -> int:
    """Return permanent VIP tier merged with active temporary VIP without overwriting permanent tier."""
    current = now or datetime.now(timezone.utc)
    permanent_vip = max(0, int(user.get("vip_level", 0) or 0))
    temp_until = parse_iso_datetime(user.get("temp_vip_until"))
    if temp_until is not None and temp_until > current:
        temp_tier = max(1, int(user.get("temp_vip_level", 1) or 1))
        return max(permanent_vip, temp_tier)
    return permanent_vip


def get_temp_vip_expiry(user: dict[str, Any], *, now: datetime | None = None) -> datetime | None:
    """Return expiry datetime if temporary VIP is currently active."""
    current = now or datetime.now(timezone.utc)
    temp_until = parse_iso_datetime(user.get("temp_vip_until"))
    if temp_until is not None and temp_until > current:
        return temp_until
    return None


def is_xp_boost_active(user: dict[str, Any], *, now: datetime | None = None) -> bool:
    """Return True if x2 XP buff is active."""
    current = now or datetime.now(timezone.utc)
    expiry = parse_iso_datetime(user.get("buff_xp_until"))
    return expiry is not None and expiry > current


def is_money_boost_active(user: dict[str, Any], *, now: datetime | None = None) -> bool:
    """Return True if x2 Money buff is active."""
    current = now or datetime.now(timezone.utc)
    expiry = parse_iso_datetime(user.get("buff_money_until"))
    return expiry is not None and expiry > current


def get_xp_multiplier(user: dict[str, Any], *, now: datetime | None = None) -> float:
    """Return XP multiplier (2.0 when buff_xp_until is active)."""
    return 2.0 if is_xp_boost_active(user, now=now) else 1.0


def get_money_multiplier(user: dict[str, Any], *, now: datetime | None = None) -> float:
    """Return money multiplier (2.0 when buff_money_until is active)."""
    return 2.0 if is_money_boost_active(user, now=now) else 1.0


def grant_timed_buff(
    user: dict[str, Any],
    field: str,
    duration: timedelta,
    *,
    now: datetime | None = None,
) -> datetime:
    """Stack duration onto an active timed buff or start it from now."""
    current = now or datetime.now(timezone.utc)
    existing = parse_iso_datetime(user.get(field))
    anchor = existing if (existing is not None and existing > current) else current
    expires_at = anchor + duration
    user[field] = expires_at.isoformat()
    return expires_at


def get_vip_cooldown_reduction(user: dict[str, Any], *, now: datetime | None = None) -> float:
    """Return fractional cooldown reduction [0.0..0.75] based on effective VIP tier."""
    level = get_effective_vip_level(user, now=now)
    return float(get_vip_level(level).get("cooldown_reduction", 0.0) or 0.0)


def get_vip_income_multiplier(user: dict[str, Any], *, now: datetime | None = None) -> float:
    """Return income multiplier from effective VIP tier."""
    level = get_effective_vip_level(user, now=now)
    return float(get_vip_level(level).get("daily_bonus", 1.0) or 1.0)


def apply_cash_modifiers(
    user: dict[str, Any],
    base_amount: int,
    *,
    market_multiplier: float = 1.0,
    apply_vip: bool = False,
    apply_money_buff: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute final cash payout with VIP, money buff, and market multipliers."""
    current = now or datetime.now(timezone.utc)
    vip_mult = get_vip_income_multiplier(user, now=current) if apply_vip else 1.0
    money_mult = get_money_multiplier(user, now=current) if apply_money_buff else 1.0
    market_mult = max(0.1, float(market_multiplier or 1.0))

    total_mult = vip_mult * money_mult * market_mult
    final_amount = max(0, int(round(int(base_amount) * total_mult)))
    return {
        "base": int(base_amount),
        "final": final_amount,
        "vip_mult": vip_mult,
        "money_mult": money_mult,
        "market_mult": market_mult,
    }
