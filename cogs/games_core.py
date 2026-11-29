from __future__ import annotations

from datetime import datetime, timezone
import random

import discord
from discord import app_commands
from discord.ext import commands

from cogs.views import BlackjackGame, BlackjackPvpInviteView, BlackjackView
from core.locks import get_user_lock
from database import db
from game_logic import evaluate_roulette_bet, resolve_roulette_color
from ui.theme import format_money, make_embed
from utils import (
    add_xp_unlocked,
    check_channel,
    safe_defer,
    safe_edit_original_response,
    send_wrong_channel_message,
    update_game_stats_unlocked,
)

SLOTS_SYMBOLS = [
    ("🍒", 2.0, 35),
    ("🍋", 3.0, 28),
    ("🍇", 4.5, 20),
    ("🔔", 8.0, 11),
    ("💎", 18.0, 5),
    ("7️⃣", 40.0, 1),
]


class GamesCoreCog(commands.Cog, name="GamesCore"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _run_blackjack(self, interaction: discord.Interaction, bet: int, opponent: discord.Member | None) -> None:
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if bet <= 0:
            await interaction.response.send_message("Ставка должна быть больше нуля!", ephemeral=True)
            return

        if opponent is not None:
            if opponent.id == interaction.user.id or opponent.bot:
                await interaction.response.send_message("Выбери реального соперника (не себя и не бота).", ephemeral=True)
                return
            if not await safe_defer(interaction):
                return
            u1 = await db.get_user(interaction.user.id, interaction.guild_id)
            u2 = await db.get_user(opponent.id, interaction.guild_id)
            if int(u1.get("balance", 0) or 0) < bet or int(u2.get("balance", 0) or 0) < bet:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(
                        title="❌ Ставка недоступна",
                        description=f"У обоих игроков должно быть минимум **{format_money(bet)}** на руках.",
                        color="danger",
                    ),
                )
                return

            view = BlackjackPvpInviteView(interaction.user, opponent, interaction.guild_id or 0, bet)
            embed = make_embed(
                title="⚔️ Приглашение в PvP Блэкджек",
                description=f"{interaction.user.mention} вызывает {opponent.mention} на партию!\nСтавка: **{format_money(bet)}** (банк **{format_money(bet * 2)}**).",
                color="purple",
                footer="У соперника есть 90 секунд, чтобы принять вызов",
            )
            await safe_edit_original_response(interaction, embed=embed, view=view)
            try:
                view.message = await interaction.original_response()
            except Exception:
                pass
            return

        if not await safe_defer(interaction):
            return

        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            wallet = int(user.get("balance", 0) or 0)
            if bet > wallet:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(
                        title="❌ Недостаточно средств",
                        description=f"У тебя на руках **{format_money(wallet)}**.",
                        color="danger",
                    ),
                )
                return
            user["balance"] = wallet - bet
            await db.update_user(interaction.user.id, interaction.guild_id, {"balance": user["balance"]})

        game = BlackjackGame(interaction.user.id, interaction.guild_id or 0, bet)
        view = BlackjackView(game, interaction.user)
        if game.player_score == 21:
            await view.finish_game(interaction, natural_bj=True)
            return

        embed, files = view.build_payload(hide_dealer=True)
        await safe_edit_original_response(interaction, embed=embed, view=view, attachments=files)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass

    @app_commands.command(name="blackjack", description="Сыграть в блэкджек против дилера или игрока")
    @app_commands.describe(bet="Размер ставки", opponent="Необязательно: соперник для PvP")
    async def blackjack(self, interaction: discord.Interaction, bet: int, opponent: discord.Member | None = None):
        await self._run_blackjack(interaction, bet, opponent)

    @app_commands.command(name="bj", description="Быстрая команда для игры в блэкджек")
    @app_commands.describe(bet="Размер ставки", opponent="Необязательно: соперник для PvP")
    async def bj(self, interaction: discord.Interaction, bet: int, opponent: discord.Member | None = None):
        await self._run_blackjack(interaction, bet, opponent)

    @app_commands.command(name="roulette", description="Сыграть в европейскую рулетку")
    @app_commands.describe(bet="Размер ставки", choice="Ставка: red, black, green, even, odd, 1-18, 19-36 или число 0-36")
    async def roulette(self, interaction: discord.Interaction, bet: int, choice: str):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if bet <= 0:
            await interaction.response.send_message("Ставка должна быть больше нуля!", ephemeral=True)
            return

        roll = random.randint(0, 36)
        try:
            won, payout, label = evaluate_roulette_bet(choice, roll, bet)
        except ValueError:
            await interaction.response.send_message(
                "Доступные ставки: `red`, `black`, `green`, `even`, `odd`, `1-18`, `19-36` или число `0–36`.",
                ephemeral=True,
            )
            return

        if not await safe_defer(interaction):
            return

        now = datetime.now(timezone.utc)
        roll_color = resolve_roulette_color(roll)
        color_dot = {"red": "🔴", "black": "⚫", "green": "🟢"}[roll_color]

        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            wallet = int(user.get("balance", 0) or 0)
            if bet > wallet:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(
                        title="❌ Недостаточно средств",
                        description=f"На руках: **{format_money(wallet)}**.",
                        color="danger",
                    ),
                )
                return

            net_gain = max(0, payout - bet) if won else 0
            user["balance"] = wallet - bet + payout
            update_game_stats_unlocked(user, "roulette", won=won, bet=bet, money_earned=net_gain)
            xp_res = add_xp_unlocked(user, 25 if won else 10, now=now)

            await db.update_user(
                interaction.user.id,
                interaction.guild_id,
                {
                    "balance": user["balance"],
                    "games_played": user["games_played"],
                    "games_won": user["games_won"],
                    "win_streak": user["win_streak"],
                    "max_win_streak": user["max_win_streak"],
                    "total_earned": user["total_earned"],
                    "total_lost": user["total_lost"],
                    "xp": user["xp"],
                    "level": user["level"],
                    "rank": user["rank"],
                    "stats": user["stats"],
                    "quests": user.get("quests", {}),
                    "daily_quests": user.get("daily_quests", []),
                    "weekly_quests": user.get("weekly_quests", []),
                    "game_stats": user.get("game_stats", {}),
                },
            )

        embed = make_embed(
            title="🎡 Рулетка",
            description=(
                f"Выпало: {color_dot} **{roll}**\n"
                f"Твоя ставка: **{label}** на **{format_money(bet)}**\n\n"
                + (f"🏆 **Победа!** Выигрыш: **{format_money(payout)}** (+**{xp_res['gained']} XP**)" if won else f"💸 Ставка не сыграла. (+**{xp_res['gained']} XP**)")
            ),
            color="success" if won else "danger",
            author=interaction.user,
            footer=f"Баланс: {format_money(user['balance'])}",
        )
        await safe_edit_original_response(interaction, embed=embed)

    @app_commands.command(name="slots", description="Крутануть игровой автомат")
    async def slots(self, interaction: discord.Interaction, bet: int):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if bet <= 0:
            await interaction.response.send_message("Ставка должна быть больше нуля!", ephemeral=True)
            return
        if not await safe_defer(interaction):
            return

        now = datetime.now(timezone.utc)
        symbols = [s[0] for s in SLOTS_SYMBOLS]
        weights = [s[2] for s in SLOTS_SYMBOLS]
        mult_map = {s[0]: s[1] for s in SLOTS_SYMBOLS}

        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            wallet = int(user.get("balance", 0) or 0)
            if bet > wallet:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(title="❌ Недостаточно средств", description=f"На руках: **{format_money(wallet)}**.", color="danger"),
                )
                return

            reels = random.choices(symbols, weights=weights, k=3)
            payout = 0
            label = "Без совпадений"
            if reels[0] == reels[1] == reels[2]:
                mult = mult_map[reels[0]]
                payout = int(round(bet * mult))
                label = f"ДЖЕКПОТ ×{mult:g}!"
            elif reels[0] == reels[1] or reels[1] == reels[2] or reels[0] == reels[2]:
                payout = int(round(bet * 1.4))
                label = "Малая линия ×1.4"

            won = payout > bet
            net_gain = max(0, payout - bet)
            user["balance"] = wallet - bet + payout
            update_game_stats_unlocked(user, "slots", won=won, bet=bet, money_earned=net_gain)
            xp_res = add_xp_unlocked(user, 22 if won else 8, now=now)

            await db.update_user(
                interaction.user.id,
                interaction.guild_id,
                {
                    "balance": user["balance"],
                    "games_played": user["games_played"],
                    "games_won": user["games_won"],
                    "win_streak": user["win_streak"],
                    "max_win_streak": user["max_win_streak"],
                    "total_earned": user["total_earned"],
                    "total_lost": user["total_lost"],
                    "xp": user["xp"],
                    "level": user["level"],
                    "rank": user["rank"],
                    "stats": user["stats"],
                    "quests": user.get("quests", {}),
                    "daily_quests": user.get("daily_quests", []),
                    "weekly_quests": user.get("weekly_quests", []),
                    "game_stats": user.get("game_stats", {}),
                },
            )

        slot_display = f"┃ {reels[0]} ┃ {reels[1]} ┃ {reels[2]} ┃"
        embed = make_embed(
            title="🎰 Слоты",
            description=(
                f"```text\n{slot_display}\n```\n"
                f"**{label}**\n"
                + (f"💰 Выплата: **{format_money(payout)}**" if payout > 0 else f"💸 Потеряно: **{format_money(bet)}**")
                + f"\n✨ Опыт: **+{xp_res['gained']} XP**"
            ),
            color="gold" if reels[0] == reels[1] == reels[2] else ("success" if payout > 0 else "danger"),
            author=interaction.user,
            footer=f"Баланс: {format_money(user['balance'])}",
        )
        await safe_edit_original_response(interaction, embed=embed)

    @app_commands.command(name="dice", description="Бросить кости против казино")
    @app_commands.describe(bet="Размер ставки", prediction="Необязательно: higher (>7), lower (<7) или exact (7)")
    async def dice(self, interaction: discord.Interaction, bet: int, prediction: str = "higher"):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if bet <= 0:
            await interaction.response.send_message("Ставка должна быть больше нуля!", ephemeral=True)
            return
        pred = prediction.strip().lower()
        if pred not in {"higher", "lower", "exact", "больше", "меньше", "ровно"}:
            await interaction.response.send_message("Укажи прогноз: `higher` (>7), `lower` (<7) или `exact` (ровно 7).", ephemeral=True)
            return
        if not await safe_defer(interaction):
            return

        pred_norm = {"больше": "higher", "меньше": "lower", "ровно": "exact"}.get(pred, pred)
        d1, d2 = random.randint(1, 6), random.randint(1, 6)
        total = d1 + d2
        now = datetime.now(timezone.utc)

        if pred_norm == "higher":
            won = total > 7
            payout = bet * 2 if won else 0
            pred_label = "Больше 7 (×2)"
        elif pred_norm == "lower":
            won = total < 7
            payout = bet * 2 if won else 0
            pred_label = "Меньше 7 (×2)"
        else:
            won = total == 7
            payout = bet * 5 if won else 0
            pred_label = "Ровно 7 (×5)"

        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            wallet = int(user.get("balance", 0) or 0)
            if bet > wallet:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(title="❌ Недостаточно средств", description=f"На руках: **{format_money(wallet)}**.", color="danger"),
                )
                return

            user["balance"] = wallet - bet + payout
            update_game_stats_unlocked(user, "dice", won=won, bet=bet, money_earned=max(0, payout - bet))
            xp_res = add_xp_unlocked(user, 20 if won else 8, now=now)
            await db.update_user(
                interaction.user.id,
                interaction.guild_id,
                {
                    "balance": user["balance"],
                    "games_played": user["games_played"],
                    "games_won": user["games_won"],
                    "win_streak": user["win_streak"],
                    "max_win_streak": user["max_win_streak"],
                    "total_earned": user["total_earned"],
                    "total_lost": user["total_lost"],
                    "xp": user["xp"],
                    "level": user["level"],
                    "rank": user["rank"],
                    "stats": user["stats"],
                    "quests": user.get("quests", {}),
                    "daily_quests": user.get("daily_quests", []),
                    "weekly_quests": user.get("weekly_quests", []),
                    "game_stats": user.get("game_stats", {}),
                },
            )

        embed = make_embed(
            title="🎲 Кости",
            description=(
                f"Бросок: `[{d1}]` + `[{d2}]` = **{total}**\n"
                f"Прогноз: **{pred_label}**\n\n"
                + (f"🏆 **Угадал!** Выплата: **{format_money(payout)}**" if won else f"💸 Мимо! Потеряно **{format_money(bet)}**")
                + f"\n✨ Опыт: **+{xp_res['gained']} XP**"
            ),
            color="success" if won else "danger",
            author=interaction.user,
            footer=f"Баланс: {format_money(user['balance'])}",
        )
        await safe_edit_original_response(interaction, embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(GamesCoreCog(bot))
