from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from typing import Any

from core.modifiers import get_effective_vip_level, parse_iso_datetime

MAX_MINING_STORAGE_HOURS = 24
MAX_WALLET_LEVEL = 5

HOUSE_TYPES: dict[str, dict[str, Any]] = {
    "studio": {
        "name": "Дачный домик",
        "category": "Дом",
        "price": 80_000,
        "rooms": 1,
        "prestige": 1,
        "base_gpu_slots": 1,
        "rental_slots": 1,
        "max_basement_level": 2,
        "description": "Первый маленький дом для старта, аренды и базового подвала.",
    },
    "flat_one": {
        "name": "Небольшой дом",
        "category": "Дом",
        "price": 220_000,
        "rooms": 2,
        "prestige": 2,
        "base_gpu_slots": 2,
        "rental_slots": 1,
        "max_basement_level": 3,
        "description": "Уютный дом с лучшими заявками, садом и нормальным подвалом.",
    },
    "flat_two": {
        "name": "Семейный дом",
        "category": "Дом",
        "price": 520_000,
        "rooms": 3,
        "prestige": 3,
        "base_gpu_slots": 3,
        "rental_slots": 1,
        "max_basement_level": 3,
        "description": "Больше комнат, сильнее аренда и заметно полезнее подвал.",
    },
    "townhouse": {
        "name": "Таунхаус",
        "category": "Дом",
        "price": 1_250_000,
        "rooms": 4,
        "prestige": 4,
        "base_gpu_slots": 5,
        "rental_slots": 2,
        "max_basement_level": 4,
        "description": "Первый серьёзный дом с двумя арендными слотами.",
    },
    "country_house": {
        "name": "Загородный дом",
        "category": "Дом",
        "price": 3_200_000,
        "rooms": 5,
        "prestige": 5,
        "base_gpu_slots": 7,
        "rental_slots": 2,
        "max_basement_level": 5,
        "description": "Большой дом для сильной аренды и жирного подвала.",
    },
    "penthouse": {
        "name": "Особняк",
        "category": "Дом",
        "price": 7_500_000,
        "rooms": 6,
        "prestige": 6,
        "base_gpu_slots": 9,
        "rental_slots": 3,
        "max_basement_level": 5,
        "description": "Топовый дом с премиальными заявками, сильной арендой и лучшим подвалом.",
    },
}
HOUSE_ORDER: list[str] = list(HOUSE_TYPES.keys())

GARDEN_SLOT_LIMITS: dict[str, int] = {
    "studio": 6,
    "flat_one": 8,
    "flat_two": 10,
    "townhouse": 12,
    "country_house": 14,
    "penthouse": 16,
}

GARDEN_CROPS: dict[str, dict[str, Any]] = {
    "carrot": {"name": "Морковь", "price": 1_200, "growth_hours": 2, "yield_min": 2, "yield_max": 4, "emoji": "🥕"},
    "potato": {"name": "Картофель", "price": 1_800, "growth_hours": 3, "yield_min": 2, "yield_max": 5, "emoji": "🥔"},
    "tomato": {"name": "Помидор", "price": 2_500, "growth_hours": 4, "yield_min": 2, "yield_max": 4, "emoji": "🍅"},
    "cucumber": {"name": "Огурец", "price": 3_100, "growth_hours": 4, "yield_min": 2, "yield_max": 4, "emoji": "🥒"},
    "pumpkin": {"name": "Тыква", "price": 4_800, "growth_hours": 6, "yield_min": 1, "yield_max": 3, "emoji": "🎃"},
    "strawberry": {"name": "Клубника", "price": 5_600, "growth_hours": 5, "yield_min": 2, "yield_max": 5, "emoji": "🍓"},
}

WATERING_CANS: dict[str, dict[str, Any]] = {
    "basic": {"name": "Базовая лейка", "price": 18_000, "water_interval_hours": 8, "emoji": "🪣"},
    "metal": {"name": "Металлическая лейка", "price": 55_000, "water_interval_hours": 12, "emoji": "🚿"},
    "drip": {"name": "Капельный набор", "price": 180_000, "water_interval_hours": 24, "emoji": "💧"},
}

FURNITURE_ITEMS: dict[str, dict[str, Any]] = {
    "gaming_chair": {"name": "Геймерское кресло", "price": 120_000, "emoji": "🪑", "buff": "crypto"},
    "aquarium": {"name": "Аквариум", "price": 260_000, "emoji": "🐠", "buff": "fishing"},
    "plasma_tv": {"name": "Плазменный ТВ", "price": 410_000, "emoji": "📺", "buff": "rent"},
}
FURNITURE_ORDER: list[str] = list(FURNITURE_ITEMS.keys())

