from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import math
import random
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord

from core.config import ADMIN_IDS, BUSINESSES, COLORS, CRYPTO_TYPES, DAILY_QUESTS_POOL, FISH_RARITIES, OWNER_IDS, WEEKLY_QUESTS_POOL, get_rank
from core.database import db
from core.locks import get_user_lock
from core.modifiers import get_xp_multiplier, parse_iso_datetime
from inventory_system import get_general_items
from progression import progress_battle_pass

try:  # Optional plotting support
    import io
    import matplotlib.pyplot as plt
except ImportError:  # pragma: no cover
    io = None  # type: ignore[assignment]
    plt = None  # type: ignore[assignment]


def get_kyiv_timezone():
    try:
        return ZoneInfo("Europe/Kyiv")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=2), name="Europe/Kyiv")


KYIV_TZ = get_kyiv_timezone()
DAILY_QUEST_COUNT = 3
WEEKLY_QUEST_COUNT = 3
INACTIVE_MESSAGE_DELETE_DELAY = 30
_MESSAGE_CLEANUP_TASKS: dict[int, asyncio.Task] = {}

DEFAULT_USER_PREFERENCES: dict[str, Any] = {
    "smart_notifications": True,
    "notify_daily": True,
    "notify_deposit": True,
    "notify_business": True,
    "auto_casino_role": True,
}


def format_money(value: int | float) -> str:
    return f"${int(round(float(value or 0))):,}"


def normalize_datetime(value: datetime | str | None) -> datetime | None:
    return parse_iso_datetime(value)


def discord_timestamp(value: datetime | str | None, style: str = "R") -> str:
    dt = normalize_datetime(value)
    if dt is None:
        return "Сейчас"
    return f"<t:{int(dt.timestamp())}:{style}>"


def format_discord_deadline(value: datetime | str | None) -> str:
    dt = normalize_datetime(value)
    if dt is None:
        return "Сейчас"
    ts = int(dt.timestamp())
    return f"<t:{ts}:t> (<t:{ts}:R>)"


def create_embed(
    title: str,
    description: str | None = None,
    color: int | str = "primary",
) -> discord.Embed:
    resolved = COLORS.get(color, COLORS["primary"]) if isinstance(color, str) else int(color)
    return discord.Embed(
        title=title,
        description=description,
        color=resolved,
        timestamp=datetime.now(timezone.utc),
    )


def get_user_preferences(user: dict[str, Any]) -> dict[str, Any]:
    prefs = dict(DEFAULT_USER_PREFERENCES)
    raw_stats = user.get("stats")
    if isinstance(raw_stats, dict) and isinstance(raw_stats.get("_preferences"), dict):
        for k, v in raw_stats["_preferences"].items():
            if k in prefs:
                prefs[k] = bool(v)
    return prefs


def smart_notifications_enabled(user: dict[str, Any]) -> bool:
    return bool(get_user_preferences(user).get("smart_notifications", True))


def notification_type_enabled(user: dict[str, Any], key: str) -> bool:
    prefs = get_user_preferences(user)
    return bool(prefs.get("smart_notifications", True)) and bool(prefs.get(key, True))


def auto_casino_role_enabled(user: dict[str, Any]) -> bool:
    return bool(get_user_preferences(user).get("auto_casino_role", True))


async def is_bot_owner(bot: Any, user: discord.abc.User | None) -> bool:
    """Return True strictly for the bot owner (ADMIN_IDS/OWNER_IDS or Discord app owner)."""
    if user is None:
        return False
    uid = int(user.id)
    if uid in OWNER_IDS or uid in ADMIN_IDS:
        return True
    if bot is not None and hasattr(bot, "is_owner"):
        try:
            return bool(await bot.is_owner(user))
        except Exception:
            return False
    return False


async def get_guild_runtime_settings(guild_id: int | None) -> dict[str, Any]:
    if not guild_id:
        return {"guild_id": 0, "allowed_channel_id": None, "activity_role_id": None}
    return await db.get_guild_settings(int(guild_id))


