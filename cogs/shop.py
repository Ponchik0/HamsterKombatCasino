from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from cogs.fishing import ROD_ORDER, ensure_fishing_state, get_bait_shop_rotation
from cogs.fishing_world import FISHING_BAITS, FISHING_TACKLES, FISHING_ZONES
from config import FISHING_RODS, VIP_LEVELS
from core.house_data import (
    FURNITURE_BUFFS,
    FURNITURE_ITEMS,
    FURNITURE_ORDER,
    GARDEN_CROPS,
    HOUSE_ORDER,
    HOUSE_TYPES,
    WATERING_CANS,
    house_state,
)
from core.locks import get_user_lock
from core.modifiers import grant_timed_buff
from database import db
from inventory_system import add_general_item, get_general_items
from progression import (
    THEME_SHOP_ITEMS,
    TITLE_SHOP_ITEMS,
    get_profile_state,
    unlock_theme,
    unlock_title,
)
from ui.components import AmountModal, BaseView
from ui.theme import format_money, format_vip_badge, make_embed
from utils import check_channel, safe_defer, safe_edit_original_response, send_wrong_channel_message

MONEY_TO_GEM_COST = 1_500
GEM_TO_MONEY_RATE = 1_200
SHIELD_PRICE = 15_000
AUTOCOLLECT_UNLOCK_PRICE = 250_000

SHOP_CATEGORIES: list[tuple[str, str, str]] = [
    ("vip", "VIP-статусы", "Постоянные привилегии за гемы"),
    ("exchange", "Обмен валюты", "Конвертация денег в гемы и обратно"),
    ("roles", "Роли", "Роли сервера, настроенные владельцем"),
    ("titles", "Титулы", "Уникальные префиксы в профиль"),
    ("themes", "Темы профиля", "Цветовые схемы и баннеры"),
    ("houses", "Недвижимость", "Покупка и апгрейд дома"),
    ("fishing", "Рыбалка", "Удочки, снасти, локации и наживка"),
    ("garden", "Садоводство", "Лейки и наборы семян для сада"),
    ("furniture", "Мебель (ИКЕА)", "Предметы интерьера с постоянными баффами"),
    ("utilities", "Защита и модули", "Щит от краж и автосбор бизнесов"),
]


class CurrencyExchangeModal(AmountModal):
    def __init__(self, shop_view: "UnifiedShopView", direction: str):
        if direction == "to_gems":
            title = "💱 Купить гемы за деньги"
            label = f"Сколько гемов купить? (1 💎 = ${MONEY_TO_GEM_COST:,})"
        else:
            title = "💵 Обменять гемы на деньги"
            label = f"Сколько гемов продать? (1 💎 = ${GEM_TO_MONEY_RATE:,})"
        super().__init__(title=title, label=label, placeholder="Например: 10")
        self.shop_view = shop_view
        self.direction = direction

    async def on_submit(self, interaction: discord.Interaction) -> None:
        qty = self.parse_amount()
        if qty is None:
            await interaction.response.send_message("Укажи положительное целое число.", ephemeral=True)
            return

        async with get_user_lock(self.shop_view.user_id):
            user = await db.get_user(self.shop_view.user_id, self.shop_view.guild_id)
            wallet = int(user.get("balance", 0) or 0)
            gems = int(user.get("gems", 0) or 0)

            if self.direction == "to_gems":
                cost = qty * MONEY_TO_GEM_COST
                if wallet < cost:
                    await interaction.response.send_message(f"Недостаточно средств! Нужно {format_money(cost)}.", ephemeral=True)
                    return
                user["balance"] = wallet - cost
                user["gems"] = gems + qty
                msg = f"Куплено **💎 {qty:,}** за **{format_money(cost)}**."
            else:
                if gems < qty:
                    await interaction.response.send_message(f"Недостаточно гемов! Доступно: 💎 {gems:,}.", ephemeral=True)
                    return
                gained = qty * GEM_TO_MONEY_RATE
                user["gems"] = gems - qty
                user["balance"] = wallet + gained
                msg = f"Обменяно **💎 {qty:,}** на **{format_money(gained)}**."

            await db.update_user(self.shop_view.user_id, self.shop_view.guild_id, {"balance": user["balance"], "gems": user["gems"]})

        await interaction.response.send_message(msg, ephemeral=True)
        await self.shop_view.refresh_shop(interaction)


