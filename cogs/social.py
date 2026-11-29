from __future__ import annotations

from datetime import datetime, timezone
import random

import discord
from discord import app_commands
from discord.ext import commands

from config import COLORS
from core.cooldowns import check_command_cooldown, format_duration_short
from core.locks import acquire_two_user_locks
from database import db
from inventory_system import consume_general_item
from ui.components import BaseView
from ui.theme import format_deadline_ts, format_money, make_embed
from utils import (
    add_xp_unlocked,
    check_channel,
    check_quest_progress_unlocked,
    has_active_shield,
    safe_defer,
    safe_edit_original_response,
    send_wrong_channel_message,
    update_game_stats_unlocked,
)


class DuelView(BaseView):
    def __init__(self, challenger: discord.abc.User, opponent: discord.abc.User, guild_id: int, bet: int):
        super().__init__(owner_id=None, timeout=90.0)
        self.challenger = challenger
        self.opponent = opponent
        self.guild_id = int(guild_id)
        self.bet = int(bet)
        self._resolved = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id not in (self.challenger.id, self.opponent.id):
            await interaction.response.send_message("Эта дуэль создана для других игроков.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="⚔️ Принять дуэль", style=discord.ButtonStyle.success, row=0)
    async def accept_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            if interaction.user.id != self.opponent.id:
                await interaction.response.send_message("Принять дуэль может только вызванный игрок!", ephemeral=True)
                return
            if self._resolved:
                return
            self._resolved = True
            now = datetime.now(timezone.utc)

            async with acquire_two_user_locks(self.challenger.id, self.opponent.id):
                u1 = await db.get_user(self.challenger.id, self.guild_id)
                u2 = await db.get_user(self.opponent.id, self.guild_id)
                b1 = int(u1.get("balance", 0) or 0)
                b2 = int(u2.get("balance", 0) or 0)
                if b1 < self.bet or b2 < self.bet:
                    await self.update_message(
                        interaction,
                        embed=make_embed(title="❌ Дуэль отменена", description="У одного из игроков уже недостаточно средств на руках.", color="danger"),
                        view=None,
                    )
                    return

                roll1 = random.randint(1, 100)
                roll2 = random.randint(1, 100)
                while roll1 == roll2:
                    roll2 = random.randint(1, 100)

                winner, loser = (self.challenger, self.opponent) if roll1 > roll2 else (self.opponent, self.challenger)
                w_row, l_row = (u1, u2) if winner.id == self.challenger.id else (u2, u1)
                w_row["balance"] = int(w_row.get("balance", 0) or 0) + self.bet
                l_row["balance"] = int(l_row.get("balance", 0) or 0) - self.bet
                update_game_stats_unlocked(w_row, "duel", won=True, bet=self.bet, money_earned=self.bet)
                update_game_stats_unlocked(l_row, "duel", won=False, bet=self.bet, money_earned=0)
                add_xp_unlocked(w_row, 40, now=now)
                add_xp_unlocked(l_row, 15, now=now)

                for uid, row in ((self.challenger.id, u1), (self.opponent.id, u2)):
                    await db.update_user(
                        uid,
                        self.guild_id,
                        {
                            "balance": row["balance"],
                            "games_played": row["games_played"],
                            "games_won": row["games_won"],
                            "win_streak": row["win_streak"],
                            "max_win_streak": row["max_win_streak"],
                            "total_earned": row["total_earned"],
                            "total_lost": row["total_lost"],
                            "xp": row["xp"],
                            "level": row["level"],
                            "rank": row["rank"],
                            "stats": row["stats"],
                            "quests": row.get("quests"),
                            "daily_quests": row.get("daily_quests"),
                            "weekly_quests": row.get("weekly_quests"),
                            "game_stats": row.get("game_stats"),
                        },
                    )

            embed = make_embed(
                title="⚔️ Дуэль завершена!",
                description=(
                    f"{self.challenger.mention} выбросил **{roll1}**\n"
                    f"{self.opponent.mention} выбросил **{roll2}**\n\n"
                    f"🏆 Победитель: {winner.mention} — забирает **{format_money(self.bet)}**!"
                ),
                color=COLORS["gold"],
                footer=f"Ставка: {format_money(self.bet)}",
            )
            await self.update_message(interaction, embed=embed, view=None)

    @discord.ui.button(label="🏳️ Отклонить", style=discord.ButtonStyle.danger, row=0)
    async def decline_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            if self._resolved:
                return
            self._resolved = True
            await self.update_message(
                interaction,
                embed=make_embed(title="🏳️ Дуэль отклонена", description=f"{interaction.user.mention} отказался от дуэли.", color="warning"),
                view=None,
            )


class SocialCog(commands.Cog, name="Social"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="steal", description="Попытаться украсть наличные у другого игрока")
    async def steal(self, interaction: discord.Interaction, victim: discord.Member):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if victim.id == interaction.user.id:
            await interaction.response.send_message("Нельзя обокрасть самого себя!", ephemeral=True)
            return
        if victim.bot:
            await interaction.response.send_message("У ботов нет кошельков!", ephemeral=True)
            return
        if not await safe_defer(interaction):
            return

        now = datetime.now(timezone.utc)
        async with acquire_two_user_locks(interaction.user.id, victim.id):
            thief = await db.get_user(interaction.user.id, interaction.guild_id)
            target = await db.get_user(victim.id, interaction.guild_id)

            ready, next_dt, rem = check_command_cooldown(thief, "steal", "last_steal", now=now)
            if not ready:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(
                        title="⏳ Кража на перезарядке",
                        description=f"Следующая попытка {format_deadline_ts(next_dt)} (`{format_duration_short(rem)}`).",
                        color="warning",
                    ),
                )
                return

            victim_cash = int(target.get("balance", 0) or 0)
            if victim_cash < 500:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(
                        title="🤷 Нечего красть",
                        description=f"У {victim.mention} меньше `$500` наличных. Деньги в банке защищены!",
                        color="info",
                    ),
                )
                return

            thief["last_steal"] = now.isoformat()
            if has_active_shield(target, now=now):
                consume_general_item(target, code="shield", quantity=1)
                systems = target.get("game_stats", {}).get("_systems", {})
                if isinstance(systems, dict):
                    systems.pop("shield_until", None)
                await db.update_user(interaction.user.id, interaction.guild_id, {"last_steal": thief["last_steal"]})
                await db.update_user(victim.id, interaction.guild_id, {"inventory": target.get("inventory"), "game_stats": target.get("game_stats")})
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(
                        title="🛡️ Кража заблокирована щитом!",
                        description=f"У {victim.mention} сработал **Щит от краж**! Щит поглотил атаку и разрушился.",
                        color="warning",
                    ),
                )
                return

            if random.random() < 0.42:
                stolen = max(100, min(int(victim_cash * random.uniform(0.10, 0.25)), 50_000))
                target["balance"] = victim_cash - stolen
                thief["balance"] = int(thief.get("balance", 0) or 0) + stolen
                thief["total_earned"] = int(thief.get("total_earned", 0) or 0) + stolen
                check_quest_progress_unlocked(thief, "earn", stolen, now=now)
                add_xp_unlocked(thief, 35, now=now)
                embed = make_embed(
                    title="🥷 Кража удалась!",
                    description=f"Ты незаметно вытащил **{format_money(stolen)}** из кошелька {victim.mention}!",
                    color="success",
                    author=interaction.user,
                )
            else:
                thief_cash = int(thief.get("balance", 0) or 0)
                fine = min(thief_cash, max(150, int(victim_cash * 0.12))) if thief_cash > 0 else 0
                thief["balance"] = thief_cash - fine
                thief["total_lost"] = int(thief.get("total_lost", 0) or 0) + fine
                target["balance"] = victim_cash + fine
                embed = make_embed(
                    title="🚨 Попался с поличным!",
                    description=f"{victim.mention} поймал тебя и получил компенсацию **{format_money(fine)}**!",
                    color="danger",
                    author=interaction.user,
                )

            await db.update_user(
                interaction.user.id,
                interaction.guild_id,
                {
                    "balance": thief["balance"],
                    "total_earned": thief["total_earned"],
                    "total_lost": thief["total_lost"],
                    "last_steal": thief["last_steal"],
                    "xp": thief["xp"],
                    "level": thief["level"],
                    "rank": thief["rank"],
                    "quests": thief.get("quests"),
                    "daily_quests": thief.get("daily_quests"),
                    "weekly_quests": thief.get("weekly_quests"),
                    "game_stats": thief.get("game_stats"),
                },
            )
            await db.update_user(victim.id, interaction.guild_id, {"balance": target["balance"]})

        await safe_edit_original_response(interaction, embed=embed)

    @app_commands.command(name="duel", description="Вызвать игрока на денежную дуэль")
    async def duel(self, interaction: discord.Interaction, opponent: discord.Member, bet: int):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if opponent.id == interaction.user.id or opponent.bot:
            await interaction.response.send_message("Выбери живого соперника на сервере.", ephemeral=True)
            return
        if bet <= 0:
            await interaction.response.send_message("Ставка должна быть больше нуля!", ephemeral=True)
            return
        if not await safe_defer(interaction):
            return

        u1 = await db.get_user(interaction.user.id, interaction.guild_id)
        u2 = await db.get_user(opponent.id, interaction.guild_id)
        if int(u1.get("balance", 0) or 0) < bet or int(u2.get("balance", 0) or 0) < bet:
            await safe_edit_original_response(
                interaction,
                embed=make_embed(
                    title="❌ Недостаточно наличных",
                    description=f"У обоих участников должно быть минимум **{format_money(bet)}** на руках.",
                    color="danger",
                ),
            )
            return

        view = DuelView(interaction.user, opponent, interaction.guild_id or 0, bet)
        embed = make_embed(
            title="⚔️ Вызов на дуэль",
            description=f"{interaction.user.mention} вызывает {opponent.mention}!\nСтавка: **{format_money(bet)}** (банк **{format_money(bet * 2)}**).",
            color="warning",
            footer="Вызов действует 90 секунд",
        )
        await safe_edit_original_response(interaction, embed=embed, view=view)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(SocialCog(bot))