async def resolve_allowed_channel_id(guild: discord.Guild | None, guild_id: int | None) -> int | None:
    gid = guild.id if guild else guild_id
    if not gid:
        return None
    settings = await get_guild_runtime_settings(gid)
    raw = settings.get("allowed_channel_id")
    return int(raw) if raw else None


async def resolve_activity_role_id(guild: discord.Guild | None, guild_id: int | None) -> int | None:
    gid = guild.id if guild else guild_id
    if not gid:
        return None
    settings = await get_guild_runtime_settings(gid)
    raw = settings.get("activity_role_id")
    return int(raw) if raw else None


def get_preferred_guild_text_channel(bot: discord.Client, guild_id: int, allowed_channel_id: int | None = None) -> discord.TextChannel | None:
    guild = bot.get_guild(int(guild_id)) if bot else None
    if guild is None:
        return None
    if allowed_channel_id:
        ch = guild.get_channel(int(allowed_channel_id))
        if isinstance(ch, discord.TextChannel):
            return ch
    if isinstance(guild.system_channel, discord.TextChannel):
        return guild.system_channel
    for ch in guild.text_channels:
        perms = ch.permissions_for(guild.me) if guild.me else None
        if perms and perms.send_messages:
            return ch
    return None


async def check_channel(interaction: discord.Interaction) -> bool:
    """Check whether interaction occurs in the guild's allowed casino channel."""
    if interaction.guild_id is None:
        return False
    allowed = await resolve_allowed_channel_id(interaction.guild, interaction.guild_id)
    if not allowed:
        return False
    return interaction.channel_id == int(allowed)


async def send_wrong_channel_message(interaction: discord.Interaction) -> None:
    allowed = await resolve_allowed_channel_id(interaction.guild, interaction.guild_id)
    if interaction.guild_id is None:
        msg = "Команды доступны только на Discord-сервере."
    elif not allowed:
        msg = "Бот ещё не настроен! Владелец должен выполнить `/setting` и выбрать игровой чат."
    else:
        msg = f"Команды казино работают только в канале <#{allowed}>."

    try:
        if not interaction.response.is_done():
            await interaction.response.send_message(msg, ephemeral=True)
        else:
            await interaction.followup.send(msg, ephemeral=True)
    except Exception:
        pass


async def safe_defer(interaction: discord.Interaction, *, ephemeral: bool = False) -> bool:
    if interaction.response.is_done():
        return True
    try:
        await interaction.response.defer(ephemeral=ephemeral)
        return True
    except (discord.InteractionResponded, discord.HTTPException):
        return False


async def safe_edit_original_response(
    interaction: discord.Interaction,
    *,
    content: str | None = None,
    embed: discord.Embed | None = None,
    embeds: list[discord.Embed] | None = None,
    view: discord.ui.View | None = ...,
    attachments: list[discord.File | discord.Attachment] | None = None,
) -> bool:
    kwargs: dict[str, Any] = {}
    if content is not None:
        kwargs["content"] = content
    if embed is not None:
        kwargs["embed"] = embed
    if embeds is not None:
        kwargs["embeds"] = embeds
    if view is not ...:
        kwargs["view"] = view
    if attachments is not None:
        kwargs["attachments"] = attachments
    try:
        await interaction.edit_original_response(**kwargs)
        return True
    except discord.HTTPException:
        return False


async def delete_message_after_delay(message: discord.Message | None, delay_seconds: int = INACTIVE_MESSAGE_DELETE_DELAY) -> None:
    if message is None:
        return
    await asyncio.sleep(max(1, int(delay_seconds)))
    try:
        await message.delete()
    except Exception:
        pass


def schedule_message_cleanup(message: discord.Message | None, delay_seconds: int = INACTIVE_MESSAGE_DELETE_DELAY) -> None:
    if message is None or not getattr(message, "id", None):
        return
    msg_id = int(message.id)
    existing = _MESSAGE_CLEANUP_TASKS.get(msg_id)
    if existing and not existing.done():
        existing.cancel()

    async def _runner():
        try:
            await delete_message_after_delay(message, delay_seconds)
        finally:
            _MESSAGE_CLEANUP_TASKS.pop(msg_id, None)

    _MESSAGE_CLEANUP_TASKS[msg_id] = asyncio.create_task(_runner())


