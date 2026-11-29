from __future__ import annotations

import discord
from discord import app_commands, ui
from discord.ext import commands

from ui.components import BaseView
from update_notes import build_fast_update_embed, build_update_embed
from utils import check_channel, safe_defer, safe_edit_original_response, send_wrong_channel_message


class UpdatesView(BaseView):
    """Standard Embed + BaseView patch-notes switcher."""

    def __init__(self, user_id: int, actor: discord.abc.User):
        super().__init__(owner_id=user_id, timeout=180.0)
        self.actor = actor
        self.mode = "full"
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.btn_full.style = discord.ButtonStyle.success if self.mode == "full" else discord.ButtonStyle.secondary
        self.btn_fast.style = discord.ButtonStyle.success if self.mode == "fast" else discord.ButtonStyle.secondary

    def build_embed(self) -> discord.Embed:
        embed = build_update_embed() if self.mode == "full" else build_fast_update_embed()
        embed.set_thumbnail(url=self.actor.display_avatar.url)
        return embed

    @ui.button(label="Подробно", style=discord.ButtonStyle.success, row=0)
    async def btn_full(self, interaction: discord.Interaction, button: ui.Button) -> None:
        async with self._view_lock:
            self.mode = "full"
            self._sync_buttons()
            await self.update_message(interaction, embed=self.build_embed(), view=self)

    @ui.button(label="Коротко", style=discord.ButtonStyle.secondary, row=0)
    async def btn_fast(self, interaction: discord.Interaction, button: ui.Button) -> None:
        async with self._view_lock:
            self.mode = "fast"
            self._sync_buttons()
            await self.update_message(interaction, embed=self.build_embed(), view=self)


class UpdatesCog(commands.Cog, name="Updates"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="updates", description="Показать последние изменения бота")
    async def updates(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return
        view = UpdatesView(interaction.user.id, interaction.user)
        if await safe_edit_original_response(interaction, embed=view.build_embed(), view=view):
            try:
                view.message = await interaction.original_response()
            except Exception:
                pass


async def setup(bot: commands.Bot):
    await bot.add_cog(UpdatesCog(bot))
