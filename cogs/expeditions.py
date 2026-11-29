from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import random

import discord
from discord import app_commands
from discord.ext import commands

from core.cooldowns import check_command_cooldown, format_duration_short
from core.locks import get_user_lock
from core.modifiers import apply_cash_modifiers
from database import db
from inventory_system import add_general_item, consume_general_item
from ui.theme import format_deadline_ts, format_money, make_embed
from utils import (
    add_xp_unlocked,
    check_channel,
    check_quest_progress_unlocked,
    safe_defer,
    safe_edit_original_response,
    send_wrong_channel_message,
)


class ExpeditionsCog(commands.Cog, name="Expeditions"):
    """Polished /dig and /dive expeditions with real cooldowns and gear synergy."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="dig", description="Отправиться на раскопки за гемами и кладом")
    async def dig(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        now = datetime.now(timezone.utc)
        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            ready, next_dt, rem = check_command_cooldown(user, "dig", "last_dig", now=now)
            if not ready:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(
                        title="⛏️ Перезарядка раскопок",
                        description=f"Нужно отдохнуть перед новой вылазкой.\nДоступно {format_deadline_ts(next_dt)} (`{format_duration_short(rem)}`).",
                        color="warning",
                    ),
                )
                return

            has_scanner = consume_general_item(user, item_type="equipment", code="scanner", quantity=1) is not None
            user["last_dig"] = now.isoformat()
            roll = random.random()
            loot_bonus = 1.65 if has_scanner else 1.0

            if roll < (0.30 if has_scanner else 0.18):
                gems = int(round(random.randint(15, 45) * (1.8 if has_scanner else 1.0)))
                user["gems"] = int(user.get("gems", 0) or 0) + gems
                xp_res = add_xp_unlocked(user, 45, now=now)
                body = f"💎 Ты откопал **месторождение кристаллов**: **+{gems:,} гем.**!"
                color = "purple"
            elif roll < (0.72 if has_scanner else 0.55):
                base_cash = int(round(random.randint(2_500, 9_500) * loot_bonus))
                payout = apply_cash_modifiers(user, base_cash, apply_vip=True, now=now)["final"]
                user["balance"] = int(user.get("balance", 0) or 0) + payout
                user["total_earned"] = int(user.get("total_earned", 0) or 0) + payout
                check_quest_progress_unlocked(user, "earn", payout, now=now)
                xp_res = add_xp_unlocked(user, 35, now=now)
                body = f"🪙 Найдена **старинная шкатулка** с **{format_money(payout)}**!"
                color = "success"
            elif has_scanner and roll < 0.85:
                case_item = add_general_item(
                    user,
                    item_type="case",
                    code="common",
                    name="Обычный кейс (находка)",
                    description="Откопан сканером в руинах.",
                    quantity=1,
                    payload={"case_type": "common"},
                )
                xp_res = add_xp_unlocked(user, 35, now=now)
                body = f"📦 Сканер засёк **подземный тайник**: получен кейс (`#{case_item['id']}`)!"
                color = "gold"
            else:
                xp_res = add_xp_unlocked(user, 15, now=now)
                body = "🪨 На этот раз попались только старые камни и ржавые детали."
                color = "info"

            await db.update_user(
                interaction.user.id,
                interaction.guild_id,
                {
                    "balance": user["balance"],
                    "gems": user["gems"],
                    "total_earned": user["total_earned"],
                    "last_dig": user["last_dig"],
                    "xp": user["xp"],
                    "level": user["level"],
                    "rank": user["rank"],
                    "inventory": user.get("inventory"),
                    "quests": user.get("quests"),
                    "daily_quests": user.get("daily_quests"),
                    "weekly_quests": user.get("weekly_quests"),
                    "game_stats": user.get("game_stats"),
                },
            )

        await asyncio.sleep(0.8)
        gear_line = "\n🔋 *Сканер сокровищ израсходовал 1 заряд и усилил поиск.*" if has_scanner else "\n💡 *Купи 🔋 Сканер в `/blackmarket`, чтобы находить больше гемов и кладов.*"
        embed = make_embed(
            title="⛏️ Экспедиция: Раскопки",
            description=f"{body}\n✨ Опыт: **+{xp_res['gained']} XP**{gear_line}",
            color=color,
            author=interaction.user,
            footer=f"Баланс: {format_money(user['balance'])} • Гемы: 💎 {int(user['gems']):,}",
        )
        await safe_edit_original_response(interaction, embed=embed)

    @app_commands.command(name="dive", description="Погрузиться под воду за затонувшими сокровищами")
    async def dive(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        now = datetime.now(timezone.utc)
        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            ready, next_dt, rem = check_command_cooldown(user, "dive", "last_dive", now=now)
            if not ready:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(
                        title="🤿 Восстановление после заплыва",
                        description=f"Следующее погружение доступно {format_deadline_ts(next_dt)} (`{format_duration_short(rem)}`).",
                        color="warning",
                    ),
                )
                return

            has_tank = consume_general_item(user, item_type="equipment", code="oxygen_tank", quantity=1) is not None
            user["last_dive"] = now.isoformat()
            roll = random.random()

            if has_tank and roll < 0.22:
                case_item = add_general_item(
                    user,
                    item_type="case",
                    code="rare",
                    name="Редкий глубоководный кейс",
                    description="Поднят с глубины с помощью акваланга.",
                    quantity=1,
                    payload={"case_type": "rare"},
                )
                xp_res = add_xp_unlocked(user, 65, now=now)
                body = f"🧰 В затонувшем трюме найден **Редкий кейс** (`#{case_item['id']}`)!"
                color = "gold"
            elif roll < (0.72 if has_tank else 0.50):
                base_cash = random.randint(5_000, 18_000) if has_tank else random.randint(2_000, 6_500)
                payout = apply_cash_modifiers(user, base_cash, apply_vip=True, now=now)["final"]
                user["balance"] = int(user.get("balance", 0) or 0) + payout
                user["total_earned"] = int(user.get("total_earned", 0) or 0) + payout
                check_quest_progress_unlocked(user, "earn", payout, now=now)
                xp_res = add_xp_unlocked(user, 45, now=now)
                body = f"🪙 На рифе найден **сундук контрабандистов**: **+{format_money(payout)}**!"
                color = "success"
            else:
                gems = random.randint(4, 10)
                user["gems"] = int(user.get("gems", 0) or 0) + gems
                xp_res = add_xp_unlocked(user, 20, now=now)
                body = f"🐚 Ты собрал редкие жемчужины на дне: **+{gems} 💎**."
                color = "info"

            await db.update_user(
                interaction.user.id,
                interaction.guild_id,
                {
                    "balance": user["balance"],
                    "gems": user["gems"],
                    "total_earned": user["total_earned"],
                    "last_dive": user["last_dive"],
                    "xp": user["xp"],
                    "level": user["level"],
                    "rank": user["rank"],
                    "inventory": user.get("inventory"),
                    "quests": user.get("quests"),
                    "daily_quests": user.get("daily_quests"),
                    "weekly_quests": user.get("weekly_quests"),
                    "game_stats": user.get("game_stats"),
                },
            )

        await asyncio.sleep(0.8)
        gear_line = "\n💨 *Баллон с кислородом позволил уйти на глубину (-1 заряд).*" if has_tank else "\n💡 *Купи 💨 Баллон с кислородом в `/blackmarket` для глубоководных сундуков.*"
        embed = make_embed(
            title="🤿 Глубоководное погружение",
            description=f"{body}\n✨ Опыт: **+{xp_res['gained']} XP**{gear_line}",
            color=color,
            author=interaction.user,
            footer=f"Баланс: {format_money(user['balance'])} • Гемы: 💎 {int(user['gems']):,}",
        )
        await safe_edit_original_response(interaction, embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(ExpeditionsCog(bot))
