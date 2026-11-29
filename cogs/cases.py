from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import random
from textwrap import shorten
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from config import COLORS
from core.locks import get_user_lock
from core.modifiers import grant_timed_buff, parse_iso_datetime
from database import db
from inventory_system import add_general_item, consume_case_item
from ui.components import BaseView
from ui.theme import format_deadline_ts, format_money, make_embed
from utils import (
    KYIV_TZ,
    check_channel,
    check_quest_progress_unlocked,
    safe_defer,
    safe_edit_original_response,
    send_wrong_channel_message,
)

LOOTBOXES: dict[str, dict[str, Any]] = {
    "common": {
        "name": "Обычный кейс",
        "price": 5_000,
        "emoji": "📦",
        "color": 0x95A5A6,
        "prizes": [
            {"name": "$1,500", "type": "money", "value": 1_500, "weight": 30},
            {"name": "$3,000", "type": "money", "value": 3_000, "weight": 25},
            {"name": "$6,000", "type": "money", "value": 6_000, "weight": 15},
            {"name": "$12,000", "type": "money", "value": 12_000, "weight": 8},
            {"name": "5 гемов", "type": "gems", "value": 5, "weight": 20},
            {"name": "15 гемов", "type": "gems", "value": 15, "weight": 10},
            {"name": "30 гемов", "type": "gems", "value": 30, "weight": 3},
            {"name": "x2 опыта (1ч)", "type": "buff_xp", "value": 1, "weight": 7},
            {"name": "x2 денег (1ч)", "type": "buff_money", "value": 1, "weight": 5},
        ],
    },
    "rare": {
        "name": "Редкий кейс",
        "price": 25_000,
        "emoji": "💼",
        "color": 0x9B59B6,
        "prizes": [
            {"name": "$10,000", "type": "money", "value": 10_000, "weight": 25},
            {"name": "$25,000", "type": "money", "value": 25_000, "weight": 20},
            {"name": "$50,000", "type": "money", "value": 50_000, "weight": 10},
            {"name": "$100,000", "type": "money", "value": 100_000, "weight": 3},
            {"name": "25 гемов", "type": "gems", "value": 25, "weight": 20},
            {"name": "50 гемов", "type": "gems", "value": 50, "weight": 10},
            {"name": "100 гемов", "type": "gems", "value": 100, "weight": 3},
            {"name": "x2 опыта (3ч)", "type": "buff_xp", "value": 3, "weight": 5},
            {"name": "x2 денег (3ч)", "type": "buff_money", "value": 3, "weight": 4},
        ],
    },
    "epic": {
        "name": "Эпический кейс",
        "price": 100_000,
        "emoji": "🧳",
        "color": 0xF1C40F,
        "prizes": [
            {"name": "$50,000", "type": "money", "value": 50_000, "weight": 20},
            {"name": "$100,000", "type": "money", "value": 100_000, "weight": 15},
            {"name": "$250,000", "type": "money", "value": 250_000, "weight": 8},
            {"name": "$500,000", "type": "money", "value": 500_000, "weight": 2},
            {"name": "100 гемов", "type": "gems", "value": 100, "weight": 15},
            {"name": "250 гемов", "type": "gems", "value": 250, "weight": 5},
            {"name": "500 гемов", "type": "gems", "value": 500, "weight": 2},
            {"name": "x2 опыта (6ч)", "type": "buff_xp", "value": 6, "weight": 8},
            {"name": "x2 денег (6ч)", "type": "buff_money", "value": 6, "weight": 5},
            {"name": "Временный VIP (1д)", "type": "temp_vip", "value": 1, "weight": 3},
        ],
    },
    "legendary": {
        "name": "Легендарный кейс",
        "price": 500_000,
        "emoji": "👑",
        "color": 0xE74C3C,
        "prizes": [
            {"name": "$250,000", "type": "money", "value": 250_000, "weight": 15},
            {"name": "$500,000", "type": "money", "value": 500_000, "weight": 12},
            {"name": "$1,000,000", "type": "money", "value": 1_000_000, "weight": 5},
            {"name": "$2,500,000", "type": "money", "value": 2_500_000, "weight": 1},
            {"name": "250 гемов", "type": "gems", "value": 250, "weight": 12},
            {"name": "500 гемов", "type": "gems", "value": 500, "weight": 8},
            {"name": "1000 гемов", "type": "gems", "value": 1_000, "weight": 2},
            {"name": "x2 опыта (24ч)", "type": "buff_xp", "value": 24, "weight": 6},
            {"name": "x2 денег (24ч)", "type": "buff_money", "value": 24, "weight": 4},
            {"name": "Временный VIP (3д)", "type": "temp_vip", "value": 3, "weight": 3},
        ],
    },
}

