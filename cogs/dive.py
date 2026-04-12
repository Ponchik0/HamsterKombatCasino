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

class DivingCog(commands.Cog, name="Diving"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="dive", description="Погрузиться под воду за сокровищами")
    async def dive(self, interaction: discord.Interaction):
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

            # Basic logic: Check for oxygen tanks in inventory or a simple cooldown
            # For now, let's implement a placeholder interaction
            embed = discord.Embed(
                title="🤿 Подводное погружение",
                description="Ты готовишься к заплыву в Бездну...",
                color=COLORS["info"]
            )
            await safe_edit_original_response(interaction, embed=embed)
            await asyncio.sleep(2)
            
            # Simple loot roll
            loot_chance = random.random()
            if loot_chance < 0.2:
                reward = random.randint(50000, 150000)
                msg = f"Ты нашел **Затонувший сундук** с **${reward:,}**!"
                user["balance"] = int(user.get("balance", 0) or 0) + reward
            elif loot_chance < 0.5:
                msg = "Ты собрал немного редких кораллов. Ничего ценного, но красиво."
            else:
                msg = "Сегодня на дне пусто."

            user["last_dive"] = datetime.now(timezone.utc).isoformat()
            await db.update_user(interaction.user.id, interaction.guild_id, {"balance": user.get("balance"), "last_dive": user["last_dive"]})

            embed.description = msg
            await safe_edit_original_response(interaction, embed=embed)

async def setup(bot: commands.Bot):
    await bot.add_cog(DivingCog(bot))
