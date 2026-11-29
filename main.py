from __future__ import annotations

import os

import discord
from discord.ext import commands
from dotenv import load_dotenv

from core.config import ensure_runtime_env
from core.database import Database

load_dotenv()

LEGACY_COMMANDS: tuple[str, ...] = (
    "quest",
    "bankdep",
    "bankwith",
    "deposit",
    "withdraw_deposit",
    "leaderboard",
    "houseshop",
    "fishshop",
    "easter",
    "eggcollection",
)

ADMIN_BYPASS_COMMANDS: frozenset[str] = frozenset(
    {
        "setting",
        "draw_lottery",
        "give_money",
        "give_gems",
        "set_vip",
        "reset_profile",
        "give_business",
        "clear_businesses",
    }
)

COGS: tuple[str, ...] = (
    "cogs.economy",
    "cogs.bank",
    "cogs.business",
    "cogs.games_core",
    "cogs.fishing",
    "cogs.expeditions",
    "cogs.house",
    "cogs.cases",
    "cogs.shop",
    "cogs.inventory",
    "cogs.social",
    "cogs.clans",
    "cogs.stats",
    "cogs.systems",
    "cogs.user",
    "cogs.misc",
    "cogs.help",
    "cogs.updates",
    "cogs.admin",
)


class CasinoBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        intents.guilds = True
        super().__init__(command_prefix="!", intents=intents, help_command=None)
        self._slash_commands_synced = False

    async def sync_guild_commands(self, guild: discord.Guild) -> None:
        self.tree.clear_commands(guild=guild)
        self.tree.copy_global_to(guild=guild)
        for command_name in LEGACY_COMMANDS:
            self.tree.remove_command(command_name, guild=guild)
        await self.tree.sync(guild=guild)

    async def global_interaction_check(self, interaction: discord.Interaction) -> bool:
        cmd_name = interaction.command.name if interaction.command else None
        if interaction.guild_id is None:
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "Команды казино работают только на Discord-сервере.",
                    ephemeral=True,
                )
            return False

        if cmd_name in ADMIN_BYPASS_COMMANDS:
            return True

        settings = await Database.get_guild_settings(interaction.guild_id)
        channel_id = settings.get("allowed_channel_id") if isinstance(settings, dict) else None
        if not channel_id:
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "Бот ещё не настроен! Администратор должен выполнить `/setting` и выбрать игровой канал.",
                    ephemeral=True,
                )
            return False

        if interaction.channel_id != int(channel_id):
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    f"Бот работает только в канале <#{channel_id}>.",
                    ephemeral=True,
                )
            return False
        return True

    async def setup_hook(self) -> None:
        self.tree.interaction_check = self.global_interaction_check

        for cog in COGS:
            try:
                await self.load_extension(cog)
                print(f"Loaded {cog}")
            except Exception as exc:
                print(f"Failed to load {cog}: {exc}")

        for command_name in LEGACY_COMMANDS:
            self.tree.remove_command(command_name)


bot = CasinoBot()


@bot.event
async def on_ready() -> None:
    print(f"Bot started as {bot.user} | Guilds: {len(bot.guilds)}")
    try:
        await bot.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.playing,
                name="/hohelp • Сезон 1",
            )
        )
    except Exception as exc:
        print(f"Presence error: {exc}")

    if not bot._slash_commands_synced:
        try:
            synced_guilds = 0
            for guild in bot.guilds:
                await bot.sync_guild_commands(guild)
                synced_guilds += 1
            bot.tree.clear_commands(guild=None)
            await bot.tree.sync()
            bot._slash_commands_synced = True
            print(f"Synced guild slash commands on {synced_guilds} guild(s) and cleared global duplicates.")
        except Exception as exc:
            print(f"Guild sync error: {exc}")


@bot.event
async def on_guild_join(guild: discord.Guild) -> None:
    try:
        await bot.wait_until_ready()
        await bot.sync_guild_commands(guild)
        print(f"Joined {guild.name} ({guild.id}) and synced slash commands.")
    except Exception as exc:
        print(f"Guild join sync error for {guild.id}: {exc}")


if __name__ == "__main__":
    ensure_runtime_env()
    token = os.getenv("DISCORD_BOT_TOKEN")
    assert token is not None
    bot.run(token)
