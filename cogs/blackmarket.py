from __future__ import annotations
import asyncio
from typing import Any
import discord
from discord import app_commands
from discord.ext import commands
from config import COLORS
from database import db, get_user_lock
from inventory_system import add_general_item
from utils import check_channel, safe_defer, safe_edit_original_response, send_wrong_channel_message, format_money

class BlackMarketView(discord.ui.View):
    def __init__(self, cog: "BlackMarketCog", user_id: int, guild_id: int):
        super().__init__(timeout=180)
        self.cog = cog
        self.user_id = user_id
        self.guild_id = guild_id
        self.active_tab = "equipment"
        self.message: discord.Message | None = None
        self._view_lock = asyncio.Lock()
        self._build_interface()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("Этот рынок открыт не для тебя.", ephemeral=True)
            return False
        return True

    def _build_interface(self):
        self.clear_items()
        
        # Tabs Row 1
        tabs = [
            ("equipment", "🛒 Снаряжение", discord.ButtonStyle.primary),
            ("consumables", "📦 Расходники", discord.ButtonStyle.primary),
            ("special", "🃏 Особое", discord.ButtonStyle.primary),
        ]
        for tab_id, label, style in tabs:
            btn = discord.ui.Button(
                label=label, 
                style=discord.ButtonStyle.success if self.active_tab == tab_id else style,
                row=0
            )
            btn.callback = self._create_tab_callback(tab_id)
            self.add_item(btn)

        if self.active_tab == "equipment":
            self._build_equipment()
        elif self.active_tab == "consumables":
            self._build_consumables()
        elif self.active_tab == "special":
            self._build_special()

    def _create_tab_callback(self, tab_id: str):
        async def callback(interaction: discord.Interaction):
            async with self._view_lock:
                if not await safe_defer(interaction): return
                self.active_tab = tab_id
                self._build_interface()
                await self._update(interaction)
        return callback

    def _build_equipment(self):
        # Action Buttons (Navigation)
        actions = [
            ("🎣 Рыбачить", "fish", discord.ButtonStyle.secondary),
            ("🤿 Нырять", "dive", discord.ButtonStyle.secondary),
            ("⛏️ Копать", "dig", discord.ButtonStyle.secondary),
        ]
        for label, cmd, style in actions:
            btn = discord.ui.Button(label=label, style=style, row=1)
            btn.callback = self._create_command_callback(cmd)
            self.add_item(btn)
        
        # Equipment Items
        items = [
            ("oxygen_tank", "💨 Баллон с кислородом", 15000, "Нужен для /dive"),
            ("scanner", "🔋 Сканер сокровищ", 20000, "Нужен для /dig"),
        ]
        for code, name, price, desc in items:
            btn = discord.ui.Button(label=f"{name} - ${price:,}", style=discord.ButtonStyle.success, row=2)
            btn.callback = self._create_buy_callback(code, name, price)
            self.add_item(btn)

    def _create_buy_callback(self, code: str, name: str, price: int):
        async def callback(interaction: discord.Interaction):
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                if not user: return
                balance = int(user.get("balance", 0) or 0)
                if balance < price:
                    await interaction.response.send_message("Не хватает денег!", ephemeral=True)
                    return
                
                user["balance"] = balance - price
                add_general_item(user, item_type="equipment", code=code, name=name, description=f"Используется для спец. команд.", quantity=1)
                
                await db.update_user(self.user_id, self.guild_id, {
                    "balance": user["balance"],
                    "inventory": user.get("inventory")
                })
                await interaction.response.send_message(f"Куплено: **{name}**!", ephemeral=True)
                await self._update(interaction)
        return callback

    def _build_consumables(self):
        # Placeholder for consumables
        buy_bait = discord.ui.Button(label="Купить наживку (Placeholder)", style=discord.ButtonStyle.success, row=1, disabled=True)
        self.add_item(buy_bait)

    def _build_special(self):
        # Placeholder for special items like Cases
        buy_case = discord.ui.Button(label="Купить обычный кейс (Placeholder)", style=discord.ButtonStyle.success, row=1, disabled=True)
        self.add_item(buy_case)

    def _create_command_callback(self, cmd_name: str):
        async def callback(interaction: discord.Interaction):
            # We want to trigger the slash command. 
            # In discord.py 2.x, calling a command directly is tricky. 
            # We will instead invoke the logic from the respective cog.
            if cmd_name == "fish":
                cog = self.cog.bot.get_cog("Fishing")
                if cog: await cog.fish(interaction)
            elif cmd_name == "dive":
                cog = self.cog.bot.get_cog("Diving")
                if cog: await cog.dive(interaction)
            elif cmd_name == "dig":
                cog = self.cog.bot.get_cog("Digging")
                if cog: await cog.dig(interaction)
        return callback

    async def _update(self, interaction: discord.Interaction):
        embed = self._build_embed()
        if not await safe_edit_original_response(interaction, embed=embed, view=self):
            return
        self.message = await interaction.original_response()

    def _build_embed(self) -> discord.Embed:
        titles = {
            "equipment": "🛒 Черный Рынок: Снаряжение",
            "consumables": "📦 Черный Рынок: Расходники",
            "special": "🃏 Черный Рынок: Особое"
        }
        descriptions = {
            "equipment": "Здесь можно подготовиться к вылазкам. Купи акваланг, сканер или новую удочку.",
            "consumables": "Наживка, батарейки и прочие мелочи для твоих инструментов.",
            "special": "Кейсы, артефакты и редкие контрабандные товары."
        }
        embed = discord.Embed(
            title=titles.get(self.active_tab, "Черный Рынок"),
            description=descriptions.get(self.active_tab, ""),
            color=COLORS["purple"]
        )
        embed.set_footer(text="Используй кнопки ниже для навигации.")
        return embed

class BlackMarketCog(commands.Cog, name="BlackMarket"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="blackmarket", description="Открыть Теневой Рынок 2.0")
    async def blackmarket(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        view = BlackMarketView(self, interaction.user.id, interaction.guild_id)
        await safe_edit_original_response(interaction, embed=view._build_embed(), view=view)
        view.message = await interaction.original_response()

async def setup(bot: commands.Bot):
    await bot.add_cog(BlackMarketCog(bot))
