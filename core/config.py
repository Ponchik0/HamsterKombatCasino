from __future__ import annotations

import os
from typing import Any

from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN: str | None = os.getenv("DISCORD_BOT_TOKEN")
SUPABASE_URL: str | None = os.getenv("SUPABASE_URL")
SUPABASE_KEY: str | None = os.getenv("SUPABASE_KEY")


def ensure_runtime_env() -> None:
    """Validate required runtime environment variables before booting the bot."""
    missing: list[str] = []
    if not (os.getenv("DISCORD_BOT_TOKEN") or DISCORD_TOKEN):
        missing.append("DISCORD_BOT_TOKEN")
    if not (os.getenv("SUPABASE_URL") or SUPABASE_URL):
        missing.append("SUPABASE_URL")
    if not (os.getenv("SUPABASE_KEY") or SUPABASE_KEY):
        missing.append("SUPABASE_KEY")
    if missing:
        joined = ", ".join(missing)
        raise ValueError(f"Missing required environment variable(s): {joined}")


# Owner / Admin IDs (Discord user IDs)
def _parse_owner_ids() -> list[int]:
    ids: list[int] = [1297988635743883295]
    raw = os.getenv("BOT_OWNER_IDS", "")
    for token in raw.replace(";", ",").split(","):
        cleaned = token.strip()
        if cleaned.isdigit():
            uid = int(cleaned)
            if uid not in ids:
                ids.append(uid)
    return ids


OWNER_IDS: list[int] = _parse_owner_ids()
ADMIN_IDS: list[int] = list(OWNER_IDS)

# Muted dark-mode semantic color palette
COLORS: dict[str, int] = {
    "primary": 0x4E5D94,
    "success": 0x3BA55D,
    "warning": 0xC98A2B,
    "danger": 0xB84A4A,
    "gold": 0xC5A059,
    "purple": 0x7A5EA8,
    "info": 0x3E8E8E,
    "aqua": 0x4B8B8B,
    "dark": 0x2B2D31,
}

# Progression ranks driven by persistent XP
RANKS: dict[str, dict[str, Any]] = {
    "Bronze": {"name_ru": "Бронза", "min": 0, "max": 999, "emoji": "🥉", "bonus": 1.0, "color": 0xCD7F32},
    "Silver": {"name_ru": "Серебро", "min": 1000, "max": 4999, "emoji": "🥈", "bonus": 1.1, "color": 0xC0C0C0},
    "Gold": {"name_ru": "Золото", "min": 5000, "max": 9999, "emoji": "🥇", "bonus": 1.25, "color": 0xFFD700},
    "Platinum": {"name_ru": "Платина", "min": 10000, "max": 24999, "emoji": "💎", "bonus": 1.5, "color": 0xE5E4E2},
    "Diamond": {"name_ru": "Алмаз", "min": 25000, "max": 49999, "emoji": "💠", "bonus": 2.0, "color": 0xB9F2FF},
    "Master": {"name_ru": "Мастер", "min": 50000, "max": 999999999, "emoji": "👑", "bonus": 3.0, "color": 0xFF0080},
}

# VIP tiers
VIP_LEVELS: dict[int, dict[str, Any]] = {
    0: {"name": "None", "name_ru": "Без VIP", "emoji": "▫️", "cost": 0, "daily_bonus": 1.0, "cooldown_reduction": 0.0},
    1: {"name": "Bronze VIP", "name_ru": "Бронзовый VIP", "emoji": "🥉", "cost": 500, "daily_bonus": 1.1, "cooldown_reduction": 0.1},
    2: {"name": "Silver VIP", "name_ru": "Серебряный VIP", "emoji": "🥈", "cost": 1500, "daily_bonus": 1.25, "cooldown_reduction": 0.25},
    3: {"name": "Gold VIP", "name_ru": "Золотой VIP", "emoji": "🥇", "cost": 3000, "daily_bonus": 1.5, "cooldown_reduction": 0.5},
    4: {"name": "Diamond VIP", "name_ru": "Алмазный VIP", "emoji": "💎", "cost": 5000, "daily_bonus": 2.0, "cooldown_reduction": 0.75},
}

# Cryptocurrencies
CRYPTO_TYPES: dict[str, dict[str, Any]] = {
    "BTC": {
        "name": "Bitcoin",
        "emoji": "₿",
        "color": 0xF7931A,
        "base_price": 50000,
        "volatility": 0.15,
        "mine_amount_min": 0.0001,
        "mine_amount_max": 0.001,
        "chance": 0.15,
    },
    "ETH": {
        "name": "Ethereum",
        "emoji": "Ξ",
        "color": 0x627EEA,
        "base_price": 3000,
        "volatility": 0.20,
        "mine_amount_min": 0.001,
        "mine_amount_max": 0.01,
        "chance": 0.20,
    },
    "DOGE": {
        "name": "Dogecoin",
        "emoji": "Ð",
        "color": 0xC2A633,
        "base_price": 0.15,
        "volatility": 0.30,
        "mine_amount_min": 10,
        "mine_amount_max": 100,
        "chance": 0.30,
    },
    "LTC": {
        "name": "Litecoin",
        "emoji": "Ł",
        "color": 0x345D9D,
        "base_price": 100,
        "volatility": 0.18,
        "mine_amount_min": 0.01,
        "mine_amount_max": 0.1,
        "chance": 0.20,
    },
    "XRP": {
        "name": "Ripple",
        "emoji": "✕",
        "color": 0x23292F,
        "base_price": 0.50,
        "volatility": 0.25,
        "mine_amount_min": 5,
        "mine_amount_max": 50,
        "chance": 0.15,
    },
}

