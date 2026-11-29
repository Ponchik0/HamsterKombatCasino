from __future__ import annotations

from datetime import datetime, timedelta, timezone
import random
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from core.locks import get_user_lock
from core.modifiers import apply_cash_modifiers, get_effective_vip_level, parse_iso_datetime
from database import db
from inventory_system import add_general_item
from progression import (
    black_market_discount_multiplier,
    change_reputation,
    contract_rerolls_for_vip,
    contract_slots_for_vip,
    current_day_key,
    get_reputation,
    legendary_market_roll_chance,
    reputation_contract_bonus,
)
from ui.components import BaseView
from ui.theme import format_deadline_ts, format_money, make_embed, progress_bar
from utils import (
    add_xp_unlocked,
    check_channel,
    check_quest_progress_unlocked,
    get_preferred_guild_text_channel,
    resolve_allowed_channel_id,
    safe_defer,
    safe_edit_original_response,
    send_wrong_channel_message,
)

MARKET_EVENTS: list[dict[str, Any]] = [
    {"key": "work_boom", "name": "Индустриальный бум", "target": "work", "multiplier": 1.35, "description": "Выплаты в `/work` увеличены на **+35%**!"},
    {"key": "shadow_night", "name": "Тёмная ночь", "target": "crime", "multiplier": 1.35, "description": "Добыча в `/crime` увеличена на **+35%**!"},
    {"key": "golden_catch", "name": "Богатый прилив", "target": "fish", "multiplier": 1.25, "description": "Цена рыбы и клёв сегодня выше обычного!"},
]

CONTRACT_POOL: list[dict[str, Any]] = [
    {"code": "work", "name": "Сверхурочные", "desc": "Выполнить /work {target} раз", "target": 2, "reward_money": 3_500, "reward_gems": 6, "rep": 4},
    {"code": "fish", "name": "Свежий улов", "desc": "Поймать {target} рыб", "target": 4, "reward_money": 4_200, "reward_gems": 8, "rep": 5},
    {"code": "play", "name": "Вечер в зале", "desc": "Сыграть {target} игр в казино", "target": 5, "reward_money": 4_500, "reward_gems": 8, "rep": 4},
    {"code": "crime", "name": "Теневой заказ", "desc": "Успешный /crime {target} раз", "target": 2, "reward_money": 6_000, "reward_gems": 10, "rep": 6},
    {"code": "mine", "name": "Проверка фермы", "desc": "Собрать крипту в подвале {target} раз", "target": 2, "reward_money": 5_000, "reward_gems": 9, "rep": 5},
]

EXPEDITION_GEAR: list[dict[str, Any]] = [
    {
        "code": "scanner",
        "item_type": "equipment",
        "name": "🔋 Сканер сокровищ",
        "price": 18_000,
        "description": "Повышает шанс редкого клада и удваивает гемы в /dig (хватает на 5 использований).",
        "charges": 5,
    },
    {
        "code": "oxygen_tank",
        "item_type": "equipment",
        "name": "💨 Баллон с кислородом",
        "price": 22_000,
        "description": "Открывает глубокий заплыв с повышенной добычей в /dive (хватает на 5 погружений).",
        "charges": 5,
    },
]

CONTRABAND_POOL: list[dict[str, Any]] = [
    {"code": "rare", "item_type": "case", "name": "💼 Редкий кейс (со скидкой)", "base_price": 20_000, "payload": {"case_type": "rare"}, "description": "Контрабандный редкий кейс со скидкой."},
    {"code": "epic", "item_type": "case", "name": "🧳 Эпический кейс (теневой)", "base_price": 82_000, "payload": {"case_type": "epic"}, "description": "Выгодный эпический кейс с чёрного рынка."},
    {"code": "legendary", "item_type": "case", "name": "👑 Легендарный кейс (лот)", "base_price": 410_000, "payload": {"case_type": "legendary"}, "description": "Редчайший контрабандный лот.", "legendary": True},
    {"code": "shield", "item_type": "shield", "name": "🛡️ Теневой щит (24ч)", "base_price": 11_000, "payload": {}, "description": "Защита от следующей попытки /steal."},
]


