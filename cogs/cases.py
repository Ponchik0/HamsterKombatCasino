from __future__ import annotations
import random
import asyncio
from typing import Any
import discord
from config import COLORS, FISHING_RODS
from database import db, get_user_lock
from inventory_system import consume_case_item, add_general_item

CASE_CONFIG = {
    "basic": {
        "name": "Обычный кейс",
        "emoji": "📦",
        "color": COLORS["secondary"],
        "loot": [
            {"type": "money", "min": 5000, "max": 15000, "weight": 50},
            {"type": "gems", "min": 5, "max": 15, "weight": 20},
            {"type": "bait", "code": "worm", "qty": 5, "weight": 30},
        ]
    },
    "rare": {
        "name": "Редкий кейс",
        "emoji": "🎁",
        "color": COLORS["info"],
        "loot": [
            {"type": "money", "min": 20000, "max": 50000, "weight": 40},
            {"type": "gems", "min": 20, "max": 50, "weight": 30},
            {"type": "bait", "code": "shrimp", "qty": 10, "weight": 20},
            {"type": "bait", "code": "boilies", "qty": 5, "weight": 10},
        ]
    },
    "epic": {
        "name": "Эпический кейс",
        "emoji": "💎",
        "color": COLORS["purple"],
        "loot": [
            {"type": "money", "min": 75000, "max": 200000, "weight": 30},
            {"type": "gems", "min": 75, "max": 200, "weight": 40},
            {"type": "bait", "code": "technoplankton", "qty": 10, "weight": 20},
            {"type": "special", "code": "vip_1d", "weight": 10},
        ]
    },
    "legendary": {
        "name": "Легендарный кейс",
        "emoji": "🏆",
        "color": COLORS["gold"],
        "loot": [
            {"type": "money", "min": 250000, "max": 1000000, "weight": 20},
            {"type": "gems", "min": 250, "max": 1000, "weight": 50},
            {"type": "special", "code": "vip_3d", "weight": 20},
            {"type": "special", "code": "mega_rod", "weight": 10},
        ]
    }
}

def roll_case_loot(case_type: str) -> dict[str, Any]:
    config = CASE_CONFIG.get(case_type, CASE_CONFIG["basic"])
    loot_pool = config["loot"]
    
    weights = [item["weight"] for item in loot_pool]
    selected = random.choices(loot_pool, weights=weights, k=1)[0]
    
    result = {"type": selected["type"]}
    
    if selected["type"] == "money":
        val = random.randint(selected["min"], selected["max"])
        result["amount"] = val
        result["text"] = f"**${val:,}**"
    elif selected["type"] == "gems":
        val = random.randint(selected["min"], selected["max"])
        result["amount"] = val
        result["text"] = f"**{val} гемов**"
    elif selected["type"] == "bait":
        result["code"] = selected["code"]
        result["qty"] = selected["qty"]
        result["text"] = f"**{selected['qty']}x** наживки ({selected['code']})"
    elif selected["type"] == "special":
        result["code"] = selected["code"]
        result["text"] = f"Спец. предмет: **{selected['code']}**"
        
    return result

def build_case_open_embed(case_type: str, loot: dict[str, Any]) -> discord.Embed:
    config = CASE_CONFIG.get(case_type, CASE_CONFIG["basic"])
    embed = discord.Embed(
        title=f"{config['emoji']} Кейс открыт!",
        description=f"Из **{config['name']}** ты достал:\n\n> {loot['text']}",
        color=config["color"]
    )
    return embed

async def open_case_from_inventory(interaction: discord.Interaction, user_id: int, guild_id: int, item_id: int, ephemeral: bool = True) -> tuple[bool, discord.Embed | str]:
    async with get_user_lock(user_id):
        user = await db.get_user(user_id, guild_id)
        if not user:
            return False, "Не удалось загрузить профиль."
        
        # Consume item
        consumed = consume_case_item(user, item_id=item_id)
        if not consumed:
            return False, "Не удалось найти или использовать кейс."
        
        case_type = str(consumed.get("payload", {}).get("case_type") or consumed.get("code") or "basic")
        loot = roll_case_loot(case_type)
        
        # Apply rewards
        if loot["type"] == "money":
            user["balance"] = int(user.get("balance", 0) or 0) + loot["amount"]
        elif loot["type"] == "gems":
            user["gems"] = int(user.get("gems", 0) or 0) + loot["amount"]
        elif loot["type"] == "bait":
            # Add bait to fishing stock
            game_stats = user.get("game_stats", {})
            if not isinstance(game_stats, dict): game_stats = {}
            fishing = game_stats.get("fishing", {})
            if not isinstance(fishing, dict): fishing = {}
            bait_stock = fishing.get("bait_stock", {})
            if not isinstance(bait_stock, dict): bait_stock = {}
            
            bait_code = loot["code"]
            bait_stock[bait_code] = int(bait_stock.get(bait_code, 0) or 0) + loot["qty"]
            
            fishing["bait_stock"] = bait_stock
            game_stats["fishing"] = fishing
            user["game_stats"] = game_stats
        elif loot["type"] == "special":
            if loot["code"] == "mega_rod":
                # Special legendary rod
                user["fishing_rod"] = "mega_rod" # Logic for adding to owned rods should be here
                game_stats = user.get("game_stats", {})
                fishing = game_stats.get("fishing", {})
                owned_rods = set(fishing.get("owned_rods", []))
                owned_rods.add("mega_rod")
                fishing["owned_rods"] = list(owned_rods)
                game_stats["fishing"] = fishing
                user["game_stats"] = game_stats
            # Add other special logic if needed
            
        await db.update_user(user_id, guild_id, {
            "balance": user.get("balance", 0),
            "gems": user.get("gems", 0),
            "inventory": user.get("inventory"),
            "game_stats": user.get("game_stats", {}),
            "fishing_rod": user.get("fishing_rod")
        })
        
        embed = build_case_open_embed(case_type, loot)
        return True, embed
