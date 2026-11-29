from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from core.house_data import (
    FURNITURE_ITEMS,
    GPU_MODELS,
    HOUSE_TYPES,
    calculate_house_net_worth,
    house_state,
    refresh_garden_state,
)
from core.locks import acquire_two_user_locks, get_user_lock
from utils import add_xp_unlocked, check_quest_progress_unlocked


def test_house_net_worth_and_garden_growth():
    now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    user: dict = {"game_stats": {}}
    st = house_state(user)
    st["owned_house_id"] = "studio"
    st["installed_gpus"] = [{"id": "gtx_1060", "price": GPU_MODELS["gtx_1060"]["price"]}]
    st["furniture"] = {"gaming_chair": True}

    expected = (
        HOUSE_TYPES["studio"]["price"]
        + round(GPU_MODELS["gtx_1060"]["price"] * 0.80)
        + round(FURNITURE_ITEMS["gaming_chair"]["price"] * 0.70)
    )
    assert calculate_house_net_worth(user) == expected

    refresh_garden_state(st, now)
    assert len(st["garden_plots"]) == 6
    st["garden_plots"][0]["crop"] = "carrot"
    st["garden_plots"][0]["planted_at"] = (now - timedelta(hours=3)).isoformat()
    st["garden_plots"][0]["watered_at"] = (now - timedelta(hours=3)).isoformat()
    refresh_garden_state(st, now)
    assert st["garden_plots"][0]["ready"] is True


async def test_dual_user_locks_never_deadlock_and_unlocked_helpers_safe():
    results: list[int] = []

    async def worker_ab():
        async with acquire_two_user_locks(10, 20):
            await asyncio.sleep(0.01)
            results.append(1)

    async def worker_ba():
        async with acquire_two_user_locks(20, 10):
            await asyncio.sleep(0.01)
            results.append(2)

    await asyncio.wait_for(asyncio.gather(worker_ab(), worker_ba()), timeout=2.0)
    assert sorted(results) == [1, 2]

    user = {"xp": 0, "level": 1, "rank": "Bronze", "balance": 0, "gems": 0, "quests": {}, "daily_quests": [], "weekly_quests": [], "game_stats": {}}
    async with get_user_lock(999):
        xp_res = add_xp_unlocked(user, 100)
        check_quest_progress_unlocked(user, "work", 1)
    assert xp_res["gained"] == 100
