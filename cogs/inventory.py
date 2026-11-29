from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from cogs.cases import open_case_from_inventory
from core.house_data import crop_harvest_unit_price, house_state
from core.locks import get_user_lock
from core.modifiers import apply_cash_modifiers
from database import db
from inventory_system import (
    consume_general_item,
    ensure_inventory_state,
    find_fish_item,
    find_general_item,
    get_fish_items,
    get_general_items,
    sell_fish_by_id,
    sell_fish_items,
    toggle_fish_lock,
)
from ui.components import AmountModal, BaseView
from ui.theme import format_money, make_embed
from utils import (
    check_channel,
    check_quest_progress_unlocked,
    safe_defer,
    safe_edit_original_response,
    send_wrong_channel_message,
)

FISH_PAGE_SIZE = 6
ITEMS_PAGE_SIZE = 6


class FishIdModal(AmountModal):
    def __init__(self, inv_view: "InventoryView", action: str):
        title = "🔒 Закрепить / открепить рыбу" if action == "lock" else "💵 Продать рыбу по ID"
        super().__init__(title=title, label="Укажи ID рыбы (#...)", placeholder="Например: 5")
        self.inv_view = inv_view
        self.action = action

    async def on_submit(self, interaction: discord.Interaction) -> None:
        item_id = self.parse_amount()
        if item_id is None:
            await interaction.response.send_message("Укажи положительный ID.", ephemeral=True)
            return

        now = datetime.now(timezone.utc)
        async with get_user_lock(self.inv_view.user_id):
            user = await db.get_user(self.inv_view.user_id, self.inv_view.guild_id)
            fish = find_fish_item(user, item_id)
            if not fish:
                await interaction.response.send_message(f"Рыба с ID `#{item_id}` не найдена.", ephemeral=True)
                return

            if self.action == "lock":
                updated_fish = toggle_fish_lock(user, item_id)
                new_lock = bool(updated_fish.get("locked")) if updated_fish else False
                msg = f"Рыба `#{item_id}` **{fish['name']}** {'🔒 закреплена' if new_lock else '🔓 откреплена'}."
            else:
                if fish.get("locked"):
                    await interaction.response.send_message("Сначала сними блокировку (`🔒`) с этой рыбы!", ephemeral=True)
                    return
                sold, sold_price = sell_fish_by_id(user, item_id)
                if not sold:
                    return
                payout = apply_cash_modifiers(user, sold_price, apply_money_buff=True, now=now)["final"]
                user["balance"] = int(user.get("balance", 0) or 0) + payout
                user["total_earned"] = int(user.get("total_earned", 0) or 0) + payout
                check_quest_progress_unlocked(user, "earn", payout, now=now)
                msg = f"Продано: **{sold['name']}** (`#{item_id}`) за **{format_money(payout)}**!"

            await db.update_user(
                self.inv_view.user_id,
                self.inv_view.guild_id,
                {
                    "balance": user["balance"],
                    "total_earned": user["total_earned"],
                    "inventory": user["inventory"],
                    "quests": user.get("quests"),
                    "daily_quests": user.get("daily_quests"),
                    "weekly_quests": user.get("weekly_quests"),
                    "game_stats": user.get("game_stats"),
                },
            )

        await interaction.response.send_message(msg, ephemeral=True)
        await self.inv_view.refresh_view(interaction)


