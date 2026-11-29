from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from core.locks import acquire_two_user_locks, get_user_lock
from database import db
from ui.components import BaseView
from ui.theme import format_money, make_embed
from utils import check_channel, safe_defer, safe_edit_original_response, send_wrong_channel_message

CLAN_CREATE_COST = 10_000


class ClanInviteView(BaseView):
    def __init__(self, clan_id: int, clan_name: str, inviter: discord.abc.User, invited: discord.abc.User):
        super().__init__(owner_id=invited.id, timeout=90.0, wrong_owner_message="Это приглашение отправлено другому игроку.")
        self.clan_id = int(clan_id)
        self.clan_name = clan_name
        self.inviter = inviter
        self.invited = invited
        self._done = False

    @discord.ui.button(label="✅ Вступить в клан", style=discord.ButtonStyle.success, row=0)
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            if self._done:
                return
            self._done = True
            async with acquire_two_user_locks(self.inviter.id, self.invited.id):
                clans = await db.list_clans(interaction.guild_id or 0)
                clan = next((c for c in clans if int(c.get("id", 0)) == self.clan_id), None)
                if not clan:
                    await self.update_message(interaction, embed=make_embed(title="❌ Клан не найден", description="Клан был расформирован.", color="danger"), view=None)
                    return
                members = [int(m) for m in (clan.get("members") or [])]
                if self.invited.id not in members:
                    members.append(self.invited.id)
                    await db.update_clan_members(self.clan_id, members)
            await self.update_message(
                interaction,
                embed=make_embed(title="🛡️ Добро пожаловать в клан!", description=f"{self.invited.mention} вступил в клан **{self.clan_name}**!", color="success"),
                view=None,
            )

    @discord.ui.button(label="❌ Отказаться", style=discord.ButtonStyle.danger, row=0)
    async def decline(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            if self._done:
                return
            self._done = True
            await self.update_message(
                interaction,
                embed=make_embed(title="Приглашение отклонено", description=f"{self.invited.mention} отклонил вступление в **{self.clan_name}**.", color="warning"),
                view=None,
            )


class ClansCog(commands.Cog, name="Clans"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="create_clan", description="Создать свой клан ($10,000)")
    @app_commands.describe(name="Название клана (3–24 символа)")
    async def create_clan(self, interaction: discord.Interaction, name: str):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        clean = name.strip()
        if len(clean) < 3 or len(clean) > 24:
            await interaction.response.send_message("Название клана должно быть от 3 до 24 символов.", ephemeral=True)
            return
        if not await safe_defer(interaction):
            return

        async with get_user_lock(interaction.user.id):
            existing = await db.get_clan_by_member(interaction.user.id, interaction.guild_id or 0)
            if existing:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(title="❌ Уже в клане", description=f"Ты уже состоишь в клане **{existing['name']}**.", color="warning"),
                )
                return

            user = await db.get_user(interaction.user.id, interaction.guild_id)
            wallet = int(user.get("balance", 0) or 0)
            if wallet < CLAN_CREATE_COST:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(title="❌ Недостаточно средств", description=f"Создание клана стоит **{format_money(CLAN_CREATE_COST)}**.", color="danger"),
                )
                return

            user["balance"] = wallet - CLAN_CREATE_COST
            clan = await db.create_clan(name=clean, owner_id=interaction.user.id, guild_id=interaction.guild_id or 0)
            await db.update_user(interaction.user.id, interaction.guild_id, {"balance": user["balance"]})

        await safe_edit_original_response(
            interaction,
            embed=make_embed(
                title=f"🛡️ Клан «{clan['name']}» создан!",
                description=f"Лидер: {interaction.user.mention}\nПригласить игроков: `/clan_invite @игрок`",
                color="success",
            ),
        )

    @app_commands.command(name="clan_info", description="Информация о твоём клане")
    async def clan_info(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        clan = await db.get_clan_by_member(interaction.user.id, interaction.guild_id or 0)
        if not clan:
            await safe_edit_original_response(
                interaction,
                embed=make_embed(title="🛡️ Ты не состоишь в клане", description="Создай свой клан за `$10,000` через `/create_clan` или прими приглашение.", color="info"),
            )
            return

        members = [int(m) for m in (clan.get("members") or [])]
        mentions = ", ".join(f"<@{mid}>" for mid in members[:20])
        await safe_edit_original_response(
            interaction,
            embed=make_embed(
                title=f"🛡️ Клан — {clan['name']}",
                description=(
                    f"Лидер: <@{clan['owner_id']}>\n"
                    f"Уровень: **{clan.get('level', 1)}** • Казна: **{format_money(clan.get('bank', 0))}**\n"
                    f"Участники ({len(members)}): {mentions}"
                ),
                color="primary",
            ),
        )

    @app_commands.command(name="clan_invite", description="Пригласить игрока в свой клан")
    async def clan_invite(self, interaction: discord.Interaction, member: discord.Member):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if member.bot or member.id == interaction.user.id:
            await interaction.response.send_message("Укажи другого игрока сервера.", ephemeral=True)
            return
        if not await safe_defer(interaction):
            return

        clan = await db.get_clan_by_member(interaction.user.id, interaction.guild_id or 0)
        if not clan:
            await safe_edit_original_response(interaction, embed=make_embed(title="❌ Нет клана", description="Сначала создай клан через `/create_clan`.", color="danger"))
            return
        target_clan = await db.get_clan_by_member(member.id, interaction.guild_id or 0)
        if target_clan:
            await safe_edit_original_response(interaction, embed=make_embed(title="❌ Игрок занят", description=f"{member.mention} уже состоит в клане.", color="warning"))
            return

        view = ClanInviteView(int(clan["id"]), clan["name"], interaction.user, member)
        embed = make_embed(
            title="🛡️ Приглашение в клан",
            description=f"{interaction.user.mention} приглашает {member.mention} в клан **{clan['name']}**!",
            color="info",
            footer="Приглашение действует 90 секунд",
        )
        await safe_edit_original_response(interaction, embed=embed, view=view)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(ClansCog(bot))