FURNITURE_BUFFS: dict[str, str] = {
    "gaming_chair": "Даёт +5% к доходности криптоподвала.",
    "aquarium": "Даёт +5% шанса на редкую, эпическую и легендарную рыбу.",
    "plasma_tv": "Даёт +8% к выплате с аренды.",
}

GPU_MODELS: dict[str, dict[str, Any]] = {
    "gtx_1060": {
        "name": "NVIDIA GTX 1060 6GB",
        "price": 42_000,
        "hourly_income": 130,
        "emoji": "🟩",
        "description": "Дешёвая стартовая карта для маленького подвала.",
    },
    "rtx_2060": {
        "name": "NVIDIA RTX 2060 SUPER",
        "price": 112_000,
        "hourly_income": 315,
        "emoji": "🟦",
        "description": "Надёжная карта среднего уровня для первых сборок.",
    },
    "rtx_3060_ti": {
        "name": "NVIDIA RTX 3060 Ti",
        "price": 245_000,
        "hourly_income": 650,
        "emoji": "🟪",
        "description": "Хороший баланс цены и дохода на длинной дистанции.",
    },
    "rtx_4080": {
        "name": "NVIDIA RTX 4080 SUPER",
        "price": 590_000,
        "hourly_income": 1_500,
        "emoji": "🟧",
        "description": "Топовая карта для дорогих домов и мощного фарма.",
    },
    "rtx_5090": {
        "name": "NVIDIA RTX 5090",
        "price": 1_380_000,
        "hourly_income": 3_400,
        "emoji": "💠",
        "description": "Премиум-карта для поздней игры и максимального подвала.",
    },
}
GPU_ORDER: list[str] = list(GPU_MODELS.keys())

TENANT_TYPES: list[dict[str, Any]] = [
    {"name": "Студент", "description": "Снимает быстро, платит скромно, но стабильно.", "min_rooms": 1, "min_prestige": 1, "multiplier": 0.92, "durations": [6, 12]},
    {"name": "Фрилансер", "description": "Любит короткие заезды и спокойные дома.", "min_rooms": 2, "min_prestige": 1, "multiplier": 1.0, "durations": [6, 12, 24]},
    {"name": "Семья", "description": "Нуждается в комнатах и остаётся подольше.", "min_rooms": 3, "min_prestige": 2, "multiplier": 1.15, "durations": [12, 24]},
    {"name": "Стример", "description": "Ищет стильный дом и платит выше рынка.", "min_rooms": 2, "min_prestige": 3, "multiplier": 1.22, "durations": [6, 12]},
    {"name": "Стартап-команда", "description": "Нужен простор, но платит отлично.", "min_rooms": 4, "min_prestige": 4, "multiplier": 1.35, "durations": [12, 24]},
    {"name": "Премиум-клиент", "description": "Редкий арендатор с максимальной выплатой.", "min_rooms": 5, "min_prestige": 5, "multiplier": 1.55, "durations": [24]},
]

TENANT_EVENTS: dict[str, list[dict[str, Any]]] = {
    "positive": [
        {"name": "оставили чаевые за идеальный порядок", "multiplier": 1.20, "emoji": "🔔"},
        {"name": "продлили аренду и доплатили сверху", "multiplier": 1.15, "emoji": "✨"},
        {"name": "оставили отличный отзыв о доме", "multiplier": 1.10, "emoji": "💌"},
    ],
    "negative": [
        {"name": "сломали кран на кухне", "multiplier": 0.90, "emoji": "⚠️"},
        {"name": "подпалили ковёр", "multiplier": 0.82, "emoji": "🔥"},
        {"name": "устроили шумную вечеринку", "multiplier": 0.88, "emoji": "🧯"},
    ],
}


def empty_plot() -> dict[str, Any]:
    return {
        "crop": None,
        "planted_at": None,
        "watered_at": None,
        "progress_seconds": 0.0,
        "ready": False,
    }


def ensure_system_state(user: dict[str, Any]) -> dict[str, Any]:
    game_stats = user.get("game_stats")
    if not isinstance(game_stats, dict):
        game_stats = {}
        user["game_stats"] = game_stats
    systems = game_stats.get("_systems")
    if not isinstance(systems, dict):
        systems = {}
        game_stats["_systems"] = systems
    return systems