class InventoryView(BaseView):
    def __init__(self, user_id: int, guild_id: int, user: dict[str, Any]):
        super().__init__(owner_id=user_id, timeout=180.0, wrong_owner_message="Этот инвентарь открыт для другого игрока.")
        self.user_id = user_id
        self.guild_id = guild_id
        self.tab = "fish"
        self.page = 0
        self._build_controls(user)

    def _build_controls(self, user: dict[str, Any]) -> None:
        self.clear_items()
        tabs = [("fish", "Рыба"), ("items", "Предметы"), ("harvest", "Урожай")]
        for tid, lbl in tabs:
            btn = discord.ui.Button(
                label=lbl,
                style=discord.ButtonStyle.primary if self.tab == tid else discord.ButtonStyle.secondary,
                row=0,
            )
            btn.callback = self._make_tab_cb(tid)
            self.add_item(btn)

        if self.tab == "fish":
            items = get_fish_items(user)
            max_page = max(0, (len(items) - 1) // FISH_PAGE_SIZE)
            self.page = min(self.page, max_page)
            sell_all_btn = discord.ui.Button(
                label="Продать незалоченных",
                style=discord.ButtonStyle.success,
                disabled=(not any(not f.get("locked") for f in items)),
                row=1,
            )
            sell_all_btn.callback = self._on_sell_all_fish
            self.add_item(sell_all_btn)

            lock_btn = discord.ui.Button(label="Блок/разблок ID", style=discord.ButtonStyle.secondary, disabled=(len(items) == 0), row=1)
            lock_btn.callback = self._on_lock_modal
            self.add_item(lock_btn)

            sell_one_btn = discord.ui.Button(label="Продать по ID", style=discord.ButtonStyle.secondary, disabled=(len(items) == 0), row=1)
            sell_one_btn.callback = self._on_sell_id_modal
            self.add_item(sell_one_btn)
            self._add_pagination(max_page, row=2)

        elif self.tab == "items":
            items = [it for it in get_general_items(user) if it.get("item_type") != "harvest"]
            max_page = max(0, (len(items) - 1) // ITEMS_PAGE_SIZE)
            self.page = min(self.page, max_page)
            usable = [it for it in items if it.get("item_type") in {"case", "home_furniture"}]
            if usable:
                opts = [
                    discord.SelectOption(
                        label=f"#{it['id']} {it['name']} (×{it.get('quantity', 1)})"[:100],
                        value=str(it["id"]),
                        description=str(it.get("description") or "Нажми, чтобы использовать")[:100],
                    )
                    for it in usable[:25]
                ]
                sel = discord.ui.Select(placeholder="🎁 Использовать / открыть кейс / поставить мебель...", options=opts, row=1)
                sel.callback = self._on_use_item
                self.add_item(sel)
            self._add_pagination(max_page, row=2)

        else:
            harvest = [it for it in get_general_items(user) if it.get("item_type") == "harvest"]
            max_page = max(0, (len(harvest) - 1) // ITEMS_PAGE_SIZE)
            self.page = min(self.page, max_page)
            sell_harv = discord.ui.Button(
                label="🌾 Продать весь урожай",
                style=discord.ButtonStyle.success,
                disabled=(len(harvest) == 0),
                row=1,
            )
            sell_harv.callback = self._on_sell_harvest
            self.add_item(sell_harv)
            self._add_pagination(max_page, row=2)

    def _add_pagination(self, max_page: int, row: int) -> None:
        if max_page <= 0:
            return
        prev_b = discord.ui.Button(label="◀", style=discord.ButtonStyle.secondary, disabled=(self.page <= 0), row=row)
        prev_b.callback = self._on_prev
        self.add_item(prev_b)

        mid = discord.ui.Button(label=f"{self.page + 1}/{max_page + 1}", style=discord.ButtonStyle.secondary, disabled=True, row=row)
        self.add_item(mid)

        next_b = discord.ui.Button(label="▶", style=discord.ButtonStyle.secondary, disabled=(self.page >= max_page), row=row)
        next_b.callback = self._on_next
        self.add_item(next_b)

    def build_embed(self, user: dict[str, Any], actor: discord.abc.User) -> discord.Embed:
        ensure_inventory_state(user)
        if self.tab == "fish":
            all_fish = get_fish_items(user)
            chunk = all_fish[self.page * FISH_PAGE_SIZE:(self.page + 1) * FISH_PAGE_SIZE]
            total_unlocked = sum(int(f.get("price", 0) or 0) for f in all_fish if not f.get("locked"))
            if not chunk:
                desc = "Садок пуст. Поймай рыбу через `/fish`!"
            else:
                lines = []
                for f in chunk:
                    lock_icon = "🔒 " if f.get("locked") else ""
                    lines.append(
                        f"`#{f['id']}` {lock_icon}{f.get('emoji', '🐟')} **{f['name']}** ({f.get('weight_kg', 0)} кг) — **{format_money(f.get('price', 0))}**"
                    )
                desc = "\n".join(lines)
            return make_embed(
                title="🐟 Инвентарь — Улов",
                description=desc,
                color="info",
                author=actor,
                footer=f"Всего рыб: {len(all_fish)} • К продаже (незалоч.): {format_money(total_unlocked)}",
            )

        if self.tab == "items":
            items = [it for it in get_general_items(user) if it.get("item_type") != "harvest"]
            chunk = items[self.page * ITEMS_PAGE_SIZE:(self.page + 1) * ITEMS_PAGE_SIZE]
            if not chunk:
                desc = "Предметов нет. Кейсы, семена и снаряжение можно купить в `/shop` или `/blackmarket`."
            else:
                desc = "\n\n".join(
                    f"`#{it['id']}` **{it['name']}** ×**{it.get('quantity', 1)}**\n  *{it.get('description') or 'Предмет'}*"
                    for it in chunk
                )
            return make_embed(
                title="🎒 Инвентарь — Предметы",
                description=desc,
                color="primary",
                author=actor,
                footer=f"Предметов: {len(items)}",
            )

        harvest = [it for it in get_general_items(user) if it.get("item_type") == "harvest"]
        chunk = harvest[self.page * ITEMS_PAGE_SIZE:(self.page + 1) * ITEMS_PAGE_SIZE]
        total_val = 0
        lines = []
        for it in harvest:
            code = str((it.get("payload") or {}).get("crop_code") or it.get("code") or "")
            unit = crop_harvest_unit_price(code)
            total_val += unit * int(it.get("quantity", 1) or 1)
        for it in chunk:
            code = str((it.get("payload") or {}).get("crop_code") or it.get("code") or "")
            unit = crop_harvest_unit_price(code)
            qty = int(it.get("quantity", 1) or 1)
            lines.append(f"`#{it['id']}` **{it['name']}** ×**{qty}** — **{format_money(unit * qty)}**")
        desc = "\n".join(lines) if lines else "Собранного урожая пока нет. Выращивай его в `/house -> 🌱 Сад`!"
        return make_embed(
            title="🍅 Инвентарь — Урожай",
            description=desc,
            color="success",
            author=actor,
            footer=f"Общая стоимость урожая: {format_money(total_val)}",
        )

    async def refresh_view(self, interaction: discord.Interaction) -> None:
        user = await db.get_user(self.user_id, self.guild_id)
        self._build_controls(user)
        embed = self.build_embed(user, interaction.user)
        if self.message is not None:
            try:
                await self.message.edit(embed=embed, view=self)
                return
            except Exception:
                pass
        await self.update_message(interaction, embed=embed, view=self)

    def _make_tab_cb(self, tab_id: str):
        async def cb(interaction: discord.Interaction) -> None:
            async with self._view_lock:
                self.tab = tab_id
                self.page = 0
                user = await db.get_user(self.user_id, self.guild_id)
                self._build_controls(user)
                await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)
        return cb

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            self.page = max(0, self.page - 1)
            await self.refresh_view(interaction)

    async def _on_next(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            self.page += 1
            await self.refresh_view(interaction)

    async def _on_lock_modal(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(FishIdModal(self, "lock"))

    async def _on_sell_id_modal(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(FishIdModal(self, "sell"))

    async def _on_sell_all_fish(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                sold_fishes, total_price = sell_fish_items(user, lambda f: not f.get("locked"))
                sold_count = len(sold_fishes)
                if sold_count <= 0:
                    await interaction.response.send_message("Нет незалоченной рыбы для продажи!", ephemeral=True)
                    return
                payout = apply_cash_modifiers(user, total_price, apply_money_buff=True, now=now)["final"]
                user["balance"] = int(user.get("balance", 0) or 0) + payout
                user["total_earned"] = int(user.get("total_earned", 0) or 0) + payout
                check_quest_progress_unlocked(user, "earn", payout, now=now)
                await db.update_user(
                    self.user_id,
                    self.guild_id,
                    {
                        "balance": user["balance"],
                        "total_earned": user["total_earned"],
                        "inventory": user["inventory"],
                        "quests": user.get("quests"),
                        "daily_quests": user.get("daily_quests"),
                        "weekly_quests": user.get("weekly_quests"),
                        "game_stats": user.get("game_stats"),
                    },
                )
            await self.refresh_view(interaction)
            await interaction.followup.send(f"💰 Продано рыб: **{sold_count}**, выручка: **{format_money(payout)}**!", ephemeral=True)

    async def _on_use_item(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            item_id = int(interaction.data["values"][0])
            user = await db.get_user(self.user_id, self.guild_id)
            item = find_general_item(user, item_id)
            if not item:
                await interaction.response.send_message("Предмет не найден.", ephemeral=True)
                return

            if item.get("item_type") == "case":
                await self.ensure_deferred(interaction, ephemeral=False)
                ok, err = await open_case_from_inventory(
                    interaction,
                    user_id=self.user_id,
                    guild_id=self.guild_id,
                    item_id=item_id,
                    ephemeral=False,
                )
                if not ok and err:
                    await interaction.followup.send(err, ephemeral=True)
                await self.refresh_view(interaction)
                return

            if item.get("item_type") == "home_furniture":
                code = str(item.get("code") or "")
                async with get_user_lock(self.user_id):
                    user = await db.get_user(self.user_id, self.guild_id)
                    st = house_state(user)
                    if not st.get("owned_house_id"):
                        await interaction.response.send_message("Сначала купи дом через `/house` или `/shop`!", ephemeral=True)
                        return
                    if st["furniture"].get(code):
                        await interaction.response.send_message("Такой предмет уже установлен в твоём доме!", ephemeral=True)
                        return
                    consume_general_item(user, item_type="home_furniture", code=code, quantity=1)
                    st["furniture"][code] = True
                    await db.update_user(self.user_id, self.guild_id, {"inventory": user["inventory"], "game_stats": user["game_stats"]})
                    await db.sync_house_state(self.user_id, self.guild_id, user)
                await self.refresh_view(interaction)
                await interaction.followup.send(f"🛋️ Предмет **{item['name']}** установлен в доме!", ephemeral=True)

    async def _on_sell_harvest(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                harvest = [it for it in get_general_items(user) if it.get("item_type") == "harvest"]
                if not harvest:
                    await interaction.response.send_message("Урожая для продажи нет.", ephemeral=True)
                    return
                raw_sum = 0
                for it in harvest:
                    code = str((it.get("payload") or {}).get("crop_code") or it.get("code") or "")
                    qty = int(it.get("quantity", 1) or 1)
                    raw_sum += crop_harvest_unit_price(code) * qty
                    consume_general_item(user, item_type="harvest", code=str(it.get("code") or ""), quantity=qty)
                payout = apply_cash_modifiers(user, raw_sum, apply_money_buff=True, now=now)["final"]
                user["balance"] = int(user.get("balance", 0) or 0) + payout
                user["total_earned"] = int(user.get("total_earned", 0) or 0) + payout
                check_quest_progress_unlocked(user, "earn", payout, now=now)
                await db.update_user(
                    self.user_id,
                    self.guild_id,
                    {
                        "balance": user["balance"],
                        "total_earned": user["total_earned"],
                        "inventory": user["inventory"],
                        "quests": user.get("quests"),
                        "daily_quests": user.get("daily_quests"),
                        "weekly_quests": user.get("weekly_quests"),
                        "game_stats": user.get("game_stats"),
                    },
                )
            await self.refresh_view(interaction)
            await interaction.followup.send(f"🌾 Весь урожай продан за **{format_money(payout)}**!", ephemeral=True)


class InventoryCog(commands.Cog, name="Inventory"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="inventory", description="Открыть инвентарь улова, предметов, кейсов и урожая")
    async def inventory(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return
        user = await db.get_user(interaction.user.id, interaction.guild_id)
        view = InventoryView(interaction.user.id, interaction.guild_id or 0, user)
        await safe_edit_original_response(interaction, embed=view.build_embed(user, interaction.user), view=view)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(InventoryCog(bot))
