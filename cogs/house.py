from __future__ import annotations

from datetime import datetime, timedelta, timezone
import random
from typing import Any

import discord
from discord import app_commands, ui
from discord.ext import commands

from config import CRYPTO_TYPES
from core.house_data import (
    FURNITURE_BUFFS,
    FURNITURE_ITEMS,
    FURNITURE_ORDER,
    GARDEN_CROPS,
    GPU_MODELS,
    GPU_ORDER,
    HOUSE_ORDER,
    HOUSE_TYPES,
    TENANT_EVENTS,
    TENANT_TYPES,
    WATERING_CANS,
    calculate_house_net_worth,
    get_basement_upgrade_cost,
    get_garden_slot_count,
    get_house_basement_capacity,
    get_owned_house,
    get_wallet_bonus_multiplier,
    get_wallet_storage_hours,
    get_wallet_upgrade_cost,
    gpu_entry_id,
    gpu_entry_resale_price,
    has_furniture,
    house_index,
    house_state,
    is_plot_water_expired,
    refresh_garden_state,
)
from core.locks import get_user_lock
from core.modifiers import apply_cash_modifiers, get_effective_vip_level, parse_iso_datetime
from database import db
from inventory_system import add_general_item, consume_general_item, get_general_items
from ui.components import BaseView
from ui.theme import format_deadline_ts, format_money, make_embed, progress_bar
from utils import (
    add_xp_unlocked,
    check_channel,
    check_quest_progress_unlocked,
    get_crypto_price,
    get_random_crypto,
    safe_defer,
    safe_edit_original_response,
    send_wrong_channel_message,
)


def _generate_rental_offers(house_data: dict[str, Any], seed_key: str) -> list[dict[str, Any]]:
    rng = random.Random(seed_key)
    eligible = [
        t for t in TENANT_TYPES
        if int(house_data["rooms"]) >= int(t["min_rooms"]) and int(house_data["prestige"]) >= int(t["min_prestige"])
    ] or TENANT_TYPES[:2]
    offers: list[dict[str, Any]] = []
    base_hourly = max(250, int(house_data["price"] * 0.0018))
    for _ in range(3):
        tenant = rng.choice(eligible)
        hours = rng.choice(tenant["durations"])
        hourly = int(round(base_hourly * float(tenant["multiplier"])))
        offers.append(
            {
                "name": tenant["name"],
                "description": tenant["description"],
                "hours": int(hours),
                "total_payout": hourly * int(hours),
            }
        )
    return offers


def _compute_pending_crypto(user: dict[str, Any], now: datetime) -> tuple[dict[str, float], float]:
    state = house_state(user)
    gpus = state.get("installed_gpus") or []
    pending = {k: float(v or 0.0) for k, v in (state.get("pending_crypto") or {}).items()}
    if not gpus:
        return pending, 0.0

    last_dt = parse_iso_datetime(state.get("last_mining_collect"))
    if last_dt is None:
        return pending, 0.0

    wallet_lvl = int(state.get("wallet_level", 1) or 1)
    max_hours = float(get_wallet_storage_hours(wallet_lvl))
    elapsed_hours = min(max_hours, max(0.0, (now - last_dt).total_seconds() / 3600.0))
    if elapsed_hours <= 0.02:
        return pending, elapsed_hours

    hourly_usd_units = sum(float(GPU_MODELS.get(gpu_entry_id(g), {}).get("hourly_income", 0)) for g in gpus)
    if has_furniture(user, "gaming_chair"):
        hourly_usd_units *= 1.05
    hourly_usd_units *= get_wallet_bonus_multiplier(wallet_lvl)

    earned_usd = hourly_usd_units * elapsed_hours
    focus = str(state.get("crypto_focus") or "auto").upper()
    coin = focus if focus in CRYPTO_TYPES else get_random_crypto()
    price = max(0.01, get_crypto_price(coin))
    pending[coin] = round(pending.get(coin, 0.0) + earned_usd / price, 6)
    return pending, elapsed_hours


def _format_crypto_map(coins: dict[str, float]) -> str:
    parts = [
        f"**{sym}**: `{float(amt):,.6f}`"
        for sym, amt in coins.items()
        if float(amt or 0.0) > 0
    ]
    return " • ".join(parts) if parts else "Пусто"