class UnifiedShopView(BaseView):
    def __init__(
        self,
        user_id: int,
        guild_id: int,
        user: dict[str, Any],
        *,
        role_shop_items: list[dict[str, Any]] | None = None,
        member: discord.Member | None = None,
    ):
        super().__init__(owner_id=user_id, timeout=240.0, wrong_owner_message="Этот магазин открыт для другого игрока.")
        self.user_id = user_id
        self.guild_id = guild_id
        self.category = "vip"
        self.fishing_subtab = "rods"
        self.role_shop_items: list[dict[str, Any]] = list(role_shop_items or [])
        self.member = member
        self._build_controls(user)

    def _build_controls(self, user: dict[str, Any]) -> None:
        self.clear_items()
        now = datetime.now(timezone.utc)

        cat_opts = [
            discord.SelectOption(
                label=label[:100],
                value=cid,
                description=desc[:100],
                default=(cid == self.category),
            )
            for cid, label, desc in SHOP_CATEGORIES
        ]
        cat_sel = discord.ui.Select(placeholder="Выбери раздел магазина...", options=cat_opts, row=0)
        cat_sel.callback = self._on_category_select
        self.add_item(cat_sel)

        if self.category == "vip":
            cur_vip = int(user.get("vip_level", 0) or 0)
            opts = [
                discord.SelectOption(
                    label=f"{VIP_LEVELS[lvl]['name_ru']} — 💎 {VIP_LEVELS[lvl]['cost']:,}",
                    value=str(lvl),
                    description=f"Бонус ×{VIP_LEVELS[lvl]['daily_bonus']} | Кулдаун -{int(VIP_LEVELS[lvl]['cooldown_reduction']*100)}%",
                )
                for lvl in (1, 2, 3, 4)
                if lvl > cur_vip
            ]
            if opts:
                sel = discord.ui.Select(placeholder="Купить постоянный VIP за гемы...", options=opts, row=1)
                sel.callback = self._on_buy_vip
                self.add_item(sel)

        elif self.category == "exchange":
            b1 = discord.ui.Button(label=f"💎 Купить гемы (${MONEY_TO_GEM_COST:,}/шт)", style=discord.ButtonStyle.primary, row=1)
            b1.callback = self._on_ex_to_gems
            self.add_item(b1)
            b2 = discord.ui.Button(label=f"💵 Продать гемы (${GEM_TO_MONEY_RATE:,}/шт)", style=discord.ButtonStyle.success, row=1)
            b2.callback = self._on_ex_to_money
            self.add_item(b2)

        elif self.category == "roles":
            owned_role_ids = {r.id for r in self.member.roles} if isinstance(self.member, discord.Member) else set()
            opts: list[discord.SelectOption] = []
            for it in self.role_shop_items:
                rid = it.get("role_id")
                if not rid or int(rid) in owned_role_ids:
                    continue
                price = int(it["price"])
                cur = str(it.get("currency") or "money")
                price_label = f"{price:,} гем." if cur == "gems" else format_money(price)
                opts.append(
                    discord.SelectOption(
                        label=f"{it['name']} — {price_label}"[:100],
                        value=str(int(rid)),
                        description=(it.get("description") or "Серверная роль")[:100],
                    )
                )
                if len(opts) >= 25:
                    break
            if opts:
                sel = discord.ui.Select(placeholder="Купить роль сервера...", options=opts, row=1)
                sel.callback = self._on_buy_role
                self.add_item(sel)

        elif self.category == "titles":
            unlocked = set(get_profile_state(user).get("unlocked_titles") or [])
            opts = [
                discord.SelectOption(
                    label=f"{meta['name']} — {format_money(meta['price'])}"[:100],
                    value=k,
                    description=meta["description"][:100],
                )
                for k, meta in TITLE_SHOP_ITEMS.items()
                if k not in unlocked
            ][:25]
            if opts:
                sel = discord.ui.Select(placeholder="Купить титул...", options=opts, row=1)
                sel.callback = self._on_buy_title
                self.add_item(sel)

        elif self.category == "themes":
            unlocked = set(get_profile_state(user).get("unlocked_themes") or [])
            opts = [
                discord.SelectOption(
                    label=f"{meta['name']} — {format_money(meta['price'])}"[:100],
                    value=k,
                    description=meta["description"][:100],
                )
                for k, meta in THEME_SHOP_ITEMS.items()
                if k not in unlocked
            ][:25]
            if opts:
                sel = discord.ui.Select(placeholder="Купить тему профиля...", options=opts, row=1)
                sel.callback = self._on_buy_theme
                self.add_item(sel)

        elif self.category == "houses":
            cur_hid = house_state(user).get("owned_house_id")
            cur_idx = HOUSE_ORDER.index(cur_hid) if cur_hid in HOUSE_ORDER else -1
            opts = [
                discord.SelectOption(
                    label=f"{HOUSE_TYPES[hid]['name']} — {format_money(HOUSE_TYPES[hid]['price'])}"[:100],
                    value=hid,
                    description=f"Комнат: {HOUSE_TYPES[hid]['rooms']} | GPU база: {HOUSE_TYPES[hid]['base_gpu_slots']}",
                )
                for i, hid in enumerate(HOUSE_ORDER)
                if i > cur_idx
            ][:25]
            if opts:
                sel = discord.ui.Select(placeholder="Купить дом...", options=opts, row=1)
                sel.callback = self._on_buy_house
                self.add_item(sel)

        elif self.category == "fishing":
            for sub, lbl in (("rods", "🎣 Удочки"), ("tackles", "🪝 Снасти"), ("baits", "🪱 Наживка"), ("zones", "🌊 Локации")):
                btn = discord.ui.Button(
                    label=lbl,
                    style=discord.ButtonStyle.success if self.fishing_subtab == sub else discord.ButtonStyle.secondary,
                    row=1,
                )
                btn.callback = self._make_fish_subtab_cb(sub)
                self.add_item(btn)

            fstate = ensure_fishing_state(user)
            if self.fishing_subtab == "rods":
                cur_rod = str(user.get("rod_level") or "none")
                cur_r_idx = ROD_ORDER.index(cur_rod) if cur_rod in ROD_ORDER else 0
                opts = [
                    discord.SelectOption(
                        label=f"{FISHING_RODS[rk]['name']} — {format_money(FISHING_RODS[rk]['price'])} + 💎{FISHING_RODS[rk]['gems']}"[:100],
                        value=rk,
                        description=f"Бонус ×{FISHING_RODS[rk]['bonus']}",
                    )
                    for i, rk in enumerate(ROD_ORDER)
                    if i > cur_r_idx
                ]
                if opts:
                    sel = discord.ui.Select(placeholder="Улучшить удочку...", options=opts, row=2)
                    sel.callback = self._on_buy_rod
                    self.add_item(sel)
            elif self.fishing_subtab == "tackles":
                owned_t = set(fstate["unlocked_tackles"])
                opts = [
                    discord.SelectOption(
                        label=f"{tm['name']} — {format_money(tm.get('price', 0))}"[:100],
                        value=tk,
                        description=f"Цена рыбы ×{tm.get('value_bonus', 1.0)}",
                    )
                    for tk, tm in FISHING_TACKLES.items()
                    if tk not in owned_t and int(tm.get("price", 0) or 0) > 0
                ][:25]
                if opts:
                    sel = discord.ui.Select(placeholder="Купить снасть...", options=opts, row=2)
                    sel.callback = self._on_buy_tackle
                    self.add_item(sel)
            elif self.fishing_subtab == "baits":
                rot = get_bait_shop_rotation(now)
                opts = [
                    discord.SelectOption(
                        label=f"{FISHING_BAITS[bk]['name']} (×{FISHING_BAITS[bk].get('bundle', 5)}) — {format_money(FISHING_BAITS[bk].get('price', 0))}"[:100],
                        value=bk,
                    )
                    for bk in rot
                    if bk in FISHING_BAITS
                ][:25]
                if opts:
                    sel = discord.ui.Select(placeholder="Купить набор наживки...", options=opts, row=2)
                    sel.callback = self._on_buy_bait
                    self.add_item(sel)
            elif self.fishing_subtab == "zones":
                owned_z = set(fstate["unlocked_zones"])
                opts = [
                    discord.SelectOption(
                        label=f"{zm['name']} — {format_money(zm.get('price', 0))}"[:100],
                        value=zk,
                        description=f"Ценность улова ×{zm.get('value_bonus', 1.0)}",
                    )
                    for zk, zm in FISHING_ZONES.items()
                    if zk not in owned_z and int(zm.get("price", 0) or 0) > 0
                ][:25]
                if opts:
                    sel = discord.ui.Select(placeholder="Открыть локацию...", options=opts, row=2)
                    sel.callback = self._on_buy_zone
                    self.add_item(sel)

        elif self.category == "garden":
            opts = [
                discord.SelectOption(
                    label=f"{GARDEN_CROPS[ck]['emoji']} Семена: {GARDEN_CROPS[ck]['name']} (×3) — {format_money(GARDEN_CROPS[ck]['price'] * 3)}"[:100],
                    value=f"seed:{ck}",
                    description=f"Рост: {GARDEN_CROPS[ck]['growth_hours']}ч | Урожай: {GARDEN_CROPS[ck]['yield_min']}-{GARDEN_CROPS[ck]['yield_max']} шт.",
                )
                for ck in GARDEN_CROPS
            ]
            cur_can = str(house_state(user).get("watering_can") or "none")
            for wkey, wm in WATERING_CANS.items():
                if wkey != cur_can:
                    opts.append(
                        discord.SelectOption(
                            label=f"{wm['emoji']} {wm['name']} — {format_money(wm['price'])}"[:100],
                            value=f"can:{wkey}",
                            description=f"Автополив хватает на {wm['water_interval_hours']}ч",
                        )
                    )
            sel = discord.ui.Select(placeholder="Купить семена или лейку...", options=opts[:25], row=1)
            sel.callback = self._on_buy_garden
            self.add_item(sel)

        elif self.category == "furniture":
            installed = house_state(user).get("furniture") or {}
            opts = [
                discord.SelectOption(
                    label=f"{FURNITURE_ITEMS[fk]['emoji']} {FURNITURE_ITEMS[fk]['name']} — {format_money(FURNITURE_ITEMS[fk]['price'])}"[:100],
                    value=fk,
                    description=FURNITURE_BUFFS[fk][:100],
                )
                for fk in FURNITURE_ORDER
                if not installed.get(fk)
            ]
            if opts:
                sel = discord.ui.Select(placeholder="Купить мебель для дома...", options=opts, row=1)
                sel.callback = self._on_buy_furniture
                self.add_item(sel)

        elif self.category == "utilities":
            b_shield = discord.ui.Button(label=f"🛡️ Щит на 24ч ({format_money(SHIELD_PRICE)})", style=discord.ButtonStyle.primary, row=1)
            b_shield.callback = self._on_buy_shield
            self.add_item(b_shield)
            auto_owned = bool(user.get("business_autocollect"))
            b_auto = discord.ui.Button(
                label="🤖 Автосбор уже открыт" if auto_owned else f"🤖 Открыть автосбор ({format_money(AUTOCOLLECT_UNLOCK_PRICE)})",
                style=discord.ButtonStyle.success,
                disabled=auto_owned,
                row=1,
            )
            b_auto.callback = self._on_buy_autocollect
            self.add_item(b_auto)

    def build_embed(self, user: dict[str, Any], actor: discord.abc.User) -> discord.Embed:
        wallet = int(user.get("balance", 0) or 0)
        gems = int(user.get("gems", 0) or 0)
        cat_label = next((lbl for cid, lbl, _ in SHOP_CATEGORIES if cid == self.category), "Магазин")
        footer = f"Баланс: {format_money(wallet)} • Гемы: 💎 {gems:,}"

        if self.category == "vip":
            cur = int(user.get("vip_level", 0) or 0)
            lines = [f"Текущий постоянный статус: **{format_vip_badge(cur)}**\n"]
            for lvl in (1, 2, 3, 4):
                m = VIP_LEVELS[lvl]
                tag = " ✅" if cur >= lvl else ""
                lines.append(
                    f"{m['emoji']} **{m['name_ru']}** — **💎 {m['cost']:,}**{tag}\n"
                    f"  Доход ×**{m['daily_bonus']}** • Перезарядка **-{int(m['cooldown_reduction']*100)}%**"
                )
            desc = "\n".join(lines)
        elif self.category == "exchange":
            desc = (
                f"• Купить гемы: **${MONEY_TO_GEM_COST:,}** → **💎 1**\n"
                f"• Продать гемы: **💎 1** → **${GEM_TO_MONEY_RATE:,}**\n\n"
                "Нажми кнопку ниже, чтобы указать точное количество."
            )
        elif self.category == "roles":
            owned_role_ids = {r.id for r in self.member.roles} if isinstance(self.member, discord.Member) else set()
            role_items = [it for it in self.role_shop_items if it.get("role_id")]
            if not role_items:
                desc = "Владелец ещё не добавил ни одной роли.\nНастройка: `/setting` -> **Магазин ролей**."
            else:
                lines = []
                guild = self.member.guild if isinstance(self.member, discord.Member) else None
                for it in role_items:
                    rid = int(it["role_id"])
                    price_str = f"{int(it['price']):,} гем." if it.get("currency") == "gems" else format_money(it["price"])
                    tag = "✅ Получено" if rid in owned_role_ids else f"**{price_str}**"
                    role_label = f"<@&{rid}>" if guild and guild.get_role(rid) else f"**{it['name']}**"
                    extra = f"\n  *{it['description']}*" if it.get("description") else ""
                    lines.append(f"• {role_label} — {tag}{extra}")
                desc = "\n".join(lines)
        elif self.category == "titles":
            unlocked = set(get_profile_state(user).get("unlocked_titles") or [])
            desc = "\n".join(
                f"• **{m['name']}** — {('✅ Куплено' if k in unlocked else format_money(m['price']))}\n  *{m['description']}*"
                for k, m in TITLE_SHOP_ITEMS.items()
            )
        elif self.category == "themes":
            unlocked = set(get_profile_state(user).get("unlocked_themes") or [])
            desc = "\n".join(
                f"• **{m['name']}** — {('✅ Куплено' if k in unlocked else format_money(m['price']))}\n  *{m['description']}*"
                for k, m in THEME_SHOP_ITEMS.items()
            )
        elif self.category == "houses":
            cur_hid = house_state(user).get("owned_house_id")
            cur_idx = HOUSE_ORDER.index(cur_hid) if cur_hid in HOUSE_ORDER else -1
            desc = "\n".join(
                f"• **{HOUSE_TYPES[hid]['name']}** — {('✅ Владеешь' if i <= cur_idx else format_money(HOUSE_TYPES[hid]['price']))}\n"
                f"  Комнат: `{HOUSE_TYPES[hid]['rooms']}` • Подвал до ур.`{HOUSE_TYPES[hid]['max_basement_level']}`"
                for i, hid in enumerate(HOUSE_ORDER)
            )
        elif self.category == "fishing":
            fstate = ensure_fishing_state(user)
            if self.fishing_subtab == "rods":
                cur_rod = str(user.get("rod_level") or "none")
                rod_lines: list[str] = []
                for rk in ROD_ORDER:
                    rod = FISHING_RODS[rk]
                    price_str = "✅" if rk == cur_rod else f"{format_money(rod['price'])} + 💎{rod['gems']}"
                    rod_lines.append(f"• **{rod['name']}** — {price_str} • Бонус ×{rod['bonus']}")
                desc = "\n".join(rod_lines)
            elif self.fishing_subtab == "tackles":
                desc = "\n".join(
                    f"• **{tm['name']}** — {('✅ Куплено' if tk in fstate['unlocked_tackles'] else format_money(tm.get('price', 0)))} • Цена ×{tm.get('value_bonus', 1.0)}"
                    for tk, tm in FISHING_TACKLES.items()
                )
            elif self.fishing_subtab == "baits":
                rot = get_bait_shop_rotation()
                desc = "Доступная наживка (обновляется каждые 2 часа):\n\n" + "\n".join(
                    f"• **{FISHING_BAITS[bk]['name']}** ×{FISHING_BAITS[bk].get('bundle', 5)} — **{format_money(FISHING_BAITS[bk].get('price', 0))}** (у тебя: `{fstate['bait_stock'].get(bk, 0)}`)"
                    for bk in rot
                    if bk in FISHING_BAITS
                )
            else:
                desc = "\n".join(
                    f"• **{zm['name']}** — {('✅ Открыта' if zk in fstate['unlocked_zones'] else format_money(zm.get('price', 0)))} • Коэф. ×{zm.get('value_bonus', 1.0)}"
                    for zk, zm in FISHING_ZONES.items()
                )
        elif self.category == "garden":
            cur_can = str(house_state(user).get("watering_can") or "none")
            lines = ["**Семена (набор ×3):**"]
            for cm in GARDEN_CROPS.values():
                lines.append(f"• {cm['emoji']} **{cm['name']}** — **{format_money(cm['price'] * 3)}** (рост {cm['growth_hours']}ч)")
            lines.append("\n**Лейки:**")
            for wk, wm in WATERING_CANS.items():
                st = "✅ Активна" if cur_can == wk else format_money(wm["price"])
                lines.append(f"• {wm['emoji']} **{wm['name']}** — {st} (полив на {wm['water_interval_hours']}ч)")
            desc = "\n".join(lines)
        elif self.category == "furniture":
            installed = house_state(user).get("furniture") or {}
            inv_codes = {
                str(it.get("code"))
                for it in get_general_items(user)
                if it.get("item_type") == "home_furniture" and int(it.get("quantity", 0) or 0) > 0
            }
            lines = []
            for fk in FURNITURE_ORDER:
                fm = FURNITURE_ITEMS[fk]
                if installed.get(fk):
                    st = "✅ Установлено в доме"
                elif fk in inv_codes:
                    st = "📦 В инвентаре (установи в `/house`)"
                else:
                    st = f"💰 **{format_money(fm['price'])}**"
                lines.append(f"{fm['emoji']} **{fm['name']}** — {st}\n  *{FURNITURE_BUFFS[fk]}*")
            desc = "\n\n".join(lines)
        else:
            desc = (
                f"• 🛡️ **Щит от краж (24ч)** — **{format_money(SHIELD_PRICE)}**\n"
                "  Блокирует следующую попытку `/steal` против тебя!\n\n"
                f"• 🤖 **Автосбор бизнесов** — **{format_money(AUTOCOLLECT_UNLOCK_PRICE)}**\n"
                "  Автоматически собирает прибыль бизнесов раз в 15 минут."
            )

        return make_embed(title=f"Магазин — {cat_label}", description=desc, color="primary", author=actor, footer=footer)

    async def refresh_shop(self, interaction: discord.Interaction) -> None:
        if isinstance(interaction.user, discord.Member):
            self.member = interaction.user
        if self.category == "roles" and self.guild_id:
            self.role_shop_items = await db.get_shop_items(self.guild_id)
        user = await db.get_user(self.user_id, self.guild_id)
        self._build_controls(user)
        embed = self.build_embed(user, interaction.user)
        if interaction.response.is_done() and self.message is not None:
            try:
                await self.message.edit(embed=embed, view=self)
                return
            except Exception:
                pass
        await self.update_message(interaction, embed=embed, view=self)

    async def _on_category_select(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            self.category = interaction.data["values"][0]
            if isinstance(interaction.user, discord.Member):
                self.member = interaction.user
            if self.category == "roles" and self.guild_id:
                self.role_shop_items = await db.get_shop_items(self.guild_id)
            user = await db.get_user(self.user_id, self.guild_id)
            self._build_controls(user)
            await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)

    async def _on_buy_role(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            if not interaction.guild or not isinstance(interaction.user, discord.Member):
                await interaction.response.send_message("Покупка ролей доступна только на сервере.", ephemeral=True)
                return

            try:
                role_id = int(interaction.data["values"][0])
            except (KeyError, IndexError, TypeError, ValueError):
                await interaction.response.send_message("Некорректный выбор роли.", ephemeral=True)
                return

            self.role_shop_items = await db.get_shop_items(self.guild_id)
            item = next((it for it in self.role_shop_items if int(it.get("role_id") or 0) == role_id), None)
            if item is None:
                await interaction.response.send_message("Эта роль больше не продаётся.", ephemeral=True)
                return

            role = interaction.guild.get_role(role_id)
            if role is None:
                await interaction.response.send_message("Роль не найдена на сервере.", ephemeral=True)
                return
            if role in interaction.user.roles:
                await interaction.response.send_message("У тебя уже есть эта роль.", ephemeral=True)
                return
            if interaction.guild.me and (not interaction.guild.me.guild_permissions.manage_roles or role >= interaction.guild.me.top_role):
                await interaction.response.send_message("Бот не может выдать эту роль (проверь права `Управление ролями` и позицию роли бота).", ephemeral=True)
                return

            price = int(item["price"])
            currency = str(item.get("currency") or "money")

            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                if currency == "gems":
                    cur_gems = int(user.get("gems", 0) or 0)
                    if cur_gems < price:
                        await interaction.response.send_message(f"Недостаточно гемов. Нужно 💎 {price:,}.", ephemeral=True)
                        return
                    user["gems"] = cur_gems - price
                    update_payload: dict[str, Any] = {"gems": user["gems"]}
                    rollback_payload: dict[str, Any] = {"gems": cur_gems}
                else:
                    wallet = int(user.get("balance", 0) or 0)
                    if wallet < price:
                        await interaction.response.send_message(f"Недостаточно средств. Нужно {format_money(price)}.", ephemeral=True)
                        return
                    user["balance"] = wallet - price
                    update_payload = {"balance": user["balance"]}
                    rollback_payload = {"balance": wallet}

                await db.update_user(self.user_id, self.guild_id, update_payload)
                try:
                    await interaction.user.add_roles(role, reason=f"Покупка роли в /shop ({self.user_id})")
                except Exception:
                    await db.update_user(self.user_id, self.guild_id, rollback_payload)
                    await interaction.response.send_message("Не удалось выдать роль в Discord — средства возвращены.", ephemeral=True)
                    return

            self.member = interaction.user
            await self.refresh_shop(interaction)
            await interaction.followup.send(f"Роль {role.mention} успешно куплена и выдана.", ephemeral=True)

    def _make_fish_subtab_cb(self, sub: str):
        async def cb(interaction: discord.Interaction) -> None:
            async with self._view_lock:
                self.fishing_subtab = sub
                user = await db.get_user(self.user_id, self.guild_id)
                self._build_controls(user)
                await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)
        return cb

    async def _on_ex_to_gems(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(CurrencyExchangeModal(self, "to_gems"))

    async def _on_ex_to_money(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(CurrencyExchangeModal(self, "to_money"))

    async def _on_buy_vip(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            lvl = int(interaction.data["values"][0])
            meta = VIP_LEVELS[lvl]
            cost = int(meta["cost"])
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                gems = int(user.get("gems", 0) or 0)
                if gems < cost:
                    await interaction.response.send_message(f"Недостаточно гемов! Нужно 💎 {cost:,}.", ephemeral=True)
                    return
                user["gems"] = gems - cost
                user["vip_level"] = lvl
                await db.update_user(self.user_id, self.guild_id, {"gems": user["gems"], "vip_level": lvl})
            await self.refresh_shop(interaction)
            await interaction.followup.send(f"⭐ Активирован **{meta['name_ru']}**!", ephemeral=True)

    async def _on_buy_title(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            key = interaction.data["values"][0]
            meta = TITLE_SHOP_ITEMS[key]
            price = int(meta["price"])
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                wallet = int(user.get("balance", 0) or 0)
                if wallet < price:
                    await interaction.response.send_message(f"Нужно {format_money(price)}.", ephemeral=True)
                    return
                user["balance"] = wallet - price
                unlock_title(user, key)
                await db.update_user(self.user_id, self.guild_id, {"balance": user["balance"], "game_stats": user["game_stats"]})
            await self.refresh_shop(interaction)
            await interaction.followup.send(f"🏷️ Куплен титул **{meta['name']}**! Выбери его в `/profile`.", ephemeral=True)

    async def _on_buy_theme(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            key = interaction.data["values"][0]
            meta = THEME_SHOP_ITEMS[key]
            price = int(meta["price"])
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                wallet = int(user.get("balance", 0) or 0)
                if wallet < price:
                    await interaction.response.send_message(f"Нужно {format_money(price)}.", ephemeral=True)
                    return
                user["balance"] = wallet - price
                unlock_theme(user, key)
                await db.update_user(self.user_id, self.guild_id, {"balance": user["balance"], "game_stats": user["game_stats"]})
            await self.refresh_shop(interaction)
            await interaction.followup.send(f"🎨 Куплена тема **{meta['name']}**! Активируй в `/profile`.", ephemeral=True)

    async def _on_buy_house(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            hid = interaction.data["values"][0]
            meta = HOUSE_TYPES[hid]
            price = int(meta["price"])
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                wallet = int(user.get("balance", 0) or 0)
                if wallet < price:
                    await interaction.response.send_message(f"Нужно {format_money(price)}.", ephemeral=True)
                    return
                user["balance"] = wallet - price
                state = house_state(user)
                state["owned_house_id"] = hid
                if not state.get("last_mining_collect"):
                    state["last_mining_collect"] = datetime.now(timezone.utc).isoformat()
                await db.update_user(self.user_id, self.guild_id, {"balance": user["balance"], "game_stats": user["game_stats"]})
                await db.sync_house_state(self.user_id, self.guild_id, user)
            await self.refresh_shop(interaction)
            await interaction.followup.send(f"🏡 Куплен дом **{meta['name']}**! Открой `/house`.", ephemeral=True)

    async def _on_buy_rod(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            rk = interaction.data["values"][0]
            rm = FISHING_RODS[rk]
            price, gcost = int(rm["price"]), int(rm["gems"])
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                wallet = int(user.get("balance", 0) or 0)
                gems = int(user.get("gems", 0) or 0)
                if wallet < price or gems < gcost:
                    await interaction.response.send_message(f"Нужно {format_money(price)} и 💎 {gcost}.", ephemeral=True)
                    return
                user["balance"] = wallet - price
                user["gems"] = gems - gcost
                user["rod_level"] = rk
                await db.update_user(self.user_id, self.guild_id, {"balance": user["balance"], "gems": user["gems"], "rod_level": rk})
            await self.refresh_shop(interaction)
            await interaction.followup.send(f"🎣 Куплена **{rm['name']}**!", ephemeral=True)

    async def _on_buy_tackle(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            tk = interaction.data["values"][0]
            tm = FISHING_TACKLES[tk]
            price = int(tm.get("price", 0) or 0)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                wallet = int(user.get("balance", 0) or 0)
                if wallet < price:
                    await interaction.response.send_message(f"Нужно {format_money(price)}.", ephemeral=True)
                    return
                user["balance"] = wallet - price
                fs = ensure_fishing_state(user)
                if tk not in fs["unlocked_tackles"]:
                    fs["unlocked_tackles"].append(tk)
                fs["equipped_tackle"] = tk
                await db.update_user(self.user_id, self.guild_id, {"balance": user["balance"], "game_stats": user["game_stats"]})
            await self.refresh_shop(interaction)
            await interaction.followup.send(f"🪝 Снасть **{tm['name']}** куплена и надета!", ephemeral=True)

    async def _on_buy_bait(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            bk = interaction.data["values"][0]
            bm = FISHING_BAITS[bk]
            price = int(bm.get("price", 0) or 0)
            bundle = int(bm.get("bundle", 5) or 5)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                wallet = int(user.get("balance", 0) or 0)
                if wallet < price:
                    await interaction.response.send_message(f"Нужно {format_money(price)}.", ephemeral=True)
                    return
                user["balance"] = wallet - price
                fs = ensure_fishing_state(user)
                fs["bait_stock"][bk] = int(fs["bait_stock"].get(bk, 0) or 0) + bundle
                fs["equipped_bait"] = bk
                await db.update_user(self.user_id, self.guild_id, {"balance": user["balance"], "game_stats": user["game_stats"]})
            await self.refresh_shop(interaction)
            await interaction.followup.send(f"🪱 Куплено: **{bm['name']} ×{bundle}**!", ephemeral=True)

    async def _on_buy_zone(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            zk = interaction.data["values"][0]
            zm = FISHING_ZONES[zk]
            price = int(zm.get("price", 0) or 0)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                wallet = int(user.get("balance", 0) or 0)
                if wallet < price:
                    await interaction.response.send_message(f"Нужно {format_money(price)}.", ephemeral=True)
                    return
                user["balance"] = wallet - price
                fs = ensure_fishing_state(user)
                if zk not in fs["unlocked_zones"]:
                    fs["unlocked_zones"].append(zk)
                fs["equipped_zone"] = zk
                await db.update_user(self.user_id, self.guild_id, {"balance": user["balance"], "game_stats": user["game_stats"]})
            await self.refresh_shop(interaction)
            await interaction.followup.send(f"🌊 Локация **{zm['name']}** открыта и выбрана!", ephemeral=True)

    async def _on_buy_garden(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            kind, code = interaction.data["values"][0].split(":", 1)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                wallet = int(user.get("balance", 0) or 0)
                if kind == "seed":
                    cm = GARDEN_CROPS[code]
                    price = int(cm["price"]) * 3
                    if wallet < price:
                        await interaction.response.send_message(f"Нужно {format_money(price)}.", ephemeral=True)
                        return
                    user["balance"] = wallet - price
                    add_general_item(
                        user,
                        item_type="seed",
                        code=code,
                        name=f"Семена: {cm['name']}",
                        description="Высаживаются в /house -> Сад.",
                        quantity=3,
                    )
                    msg = f"🌱 Куплено **3× Семена: {cm['name']}**!"
                else:
                    wm = WATERING_CANS[code]
                    price = int(wm["price"])
                    if wallet < price:
                        await interaction.response.send_message(f"Нужно {format_money(price)}.", ephemeral=True)
                        return
                    user["balance"] = wallet - price
                    house_state(user)["watering_can"] = code
                    msg = f"🚿 Установлена лейка: **{wm['name']}**!"
                await db.update_user(
                    self.user_id,
                    self.guild_id,
                    {"balance": user["balance"], "inventory": user["inventory"], "game_stats": user["game_stats"]},
                )
            await self.refresh_shop(interaction)
            await interaction.followup.send(msg, ephemeral=True)

    async def _on_buy_furniture(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            fk = interaction.data["values"][0]
            fm = FURNITURE_ITEMS[fk]
            price = int(fm["price"])
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                wallet = int(user.get("balance", 0) or 0)
                if wallet < price:
                    await interaction.response.send_message(f"Нужно {format_money(price)}.", ephemeral=True)
                    return
                user["balance"] = wallet - price
                st = house_state(user)
                if st.get("owned_house_id"):
                    st["furniture"][fk] = True
                    msg = f"🛋️ Куплено и сразу установлено в доме: **{fm['name']}**!"
                else:
                    add_general_item(
                        user,
                        item_type="home_furniture",
                        code=fk,
                        name=fm["name"],
                        description=FURNITURE_BUFFS[fk],
                        quantity=1,
                    )
                    msg = f"📦 Куплено в инвентарь: **{fm['name']}**! Установи после покупки дома."
                await db.update_user(
                    self.user_id,
                    self.guild_id,
                    {"balance": user["balance"], "inventory": user["inventory"], "game_stats": user["game_stats"]},
                )
            await self.refresh_shop(interaction)
            await interaction.followup.send(msg, ephemeral=True)

    async def _on_buy_shield(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                wallet = int(user.get("balance", 0) or 0)
                if wallet < SHIELD_PRICE:
                    await interaction.response.send_message(f"Нужно {format_money(SHIELD_PRICE)}.", ephemeral=True)
                    return
                user["balance"] = wallet - SHIELD_PRICE
                systems = user.setdefault("game_stats", {}).setdefault("_systems", {})
                grant_timed_buff(systems, "shield_until", timedelta(hours=24), now=now)
                await db.update_user(self.user_id, self.guild_id, {"balance": user["balance"], "game_stats": user["game_stats"]})
            await self.refresh_shop(interaction)
            await interaction.followup.send("🛡️ Щит от краж активирован на 24 часа!", ephemeral=True)

    async def _on_buy_autocollect(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                if user.get("business_autocollect"):
                    return
                wallet = int(user.get("balance", 0) or 0)
                if wallet < AUTOCOLLECT_UNLOCK_PRICE:
                    await interaction.response.send_message(f"Нужно {format_money(AUTOCOLLECT_UNLOCK_PRICE)}.", ephemeral=True)
                    return
                user["balance"] = wallet - AUTOCOLLECT_UNLOCK_PRICE
                user["business_autocollect"] = True
                await db.update_user(self.user_id, self.guild_id, {"balance": user["balance"], "business_autocollect": True})
            await self.refresh_shop(interaction)
            await interaction.followup.send("🤖 Модуль автосбора бизнесов куплен и включён!", ephemeral=True)


class ShopCog(commands.Cog, name="Shop"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="shop", description="Открыть единый магазин (VIP, роли, дома, рыбалка, сад, мебель)")
    async def shop(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return
        user = await db.get_user(interaction.user.id, interaction.guild_id)
        role_shop_items = await db.get_shop_items(interaction.guild_id) if interaction.guild_id else []
        member = interaction.user if isinstance(interaction.user, discord.Member) else None
        view = UnifiedShopView(
            interaction.user.id,
            interaction.guild_id or 0,
            user,
            role_shop_items=role_shop_items,
            member=member,
        )
        await safe_edit_original_response(interaction, embed=view.build_embed(user, interaction.user), view=view)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(ShopCog(bot))