# Business catalog (1..30, complete with emojis and clean progression)
BUSINESSES: dict[int, dict[str, Any]] = {
    1: {"name": "🍋 Лимонадный киоск", "cost": 1000, "income": 50, "time": 1},
    2: {"name": "🌭 Фургон хот-догов", "cost": 2500, "income": 120, "time": 1},
    3: {"name": "☕ Кофейня", "cost": 5000, "income": 250, "time": 2},
    4: {"name": "🍕 Пиццерия", "cost": 10000, "income": 500, "time": 2},
    5: {"name": "🍔 Бургерная", "cost": 15000, "income": 750, "time": 2},
    6: {"name": "🎮 Компьютерный клуб", "cost": 25000, "income": 1200, "time": 3},
    7: {"name": "🏪 Минимаркет", "cost": 35000, "income": 1700, "time": 3},
    8: {"name": "💇 Барбершоп", "cost": 50000, "income": 2500, "time": 4},
    9: {"name": "🏋️ Фитнес-клуб", "cost": 75000, "income": 3800, "time": 4},
    10: {"name": "🎬 Кинотеатр", "cost": 100000, "income": 5000, "time": 5},
    11: {"name": "🏨 Бутик-отель", "cost": 150000, "income": 7500, "time": 5},
    12: {"name": "🛒 Супермаркет", "cost": 200000, "income": 10000, "time": 6},
    13: {"name": "🏭 Завод", "cost": 300000, "income": 15000, "time": 6},
    14: {"name": "🏢 Бизнес-центр", "cost": 500000, "income": 25000, "time": 7},
    15: {"name": "🏬 Торговый центр", "cost": 750000, "income": 38000, "time": 8},
    16: {"name": "🏦 Отделение банка", "cost": 1000000, "income": 50000, "time": 8},
    17: {"name": "🏥 Частная клиника", "cost": 1500000, "income": 75000, "time": 9},
    18: {"name": "🏰 Казино-отель", "cost": 2500000, "income": 125000, "time": 10},
    19: {"name": "✈️ Аэропорт", "cost": 5000000, "income": 250000, "time": 12, "unique": False},
    20: {"name": "🌆 Небоскрёб", "cost": 10000000, "income": 500000, "time": 14, "unique": True},
    21: {"name": "🛸 Дрон-хаб доставки", "cost": 15000000, "income": 700000, "time": 14},
    22: {"name": "🏝️ Премиум-курорт", "cost": 25000000, "income": 1200000, "time": 16},
    23: {"name": "🖥️ Дата-центр", "cost": 40000000, "income": 2000000, "time": 18},
    24: {"name": "🚀 Космодром", "cost": 65000000, "income": 3200000, "time": 20},
    25: {"name": "🧠 ИИ-лаборатория", "cost": 90000000, "income": 4500000, "time": 22},
    26: {"name": "🚢 Круизный флот", "cost": 125000000, "income": 6500000, "time": 24},
    27: {"name": "🏟️ Мегастадион", "cost": 175000000, "income": 9000000, "time": 26},
    28: {"name": "🤖 Завод робототехники", "cost": 250000000, "income": 13000000, "time": 28},
    29: {"name": "🛰️ Орбитальная верфь", "cost": 400000000, "income": 21000000, "time": 32},
    30: {"name": "⚡ Квантовый мегаполис", "cost": 750000000, "income": 40000000, "time": 36},
}

DAILY_QUESTS_POOL: list[dict[str, Any]] = [
    {"id": "earn_1k", "name": "Заработок новичка", "desc": "Заработай $1,000", "type": "earn", "target": 1000, "reward_money": 500, "reward_gems": 3},
    {"id": "play_5_games", "name": "Игрок", "desc": "Сыграй 5 игр", "type": "play", "target": 5, "reward_money": 800, "reward_gems": 5},
    {"id": "win_3_games", "name": "Победитель", "desc": "Выиграй 3 игры", "type": "win", "target": 3, "reward_money": 1000, "reward_gems": 7},
    {"id": "fish_3_times", "name": "Рыбак", "desc": "Поймай 3 рыбы", "type": "fish", "target": 3, "reward_money": 600, "reward_gems": 4},
    {"id": "mine_2_times", "name": "Подвал работает", "desc": "Собери доход из подвала 2 раза", "type": "mine", "target": 2, "reward_money": 1200, "reward_gems": 8},
    {"id": "collect_hourly", "name": "Активный", "desc": "Собери почасовой бонус 3 раза", "type": "hourly", "target": 3, "reward_money": 700, "reward_gems": 5},
    {"id": "work_3_times", "name": "Работяга", "desc": "Поработай 3 раза", "type": "work", "target": 3, "reward_money": 900, "reward_gems": 6},
    {"id": "spin_wheel", "name": "Удачливый", "desc": "Крути колесо фортуны 1 раз", "type": "wheel", "target": 1, "reward_money": 1500, "reward_gems": 10},
]

