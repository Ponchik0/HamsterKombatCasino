from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from core.locks import get_user_lock
from database import Database, db
from ui.theme import format_money, format_vip_badge, make_embed, progress_bar
from utils import (
    check_channel,
    ensure_quest_rotation,
    safe_defer,
    safe_edit_original_response,
    send_wrong_channel_message,
)


class StatsCog(commands.Cog, name="Stats"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="top", description="Таблица лидеров по общему капиталу")
    async def top(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        board = await db.get_top_net_worth(interaction.guild_id, limit=15, requester_id=interaction.user.id)
        entries = board["entries"]
        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        lines: list[str] = []
        for row in entries:
            pos = int(row["position"])
            badge = medals.get(pos, f"`#{pos:02d}`")
            vip_tag = f" • {format_vip_badge(row['vip_level'])}" if int(row.get("vip_level", 0) or 0) > 0 else ""
            lines.append(f"{badge} <@{row['user_id']}> — **{format_money(row['net_worth'])}** (Ур. {row['level']}{vip_tag})")

        req = board.get("requester_entry")
        footer = f"Твоё место: #{req['position']} из {board['total_players']} ({format_money(req['net_worth'])})" if req else f"Всего игроков: {board['total_players']}"
        embed = make_embed(
            title="🏆 Глобальный топ богачей",
            description="\n".join(lines) if lines else "Таблица пока пуста — сыграй или заработай первым!",
            color="gold",
            footer=footer,
        )
        await safe_edit_original_response(interaction, embed=embed)

    @app_commands.command(name="stats", description="Подробная игровая статистика")
    async def stats(self, interaction: discord.Interaction, member: discord.Member | None = None):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        target = member or interaction.user
        user = await db.get_user(target.id, interaction.guild_id)
        played = int(user.get("games_played", 0) or 0)
        won = int(user.get("games_won", 0) or 0)
        winrate = round((won / played) * 100, 1) if played > 0 else 0.0
        earned = int(user.get("total_earned", 0) or 0)
        lost = int(user.get("total_lost", 0) or 0)
        net_worth = Database._build_live_user_net_worth(user)

        gstats = user.get("stats") or {}
        per_game_lines: list[str] = []
        game_names = {
            "blackjack": "🃏 Блэкджек",
            "blackjack_pvp": "⚔️ PvP Блэкджек",
            "roulette": "🎡 Рулетка",
            "slots": "🎰 Слоты",
            "dice": "🎲 Кости",
            "duel": "🤺 Дуэли",
        }
        for key, label in game_names.items():
            g = gstats.get(key)
            if isinstance(g, dict) and int(g.get("played", 0) or 0) > 0:
                per_game_lines.append(f"• {label}: **{g['played']}** игр (побед: **{g.get('won', 0)}**)")

        embed = make_embed(
            title=f"📊 Статистика — {target.display_name}",
            description="\n".join(per_game_lines) if per_game_lines else "Игр пока не сыграно.",
            color="primary",
            author=target,
            footer=f"Чистый капитал: {format_money(net_worth)}",
        )
        embed.add_field(
            name="🎮 Казино и дуэли",
            value=f"Сыграно: **{played}** • Побед: **{won}** (`{winrate}%`)\nСерия: **{user.get('win_streak', 0)}** (макс. **{user.get('max_win_streak', 0)}**)",
            inline=True,
        )
        embed.add_field(
            name="💵 Денежный поток",
            value=f"Заработано: **{format_money(earned)}**\nПроиграно: **{format_money(lost)}**\nСтрик `/daily`: **{user.get('daily_streak', 0)} дн.**",
            inline=True,
        )
        await safe_edit_original_response(interaction, embed=embed)

    @app_commands.command(name="quests", description="Посмотреть ежедневные и недельные квесты")
    async def quests(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            if ensure_quest_rotation(user):
                await db.update_user(
                    interaction.user.id,
                    interaction.guild_id,
                    {
                        "quests": user.get("quests"),
                        "daily_quests": user.get("daily_quests"),
                        "weekly_quests": user.get("weekly_quests"),
                    },
                )

        def _fmt_list(qlist: list[dict]) -> str:
            out: list[str] = []
            for q in qlist:
                prog = int(q.get("progress", 0) or 0)
                target = max(1, int(q.get("target", 1) or 1))
                bar = "✅ Выполнено" if q.get("completed") else f"{progress_bar(prog, target, length=8)} `{prog}/{target}`"
                out.append(
                    f"**{q['name']}** — {q['desc']}\n"
                    f"  {bar} • Награда: **{format_money(q['reward_money'])}** + 💎**{q['reward_gems']}**"
                )
            return "\n".join(out) or "Нет заданий"

        embed = make_embed(
            title="📋 Ежедневные и недельные квесты",
            description="Квесты засчитываются автоматически при игре и сдаче активностей.",
            color="info",
            author=interaction.user,
            footer="Ежедневные сбрасываются в 00:00 по Киеву",
        )
        embed.add_field(name="☀️ Ежедневные квесты", value=_fmt_list(user.get("daily_quests") or []), inline=False)
        embed.add_field(name="🗓️ Недельные квесты", value=_fmt_list(user.get("weekly_quests") or []), inline=False)
        await safe_edit_original_response(interaction, embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(StatsCog(bot))