class HouseView(BaseView):
    """Standard Embed + BaseView house management panel."""

    def __init__(self, user_id: int, guild_id: int, actor: discord.abc.User, user: dict[str, Any]):
        super().__init__(owner_id=user_id, timeout=240.0, wrong_owner_message="Этот дом принадлежит другому игроку.")
        self.user_id = user_id
        self.guild_id = guild_id
        self.actor = actor
        self.active_tab = "overview"
        self.selected_gpu_model = GPU_ORDER[0]
        self._embed: discord.Embed = discord.Embed()
        self._build(user)

    def build_embed(self) -> discord.Embed:
        return self._embed

    def _build(self, user: dict[str, Any]) -> None:
        self.clear_items()
        state = house_state(user)
        hid, hdata = get_owned_house(user)
        now = datetime.now(timezone.utc)
        vip = get_effective_vip_level(user, now=now)

        for tab_id, label in (
            ("overview", "Дом"),
            ("upgrades", "Улучшения"),
            ("crypto", "Крипта"),
            ("garden", "Сад"),
            ("rent", "Аренда"),
        ):
            btn = ui.Button(
                label=label,
                style=discord.ButtonStyle.primary if self.active_tab == tab_id else discord.ButtonStyle.secondary,
                row=0,
            )
            btn.callback = self._make_tab_cb(tab_id)
            self.add_item(btn)

        furn_btn = ui.Button(
            label="Мебель",
            style=discord.ButtonStyle.primary if self.active_tab == "furniture" else discord.ButtonStyle.secondary,
            row=1,
        )
        furn_btn.callback = self._make_tab_cb("furniture")
        self.add_item(furn_btn)

        footer_text = f"На руках: {format_money(user.get('balance', 0))}"

        if not hdata:
            starter = HOUSE_TYPES[HOUSE_ORDER[0]]
            embed = make_embed(
                title="Недвижимость — нет дома",
                description=(
                    "Купи свой первый дом, чтобы открыть **криптоподвал**, **сад**, **аренду** и **мебель**.\n\n"
                    f"Стартовый вариант: **{starter['name']}** — **{format_money(starter['price'])}**"
                ),
                color="info",
                author=self.actor,
                footer=footer_text,
            )
            buy_starter = ui.Button(
                label=f"Купить: {starter['name']} ({format_money(starter['price'])})"[:80],
                style=discord.ButtonStyle.success,
                row=1,
            )
            buy_starter.callback = self._on_buy_next_house
            self.add_item(buy_starter)
            self._embed = embed
            return

        if self.active_tab == "overview":
            gpus = state.get("installed_gpus") or []
            cap = get_house_basement_capacity(hdata, int(state.get("basement_level", 1)), vip)
            installed_furn = [
                FURNITURE_ITEMS[k]["name"]
                for k, v in (state.get("furniture") or {}).items()
                if v and k in FURNITURE_ITEMS
            ]
            refresh_garden_state(state, now)
            ready_plots = sum(1 for p in state["garden_plots"] if p.get("ready"))
            rental = state.get("active_rental")
            rent_line = (
                f"{rental['tenant_name']} (до {format_deadline_ts(parse_iso_datetime(rental['ends_at']))})"
                if isinstance(rental, dict)
                else "Свободен"
            )
            embed = make_embed(
                title=f"Недвижимость — {hdata['name']}",
                description=hdata["description"],
                color="primary",
                author=self.actor,
                footer=footer_text,
            )
            embed.add_field(
                name="Параметры",
                value=f"Оценка: **{format_money(calculate_house_net_worth(user))}**\nКомнат: **{hdata['rooms']}** • Престиж: **{hdata['prestige']}**",
                inline=True,
            )
            embed.add_field(
                name="Подвал GPU",
                value=f"Уровень: **{state['basement_level']}/{hdata['max_basement_level']}**\nКарт: `{len(gpus)}/{cap}`",
                inline=True,
            )
            embed.add_field(
                name="Сад и аренда",
                value=f"Грядок: `{len(state['garden_plots'])}` (готово `{ready_plots}`)\nАренда: {rent_line}",
                inline=False,
            )
            embed.add_field(
                name="Мебель",
                value=", ".join(installed_furn) if installed_furn else "Пусто",
                inline=False,
            )
            ref_b = ui.Button(label="Обновить", style=discord.ButtonStyle.secondary, row=1)
            ref_b.callback = self._on_refresh
            self.add_item(ref_b)
            self._embed = embed
            return

        if self.active_tab == "upgrades":
            next_idx = house_index(hid) + 1
            if next_idx < len(HOUSE_ORDER):
                nh = HOUSE_TYPES[HOUSE_ORDER[next_idx]]
                move_txt = (
                    f"**{nh['name']}** — {format_money(nh['price'])}\n"
                    f"Комнат: `{nh['rooms']}` • Грядок: `{get_garden_slot_count(HOUSE_ORDER[next_idx])}`"
                )
                up_h_btn = ui.Button(
                    label=f"Переезд: {nh['name']}"[:80],
                    style=discord.ButtonStyle.success,
                    row=1,
                )
                up_h_btn.callback = self._on_buy_next_house
                self.add_item(up_h_btn)
            else:
                move_txt = "Достигнут максимальный дом (Особняк)."

            cur_b = int(state.get("basement_level", 1) or 1)
            max_b = int(hdata["max_basement_level"])
            cur_w = int(state.get("wallet_level", 1) or 1)
            b_cost = get_basement_upgrade_cost(hdata, cur_b, vip)
            w_cost = get_wallet_upgrade_cost(cur_w)
            cap = get_house_basement_capacity(hdata, cur_b, vip)

            embed = make_embed(
                title=f"Улучшения — {hdata['name']}",
                color="gold",
                author=self.actor,
                footer=footer_text,
            )
            embed.add_field(name="Переезд", value=move_txt, inline=False)
            embed.add_field(
                name="Подвал",
                value=f"Уровень: `{cur_b}/{max_b}` • Слотов GPU: **{cap}**\nАпгрейд: {format_money(b_cost) if cur_b < max_b else 'Макс.'}",
                inline=True,
            )
            embed.add_field(
                name="Криптокошелёк",
                value=f"Уровень: `{cur_w}/5` • Буфер: **{get_wallet_storage_hours(cur_w)}ч**\nБонус: **+{(cur_w - 1) * 8}%** • Цена: {format_money(w_cost) if cur_w < 5 else 'Макс.'}",
                inline=True,
            )

            b_btn = ui.Button(
                label=f"Подвал +1 ({format_money(b_cost)})" if cur_b < max_b else "Подвал макс.",
                style=discord.ButtonStyle.primary,
                disabled=(cur_b >= max_b),
                row=1,
            )
            b_btn.callback = self._on_upgrade_basement
            w_btn = ui.Button(
                label=f"Кошелёк +1 ({format_money(w_cost)})" if cur_w < 5 else "Кошелёк макс.",
                style=discord.ButtonStyle.primary,
                disabled=(cur_w >= 5),
                row=1,
            )
            w_btn.callback = self._on_upgrade_wallet
            self.add_item(b_btn)
            self.add_item(w_btn)
            self._embed = embed
            return

        if self.active_tab == "crypto":
            gpus = state.get("installed_gpus") or []
            cap = get_house_basement_capacity(hdata, int(state.get("basement_level", 1)), vip)
            pending_snap, elapsed = _compute_pending_crypto(user, now)
            hourly_units = sum(int(GPU_MODELS.get(gpu_entry_id(g), {}).get("hourly_income", 0)) for g in gpus)
            if has_furniture(user, "gaming_chair"):
                hourly_units = int(round(hourly_units * 1.05))
            hourly_units = int(round(hourly_units * get_wallet_bonus_multiplier(int(state.get("wallet_level", 1) or 1))))

            embed = make_embed(
                title=f"Криптоподвал — {len(gpus)}/{cap} GPU",
                color="purple",
                author=self.actor,
                footer=footer_text,
            )
            embed.add_field(
                name="Ферма",
                value=f"Мощность: **{format_money(hourly_units)}/ч**\nФокус: **{str(state.get('crypto_focus', 'auto')).upper()}** • Накоплено за `{elapsed:.1f}ч`",
                inline=False,
            )
            embed.add_field(name="К сбору", value=_format_crypto_map(pending_snap), inline=True)
            embed.add_field(name="Криптокошелёк", value=_format_crypto_map(user.get("crypto") or {}), inline=True)

            col_b = ui.Button(label="Собрать", style=discord.ButtonStyle.success, row=1)
            col_b.callback = self._on_collect_crypto
            sell_c_b = ui.Button(label="Продать монеты", style=discord.ButtonStyle.primary, row=1)
            sell_c_b.callback = self._on_sell_all_crypto
            buy_g_b = ui.Button(
                label=f"+GPU ({format_money(GPU_MODELS[self.selected_gpu_model]['price'])})"[:80],
                style=discord.ButtonStyle.success,
                row=1,
            )
            buy_g_b.callback = self._on_buy_gpu
            sell_g_b = ui.Button(
                label="Продать GPU",
                style=discord.ButtonStyle.danger,
                disabled=(len(gpus) == 0),
                row=1,
            )
            sell_g_b.callback = self._on_sell_last_gpu
            self.add_item(col_b)
            self.add_item(sell_c_b)
            self.add_item(buy_g_b)
            self.add_item(sell_g_b)

            gpu_opts = [
                discord.SelectOption(
                    label=f"{GPU_MODELS[gid]['name']} — {format_money(GPU_MODELS[gid]['price'])}"[:100],
                    value=gid,
                    description=f"+${GPU_MODELS[gid]['hourly_income']:,}/ч",
                    default=(gid == self.selected_gpu_model),
                )
                for gid in GPU_ORDER
            ]
            g_sel = ui.Select(placeholder="Выбрать модель GPU для установки...", options=gpu_opts, row=2)
            g_sel.callback = self._on_gpu_select
            self.add_item(g_sel)

            focus_opts = [
                discord.SelectOption(label="Авто (случайная монета)", value="auto", default=(state.get("crypto_focus") == "auto")),
            ] + [
                discord.SelectOption(label=f"{m['name']} ({s})", value=s, default=(str(state.get("crypto_focus")).upper() == s))
                for s, m in CRYPTO_TYPES.items()
            ]
            f_sel = ui.Select(placeholder="Выбрать целевую монету...", options=focus_opts, row=3)
            f_sel.callback = self._on_focus_select
            self.add_item(f_sel)
            self._embed = embed
            return

        if self.active_tab == "garden":
            refresh_garden_state(state, now)
            can_key = str(state.get("watering_can") or "none")
            can_name = WATERING_CANS[can_key]["name"] if can_key in WATERING_CANS else "Ведро (4ч)"
            lines: list[str] = []
            for idx, plot in enumerate(state["garden_plots"], start=1):
                crop_code = plot.get("crop")
                if not crop_code:
                    lines.append(f"`#{idx:02d}` Пусто")
                elif plot.get("ready"):
                    c = GARDEN_CROPS[crop_code]
                    lines.append(f"`#{idx:02d}` **{c['name']}** — готово к сбору")
                else:
                    c = GARDEN_CROPS[crop_code]
                    tgt = int(c["growth_hours"]) * 3600
                    prog = float(plot.get("progress_seconds") or 0.0)
                    dry = " • нужна вода" if is_plot_water_expired(plot, state, now) else " • полито"
                    lines.append(f"`#{idx:02d}` {c['name']} {progress_bar(prog, tgt, length=6)}{dry}")

            embed = make_embed(
                title=f"Сад — {can_name}",
                description="\n".join(lines),
                color="success",
                author=self.actor,
                footer=footer_text,
            )
            w_b = ui.Button(label="Полить все", style=discord.ButtonStyle.primary, row=1)
            w_b.callback = self._on_water_garden
            h_b = ui.Button(label="Собрать урожай", style=discord.ButtonStyle.success, row=1)
            h_b.callback = self._on_harvest_garden
            self.add_item(w_b)
            self.add_item(h_b)

            seed_items = [
                it for it in get_general_items(user)
                if it.get("item_type") == "seed" and int(it.get("quantity", 0) or 0) > 0
            ]
            if seed_items:
                s_sel = ui.Select(
                    placeholder="Посадить семена...",
                    options=[
                        discord.SelectOption(label=f"{it['name']} (×{it['quantity']})"[:100], value=str(it["code"]))
                        for it in seed_items[:25]
                    ],
                    row=2,
                )
                s_sel.callback = self._on_plant_seed
                self.add_item(s_sel)
            self._embed = embed
            return

        if self.active_tab == "rent":
            rental = state.get("active_rental")
            if isinstance(rental, dict):
                end_dt = parse_iso_datetime(rental["ends_at"])
                embed = make_embed(
                    title="Аренда недвижимости",
                    description=f"Жилец: **{rental['tenant_name']}**\nВыплата: **{format_money(rental['payout'])}**\nЗавершение: {format_deadline_ts(end_dt)}",
                    color="info",
                    author=self.actor,
                    footer=footer_text,
                )
                c_b = ui.Button(label="Забрать аренду", style=discord.ButtonStyle.success, row=1)
                c_b.callback = self._on_claim_rent
                self.add_item(c_b)
            else:
                offers = state.get("rental_offers") or _generate_rental_offers(hdata, f"{self.user_id}:{int(now.timestamp() // 10800)}")
                state["rental_offers"] = offers
                lines = [
                    f"• **{o['name']}** ({o['hours']}ч) — **{format_money(o['total_payout'])}** — {o['description']}"
                    for o in offers
                ]
                embed = make_embed(
                    title="Аренда недвижимости",
                    description="\n".join(lines),
                    color="info",
                    author=self.actor,
                    footer=footer_text,
                )
                for idx, offer in enumerate(offers[:3]):
                    rb = ui.Button(
                        label=f"{offer['name']} ({offer['hours']}ч)"[:80],
                        style=discord.ButtonStyle.success,
                        row=1,
                    )
                    rb.callback = self._make_rent_cb(idx)
                    self.add_item(rb)
            self._embed = embed
            return

        # furniture
        installed_furniture = state.get("furniture") or {}
        owned_inv = {
            str(it.get("code")): it
            for it in get_general_items(user)
            if it.get("item_type") == "home_furniture" and int(it.get("quantity", 0) or 0) > 0
        }
        lines = []
        for fkey in FURNITURE_ORDER:
            fm = FURNITURE_ITEMS[fkey]
            st = "Установлено" if installed_furniture.get(fkey) else ("В инвентаре" if fkey in owned_inv else format_money(fm["price"]))
            lines.append(f"**{fm['name']}** — {st}\n{FURNITURE_BUFFS[fkey]}")
            if installed_furniture.get(fkey):
                fb = ui.Button(label=f"{fm['name']} (установлено)"[:80], style=discord.ButtonStyle.secondary, disabled=True, row=1)
            elif fkey in owned_inv:
                fb = ui.Button(label=f"Поставить: {fm['name']}"[:80], style=discord.ButtonStyle.success, row=1)
                fb.callback = self._make_install_furniture_cb(fkey)
            else:
                fb = ui.Button(label=f"{fm['name']} ({format_money(fm['price'])})"[:80], style=discord.ButtonStyle.primary, row=1)
                fb.callback = self._make_buy_install_furniture_cb(fkey)
            self.add_item(fb)

        self._embed = make_embed(
            title="Мебель и обустройство",
            description="\n\n".join(lines),
            color="primary",
            author=self.actor,
            footer=footer_text,
        )

    async def _persist_and_refresh(self, interaction: discord.Interaction, user: dict[str, Any], *, toast: str | None = None) -> None:
        await db.update_user(
            self.user_id,
            self.guild_id,
            {
                "balance": user["balance"],
                "crypto": user["crypto"],
                "total_earned": user["total_earned"],
                "xp": user["xp"],
                "level": user["level"],
                "rank": user["rank"],
                "inventory": user["inventory"],
                "quests": user.get("quests"),
                "daily_quests": user.get("daily_quests"),
                "weekly_quests": user.get("weekly_quests"),
                "game_stats": user.get("game_stats"),
            },
        )
        await db.sync_house_state(self.user_id, self.guild_id, user)
        self._build(user)
        await self.update_message(interaction, embed=self.build_embed(), view=self)
        if toast:
            await interaction.followup.send(toast, ephemeral=True)

    def _make_tab_cb(self, tab_id: str):
        async def cb(interaction: discord.Interaction) -> None:
            async with self._view_lock:
                self.active_tab = tab_id
                user = await db.get_user(self.user_id, self.guild_id)
                self._build(user)
                await self.update_message(interaction, embed=self.build_embed(), view=self)
        return cb

    async def _on_refresh(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            user = await db.get_user(self.user_id, self.guild_id)
            self._build(user)
            await self.update_message(interaction, embed=self.build_embed(), view=self)

    async def _on_buy_next_house(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                state = house_state(user)
                hid, _ = get_owned_house(user)
                next_idx = house_index(hid) + 1
                if next_idx >= len(HOUSE_ORDER):
                    await interaction.response.send_message("У тебя уже максимальный дом.", ephemeral=True)
                    return
                next_id = HOUSE_ORDER[next_idx]
                next_meta = HOUSE_TYPES[next_id]
                price = int(next_meta["price"])
                wallet = int(user.get("balance", 0) or 0)
                if wallet < price:
                    await interaction.response.send_message(f"Нужно {format_money(price)}.", ephemeral=True)
                    return
                user["balance"] = wallet - price
                state["owned_house_id"] = next_id
                state["last_mining_collect"] = state.get("last_mining_collect") or now.isoformat()
                refresh_garden_state(state, now)
                add_xp_unlocked(user, 100, now=now)
                await self._persist_and_refresh(interaction, user, toast=f"Куплен дом: **{next_meta['name']}**.")

    async def _on_upgrade_basement(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                state = house_state(user)
                _, hdata = get_owned_house(user)
                if not hdata:
                    return
                cur = int(state.get("basement_level", 1) or 1)
                if cur >= int(hdata["max_basement_level"]):
                    await interaction.response.send_message("Достигнут предел подвала для этого дома.", ephemeral=True)
                    return
                cost = get_basement_upgrade_cost(hdata, cur, get_effective_vip_level(user, now=now))
                wallet = int(user.get("balance", 0) or 0)
                if wallet < cost:
                    await interaction.response.send_message(f"Нужно {format_money(cost)}.", ephemeral=True)
                    return
                user["balance"] = wallet - cost
                state["basement_level"] = cur + 1
                await self._persist_and_refresh(interaction, user, toast=f"Подвал улучшен до **ур. {cur + 1}**.")

    async def _on_upgrade_wallet(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                state = house_state(user)
                cur = int(state.get("wallet_level", 1) or 1)
                if cur >= 5:
                    return
                cost = get_wallet_upgrade_cost(cur)
                wallet = int(user.get("balance", 0) or 0)
                if wallet < cost:
                    await interaction.response.send_message(f"Нужно {format_money(cost)}.", ephemeral=True)
                    return
                user["balance"] = wallet - cost
                state["wallet_level"] = cur + 1
                await self._persist_and_refresh(interaction, user, toast=f"Кошелёк улучшен до **ур. {cur + 1}**.")

    async def _on_gpu_select(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            self.selected_gpu_model = interaction.data["values"][0]
            user = await db.get_user(self.user_id, self.guild_id)
            self._build(user)
            await self.update_message(interaction, embed=self.build_embed(), view=self)

    async def _on_focus_select(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            chosen = interaction.data["values"][0]
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                house_state(user)["crypto_focus"] = chosen
                await self._persist_and_refresh(interaction, user)

    async def _on_buy_gpu(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                state = house_state(user)
                _, hdata = get_owned_house(user)
                if not hdata:
                    return
                cap = get_house_basement_capacity(hdata, int(state.get("basement_level", 1)), get_effective_vip_level(user, now=now))
                if len(state["installed_gpus"]) >= cap:
                    await interaction.response.send_message("Подвал заполнен. Улучши подвал во вкладке `Улучшения`.", ephemeral=True)
                    return
                model = GPU_MODELS[self.selected_gpu_model]
                price = int(model["price"])
                wallet = int(user.get("balance", 0) or 0)
                if wallet < price:
                    await interaction.response.send_message(f"Нужно {format_money(price)}.", ephemeral=True)
                    return
                user["balance"] = wallet - price
                state["last_mining_collect"] = state.get("last_mining_collect") or now.isoformat()
                state["installed_gpus"].append({"id": self.selected_gpu_model, "price": price, "bought_at": now.isoformat()})
                await self._persist_and_refresh(interaction, user, toast=f"Установлена **{model['name']}**.")

    async def _on_sell_last_gpu(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                state = house_state(user)
                gpus = state.get("installed_gpus") or []
                if not gpus:
                    return
                removed = gpus.pop()
                resale = gpu_entry_resale_price(removed)
                user["balance"] = int(user.get("balance", 0) or 0) + resale
                await self._persist_and_refresh(interaction, user, toast=f"Продана видеокарта за **{format_money(resale)}**.")

    async def _on_collect_crypto(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                state = house_state(user)
                pending, _ = _compute_pending_crypto(user, now)
                if not any(float(v or 0) > 0 for v in pending.values()):
                    await interaction.response.send_message("Подвал ещё не накопил монеты.", ephemeral=True)
                    return
                wallet_crypto = user.setdefault("crypto", {})
                for sym, amt in pending.items():
                    if amt > 0:
                        wallet_crypto[sym] = round(float(wallet_crypto.get(sym, 0.0) or 0.0) + amt, 6)
                state["pending_crypto"] = {}
                state["last_mining_collect"] = now.isoformat()
                check_quest_progress_unlocked(user, "mine", 1, now=now)
                add_xp_unlocked(user, 25, now=now)
                await self._persist_and_refresh(interaction, user, toast="Добытая крипта зачислена в криптокошелёк.")

    async def _on_sell_all_crypto(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                total_usd = sum(
                    int(round(float(amt) * get_crypto_price(sym)))
                    for sym, amt in (user.get("crypto") or {}).items()
                    if float(amt or 0.0) > 0 and sym in CRYPTO_TYPES
                )
                if total_usd <= 0:
                    await interaction.response.send_message("Криптокошелёк пуст.", ephemeral=True)
                    return
                final = apply_cash_modifiers(user, total_usd, apply_money_buff=True, now=now)["final"]
                user["crypto"] = {}
                user["balance"] = int(user.get("balance", 0) or 0) + final
                user["total_earned"] = int(user.get("total_earned", 0) or 0) + final
                check_quest_progress_unlocked(user, "earn", final, now=now)
                await self._persist_and_refresh(interaction, user, toast=f"Продано на **{format_money(final)}**.")

    async def _on_water_garden(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                state = house_state(user)
                refresh_garden_state(state, now)
                watered = 0
                for plot in state["garden_plots"]:
                    if plot.get("crop") and not plot.get("ready"):
                        plot["watered_at"] = now.isoformat()
                        watered += 1
                if watered == 0:
                    await interaction.response.send_message("Нет грядок для полива.", ephemeral=True)
                    return
                await self._persist_and_refresh(interaction, user, toast=f"Полито грядок: **{watered}**.")

    async def _on_plant_seed(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            crop_code = interaction.data["values"][0]
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                state = house_state(user)
                refresh_garden_state(state, now)
                empty = next((p for p in state["garden_plots"] if not p.get("crop")), None)
                if empty is None:
                    await interaction.response.send_message("Все грядки заняты.", ephemeral=True)
                    return
                if not consume_general_item(user, item_type="seed", code=crop_code, quantity=1):
                    await interaction.response.send_message("Семена закончились. Купи их в `/shop`.", ephemeral=True)
                    return
                empty.update({"crop": crop_code, "planted_at": now.isoformat(), "watered_at": now.isoformat(), "progress_seconds": 0.0, "ready": False})
                await self._persist_and_refresh(interaction, user, toast=f"Посажено: **{GARDEN_CROPS[crop_code]['name']}**.")

    async def _on_harvest_garden(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                state = house_state(user)
                refresh_garden_state(state, now)
                harvested: list[str] = []
                for idx, plot in enumerate(state["garden_plots"]):
                    crop_code = plot.get("crop")
                    if not crop_code or not plot.get("ready"):
                        continue
                    crop = GARDEN_CROPS[crop_code]
                    qty = random.randint(int(crop["yield_min"]), int(crop["yield_max"]))
                    add_general_item(
                        user,
                        item_type="harvest",
                        code=crop_code,
                        name=crop["name"],
                        description="Урожай из сада (/inventory).",
                        quantity=qty,
                        payload={"crop_code": crop_code},
                    )
                    harvested.append(f"{crop['name']} ×{qty}")
                    state["garden_plots"][idx] = {"crop": None, "planted_at": None, "watered_at": None, "progress_seconds": 0.0, "ready": False}
                if not harvested:
                    await interaction.response.send_message("Созревшего урожая пока нет.", ephemeral=True)
                    return
                add_xp_unlocked(user, 25 * len(harvested), now=now)
                await self._persist_and_refresh(interaction, user, toast="Собрано: " + ", ".join(harvested))

    def _make_rent_cb(self, offer_idx: int):
        async def cb(interaction: discord.Interaction) -> None:
            async with self._view_lock:
                now = datetime.now(timezone.utc)
                async with get_user_lock(self.user_id):
                    user = await db.get_user(self.user_id, self.guild_id)
                    state = house_state(user)
                    _, hdata = get_owned_house(user)
                    if not hdata or isinstance(state.get("active_rental"), dict):
                        return
                    offers = state.get("rental_offers") or _generate_rental_offers(hdata, f"{self.user_id}:{int(now.timestamp() // 10800)}")
                    chosen = offers[offer_idx]
                    state["active_rental"] = {
                        "tenant_name": chosen["name"],
                        "hours": int(chosen["hours"]),
                        "payout": int(chosen["total_payout"]),
                        "ends_at": (now + timedelta(hours=int(chosen["hours"]))).isoformat(),
                    }
                    state["rental_offers"] = []
                    await self._persist_and_refresh(interaction, user, toast=f"Дом сдан жильцу **{chosen['name']}**.")
        return cb

    async def _on_claim_rent(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                state = house_state(user)
                rental = state.get("active_rental")
                if not isinstance(rental, dict):
                    return
                end_dt = parse_iso_datetime(rental["ends_at"])
                if end_dt and now < end_dt:
                    await interaction.response.send_message(f"Аренда завершится {format_deadline_ts(end_dt)}.", ephemeral=True)
                    return
                base_pay = int(rental.get("payout", 0) or 0)
                if has_furniture(user, "plasma_tv"):
                    base_pay = int(round(base_pay * 1.08))
                event_note = ""
                if random.random() < 0.45:
                    pool = TENANT_EVENTS["positive"] if random.random() < 0.7 else TENANT_EVENTS["negative"]
                    ev = random.choice(pool)
                    base_pay = int(round(base_pay * float(ev["multiplier"])))
                    event_note = f"\nЖильцы {ev['name']}."
                final = apply_cash_modifiers(user, base_pay, apply_money_buff=True, now=now)["final"]
                user["balance"] = int(user.get("balance", 0) or 0) + final
                user["total_earned"] = int(user.get("total_earned", 0) or 0) + final
                state["rental_total_earned"] = int(state.get("rental_total_earned", 0) or 0) + final
                state["active_rental"] = None
                check_quest_progress_unlocked(user, "rent", 1, now=now)
                check_quest_progress_unlocked(user, "earn", final, now=now)
                xp_res = add_xp_unlocked(user, 40, now=now)
                await self._persist_and_refresh(interaction, user, toast=f"Собрано с аренды: **{format_money(final)}** (+**{xp_res['gained']} XP**).{event_note}")

    def _make_install_furniture_cb(self, fkey: str):
        async def cb(interaction: discord.Interaction) -> None:
            async with self._view_lock:
                async with get_user_lock(self.user_id):
                    user = await db.get_user(self.user_id, self.guild_id)
                    state = house_state(user)
                    if state["furniture"].get(fkey) or not consume_general_item(user, item_type="home_furniture", code=fkey, quantity=1):
                        return
                    state["furniture"][fkey] = True
                    await self._persist_and_refresh(interaction, user, toast=f"Установлено: **{FURNITURE_ITEMS[fkey]['name']}**.")
        return cb

    def _make_buy_install_furniture_cb(self, fkey: str):
        async def cb(interaction: discord.Interaction) -> None:
            async with self._view_lock:
                fm = FURNITURE_ITEMS[fkey]
                price = int(fm["price"])
                async with get_user_lock(self.user_id):
                    user = await db.get_user(self.user_id, self.guild_id)
                    state = house_state(user)
                    if state["furniture"].get(fkey):
                        return
                    wallet = int(user.get("balance", 0) or 0)
                    if wallet < price:
                        await interaction.response.send_message(f"Нужно {format_money(price)}.", ephemeral=True)
                        return
                    user["balance"] = wallet - price
                    state["furniture"][fkey] = True
                    await self._persist_and_refresh(interaction, user, toast=f"Куплено и установлено: **{fm['name']}**.")
        return cb


HouseV2View = HouseView


class HouseCog(commands.Cog, name="House"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="house", description="Дом, улучшения, криптоподвал, сад, аренда и мебель")
    async def house(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            house_state(user)
        view = HouseView(interaction.user.id, interaction.guild_id or 0, interaction.user, user)
        if await safe_edit_original_response(interaction, embed=view.build_embed(), view=view):
            try:
                view.message = await interaction.original_response()
            except Exception:
                pass


async def setup(bot: commands.Bot):
    await bot.add_cog(HouseCog(bot))