def has_active_shield(user: dict[str, Any], *, now: datetime | None = None) -> bool:
    current = now or datetime.now(timezone.utc)
    for item in get_general_items(user):
        if item.get("code") == "shield" and int(item.get("quantity", 0) or 0) > 0:
            return True
    systems = (user.get("game_stats") or {}).get("_systems", {})
    if isinstance(systems, dict):
        shield_until = parse_iso_datetime(systems.get("shield_until"))
        if shield_until and shield_until > current:
            return True
    return False


# --- Unlocked progression / quests / XP helpers (never acquire locks internally) ---

def _roll_quests(pool: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    chosen = random.sample(pool, min(count, len(pool)))
    return [
        {
            "id": q["id"],
            "name": q["name"],
            "desc": q["desc"],
            "type": q["type"],
            "target": int(q["target"]),
            "progress": 0,
            "reward_money": int(q["reward_money"]),
            "reward_gems": int(q["reward_gems"]),
            "completed": False,
        }
        for q in chosen
    ]


def ensure_quest_rotation(user: dict[str, Any], *, now: datetime | None = None) -> bool:
    current_kyiv = (now or datetime.now(timezone.utc)).astimezone(KYIV_TZ)
    day_key = current_kyiv.date().isoformat()
    week_start = (current_kyiv.date() - timedelta(days=current_kyiv.weekday())).isoformat()
    q_meta = user.get("quests")
    if not isinstance(q_meta, dict):
        q_meta = {}
        user["quests"] = q_meta

    changed = False
    if q_meta.get("daily_date") != day_key or not isinstance(user.get("daily_quests"), list) or not user["daily_quests"]:
        user["daily_quests"] = _roll_quests(DAILY_QUESTS_POOL, DAILY_QUEST_COUNT)
        q_meta["daily_date"] = day_key
        changed = True
    if q_meta.get("weekly_date") != week_start or not isinstance(user.get("weekly_quests"), list) or not user["weekly_quests"]:
        user["weekly_quests"] = _roll_quests(WEEKLY_QUESTS_POOL, WEEKLY_QUEST_COUNT)
        q_meta["weekly_date"] = week_start
        changed = True
    return changed


def check_quest_progress_unlocked(
    user: dict[str, Any],
    quest_type: str,
    amount: int = 1,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Advance matching daily/weekly quests & battle pass missions in memory (caller holds user lock)."""
    ensure_quest_rotation(user, now=now)
    completed: list[dict[str, Any]] = []
    inc = max(0, int(amount))
    if inc <= 0:
        return completed

    for list_key in ("daily_quests", "weekly_quests"):
        for quest in user.get(list_key, []):
            if quest.get("completed") or quest.get("type") != quest_type:
                continue
            target = max(1, int(quest.get("target", 1) or 1))
            if quest_type == "streak":
                quest["progress"] = max(int(quest.get("progress", 0) or 0), inc)
            else:
                quest["progress"] = min(target, int(quest.get("progress", 0) or 0) + inc)
            if int(quest["progress"]) >= target:
                quest["completed"] = True
                rm = int(quest.get("reward_money", 0) or 0)
                rg = int(quest.get("reward_gems", 0) or 0)
                user["balance"] = int(user.get("balance", 0) or 0) + rm
                user["gems"] = int(user.get("gems", 0) or 0) + rg
                completed.append(quest)

    progress_battle_pass(
        user,
        action=quest_type,
        amount=inc,
        money=inc if quest_type == "earn" else 0,
    )
    return completed


def add_xp_unlocked(user: dict[str, Any], base_xp: int, *, now: datetime | None = None) -> dict[str, Any]:
    """Grant XP applying active x2 XP boost and update level/rank (caller holds lock)."""
    current = now or datetime.now(timezone.utc)
    mult = get_xp_multiplier(user, now=current)
    gained = max(0, int(round(int(base_xp) * mult)))
    old_level = max(1, int(user.get("level", 1) or 1))
    total_xp = max(0, int(user.get("xp", 0) or 0) + gained)
    user["xp"] = total_xp

    new_level = 1 + int(math.sqrt(total_xp / 50))
    user["level"] = max(old_level, new_level)
    rank_name, _ = get_rank(total_xp)
    user["rank"] = rank_name
    return {
        "gained": gained,
        "multiplier": mult,
        "leveled_up": user["level"] > old_level,
        "old_level": old_level,
        "new_level": user["level"],
        "rank": rank_name,
    }


def update_game_stats_unlocked(
    user: dict[str, Any],
    game_name: str,
    won: bool,
    bet: int,
    money_earned: int,
) -> None:
    """Update casino statistics and quest progress in memory (caller holds lock)."""
    user["games_played"] = int(user.get("games_played", 0) or 0) + 1
    if won:
        user["games_won"] = int(user.get("games_won", 0) or 0) + 1
        user["win_streak"] = int(user.get("win_streak", 0) or 0) + 1
        user["max_win_streak"] = max(int(user.get("max_win_streak", 0) or 0), int(user["win_streak"]))
        user["total_earned"] = int(user.get("total_earned", 0) or 0) + max(0, int(money_earned))
    else:
        user["win_streak"] = 0
        user["total_lost"] = int(user.get("total_lost", 0) or 0) + max(0, int(bet))

    stats = user.get("stats")
    if not isinstance(stats, dict):
        stats = {}
        user["stats"] = stats
    g = stats.setdefault(game_name, {"played": 0, "won": 0, "wagered": 0, "earned": 0})
    g["played"] = int(g.get("played", 0) or 0) + 1
    g["wagered"] = int(g.get("wagered", 0) or 0) + max(0, int(bet))
    if won:
        g["won"] = int(g.get("won", 0) or 0) + 1
        g["earned"] = int(g.get("earned", 0) or 0) + max(0, int(money_earned))

    check_quest_progress_unlocked(user, "play", 1)
    if won:
        check_quest_progress_unlocked(user, "win", 1)
        check_quest_progress_unlocked(user, "streak", int(user.get("win_streak", 0) or 0))
        if money_earned > 0:
            check_quest_progress_unlocked(user, "earn", money_earned)


async def check_quest_progress(user_id: int, guild_id: int | None, quest_type: str, amount: int = 1) -> list[dict[str, Any]]:
    async with get_user_lock(user_id):
        user = await db.get_user(user_id, guild_id)
        completed = check_quest_progress_unlocked(user, quest_type, amount)
        await db.update_user(
            user_id,
            guild_id,
            {
                "balance": user["balance"],
                "gems": user["gems"],
                "quests": user["quests"],
                "daily_quests": user["daily_quests"],
                "weekly_quests": user["weekly_quests"],
                "game_stats": user["game_stats"],
            },
        )
        return completed


async def add_xp(
    user_id: int,
    guild_id: int | None,
    xp: int,
    interaction: discord.Interaction | None = None,
) -> dict[str, Any]:
    async with get_user_lock(user_id):
        user = await db.get_user(user_id, guild_id)
        result = add_xp_unlocked(user, xp)
        await db.update_user(
            user_id,
            guild_id,
            {"xp": user["xp"], "level": user["level"], "rank": user["rank"]},
        )
        return result


async def update_game_stats(
    user_id: int,
    guild_id: int | None,
    game_name: str,
    won: bool,
    bet: int,
    money_earned: int,
) -> None:
    async with get_user_lock(user_id):
        user = await db.get_user(user_id, guild_id)
        update_game_stats_unlocked(user, game_name, won, bet, money_earned)
        await db.update_user(
            user_id,
            guild_id,
            {
                "balance": user["balance"],
                "gems": user["gems"],
                "games_played": user["games_played"],
                "games_won": user["games_won"],
                "win_streak": user["win_streak"],
                "max_win_streak": user["max_win_streak"],
                "total_earned": user["total_earned"],
                "total_lost": user["total_lost"],
                "stats": user["stats"],
                "quests": user["quests"],
                "daily_quests": user["daily_quests"],
                "weekly_quests": user["weekly_quests"],
                "game_stats": user["game_stats"],
            },
        )


def _crypto_seed(crypto_key: str, day_offset: int = 0) -> int:
    hour_bucket = int(datetime.now(timezone.utc).timestamp() // 3600) + int(day_offset)
    digest = hashlib.sha256(f"{crypto_key}:{hour_bucket}".encode()).hexdigest()
    return int(digest[:8], 16)


def get_crypto_price(crypto_key: str, user_id: int = 0, day_offset: int = 0) -> float:
    coin = CRYPTO_TYPES.get(str(crypto_key))
    if not coin:
        return 0.0
    rng = random.Random(_crypto_seed(crypto_key, day_offset))
    base = float(coin["base_price"])
    vol = float(coin["volatility"])
    factor = 1.0 + rng.uniform(-vol, vol)
    return max(0.01, round(base * factor, 4 if base < 10 else 2))


def get_crypto_history(crypto_key: str, points: int = 12) -> list[float]:
    return [get_crypto_price(crypto_key, 0, -i) for i in range(points - 1, -1, -1)]


def get_random_crypto() -> str:
    keys = list(CRYPTO_TYPES.keys())
    weights = [float(CRYPTO_TYPES[k]["chance"]) for k in keys]
    return random.choices(keys, weights=weights, k=1)[0]


def get_crypto_chart(crypto_key: str, hours: int = 12) -> Any:
    """Generate PNG BytesIO chart when matplotlib is available, else return None cleanly."""
    if plt is None or io is None:
        return None
    prices = get_crypto_history(crypto_key, hours)
    fig, ax = plt.subplots(figsize=(6, 2.8), dpi=120)
    fig.patch.set_facecolor("#1E1F22")
    ax.set_facecolor("#2B2D31")
    ax.plot(prices, color="#2ECC71" if prices[-1] >= prices[0] else "#E74C3C", linewidth=2.4)
    ax.fill_between(range(len(prices)), prices, min(prices), alpha=0.18, color="#5865F2")
    ax.set_title(f"{crypto_key} ({hours}ч)", color="white", fontsize=11)
    ax.tick_params(colors="#B5BAC1", labelsize=8)
    for spine in ax.spines.values():
        spine.set_color("#3F4147")
    buf = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format="png")
    plt.close(fig)
    buf.seek(0)
    return buf


def get_random_fish(rod_bonus: float = 1.0) -> tuple[str, str, int]:
    """Quick weighted fish roll helper kept for compatibility."""
    rarities = list(FISH_RARITIES.keys())
    base_weights = [float(FISH_RARITIES[r]["chance"]) for r in rarities]
    boosted = [w * (rod_bonus if r in {"rare", "epic", "legendary"} else 1.0) for r, w in zip(rarities, base_weights, strict=True)]
    rarity = random.choices(rarities, weights=boosted, k=1)[0]
    meta = FISH_RARITIES[rarity]
    price = random.randint(int(meta["price_min"]), int(meta["price_max"]))
    return rarity, meta["name"], price


def normalize_businesses(raw_businesses: Any) -> dict[str, int]:
    if not isinstance(raw_businesses, dict):
        return {}
    clean: dict[str, int] = {}
    for k, v in raw_businesses.items():
        if str(k) in {str(b) for b in BUSINESSES}:
            try:
                cnt = int(v or 0)
            except (TypeError, ValueError):
                cnt = 0
            if cnt > 0:
                clean[str(k)] = cnt
    return clean


def count_owned_businesses(raw_businesses: Any) -> int:
    return sum(normalize_businesses(raw_businesses).values())


def get_business_autocollect_state(user: dict[str, Any]) -> bool:
    return bool(user.get("business_autocollect", False))


async def ensure_unique_businesses(user_id: int, guild_id: int | None, user: dict[str, Any]) -> dict[str, Any]:
    biz = normalize_businesses(user.get("businesses"))
    for k, meta in BUSINESSES.items():
        if meta.get("unique") and biz.get(str(k), 0) > 1:
            biz[str(k)] = 1
    user["businesses"] = biz
    return biz


def _business_income_timers(user: dict[str, Any]) -> dict[str, str]:
    systems = user.setdefault("game_stats", {}).setdefault("_systems", {})
    timers = systems.setdefault("business_timers", {})
    if not isinstance(timers, dict):
        timers = {}
        systems["business_timers"] = timers
    return timers


async def process_business_autocollect(
    user_id: int,
    guild_id: int | None,
    user: dict[str, Any],
    bot: discord.Client | None = None,
    *,
    now: datetime | None = None,
) -> int:
    """Collect ready business payouts safely (caller must hold user lock)."""
    if not get_business_autocollect_state(user):
        return 0
    current = now or datetime.now(timezone.utc)
    biz = normalize_businesses(user.get("businesses"))
    if not biz:
        return 0

    timers = _business_income_timers(user)
    collected = 0
    for biz_str, count in biz.items():
        bid = int(biz_str)
        meta = BUSINESSES.get(bid)
        if not meta or count <= 0:
            continue
        cycle_hours = max(1, int(meta.get("time", 1)))
        last_dt = parse_iso_datetime(timers.get(biz_str))
        if last_dt is None:
            timers[biz_str] = current.isoformat()
            continue
        elapsed_hours = (current - last_dt).total_seconds() / 3600.0
        cycles = min(24, int(elapsed_hours // cycle_hours))
        if cycles > 0:
            collected += int(meta["income"]) * count * cycles
            timers[biz_str] = current.isoformat()

    if collected > 0:
        user["balance"] = int(user.get("balance", 0) or 0) + collected
        user["total_earned"] = int(user.get("total_earned", 0) or 0) + collected
        check_quest_progress_unlocked(user, "collect_business", 1, now=current)
        check_quest_progress_unlocked(user, "earn", collected, now=current)
        await db.update_user(
            user_id,
            guild_id,
            {
                "balance": user["balance"],
                "total_earned": user["total_earned"],
                "quests": user.get("quests"),
                "daily_quests": user.get("daily_quests"),
                "weekly_quests": user.get("weekly_quests"),
                "game_stats": user.get("game_stats"),
            },
        )
    return collected


ACHIEVEMENTS: dict[str, dict[str, str]] = {
    "first_win": {"name": "Первая победа", "desc": "Выиграй свою первую игру"},
    "millionaire": {"name": "Миллионер", "desc": "Накопи $1,000,000"},
    "business_mogul": {"name": "Магнат", "desc": "Открой 5 или более бизнесов"},
    "lucky_streak": {"name": "Полоса везения", "desc": "Выиграй 5 игр подряд"},
}


async def check_achievements(user_id: int, guild_id: int | None) -> list[str]:
    return []


async def post_interaction_tasks(
    interaction: discord.Interaction,
    *,
    earned: int = 0,
) -> None:
    """Safely update post-action role/XP checks under user lock without blocking command flow."""
    if not interaction.guild_id or not interaction.user:
        return
    uid = interaction.user.id
    gid = interaction.guild_id
    async with get_user_lock(uid):
        user = await db.get_user(uid, gid)
        if earned > 0:
            check_quest_progress_unlocked(user, "earn", earned)
            await db.update_user(
                uid,
                gid,
                {
                    "balance": user["balance"],
                    "gems": user["gems"],
                    "quests": user["quests"],
                    "daily_quests": user["daily_quests"],
                    "weekly_quests": user["weekly_quests"],
                    "game_stats": user["game_stats"],
                },
            )


async def record_player_progress(user_id: int, guild_id: int | None) -> None:
    return None