def house_state(user: dict[str, Any]) -> dict[str, Any]:
    """Return initialized normalized house state inside user['game_stats']['_systems']['house']."""
    systems = ensure_system_state(user)
    raw = systems.get("house")
    if not isinstance(raw, dict):
        raw = {}
        systems["house"] = raw

    raw.setdefault("owned_house_id", None)
    raw.setdefault("basement_level", 1)
    raw.setdefault("wallet_level", 1)
    raw.setdefault("installed_gpus", [])
    raw.setdefault("last_mining_collect", None)
    raw.setdefault("crypto_focus", "auto")
    raw.setdefault("pending_crypto", {})
    raw.setdefault("mining_total_earned", 0)
    raw.setdefault("active_rental", None)
    raw.setdefault("rental_offers", [])
    raw.setdefault("rental_offer_window", None)
    raw.setdefault("rental_total_earned", 0)
    raw.setdefault("furniture", {})
    raw.setdefault("watering_can", "none")
    raw.setdefault("garden_plots", [])

    if not isinstance(raw.get("installed_gpus"), list):
        raw["installed_gpus"] = []
    if not isinstance(raw.get("pending_crypto"), dict):
        raw["pending_crypto"] = {}
    if not isinstance(raw.get("furniture"), dict):
        raw["furniture"] = {}
    if not isinstance(raw.get("rental_offers"), list):
        raw["rental_offers"] = []
    if not isinstance(raw.get("garden_plots"), list):
        raw["garden_plots"] = []
    return raw


def house_index(house_id: str | None) -> int:
    if not house_id or house_id not in HOUSE_TYPES:
        return -1
    return HOUSE_ORDER.index(house_id)