def _ensure_contracts_state(user: dict[str, Any], now: datetime) -> dict[str, Any]:
    systems = user.setdefault("game_stats", {}).setdefault("_systems", {})
    cstate = systems.setdefault("contracts", {})
    today = current_day_key(now)
    eff_vip = get_effective_vip_level(user, now=now)
    slots = contract_slots_for_vip(eff_vip)

    if cstate.get("day") != today or not isinstance(cstate.get("items"), list):
        rng = random.Random(f"contracts:{user.get('user_id')}:{today}")
        chosen = rng.sample(CONTRACT_POOL, min(slots, len(CONTRACT_POOL)))
        cstate["day"] = today
        cstate["rerolls_used"] = 0
        cstate["items"] = [
            {
                "code": c["code"],
                "name": c["name"],
                "desc": c["desc"].format(target=c["target"]),
                "target": int(c["target"]),
                "progress": 0,
                "reward_money": int(c["reward_money"]),
                "reward_gems": int(c["reward_gems"]),
                "rep": int(c["rep"]),
                "claimed": False,
            }
            for c in chosen
        ]
    return cstate


def sync_contracts_progress_from_quests(user: dict[str, Any], now: datetime) -> None:
    """Sync contract counters smoothly against daily quest progress snapshots."""
    cstate = _ensure_contracts_state(user, now)
    dq_by_type = {q.get("type"): int(q.get("progress", 0) or 0) for q in (user.get("daily_quests") or [])}
    for item in cstate.get("items", []):
        if item.get("claimed"):
            continue
        code = item.get("code")
        if code in dq_by_type:
            item["progress"] = min(int(item["target"]), max(int(item.get("progress", 0) or 0), dq_by_type[code]))