WHEEL_PRIZES: list[dict[str, Any]] = [
    {"name": "$1,000", "type": "money", "value": 1_000, "emoji": "💵", "weight": 20},
    {"name": "$2,500", "type": "money", "value": 2_500, "emoji": "💵", "weight": 15},
    {"name": "$6,500", "type": "money", "value": 6_500, "emoji": "💰", "weight": 10},
    {"name": "$18,000", "type": "money", "value": 18_000, "emoji": "💰", "weight": 5},
    {"name": "10 гемов", "type": "gems", "value": 10, "emoji": "💎", "weight": 18},
    {"name": "25 гемов", "type": "gems", "value": 25, "emoji": "💎", "weight": 8},
    {"name": "60 гемов", "type": "gems", "value": 60, "emoji": "💠", "weight": 3},
    {"name": "x2 опыта (1ч)", "type": "buff_xp", "value": 1, "emoji": "⚡", "weight": 10},
    {"name": "x2 опыта (3ч)", "type": "buff_xp", "value": 3, "emoji": "⚡", "weight": 4},
    {"name": "x2 денег (1ч)", "type": "buff_money", "value": 1, "emoji": "🔥", "weight": 8},
    {"name": "x2 денег (3ч)", "type": "buff_money", "value": 3, "emoji": "🔥", "weight": 3},
    {"name": "Временный VIP (1д)", "type": "temp_vip", "value": 1, "emoji": "⭐", "weight": 2},
    {"name": "Временный VIP (3д)", "type": "temp_vip", "value": 3, "emoji": "👑", "weight": 1},
]


def apply_prize_to_user(user: dict[str, Any], prize: dict[str, Any], *, now: datetime | None = None) -> None:
    """Apply lootbox or wheel prize cleanly without mutating permanent VIP rank."""
    current = now or datetime.now(timezone.utc)
    ptype = prize["type"]
    val = int(prize["value"])
    if ptype == "money":
        user["balance"] = int(user.get("balance", 0) or 0) + val
        user["total_earned"] = int(user.get("total_earned", 0) or 0) + val
    elif ptype == "gems":
        user["gems"] = int(user.get("gems", 0) or 0) + val
    elif ptype == "buff_xp":
        grant_timed_buff(user, "buff_xp_until", timedelta(hours=val), now=current)
    elif ptype == "buff_money":
        grant_timed_buff(user, "buff_money_until", timedelta(hours=val), now=current)
    elif ptype == "temp_vip":
        grant_timed_buff(user, "temp_vip_until", timedelta(days=val), now=current)


def roll_case_prize(case_id: str) -> dict[str, Any]:
    prizes = LOOTBOXES[case_id]["prizes"]
    return random.choices(prizes, weights=[int(p["weight"]) for p in prizes], k=1)[0]


def _rarity_badge(weight: int) -> tuple[str, int]:
    if weight <= 3:
        return "👑 Легендарная", COLORS["gold"]
    if weight <= 6:
        return "🟣 Эпическая", COLORS["purple"]
    if weight <= 12:
        return "🔵 Редкая", COLORS["primary"]
    return "⚪ Обычная", COLORS["info"]


def build_case_result_embed(case_id: str, user: dict[str, Any], prize: dict[str, Any], *, source_label: str | None = None) -> discord.Embed:
    case = LOOTBOXES[case_id]
    badge, color = _rarity_badge(int(prize["weight"]))
    embed = make_embed(
        title=f"{case['emoji']} Открытие кейса — {badge}",
        description=f"Из **{case['name']}** выпало: **{prize['name']}**!",
        color=color,
        footer=source_label,
    )
    embed.add_field(name="💵 Баланс", value=f"**{format_money(user.get('balance', 0))}**", inline=True)
    embed.add_field(name="💎 Гемы", value=f"**{int(user.get('gems', 0) or 0):,}**", inline=True)
    return embed