def get_owned_house(user: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    state = house_state(user)
    hid = state.get("owned_house_id")
    if hid and hid in HOUSE_TYPES:
        return hid, HOUSE_TYPES[hid]
    return None, None


def get_garden_slot_count(house_id: str | None) -> int:
    if not house_id:
        return 0
    return int(GARDEN_SLOT_LIMITS.get(house_id, 0))


def get_house_basement_capacity(house_data: dict[str, Any] | None, basement_level: int, vip_level: int) -> int:
    if not house_data:
        return 0
    base = int(house_data.get("base_gpu_slots", 1))
    extra = max(0, int(basement_level or 1) - 1)
    vip_extra = 1 if int(vip_level or 0) >= 3 else 0
    return base + extra + vip_extra


def get_basement_upgrade_cost(house_data: dict[str, Any], current_level: int, vip_level: int = 0) -> int:
    base_price = int(house_data.get("price", 80_000))
    raw_cost = int(round(base_price * 0.25 * max(1, int(current_level))))
    if vip_level >= 3:
        raw_cost = int(round(raw_cost * 0.90))
    return max(15_000, raw_cost)


def get_wallet_upgrade_cost(current_level: int) -> int:
    costs = {1: 45_000, 2: 120_000, 3: 320_000, 4: 800_000}
    return int(costs.get(int(current_level), 1_500_000))


def get_wallet_storage_hours(wallet_level: int) -> int:
    level = max(1, min(MAX_WALLET_LEVEL, int(wallet_level or 1)))
    return MAX_MINING_STORAGE_HOURS + (level - 1) * 6


def get_wallet_bonus_multiplier(wallet_level: int) -> float:
    level = max(1, min(MAX_WALLET_LEVEL, int(wallet_level or 1)))
    return 1.0 + (level - 1) * 0.08


def get_house_rental_capacity(house_data: dict[str, Any] | None, vip_level: int = 0) -> int:
    if not house_data:
        return 0
    slots = int(house_data.get("rental_slots", 1))
    if vip_level >= 4:
        slots += 1
    return slots


def gpu_entry_id(entry: Any) -> str:
    if isinstance(entry, dict):
        return str(entry.get("id") or "")
    return str(entry or "")


def gpu_entry_buy_price(entry: Any) -> int:
    if isinstance(entry, dict) and entry.get("price") is not None:
        return max(0, int(entry.get("price") or 0))
    gid = gpu_entry_id(entry)
    return int(GPU_MODELS.get(gid, {}).get("price", 0) or 0)


def gpu_entry_resale_price(entry: Any) -> int:
    return max(0, int(round(gpu_entry_buy_price(entry) * 0.70)))


def has_furniture(user: dict[str, Any], furniture_key: str) -> bool:
    state = house_state(user)
    return bool((state.get("furniture") or {}).get(furniture_key))


def calculate_house_net_worth(user: dict[str, Any]) -> int:
    """Compute liquidated net worth from owned house, GPUs, and installed furniture."""
    state = house_state(user)
    total = 0
    hid = state.get("owned_house_id")
    if hid and hid in HOUSE_TYPES:
        total += int(HOUSE_TYPES[hid].get("price", 0) or 0)

    for entry in state.get("installed_gpus") or []:
        total += int(round(gpu_entry_buy_price(entry) * 0.80))

    furniture = state.get("furniture") or {}
    if isinstance(furniture, dict):
        for key, installed in furniture.items():
            if installed and key in FURNITURE_ITEMS:
                total += int(round(int(FURNITURE_ITEMS[key].get("price", 0) or 0) * 0.70))
    return total


def normalize_garden(state: dict[str, Any]) -> bool:
    hid = state.get("owned_house_id")
    limit = get_garden_slot_count(hid)
    plots = state.get("garden_plots")
    changed = False
    if not isinstance(plots, list):
        plots = []
        changed = True
    normalized: list[dict[str, Any]] = []
    for raw_plot in plots[:limit]:
        if isinstance(raw_plot, dict):
            normalized.append(
                {
                    "crop": raw_plot.get("crop") if raw_plot.get("crop") in GARDEN_CROPS else None,
                    "planted_at": raw_plot.get("planted_at"),
                    "watered_at": raw_plot.get("watered_at"),
                    "progress_seconds": float(raw_plot.get("progress_seconds") or 0.0),
                    "ready": bool(raw_plot.get("ready", False)),
                }
            )
        else:
            normalized.append(empty_plot())
            changed = True
    while len(normalized) < limit:
        normalized.append(empty_plot())
        changed = True
    if len(plots) != len(normalized):
        changed = True
    state["garden_plots"] = normalized
    return changed


def refresh_garden_state(state: dict[str, Any], now: datetime | None = None) -> bool:
    """Advance crop growth timers cleanly based on watering intervals."""
    current = now or datetime.now(timezone.utc)
    changed = normalize_garden(state)
    can_key = str(state.get("watering_can") or "none")
    water_hours = int(WATERING_CANS.get(can_key, {}).get("water_interval_hours", 4))
    water_seconds = max(3600, water_hours * 3600)

    for plot in state.get("garden_plots", []):
        crop_code = plot.get("crop")
        if not crop_code or crop_code not in GARDEN_CROPS or plot.get("ready"):
            continue
        crop = GARDEN_CROPS[crop_code]
        target_seconds = int(crop["growth_hours"]) * 3600
        watered_dt = parse_iso_datetime(plot.get("watered_at")) or parse_iso_datetime(plot.get("planted_at"))
        if watered_dt is None:
            continue

        elapsed = max(0.0, (current - watered_dt).total_seconds())
        gain = min(elapsed, float(water_seconds))
        new_progress = min(float(target_seconds), float(plot.get("progress_seconds") or 0.0) + gain)
        if not math.isclose(new_progress, float(plot.get("progress_seconds") or 0.0)):
            plot["progress_seconds"] = new_progress
            changed = True

        # Advance watered_at cursor while keeping unmet watered cap respected
        if elapsed > 0:
            plot["watered_at"] = min(current, watered_dt + timedelta(seconds=gain)).isoformat()
            changed = True

        if new_progress >= target_seconds:
            plot["ready"] = True
            changed = True

    return changed


def crop_harvest_unit_price(crop_code: str) -> int:
    crop = GARDEN_CROPS.get(str(crop_code or ""))
    if not crop:
        return 0
    avg_yield = (int(crop.get("yield_min", 1)) + int(crop.get("yield_max", 1))) / 2
    base_price = int(crop.get("price", 0))
    raw = int(round((base_price * 1.35) / max(avg_yield, 1)))
    return max(50, int(round(raw / 50) * 50))


def is_plot_water_expired(plot: dict[str, Any], house_state_dict: dict[str, Any], now: datetime | None = None) -> bool:
    current = now or datetime.now(timezone.utc)
    if not plot.get("crop") or plot.get("ready"):
        return False
    can_key = str(house_state_dict.get("watering_can") or "none")
    water_hours = int(WATERING_CANS.get(can_key, {}).get("water_interval_hours", 4))
    watered_dt = parse_iso_datetime(plot.get("watered_at")) or parse_iso_datetime(plot.get("planted_at"))
    if watered_dt is None:
        return True
    return (current - watered_dt).total_seconds() >= water_hours * 3600


def get_house_profile_summary(user: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """Compute summary stats used in /profile and /house overview."""
    state = house_state(user)
    hid, hdata = get_owned_house(user)
    vip = get_effective_vip_level(user, now=now)
    gpus = state.get("installed_gpus") or []
    hourly_crypto = sum(int(GPU_MODELS.get(gpu_entry_id(g), {}).get("hourly_income", 0)) for g in gpus)
    if has_furniture(user, "gaming_chair"):
        hourly_crypto = int(round(hourly_crypto * 1.05))
    return {
        "house_id": hid,
        "house_name": hdata["name"] if hdata else "Нет",
        "basement_level": int(state.get("basement_level", 1) or 1),
        "wallet_level": int(state.get("wallet_level", 1) or 1),
        "gpu_count": len(gpus),
        "gpu_capacity": get_house_basement_capacity(hdata, int(state.get("basement_level", 1) or 1), vip),
        "hourly_crypto": hourly_crypto,
    }