class ContractsView(BaseView):
    def __init__(self, user_id: int, guild_id: int):
        super().__init__(owner_id=user_id, timeout=180.0, wrong_owner_message="Эти контракты открыты не для тебя.")
        self.user_id = user_id
        self.guild_id = guild_id

    def build_embed(self, user: dict[str, Any], actor: discord.abc.User) -> discord.Embed:
        now = datetime.now(timezone.utc)
        cstate = _ensure_contracts_state(user, now)
        sync_contracts_progress_from_quests(user, now)
        rep = get_reputation(user)
        rep_bonus = reputation_contract_bonus(rep)
        eff_vip = get_effective_vip_level(user, now=now)
        max_rerolls = contract_rerolls_for_vip(eff_vip)
        used = int(cstate.get("rerolls_used", 0) or 0)

        lines: list[str] = []
        for idx, item in enumerate(cstate.get("items", []), start=1):
            prog = int(item.get("progress", 0) or 0)
            target = max(1, int(item.get("target", 1) or 1))
            if item.get("claimed"):
                status = "✅ Забрано"
            elif prog >= target:
                status = "🎁 Готово к сдаче!"
            else:
                status = f"{progress_bar(prog, target, length=8)} `{prog}/{target}`"
            rm = int(round(int(item["reward_money"]) * rep_bonus))
            lines.append(
                f"**{idx}. {item['name']}** — {item['desc']}\n"
                f"   {status} • Награда: **{format_money(rm)}** + 💎**{item['reward_gems']}** +⭐**{item['rep']} реп.**"
            )
        return make_embed(
            title="📜 Ежедневные контракты",
            description="\n\n".join(lines),
            color="primary",
            author=actor,
            footer=f"Множитель репутации: ×{rep_bonus:.2f} • Перебросы: {used}/{max_rerolls}",
        )

    @discord.ui.button(label="Забрать выполненные", style=discord.ButtonStyle.success, row=0)
    async def claim_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                cstate = _ensure_contracts_state(user, now)
                sync_contracts_progress_from_quests(user, now)
                rep_bonus = reputation_contract_bonus(get_reputation(user))
                total_m = 0
                total_g = 0
                total_rep = 0
                claimed_names: list[str] = []
                for item in cstate.get("items", []):
                    if not item.get("claimed") and int(item.get("progress", 0)) >= int(item.get("target", 1)):
                        item["claimed"] = True
                        rm = apply_cash_modifiers(user, int(round(item["reward_money"] * rep_bonus)), now=now)["final"]
                        total_m += rm
                        total_g += int(item["reward_gems"])
                        total_rep += int(item["rep"])
                        claimed_names.append(item["name"])
                if not claimed_names:
                    await interaction.response.send_message("Пока нет полностью выполненных контрактов.", ephemeral=True)
                    return
                user["balance"] = int(user.get("balance", 0) or 0) + total_m
                user["total_earned"] = int(user.get("total_earned", 0) or 0) + total_m
                user["gems"] = int(user.get("gems", 0) or 0) + total_g
                change_reputation(user, total_rep)
                add_xp_unlocked(user, 35 * len(claimed_names), now=now)
                check_quest_progress_unlocked(user, "earn", total_m, now=now)
                await db.update_user(
                    self.user_id,
                    self.guild_id,
                    {
                        "balance": user["balance"],
                        "total_earned": user["total_earned"],
                        "gems": user["gems"],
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
            await interaction.followup.send(
                f"📜 Сданы контракты: **{', '.join(claimed_names)}**!\nПолучено: **{format_money(total_m)}** + 💎**{total_g}** (+{total_rep} репутации).",
                ephemeral=True,
            )

    @discord.ui.button(label="Обновить контракты", style=discord.ButtonStyle.secondary, row=0)
    async def reroll_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                cstate = _ensure_contracts_state(user, now)
                max_rerolls = contract_rerolls_for_vip(get_effective_vip_level(user, now=now))
                used = int(cstate.get("rerolls_used", 0) or 0)
                if used >= max_rerolls:
                    await interaction.response.send_message("Лимит обновлений контрактов на сегодня исчерпан!", ephemeral=True)
                    return
                slots = contract_slots_for_vip(get_effective_vip_level(user, now=now))
                cstate["rerolls_used"] = used + 1
                chosen = random.sample(CONTRACT_POOL, min(slots, len(CONTRACT_POOL)))
                cstate["items"] = [
                    {
                        "code": c["code"],
                        "name": c["name"],
                        "desc": c["desc"].format(target=c["target"]),
                        "target": int(c["target"]),
                        "progress": 0,
                        "reward_money": int(c["reward_money"]),
                        "reward_gems": int(c["reward_gems"]),
                        "rep": int(c["rep"]),
                        "claimed": False,
                    }
                    for c in chosen
                ]
                await db.update_user(self.user_id, self.guild_id, {"game_stats": user["game_stats"]})
            await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)


class BlackMarketView(BaseView):
    def __init__(self, user_id: int, guild_id: int, user: dict[str, Any]):
        super().__init__(owner_id=user_id, timeout=180.0, wrong_owner_message="Эта лавка открыта только для тебя.")
        self.user_id = user_id
        self.guild_id = guild_id
        self.tab = "deals"
        self._build_controls(user)

    def _get_daily_deals(self, user: dict[str, Any]) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        bucket = int(now.timestamp() // (4 * 3600))
        rep = get_reputation(user)
        discount = black_market_discount_multiplier(rep)
        rng = random.Random(f"bm:{bucket}")
        deals: list[dict[str, Any]] = []
        pool = [c for c in CONTRABAND_POOL if not c.get("legendary")]
        picked = rng.sample(pool, min(3, len(pool)))
        if rng.random() < legendary_market_roll_chance(rep):
            leg = next((c for c in CONTRABAND_POOL if c.get("legendary")), None)
            if leg:
                picked[-1] = leg
        for idx, item in enumerate(picked):
            deals.append(
                {
                    **item,
                    "offer_id": f"deal:{idx}:{item['code']}",
                    "final_price": max(500, int(round(item["base_price"] * discount))),
                }
            )
        return deals

    def _build_controls(self, user: dict[str, Any]) -> None:
        self.clear_items()
        deals_btn = discord.ui.Button(
            label="Партии дня",
            style=discord.ButtonStyle.primary if self.tab == "deals" else discord.ButtonStyle.secondary,
            row=0,
        )
        deals_btn.callback = self._make_tab_cb("deals")
        self.add_item(deals_btn)

        gear_btn = discord.ui.Button(
            label="Снаряжение",
            style=discord.ButtonStyle.primary if self.tab == "gear" else discord.ButtonStyle.secondary,
            row=0,
        )
        gear_btn.callback = self._make_tab_cb("gear")
        self.add_item(gear_btn)

        if self.tab == "deals":
            deals = self._get_daily_deals(user)
            opts = [
                discord.SelectOption(
                    label=f"{d['name']} — {format_money(d['final_price'])}"[:100],
                    value=d["offer_id"],
                    description=d["description"][:100],
                )
                for d in deals
            ]
            sel = discord.ui.Select(placeholder="Купить контрабанду...", options=opts, row=1)
            sel.callback = self._on_buy_deal
            self.add_item(sel)
        else:
            for g in EXPEDITION_GEAR:
                btn = discord.ui.Button(
                    label=f"{g['name']} — {format_money(g['price'])}"[:80],
                    style=discord.ButtonStyle.success,
                    row=1,
                )
                btn.callback = self._make_gear_cb(g["code"])
                self.add_item(btn)

    def build_embed(self, user: dict[str, Any], actor: discord.abc.User) -> discord.Embed:
        rep = get_reputation(user)
        disc_pct = int(round((1.0 - black_market_discount_multiplier(rep)) * 100))
        if self.tab == "deals":
            deals = self._get_daily_deals(user)
            desc = "\n\n".join(
                f"• **{d['name']}** — **{format_money(d['final_price'])}**\n  *{d['description']}*"
                for d in deals
            )
            title = "🕶️ Чёрный рынок — Партии контрабанды"
        else:
            desc = "\n\n".join(
                f"• **{g['name']}** — **{format_money(g['price'])}**\n  *{g['description']}*"
                for g in EXPEDITION_GEAR
            )
            title = "🧰 Чёрный рынок — Снаряжение для вылазок"
        return make_embed(
            title=title,
            description=desc,
            color="purple",
            author=actor,
            footer=f"Скидка за репутацию: {disc_pct}% • На руках: {format_money(user.get('balance', 0))}",
        )

    def _make_tab_cb(self, tab: str):
        async def cb(interaction: discord.Interaction) -> None:
            async with self._view_lock:
                self.tab = tab
                user = await db.get_user(self.user_id, self.guild_id)
                self._build_controls(user)
                await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)
        return cb

    async def _on_buy_deal(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            offer_id = interaction.data["values"][0]
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                deals = {d["offer_id"]: d for d in self._get_daily_deals(user)}
                deal = deals.get(offer_id)
                if not deal:
                    await interaction.response.send_message("Партия уже обновилась — обнови меню.", ephemeral=True)
                    return
                price = int(deal["final_price"])
                wallet = int(user.get("balance", 0) or 0)
                if wallet < price:
                    await interaction.response.send_message(f"Недостаточно средств! Нужно {format_money(price)}.", ephemeral=True)
                    return
                user["balance"] = wallet - price
                if deal["item_type"] == "shield":
                    systems = user.setdefault("game_stats", {}).setdefault("_systems", {})
                    until = now + timedelta(hours=24)
                    systems["shield_until"] = until.isoformat()
                    note = "🛡️ Щит от краж активирован на 24 часа!"
                else:
                    added = add_general_item(
                        user,
                        item_type=deal["item_type"],
                        code=deal["code"],
                        name=deal["name"],
                        description=deal["description"],
                        quantity=1,
                        payload=deal.get("payload"),
                    )
                    note = f"📦 Получено: **{deal['name']}** (`#{added['id']}`) в `/inventory`!"
                await db.update_user(
                    self.user_id,
                    self.guild_id,
                    {"balance": user["balance"], "inventory": user["inventory"], "game_stats": user["game_stats"]},
                )
            self._build_controls(user)
            await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)
            await interaction.followup.send(note, ephemeral=True)

    def _make_gear_cb(self, code: str):
        async def cb(interaction: discord.Interaction) -> None:
            async with self._view_lock:
                gear = next((g for g in EXPEDITION_GEAR if g["code"] == code), None)
                if not gear:
                    return
                price = int(gear["price"])
                async with get_user_lock(self.user_id):
                    user = await db.get_user(self.user_id, self.guild_id)
                    wallet = int(user.get("balance", 0) or 0)
                    if wallet < price:
                        await interaction.response.send_message(f"Недостаточно средств! Нужно {format_money(price)}.", ephemeral=True)
                        return
                    user["balance"] = wallet - price
                    add_general_item(
                        user,
                        item_type="equipment",
                        code=gear["code"],
                        name=gear["name"],
                        description=gear["description"],
                        quantity=int(gear["charges"]),
                    )
                    await db.update_user(
                        self.user_id,
                        self.guild_id,
                        {"balance": user["balance"], "inventory": user["inventory"], "game_stats": user["game_stats"]},
                    )
                self._build_controls(user)
                await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)
                await interaction.followup.send(
                    f"🧰 Куплено: **{gear['name']}** (зарядов: **{gear['charges']}**). Используется автоматически в `/dig` и `/dive`!",
                    ephemeral=True,
                )
        return cb


