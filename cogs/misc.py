from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from config import ADMIN_IDS, RANKS, get_next_rank, get_rank
from core.locks import get_user_lock
from database import db
from ui.theme import format_money, make_embed, progress_bar
from utils import check_channel, safe_defer, safe_edit_original_response, send_wrong_channel_message

LOTTERY_TICKET_PRICE = 100


class MiscCog(commands.Cog, name="Misc"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="lottery", description="Текущий джекпот лотереи и твои билеты")
    async def lottery(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        jackpot = await db.get_lottery_jackpot()
        my_tickets = await db.get_lottery_ticket_count(interaction.user.id)
        total_tickets = await db.get_lottery_ticket_count(None)
        chance = round((my_tickets / total_tickets) * 100, 1) if total_tickets > 0 else 0.0

        embed = make_embed(
            title="🎟️ Серверная лотерея",
            description=(
                f"🏆 **Текущий джекпот:** **{format_money(jackpot)}**\n"
                f"🎫 **Цена билета:** **{format_money(LOTTERY_TICKET_PRICE)}**\n\n"
                f"Твои билеты: **{my_tickets}** из **{total_tickets}** (шанс: `{chance}%`)\n"
                "Купить билеты: `/buy_ticket`"
            ),
            color="gold",
            author=interaction.user,
        )
        await safe_edit_original_response(interaction, embed=embed)

    @app_commands.command(name="buy_ticket", description="Купить билет лотереи ($100)")
    @app_commands.describe(count="Сколько билетов купить (1–50)")
    async def buy_ticket(self, interaction: discord.Interaction, count: int = 1):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if count < 1 or count > 50:
            await interaction.response.send_message("Можно купить от 1 до 50 билетов за раз.", ephemeral=True)
            return
        if not await safe_defer(interaction):
            return

        total_cost = count * LOTTERY_TICKET_PRICE
        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            wallet = int(user.get("balance", 0) or 0)
            if wallet < total_cost:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(title="❌ Недостаточно средств", description=f"Нужно {format_money(total_cost)}.", color="danger"),
                )
                return
            user["balance"] = wallet - total_cost
            await db.update_user(interaction.user.id, interaction.guild_id, {"balance": user["balance"]})

            bought = 0
            for _ in range(count):
                ok = await db.buy_lottery_ticket(interaction.user.id, interaction.guild_id or 0, LOTTERY_TICKET_PRICE)
                if ok:
                    bought += 1

            if bought < count:
                refund = (count - bought) * LOTTERY_TICKET_PRICE
                user["balance"] = int(user["balance"]) + refund
                await db.update_user(interaction.user.id, interaction.guild_id, {"balance": user["balance"]})

        if bought == 0:
            await safe_edit_original_response(
                interaction,
                embed=make_embed(title="❌ Ошибка покупки", description="База лотереи недоступна — средства полностью возвращены.", color="danger"),
            )
            return

        jackpot = await db.get_lottery_jackpot()
        await safe_edit_original_response(
            interaction,
            embed=make_embed(
                title="🎫 Билеты куплены!",
                description=f"Куплено билетов: **{bought}** за **{format_money(bought * LOTTERY_TICKET_PRICE)}**.\nДжекпот вырос до **{format_money(jackpot)}**!",
                color="success",
                author=interaction.user,
            ),
        )

    @app_commands.command(name="draw_lottery", description="[ADMIN] Провести розыгрыш лотереи")
    async def draw_lottery(self, interaction: discord.Interaction):
        is_admin = interaction.user.id in ADMIN_IDS or (
            interaction.guild is not None and interaction.user.guild_permissions.administrator
        )
        if not is_admin:
            await interaction.response.send_message("Только администраторы могут запускать розыгрыш лотереи.", ephemeral=True)
            return
        if not await safe_defer(interaction):
            return

        res = await db.draw_lottery()
        if not res:
            await safe_edit_original_response(
                interaction,
                embed=make_embed(title="🎟️ Нет участников", description="В текущем тираже ещё не куплено ни одного билета.", color="warning"),
            )
            return

        winner_id, jackpot = res
        async with get_user_lock(winner_id):
            winner = await db.get_user(winner_id, interaction.guild_id)
            winner["balance"] = int(winner.get("balance", 0) or 0) + jackpot
            winner["total_earned"] = int(winner.get("total_earned", 0) or 0) + jackpot
            await db.update_user(
                winner_id,
                interaction.guild_id,
                {"balance": winner["balance"], "total_earned": winner["total_earned"]},
            )

        await safe_edit_original_response(
            interaction,
            embed=make_embed(
                title="🎉 Розыгрыш лотереи завершён!",
                description=f"Победитель: <@{winner_id}>\nВыигрыш: **{format_money(jackpot)}**!",
                color="gold",
            ),
        )

    @app_commands.command(name="rank", description="Твой текущий ранг опыта и путь до следующего")
    async def rank(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        user = await db.get_user(interaction.user.id, interaction.guild_id)
        xp = int(user.get("xp", 0) or 0)
        level = int(user.get("level", 1) or 1)
        rank_key, rank_meta = get_rank(xp)
        next_rank = get_next_rank(xp)

        if next_rank:
            nr_key, nr_meta = next_rank
            span = max(1, int(nr_meta["min"]) - int(rank_meta["min"]))
            prog = xp - int(rank_meta["min"])
            next_block = (
                f"До **{nr_meta['emoji']} {nr_meta.get('name_ru', nr_key)}**:\n"
                f"{progress_bar(prog, span, length=12)} `{xp:,} / {nr_meta['min']:,} XP`"
            )
        else:
            next_block = f"{progress_bar(10, 10, length=12)} **Максимальный ранг достигнут!**"

        ladder = "\n".join(
            f"{m['emoji']} **{m.get('name_ru', k)}** (`{m['min']:,}+ XP`) — множитель ×{m['bonus']}"
            for k, m in RANKS.items()
        )
        embed = make_embed(
            title=f"{rank_meta['emoji']} Ранг: {rank_meta.get('name_ru', rank_key)}",
            description=(
                f"Уровень: **{level}** • Опыт: **{xp:,} XP**\n"
                f"{next_block}\n\n"
                f"**Лестница рангов:**\n{ladder}"
            ),
            color=rank_meta["color"],
            author=interaction.user,
        )
        await safe_edit_original_response(interaction, embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(MiscCog(bot))
