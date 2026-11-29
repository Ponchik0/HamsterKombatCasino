from __future__ import annotations

from datetime import datetime, timedelta, timezone

from cogs.fishing_world import FISHING_BAITS
from config import VIP_LEVELS
from core.cooldowns import check_command_cooldown, get_fishing_cooldown_seconds
from core.modifiers import (
    apply_cash_modifiers,
    get_effective_vip_level,
    get_xp_multiplier,
    grant_timed_buff,
)
from inventory_system import add_general_item
from utils import add_xp_unlocked, ensure_quest_rotation, has_active_shield


def test_xp_and_money_buffs_apply_and_stack():
    now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    user = {"xp": 0, "level": 1, "rank": "Bronze", "vip_level": 0}

    assert get_xp_multiplier(user, now=now) == 1.0
    exp1 = grant_timed_buff(user, "buff_xp_until", timedelta(hours=1), now=now)
    exp2 = grant_timed_buff(user, "buff_xp_until", timedelta(hours=2), now=now)
    assert exp2 == exp1 + timedelta(hours=2)

    xp_res = add_xp_unlocked(user, 50, now=now)
    assert xp_res["multiplier"] == 2.0
    assert xp_res["gained"] == 100

    grant_timed_buff(user, "buff_money_until", timedelta(hours=1), now=now)
    cash_res = apply_cash_modifiers(user, 1_000, apply_vip=False, apply_money_buff=True, now=now)
    assert cash_res["money_mult"] == 2.0
    assert cash_res["final"] == 2_000


def test_temp_vip_does_not_overwrite_permanent_vip():
    now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    user = {"vip_level": 0}
    grant_timed_buff(user, "temp_vip_until", timedelta(days=1), now=now)

    assert user["vip_level"] == 0
    assert get_effective_vip_level(user, now=now) == 1
    assert get_effective_vip_level(user, now=now + timedelta(days=2)) == 0

    vip_owner = {"vip_level": 3, "temp_vip_until": (now + timedelta(days=1)).isoformat()}
    assert get_effective_vip_level(vip_owner, now=now) == 3


def test_fishing_cooldown_monotonic_and_vip_reduces_hourly():
    now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    plain = {"vip_level": 0}
    diamond_vip = {"vip_level": 4}

    rods = ["none", "wooden", "fiberglass", "carbon", "diamond"]
    times = [get_fishing_cooldown_seconds(r, plain, now=now) for r in rods]
    assert times == sorted(times, reverse=True)
    assert get_fishing_cooldown_seconds("diamond", diamond_vip, now=now) < get_fishing_cooldown_seconds("diamond", plain, now=now)

    # /hourly was broken previously due to integer hour truncation; must now respect 75% VIP reduction
    vip_user = {"vip_level": 4, "last_hourly": (now - timedelta(minutes=20)).isoformat()}
    ready, _, rem = check_command_cooldown(vip_user, "hourly", "last_hourly", now=now)
    assert ready is True
    assert rem == 0
    assert VIP_LEVELS[4]["cooldown_reduction"] == 0.75


def test_no_festive_easter_bait_remains_and_quests_rotate():
    assert "festive" not in FISHING_BAITS
    user = {"quests": {}, "daily_quests": [], "weekly_quests": []}
    changed = ensure_quest_rotation(user)
    assert changed is True
    assert len(user["daily_quests"]) == 3
    assert len(user["weekly_quests"]) == 3


def test_active_shield_detects_item_and_timed_buff():
    now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    user_item: dict = {"inventory": {"fish_items": [], "general_items": [], "next_item_id": 1}, "game_stats": {}}
    assert has_active_shield(user_item, now=now) is False
    add_general_item(user_item, item_type="shield", code="shield", name="Щит", description="Защита", quantity=1)
    assert has_active_shield(user_item, now=now) is True

    user_timed = {"inventory": {}, "game_stats": {"_systems": {"shield_until": (now + timedelta(hours=2)).isoformat()}}}
    assert has_active_shield(user_timed, now=now) is True
    assert has_active_shield(user_timed, now=now + timedelta(hours=3)) is False
