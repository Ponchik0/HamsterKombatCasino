from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import BUSINESSES
from core.database import db
from core.locks import get_user_lock
from core.modifiers import apply_cash_modifiers, get_effective_vip_level, parse_iso_datetime
from ui.components import BaseView
from ui.theme import format_money, make_embed
from utils import (
    add_xp_unlocked,
    check_channel,
    check_quest_progress_unlocked,
    get_business_autocollect_state,
    normalize_businesses,
    process_business_autocollect,
    safe_defer,
    safe_edit_original_response,
    send_wrong_channel_message,
)

PAGE_SIZE = 5


class BusinessMarketView(BaseView):
    def __init__(self, user_id: int, guild_id: int):
        super().__init__(owner_id=user_id, timeout=180.0, wrong_owner_message="Этот каталог открыт не для тебя.")
        self.user_id = user_id
        self.guild_id = guild_id
        self.page = 0
        self.all_ids = sorted(BUSINESSES.keys())
        self.max_page = max(0, (len(self.all_ids) - 1) // PAGE_SIZE)
        self._build_controls()

    def _page_slice(self) -> list[int]:
        start = self.page * PAGE_SIZE
        return self.all_ids[start:start + PAGE_SIZE]

    def _build_controls(self) -> None:
        self.clear_items()
        opts = [
            discord.SelectOption(
                label=f"#{bid} {BUSINESSES[bid]['name']} — {format_money(BUSINESSES[bid]['cost'])}"[:100],
                value=str(bid),
                description=f"Доход: {format_money(BUSINESSES[bid]['income'])} раз в {BUSINESSES[bid]['time']}ч",
            )
            for bid in self._page_slice()
        ]
        sel = discord.ui.Select(placeholder="Купить бизнес с этой страницы...", options=opts, row=0)
        sel.callback = self._on_buy_select
        self.add_item(sel)

        prev_btn = discord.ui.Button(label="Назад", style=discord.ButtonStyle.secondary, disabled=(self.page <= 0), row=1)
        prev_btn.callback = self._on_prev
        self.add_item(prev_btn)

        ind_btn = discord.ui.Button(label=f"{self.page + 1} / {self.max_page + 1}", style=discord.ButtonStyle.secondary, disabled=True, row=1)
        self.add_item(ind_btn)

        next_btn = discord.ui.Button(label="Вперёд", style=discord.ButtonStyle.secondary, disabled=(self.page >= self.max_page), row=1)
        next_btn.callback = self._on_next
        self.add_item(next_btn)

    def build_embed(self, user: dict[str, Any], actor: discord.abc.User) -> discord.Embed:
        owned = normalize_businesses(user.get("businesses"))
        lines: list[str] = []
        for bid in self._page_slice():
            b = BUSINESSES[bid]
            cnt = owned.get(str(bid), 0)
            uniq = " • `Уникальный`" if b.get("unique") else ""
            lines.append(
                f"**#{bid} {b['name']}**{uniq}\n"
                f"Цена: **{format_money(b['cost'])}** • Доход: **{format_money(b['income'])} / {b['time']}ч** • У тебя: **{cnt}**"
            )
        return make_embed(
            title="🏢 Биржа бизнесов",
            description="\n\n".join(lines),
            color="primary",
            author=actor,
            footer=f"На руках: {format_money(user.get('balance', 0))} • Управление: /mybusinesses",
        )

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            self.page = max(0, self.page - 1)
            self._build_controls()
            user = await db.get_user(self.user_id, self.guild_id)
            await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)

    async def _on_next(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            self.page = min(self.max_page, self.page + 1)
            self._build_controls()
            user = await db.get_user(self.user_id, self.guild_id)
            await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)

    async def _on_buy_select(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            bid = int(interaction.data["values"][0])
            meta = BUSINESSES[bid]
            cost = int(meta["cost"])
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                owned = normalize_businesses(user.get("businesses"))
                if meta.get("unique") and owned.get(str(bid), 0) >= 1:
                    await interaction.response.send_message(f"Бизнес **{meta['name']}** уникальный — нельзя купить второй!", ephemeral=True)
                    return
                wallet = int(user.get("balance", 0) or 0)
                if wallet < cost:
                    await interaction.response.send_message(f"Недостаточно средств! Нужно {format_money(cost)}.", ephemeral=True)
                    return
                user["balance"] = wallet - cost
                owned[str(bid)] = owned.get(str(bid), 0) + 1
                user["businesses"] = owned
                timers = user.setdefault("game_stats", {}).setdefault("_systems", {}).setdefault("business_timers", {})
                if isinstance(timers, dict):
                    timers.setdefault(str(bid), now.isoformat())
                check_quest_progress_unlocked(user, "business", 1, now=now)
                add_xp_unlocked(user, 50, now=now)
                await db.update_user(
                    self.user_id,
                    self.guild_id,
                    {
                        "balance": user["balance"],
                        "businesses": user["businesses"],
                        "xp": user["xp"],
                        "level": user["level"],
                        "rank": user["rank"],
                        "quests": user.get("quests"),
                        "daily_quests": user.get("daily_quests"),
                        "weekly_quests": user.get("weekly_quests"),
                        "game_stats": user.get("game_stats"),
                    },
                )
            await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)
            await interaction.followup.send(f"✅ Куплен бизнес **{meta['name']}**!", ephemeral=True)


