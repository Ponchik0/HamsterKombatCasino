from __future__ import annotations
import asyncio
import random
from datetime import datetime, timezone, timedelta
import discord
from discord import app_commands
from discord.ext import commands
from config import COLORS
from database import db, get_user_lock
from utils import check_channel, safe_defer, safe_edit_original_response, send_wrong_channel_message

class DiggingCog(commands.Cog, name="Digging"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="dig", description="Искать сокровища в земле")
    async def dig(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            if not user:
                await safe_edit_original_response(interaction, content="Не удалось загрузить профиль.")
                return

            embed = discord.Embed(
                title="⛏️ Раскопки",
                description="Ты настраиваешь сканер и начинаешь поиск...",
                color=COLORS["warning"]
            )
            await safe_edit_original_response(interaction, embed=embed)
            await asyncio.sleep(2)
            
            loot_chance = random.random()
            if loot_chance < 0.2:
                reward = random.randint(100, 500)
                msg = f"Ты откопал **Древние Гемы**! Получено: **{reward} гем.**"
                user["gems"] = int(user.get("gems", 0) or 0) + reward
            elif loot_chance < 0.5:
                reward = random.randint(30000, 80000)
                msg = f"Ты нашел **Старинную шкатулку** с **${reward:,}**!"
                user["balance"] = int(user.get("balance", 0) or 0) + reward
            else:
                msg = "Только камни и ржавые гвозди. Повезет в следующий раз!"

            user["last_dig"] = datetime.now(timezone.utc).isoformat()
            await db.update_user(interaction.user.id, interaction.guild_id, {"balance": user.get("balance"), "gems": user.get("gems"), "last_dig": user["last_dig"]})

            embed.description = msg
            await safe_edit_original_response(interaction, embed=embed)

async def setup(bot: commands.Bot):
    await bot.add_cog(DiggingCog(bot))