async def open_case_from_inventory(
    interaction: discord.Interaction,
    *,
    user_id: int,
    guild_id: int | None,
    item_id: int | None = None,
    case_type: str | None = None,
    ephemeral: bool = False,
) -> tuple[bool, str | None]:
    if item_id is None and case_type is None:
        return False, "Не указан кейс для открытия."

    async with get_user_lock(user_id):
        user = await db.get_user(user_id, guild_id)
        owned = consume_case_item(user, item_id=item_id, case_type=case_type)
        if owned is None:
            return False, "Кейс не найден в инвентаре. Сначала купи его через `/cases`."

        payload = owned.get("payload") if isinstance(owned.get("payload"), dict) else {}
        ctype = str(payload.get("case_type") or owned.get("code") or "")
        if ctype not in LOOTBOXES:
            return False, "Этот тип кейса больше не поддерживается."

        prize = roll_case_prize(ctype)
        apply_prize_to_user(user, prize)
        await db.update_user(
            user_id,
            guild_id,
            {
                "balance": user["balance"],
                "total_earned": user["total_earned"],
                "gems": user["gems"],
                "buff_xp_until": user.get("buff_xp_until"),
                "buff_money_until": user.get("buff_money_until"),
                "temp_vip_until": user.get("temp_vip_until"),
                "inventory": user.get("inventory"),
                "game_stats": user.get("game_stats", {}),
            },
        )

    case = LOOTBOXES[ctype]
    msg = None
    spin_embed = make_embed(
        title=f"{case['emoji']} Открываем {case['name']}...",
        description="`[ 📦 ]` → `[ ✨ ]` → `[ 🎁 ]`",
        color=case["color"],
    )
    if interaction.response.is_done():
        msg = await interaction.followup.send(embed=spin_embed, ephemeral=ephemeral, wait=True)
    else:
        await interaction.response.send_message(embed=spin_embed, ephemeral=ephemeral)
        try:
            msg = await interaction.original_response()
        except Exception:
            pass

    await asyncio.sleep(1.1)
    result_embed = build_case_result_embed(ctype, user, prize, source_label=f"Открыто из инвентаря (#{owned['id']})")
    if msg is not None:
        try:
            await msg.edit(embed=result_embed)
            return True, None
        except Exception:
            pass
    await interaction.followup.send(embed=result_embed, ephemeral=ephemeral)
    return True, None


def _build_wheel_window(window: list[dict[str, Any]]) -> str:
    width = 28
    lines = ["+" + "-" * (width + 8) + "+"]
    for idx, prize in enumerate(window):
        label = shorten(f"{prize['emoji']} {prize['name']}", width=width, placeholder="...")
        left, right = (">>", "<<") if idx == 1 else ("  ", "  ")
        lines.append(f"| {left} {label:<{width}} {right} |")
    lines.append("+" + "-" * (width + 8) + "+")
    return "\n".join(lines)