class MyBusinessesView(BaseView):
    def __init__(self, cog: "BusinessCog", user_id: int, guild_id: int):
        super().__init__(owner_id=user_id, timeout=180.0, wrong_owner_message="Это меню твоих бизнесов открыто другим игроком.")
        self.cog = cog
        self.user_id = user_id
        self.guild_id = guild_id

    def build_embed(self, user: dict[str, Any], actor: discord.abc.User) -> discord.Embed:
        now = datetime.now(timezone.utc)
        owned = normalize_businesses(user.get("businesses"))
        timers = ((user.get("game_stats") or {}).get("_systems") or {}).get("business_timers") or {}
        if not owned:
            return make_embed(
                title="💼 Мои бизнесы",
                description="У тебя пока нет бизнесов.\nОткрой биржу через `/businesses` и начни строить империю!",
                color="info",
                author=actor,
            )

        lines: list[str] = []
        ready_total = 0
        hourly_total = 0
        for bid_str, cnt in sorted(owned.items(), key=lambda x: int(x[0])):
            meta = BUSINESSES.get(int(bid_str))
            if not meta or cnt <= 0:
                continue
            cycle_h = max(1, int(meta["time"]))
            per_cycle = int(meta["income"]) * cnt
            hourly_total += int(per_cycle / cycle_h)
            last_dt = parse_iso_datetime(timers.get(bid_str)) if isinstance(timers, dict) else None
            if last_dt is None:
                ready_cycles = 1
            else:
                ready_cycles = min(24, int(max(0.0, (now - last_dt).total_seconds() / 3600.0) // cycle_h))
            pending = per_cycle * ready_cycles
            ready_total += pending
            status = f"💰 Готово **{format_money(pending)}** ({ready_cycles} цик.)" if pending > 0 else "⏳ Накопление"
            lines.append(f"• {meta['name']} ×**{cnt}** — {status}")

        auto_on = get_business_autocollect_state(user)
        return make_embed(
            title="💼 Управление бизнесами",
            description="\n".join(lines[:15]),
            color="success" if ready_total > 0 else "primary",
            author=actor,
            footer=f"К сбору сейчас: {format_money(ready_total)} • Темп: ~{format_money(hourly_total)}/ч • Автосбор: {'ВКЛ' if auto_on else 'ВЫКЛ'}",
        )

    @discord.ui.button(label="Собрать доход", style=discord.ButtonStyle.success, row=0)
    async def collect_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                owned = normalize_businesses(user.get("businesses"))
                if not owned:
                    await interaction.response.send_message("У тебя нет бизнесов!", ephemeral=True)
                    return

                timers = user.setdefault("game_stats", {}).setdefault("_systems", {}).setdefault("business_timers", {})
                if not isinstance(timers, dict):
                    timers = {}
                    user["game_stats"]["_systems"]["business_timers"] = timers

                raw_payout = 0
                for bid_str, cnt in owned.items():
                    meta = BUSINESSES.get(int(bid_str))
                    if not meta or cnt <= 0:
                        continue
                    cycle_h = max(1, int(meta["time"]))
                    last_dt = parse_iso_datetime(timers.get(bid_str))
                    if last_dt is None:
                        cycles = 1
                    else:
                        cycles = min(24, int(max(0.0, (now - last_dt).total_seconds() / 3600.0) // cycle_h))
                    if cycles > 0:
                        raw_payout += int(meta["income"]) * cnt * cycles
                        timers[bid_str] = now.isoformat()

                if raw_payout <= 0:
                    await interaction.response.send_message("Прибыль ещё не накопилась! Загляни позже.", ephemeral=True)
                    return

                final = apply_cash_modifiers(user, raw_payout, apply_money_buff=True, now=now)["final"]
                user["balance"] = int(user.get("balance", 0) or 0) + final
                user["total_earned"] = int(user.get("total_earned", 0) or 0) + final
                check_quest_progress_unlocked(user, "collect_business", 1, now=now)
                check_quest_progress_unlocked(user, "earn", final, now=now)
                xp_res = add_xp_unlocked(user, 30, now=now)

                await db.update_user(
                    self.user_id,
                    self.guild_id,
                    {
                        "balance": user["balance"],
                        "total_earned": user["total_earned"],
                        "xp": user["xp"],
                        "level": user["level"],
                        "rank": user["rank"],
                        "quests": user.get("quests"),
                        "daily_quests": user.get("daily_quests"),
                        "weekly_quests": user.get("weekly_quests"),
                        "game_stats": user.get("game_stats"),
                    },
                )
            await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)
            await interaction.followup.send(f"💰 Собрано с бизнесов: **{format_money(final)}** (+**{xp_res['gained']} XP**)!", ephemeral=True)

    @discord.ui.button(label="Автосбор", style=discord.ButtonStyle.secondary, row=0)
    async def autocollect_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                eff_vip = get_effective_vip_level(user, now=now)
                unlocked = bool(user.get("business_autocollect")) or eff_vip >= 3
                if not unlocked:
                    await interaction.response.send_message(
                        "Автосбор открывается с **Gold VIP** (ур. 3+) или покупкой модуля в `/shop -> Защита и Утилиты`!",
                        ephemeral=True,
                    )
                    return
                new_state = not bool(user.get("business_autocollect"))
                user["business_autocollect"] = new_state
                await db.update_user(self.user_id, self.guild_id, {"business_autocollect": new_state})
            await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)
            await interaction.followup.send(f"Автосбор {'включён' if new_state else 'отключён'}.", ephemeral=True)


class BusinessCog(commands.Cog, name="Business"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.autocollect_loop.start()

    async def cog_unload(self) -> None:
        self.autocollect_loop.cancel()

    @tasks.loop(minutes=15)
    async def autocollect_loop(self) -> None:
        user_ids = await db.list_autocollect_user_ids()
        for uid in user_ids:
            try:
                async with get_user_lock(uid):
                    user = await db.get_user(uid, None)
                    await process_business_autocollect(uid, user.get("guild_id"), user, self.bot)
            except Exception as exc:
                print(f"Autocollect error ({uid}): {exc}")

    @autocollect_loop.before_loop
    async def before_autocollect_loop(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command(name="businesses", description="Биржа и покупка бизнесов")
    async def businesses(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return
        user = await db.get_user(interaction.user.id, interaction.guild_id)
        view = BusinessMarketView(interaction.user.id, interaction.guild_id or 0)
        await safe_edit_original_response(interaction, embed=view.build_embed(user, interaction.user), view=view)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass

    @app_commands.command(name="mybusinesses", description="Мои бизнесы, прибыль и автосбор")
    async def mybusinesses(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return
        user = await db.get_user(interaction.user.id, interaction.guild_id)
        view = MyBusinessesView(self, interaction.user.id, interaction.guild_id or 0)
        await safe_edit_original_response(interaction, embed=view.build_embed(user, interaction.user), view=view)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(BusinessCog(bot))
