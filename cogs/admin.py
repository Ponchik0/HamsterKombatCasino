from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from config import ADMIN_IDS, BUSINESSES, VIP_LEVELS
from core.locks import get_user_lock
from database import db
from ui.theme import format_money, format_vip_badge, make_embed


def _is_admin(interaction: discord.Interaction) -> bool:
    if interaction.user.id in ADMIN_IDS:
        return True
    return bool(interaction.guild is not None and interaction.user.guild_permissions.administrator)


class AdminCog(commands.Cog, name="Admin"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="give_money", description="[ADMIN] Выдать деньги игроку")
    async def give_money(self, interaction: discord.Interaction, member: discord.Member, amount: int):
        if not _is_admin(interaction):
            await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
            return
        async with get_user_lock(member.id):
            user = await db.get_user(member.id, interaction.guild_id)
            user["balance"] = max(0, int(user.get("balance", 0) or 0) + amount)
            await db.update_user(member.id, interaction.guild_id, {"balance": user["balance"]})
        await interaction.response.send_message(
            embed=make_embed(
                title="💰 Баланс изменён",
                description=f"{member.mention}: `{amount:+,}` → **{format_money(user['balance'])}**",
                color="success",
            ),
            ephemeral=True,
        )

    @app_commands.command(name="give_gems", description="[ADMIN] Выдать гемы игроку")
    async def give_gems(self, interaction: discord.Interaction, member: discord.Member, amount: int):
        if not _is_admin(interaction):
            await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
            return
        async with get_user_lock(member.id):
            user = await db.get_user(member.id, interaction.guild_id)
            user["gems"] = max(0, int(user.get("gems", 0) or 0) + amount)
            await db.update_user(member.id, interaction.guild_id, {"gems": user["gems"]})
        await interaction.response.send_message(
            embed=make_embed(
                title="💎 Гемы изменены",
                description=f"{member.mention}: `{amount:+,}` → **💎 {user['gems']:,}**",
                color="purple",
            ),
            ephemeral=True,
        )

    @app_commands.command(name="set_vip", description="[ADMIN] Установить постоянный VIP-уровень (0–4)")
    async def set_vip(self, interaction: discord.Interaction, member: discord.Member, level: int):
        if not _is_admin(interaction):
            await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
            return
        if level not in VIP_LEVELS:
            await interaction.response.send_message("Доступны уровни VIP от `0` до `4`.", ephemeral=True)
            return
        async with get_user_lock(member.id):
            await db.get_user(member.id, interaction.guild_id)
            await db.update_user(member.id, interaction.guild_id, {"vip_level": level})
        await interaction.response.send_message(
            embed=make_embed(title="⭐ VIP обновлён", description=f"{member.mention} → **{format_vip_badge(level)}**", color="gold"),
            ephemeral=True,
        )

    @app_commands.command(name="reset_profile", description="[ADMIN] Полностью сбросить профиль игрока")
    async def reset_profile(self, interaction: discord.Interaction, member: discord.Member):
        if not _is_admin(interaction):
            await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
            return
        async with get_user_lock(member.id):
            await db.get_user(member.id, interaction.guild_id)
            fresh = {k: (v.copy() if isinstance(v, (dict, list)) else v) for k, v in db.NEW_USER_TEMPLATE.items()}
            await db.update_user(member.id, interaction.guild_id, fresh)
        await interaction.response.send_message(
            embed=make_embed(title="🧹 Профиль сброшен", description=f"Профиль {member.mention} возвращён к стартовому состоянию.", color="warning"),
            ephemeral=True,
        )

    @app_commands.command(name="give_business", description="[ADMIN] Выдать бизнес игроку по ID (1–30)")
    async def give_business(self, interaction: discord.Interaction, member: discord.Member, business_id: int, count: int = 1):
        if not _is_admin(interaction):
            await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
            return
        if business_id not in BUSINESSES or count < 1:
            await interaction.response.send_message("Укажи ID бизнеса от `1` до `30` и количество >= `1`.", ephemeral=True)
            return
        async with get_user_lock(member.id):
            user = await db.get_user(member.id, interaction.guild_id)
            biz = user.get("businesses") or {}
            key = str(business_id)
            biz[key] = int(biz.get(key, 0) or 0) + count
            await db.update_user(member.id, interaction.guild_id, {"businesses": biz})
        await interaction.response.send_message(
            embed=make_embed(
                title="🏢 Бизнес выдан",
                description=f"{member.mention} получил **{BUSINESSES[business_id]['name']}** ×{count}.",
                color="success",
            ),
            ephemeral=True,
        )

    @app_commands.command(name="clear_businesses", description="[ADMIN] Очистить бизнесы у всех игроков")
    async def clear_businesses(self, interaction: discord.Interaction):
        if not _is_admin(interaction):
            await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        cleared = await db.clear_all_businesses(interaction.guild_id)
        await interaction.followup.send(f"Очищены бизнесы у **{cleared}** игроков.", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(AdminCog(bot))