class CasesMenuView(BaseView):
    def __init__(self, user_id: int, guild_id: int):
        super().__init__(owner_id=user_id, timeout=180.0, wrong_owner_message="Это меню кейсов открыто не тобой.")
        self.user_id = user_id
        self.guild_id = guild_id
        self.selected_case = "common"
        self._build_items()

    def _build_items(self) -> None:
        self.clear_items()
        options = [
            discord.SelectOption(
                label=f"{meta['name']} — {format_money(meta['price'])}",
                value=cid,
                emoji=meta["emoji"],
                default=(cid == self.selected_case),
            )
            for cid, meta in LOOTBOXES.items()
        ]
        sel = discord.ui.Select(placeholder="Выбери кейс...", options=options, row=0)
        sel.callback = self._on_select
        self.add_item(sel)

        meta = LOOTBOXES[self.selected_case]
        buy_btn = discord.ui.Button(
            label=f"🛒 Купить ({format_money(meta['price'])})",
            style=discord.ButtonStyle.success,
            row=1,
        )
        buy_btn.callback = self._on_buy
        self.add_item(buy_btn)

        open_btn = discord.ui.Button(label="🎁 Открыть из инвентаря", style=discord.ButtonStyle.primary, row=1)
        open_btn.callback = self._on_open
        self.add_item(open_btn)

    def build_embed(self) -> discord.Embed:
        case = LOOTBOXES[self.selected_case]
        total_w = sum(int(p["weight"]) for p in case["prizes"])
        lines = []
        for p in case["prizes"]:
            chance = round(int(p["weight"]) / total_w * 100, 1)
            lines.append(f"• **{p['name']}** — `{chance}%`")
        embed = make_embed(
            title=f"{case['emoji']} {case['name']}",
            description=f"Цена покупки: **{format_money(case['price'])}**\n\n**Возможные награды:**\n" + "\n".join(lines),
            color=case["color"],
            footer="Купленные кейсы попадают в /inventory",
        )
        return embed

    async def _on_select(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            self.selected_case = interaction.data["values"][0]
            self._build_items()
            await self.update_message(interaction, embed=self.build_embed(), view=self)

    async def _on_buy(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            case = LOOTBOXES[self.selected_case]
            price = int(case["price"])
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                wallet = int(user.get("balance", 0) or 0)
                if wallet < price:
                    await interaction.response.send_message(f"Недостаточно средств! Нужно {format_money(price)}.", ephemeral=True)
                    return
                user["balance"] = wallet - price
                item = add_general_item(
                    user,
                    item_type="case",
                    code=self.selected_case,
                    name=case["name"],
                    description="Кейс с наградами. Открой через /opencase или /inventory.",
                    quantity=1,
                    payload={"case_type": self.selected_case},
                )
                await db.update_user(
                    self.user_id,
                    self.guild_id,
                    {"balance": user["balance"], "inventory": user["inventory"], "game_stats": user.get("game_stats", {})},
                )
            await interaction.response.send_message(
                f"Куплено: **{case['name']}** (`#{item['id']}`). Можно открыть прямо кнопкой ниже!",
                ephemeral=True,
            )

    async def _on_open(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            await self.ensure_deferred(interaction, ephemeral=False)
            ok, err = await open_case_from_inventory(
                interaction,
                user_id=self.user_id,
                guild_id=self.guild_id,
                case_type=self.selected_case,
                ephemeral=False,
            )
            if not ok and err:
                await interaction.followup.send(err, ephemeral=True)


class CasesCog(commands.Cog, name="Cases"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="cases", description="Магазин и просмотр кейсов")
    async def cases(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        view = CasesMenuView(interaction.user.id, interaction.guild_id or 0)
        await interaction.response.send_message(embed=view.build_embed(), view=view)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass

    @app_commands.command(name="opencase", description="Открыть кейс из инвентаря")
    @app_commands.choices(
        case_type=[
            app_commands.Choice(name="Обычный кейс", value="common"),
            app_commands.Choice(name="Редкий кейс", value="rare"),
            app_commands.Choice(name="Эпический кейс", value="epic"),
            app_commands.Choice(name="Легендарный кейс", value="legendary"),
        ]
    )
    async def opencase(self, interaction: discord.Interaction, case_type: str):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return
        ok, err = await open_case_from_inventory(
            interaction,
            user_id=interaction.user.id,
            guild_id=interaction.guild_id,
            case_type=case_type,
            ephemeral=False,
        )
        if not ok and err:
            await safe_edit_original_response(
                interaction,
                embed=make_embed(title="❌ Кейс не найден", description=err, color="warning"),
            )

    @app_commands.command(name="fortunewheel", description="Крутнуть ежедневное колесо фортуны")
    async def fortunewheel(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        now = datetime.now(timezone.utc)
        now_kyiv = now.astimezone(KYIV_TZ)
        next_spin = datetime.combine(now_kyiv.date() + timedelta(days=1), datetime.min.time(), tzinfo=KYIV_TZ)
        won_prize = random.choices(WHEEL_PRIZES, weights=[int(p["weight"]) for p in WHEEL_PRIZES], k=1)[0]

        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            last_spin = parse_iso_datetime(user.get("last_wheel"))
            if last_spin and last_spin.astimezone(KYIV_TZ).date() == now_kyiv.date():
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(
                        title="🎡 Колесо фортуны",
                        description=f"Сегодняшняя попытка уже использована.\nСледующий спин: {format_deadline_ts(next_spin)}",
                        color="warning",
                    ),
                )
                return

            user["last_wheel"] = now.isoformat()
            apply_prize_to_user(user, won_prize, now=now)
            check_quest_progress_unlocked(user, "wheel", 1, now=now)
            await db.update_user(
                interaction.user.id,
                interaction.guild_id,
                {
                    "last_wheel": user["last_wheel"],
                    "balance": user["balance"],
                    "total_earned": user["total_earned"],
                    "gems": user["gems"],
                    "buff_xp_until": user.get("buff_xp_until"),
                    "buff_money_until": user.get("buff_money_until"),
                    "temp_vip_until": user.get("temp_vip_until"),
                    "quests": user.get("quests", {}),
                    "daily_quests": user.get("daily_quests", []),
                    "weekly_quests": user.get("weekly_quests", []),
                    "game_stats": user.get("game_stats", {}),
                },
            )

        steps = ["Запуск колеса...", "Набирает обороты...", "Замедляется...", "Почти на месте..."]
        seq = [random.choice(WHEEL_PRIZES) for _ in range(len(steps) + 3)]
        seq[len(steps)] = won_prize

        for idx, label in enumerate(steps):
            spin_embed = make_embed(
                title="🎡 Колесо фортуны",
                description=f"```text\n{_build_wheel_window(seq[idx:idx+3])}\n```\n{label}",
                color="purple",
                author=interaction.user,
            )
            await safe_edit_original_response(interaction, embed=spin_embed)
            await asyncio.sleep(0.35 + idx * 0.15)

        final_embed = make_embed(
            title="🎡 Колесо фортуны — Выигрыш!",
            description=(
                f"```text\n>> {won_prize['emoji']} {won_prize['name']} <<\n```\n"
                f"Твой приз: **{won_prize['name']}**\n"
                f"Баланс: **{format_money(user['balance'])}** • Гемы: **💎 {int(user['gems']):,}**"
            ),
            color="gold" if int(won_prize["weight"]) <= 5 else "success",
            author=interaction.user,
            footer=f"Следующий спин: через сутки ({next_spin.astimezone(KYIV_TZ).strftime('%d.%m %H:%M')} Киев)",
        )
        await safe_edit_original_response(interaction, embed=final_embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(CasesCog(bot))