WEEKLY_QUESTS_POOL: list[dict[str, Any]] = [
    {"id": "earn_50k", "name": "Богач", "desc": "Заработай $50,000", "type": "earn", "target": 50000, "reward_money": 4500, "reward_gems": 25},
    {"id": "play_50_games", "name": "Игроман", "desc": "Сыграй 50 игр", "type": "play", "target": 50, "reward_money": 6000, "reward_gems": 35},
    {"id": "win_25_games", "name": "Чемпион", "desc": "Выиграй 25 игр", "type": "win", "target": 25, "reward_money": 7000, "reward_gems": 40},
    {"id": "fish_20_times", "name": "Мастер рыбалки", "desc": "Поймай 20 рыб", "type": "fish", "target": 20, "reward_money": 5000, "reward_gems": 30},
    {"id": "mine_15_times", "name": "Хозяин подвала", "desc": "Собери доход из подвала 15 раз", "type": "mine", "target": 15, "reward_money": 8000, "reward_gems": 45},
    {"id": "catch_legendary", "name": "Легенда", "desc": "Поймай легендарную рыбу", "type": "fish_legendary", "target": 1, "reward_money": 9000, "reward_gems": 50},
    {"id": "win_streak_10", "name": "Серия побед", "desc": "Набери серию из 10 побед", "type": "streak", "target": 10, "reward_money": 10000, "reward_gems": 55},
    {"id": "buy_business", "name": "Предприниматель", "desc": "Купи любой бизнес", "type": "business", "target": 1, "reward_money": 6000, "reward_gems": 35},
    {"id": "collect_business_10", "name": "Бизнесмен", "desc": "Собери доход с бизнеса 10 раз", "type": "collect_business", "target": 10, "reward_money": 5500, "reward_gems": 30},
    {"id": "rent_5_times", "name": "Арендодатель", "desc": "Собери аренду 5 раз", "type": "rent", "target": 5, "reward_money": 12000, "reward_gems": 70},
]

FISHING_RODS: dict[str, dict[str, Any]] = {
    "none": {"name": "🪝 Обычный крючок", "bonus": 1.0, "price": 0, "gems": 0},
    "wooden": {"name": "🎣 Деревянная удочка", "bonus": 1.12, "price": 5000, "gems": 0},
    "fiberglass": {"name": "🥈 Стеклопластиковая удочка", "bonus": 1.35, "price": 25000, "gems": 10},
    "carbon": {"name": "🥇 Углепластиковая удочка", "bonus": 1.7, "price": 100000, "gems": 50},
    "diamond": {"name": "💎 Алмазная удочка", "bonus": 2.2, "price": 500000, "gems": 250},
}

FISH_RARITIES: dict[str, dict[str, Any]] = {
    "common": {"name": "Обычная", "emoji": "🐟", "color": 0x808080, "chance": 0.50, "price_min": 50, "price_max": 150},
    "uncommon": {"name": "Необычная", "emoji": "🐠", "color": 0x2ECC71, "chance": 0.30, "price_min": 200, "price_max": 500},
    "rare": {"name": "Редкая", "emoji": "🐡", "color": 0x3498DB, "chance": 0.15, "price_min": 600, "price_max": 1200},
    "epic": {"name": "Эпическая", "emoji": "🦈", "color": 0x9B59B6, "chance": 0.04, "price_min": 1500, "price_max": 3000},
    "legendary": {"name": "Легендарная", "emoji": "🐋", "color": 0xF1C40F, "chance": 0.01, "price_min": 5000, "price_max": 10000},
}


def get_rank(xp: int) -> tuple[str, dict[str, Any]]:
    """Return rank key and definition for the given XP amount."""
    normalized_xp = max(0, int(xp or 0))
    for rank_name, data in RANKS.items():
        if int(data["min"]) <= normalized_xp <= int(data["max"]):
            return rank_name, data
    return "Master", RANKS["Master"]


def get_next_rank(xp: int) -> tuple[str, dict[str, Any]] | None:
    """Return next rank threshold above current XP, or None if already Master."""
    ordered = list(RANKS.items())
    current_name, _ = get_rank(xp)
    for idx, (name, _) in enumerate(ordered):
        if name == current_name and idx + 1 < len(ordered):
            return ordered[idx + 1]
    return None


def get_vip_level(vip_level: int) -> dict[str, Any]:
    """Return normalized VIP metadata for a given tier index."""
    return VIP_LEVELS.get(int(vip_level or 0), VIP_LEVELS[0])