class SystemsCog(commands.Cog, name="Systems"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._guild_market_cache: dict[int, dict[str, Any]] = {}
        self.market_event_loop.start()

    async def cog_unload(self) -> None:
        self.market_event_loop.cancel()

    def get_market_multiplier(self, guild_id: int | None, target: str) -> float:
        if not guild_id:
            return 1.0
        state = self._guild_market_cache.get(int(guild_id))
        if not state:
            return 1.0
        ev = state.get("active_event")
        if not isinstance(ev, dict):
            return 1.0
        ends_at = parse_iso_datetime(ev.get("ends_at"))
        if ends_at and ends_at > datetime.now(timezone.utc) and ev.get("target") == target:
            return float(ev.get("multiplier", 1.0) or 1.0)
        return 1.0

    @tasks.loop(minutes=10)
    async def market_event_loop(self) -> None:
        now = datetime.now(timezone.utc)
        for guild in self.bot.guilds:
            cached = self._guild_market_cache.get(guild.id) or await db.get_market_guild_state(guild.id)
            if isinstance(cached, dict) and cached:
                self._guild_market_cache[guild.id] = cached

            ev = (cached or {}).get("active_event")
            if isinstance(ev, dict):
                ends_at = parse_iso_datetime(ev.get("ends_at"))
                if ends_at and ends_at > now:
                    continue

            next_after = parse_iso_datetime((cached or {}).get("next_event_after"))
            if next_after and next_after > now:
                continue

            if random.random() < 0.35:
                chosen = random.choice(MARKET_EVENTS)
                ends = now + timedelta(hours=2)
                payload = {
                    "active_event": {**chosen, "ends_at": ends.isoformat()},
                    "next_event_after": (now + timedelta(hours=4)).isoformat(),
                }
                self._guild_market_cache[guild.id] = payload
                await db.upsert_market_guild_state(guild.id, payload)
                allowed = await resolve_allowed_channel_id(guild, guild.id)
                ch = get_preferred_guild_text_channel(self.bot, guild.id, allowed) if allowed else None
                if ch is not None:
                    embed = make_embed(
                        title=f"📈 Рыночное событие: {chosen['name']}",
                        description=f"{chosen['description']}\nАктивно до {format_deadline_ts(ends)}.",
                        color="gold",
                    )
                    try:
                        await ch.send(embed=embed)
                    except Exception:
                        pass

    @market_event_loop.before_loop
    async def before_market_loop(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command(name="contracts", description="Ежедневные контракты с наградой репутацией")
    async def contracts(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return
        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            _ensure_contracts_state(user, datetime.now(timezone.utc))
            await db.update_user(interaction.user.id, interaction.guild_id, {"game_stats": user["game_stats"]})
        view = ContractsView(interaction.user.id, interaction.guild_id or 0)
        await safe_edit_original_response(interaction, embed=view.build_embed(user, interaction.user), view=view)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass

    @app_commands.command(name="blackmarket", description="Чёрный рынок: контрабанда и снаряжение")
    async def blackmarket(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return
        user = await db.get_user(interaction.user.id, interaction.guild_id)
        view = BlackMarketView(interaction.user.id, interaction.guild_id or 0, user)
        await safe_edit_original_response(interaction, embed=view.build_embed(user, interaction.user), view=view)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(SystemsCog(bot))
