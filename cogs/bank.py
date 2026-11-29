from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from config import COLORS
from core.locks import acquire_two_user_locks, get_user_lock
from core.modifiers import parse_iso_datetime
from database import Database, db
from ui.components import AmountModal, BaseView
from ui.theme import format_deadline_ts, format_money, make_embed
from utils import (
    check_channel,
    check_quest_progress_unlocked,
    safe_defer,
    safe_edit_original_response,
    send_wrong_channel_message,
)

DEPOSIT_HOURS = 24
DEPOSIT_INTEREST_RATE = 0.15


def deposit_snapshot(user: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """Compute current deposit status and matured payout snapshot."""
    current = now or datetime.now(timezone.utc)
    principal = max(0, int(user.get("deposit", 0) or 0))
    end_dt = parse_iso_datetime(user.get("deposit_end"))
    if principal <= 0 or end_dt is None:
        return {"active": False, "ready": False, "principal": 0, "interest": 0, "payout": 0, "end_at": None}

    interest = max(1, int(round(principal * DEPOSIT_INTEREST_RATE)))
    ready = current >= end_dt
    return {
        "active": True,
        "ready": ready,
        "principal": principal,
        "interest": interest,
        "payout": principal + interest,
        "end_at": end_dt,
    }


def _settle_matured_deposit_unlocked(user: dict[str, Any], now: datetime) -> int:
    snap = deposit_snapshot(user, now)
    if not snap["active"] or not snap["ready"]:
        return 0
    payout = snap["payout"]
    user["bank"] = int(user.get("bank", 0) or 0) + payout
    user["deposit"] = 0
    user["deposit_end"] = None
    user["total_earned"] = int(user.get("total_earned", 0) or 0) + snap["interest"]
    Database.append_bank_history(
        user,
        "deposit_matured",
        payout,
        f"Вклад +15% закрыт (+{format_money(snap['interest'])} прибыли)",
        now=now,
    )
    check_quest_progress_unlocked(user, "earn", snap["interest"], now=now)
    return payout


class BankActionModal(AmountModal):
    def __init__(self, view: "BankView", action: str):
        titles = {
            "deposit_bank": ("💳 Пополнить банковский счёт", "Сколько положить в банк?"),
            "withdraw_bank": ("💵 Снять со счёта", "Сколько снять наличными?"),
            "open_deposit": ("📈 Открыть вклад (+15% за 24ч)", "Сколько перевести во вклад?"),
        }
        title, label = titles[action]
        super().__init__(title=title, label=label, placeholder="Например: 10000")
        self.bank_view = view
        self.action = action

    async def on_submit(self, interaction: discord.Interaction) -> None:
        amount = self.parse_amount()
        if amount is None:
            await interaction.response.send_message("Введи целое число больше 0.", ephemeral=True)
            return

        now = datetime.now(timezone.utc)
        uid = self.bank_view.user_id
        gid = self.bank_view.guild_id

        async with get_user_lock(uid):
            user = await db.get_user(uid, gid)
            _settle_matured_deposit_unlocked(user, now)
            wallet = int(user.get("balance", 0) or 0)
            bank = int(user.get("bank", 0) or 0)

            if self.action == "deposit_bank":
                if amount > wallet:
                    await interaction.response.send_message(f"Недостаточно наличных. На руках: {format_money(wallet)}.", ephemeral=True)
                    return
                user["balance"] = wallet - amount
                user["bank"] = bank + amount
                Database.append_bank_history(user, "deposit_in", amount, "Пополнение счёта", now=now)
                feedback = f"На счёт зачислено **{format_money(amount)}**."

            elif self.action == "withdraw_bank":
                if amount > bank:
                    await interaction.response.send_message(f"Недостаточно средств в банке. Доступно: {format_money(bank)}.", ephemeral=True)
                    return
                user["bank"] = bank - amount
                user["balance"] = wallet + amount
                Database.append_bank_history(user, "withdraw_out", amount, "Снятие наличных", now=now)
                feedback = f"Снято **{format_money(amount)}** наличными."

            else:  # open_deposit
                if int(user.get("deposit", 0) or 0) > 0:
                    await interaction.response.send_message("У тебя уже есть активный вклад! Сначала дождись его завершения.", ephemeral=True)
                    return
                available = wallet + bank
                if amount > available:
                    await interaction.response.send_message(
                        f"Не хватает средств. Доступно суммарно (наличные + банк): {format_money(available)}.",
                        ephemeral=True,
                    )
                    return
                from_wallet = min(wallet, amount)
                from_bank = amount - from_wallet
                user["balance"] = wallet - from_wallet
                user["bank"] = bank - from_bank
                user["deposit"] = amount
                user["deposit_end"] = (now + timedelta(hours=DEPOSIT_HOURS)).isoformat()
                Database.append_bank_history(user, "deposit_open", amount, f"Вклад +{int(DEPOSIT_INTEREST_RATE * 100)}% на 24ч", now=now)
                feedback = f"Открыт вклад на **{format_money(amount)}**! Через 24ч ты получишь **+{format_money(int(round(amount * DEPOSIT_INTEREST_RATE)))}** прибыли."

            await db.update_user(
                uid,
                gid,
                {
                    "balance": user["balance"],
                    "bank": user["bank"],
                    "deposit": user["deposit"],
                    "deposit_end": user["deposit_end"],
                    "total_earned": user.get("total_earned", 0),
                    "bank_history": user.get("bank_history", []),
                    "game_stats": user.get("game_stats", {}),
                    "quests": user.get("quests"),
                    "daily_quests": user.get("daily_quests"),
                    "weekly_quests": user.get("weekly_quests"),
                },
            )

        await interaction.response.send_message(feedback, ephemeral=True)
        await self.bank_view.refresh_panel(interaction)


class BankView(BaseView):
    def __init__(self, user_id: int, guild_id: int):
        super().__init__(owner_id=user_id, timeout=180.0, wrong_owner_message="Этот банковский терминал открыт для другого игрока.")
        self.user_id = user_id
        self.guild_id = guild_id
        self.active_tab = "overview"

    def build_embed(self, user: dict[str, Any], member: discord.abc.User) -> discord.Embed:
        now = datetime.now(timezone.utc)
        wallet = int(user.get("balance", 0) or 0)
        bank = int(user.get("bank", 0) or 0)
        snap = deposit_snapshot(user, now)

        if self.active_tab == "history":
            history = Database.get_bank_history(user)
            icons = {
                "deposit_in": "💳",
                "withdraw_out": "💵",
                "deposit_open": "📈",
                "deposit_matured": "💎",
                "transfer_in": "📥",
                "transfer_out": "📤",
            }
            if not history:
                desc = "История банковских операций пока пуста."
            else:
                lines: list[str] = []
                for item in history[:15]:
                    icon = icons.get(str(item.get("type", "")), "🧾")
                    ts = format_deadline_ts(parse_iso_datetime(item.get("ts")))
                    amt = format_money(item.get("amount", 0))
                    note = item.get("note") or "Операция"
                    lines.append(f"{icon} **{amt}** — {note} ({ts})")
                desc = "\n".join(lines)
            return make_embed(
                title="📜 Банковская выписка",
                description=desc,
                color=COLORS["info"],
                author=member,
                footer="Показаны последние 15 операций",
            )

        if snap["active"]:
            if snap["ready"]:
                dep_block = f"💎 Вклад готов: **{format_money(snap['payout'])}** — нажми `Забрать вклад`!"
            else:
                dep_block = (
                    f"Вложено: **{format_money(snap['principal'])}**\n"
                    f"Выплата (+15%): **{format_money(snap['payout'])}**\n"
                    f"Завершение: {format_deadline_ts(snap['end_at'])}"
                )
        else:
            dep_block = "Нет активного вклада.\nСтавка: **+15% за 24 часа**."

        embed = make_embed(
            title="Банк",
            description="Управление счётом, вклады под **+15% за 24ч** и история операций.",
            color=COLORS["primary"],
            author=member,
            footer="Средства на счёте защищены от /steal",
        )
        embed.add_field(name="На руках", value=f"**{format_money(wallet)}**", inline=True)
        embed.add_field(name="На счёте", value=f"**{format_money(bank)}**", inline=True)
        embed.add_field(name="Итого", value=f"**{format_money(wallet + bank)}**", inline=True)
        embed.add_field(name="Срочный вклад", value=dep_block, inline=False)
        return embed

    async def refresh_panel(self, interaction: discord.Interaction) -> None:
        user = await db.get_user(self.user_id, self.guild_id)
        member = interaction.guild.get_member(self.user_id) if interaction.guild else interaction.user
        embed = self.build_embed(user, member or interaction.user)
        if self.message is not None:
            try:
                await self.message.edit(embed=embed, view=self)
                return
            except Exception:
                pass
        await self.update_message(interaction, embed=embed, view=self)

    @discord.ui.button(label="Обзор", style=discord.ButtonStyle.primary, row=0)
    async def overview_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            self.active_tab = "overview"
            user = await db.get_user(self.user_id, self.guild_id)
            member = interaction.guild.get_member(self.user_id) if interaction.guild else interaction.user
            await self.update_message(interaction, embed=self.build_embed(user, member or interaction.user), view=self)

    @discord.ui.button(label="История", style=discord.ButtonStyle.secondary, row=0)
    async def history_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            self.active_tab = "history"
            user = await db.get_user(self.user_id, self.guild_id)
            member = interaction.guild.get_member(self.user_id) if interaction.guild else interaction.user
            await self.update_message(interaction, embed=self.build_embed(user, member or interaction.user), view=self)

    @discord.ui.button(label="Пополнить", style=discord.ButtonStyle.secondary, row=1)
    async def dep_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(BankActionModal(self, "deposit_bank"))

    @discord.ui.button(label="Снять", style=discord.ButtonStyle.secondary, row=1)
    async def with_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(BankActionModal(self, "withdraw_bank"))

    @discord.ui.button(label="Открыть вклад", style=discord.ButtonStyle.secondary, row=1)
    async def open_dep_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(BankActionModal(self, "open_deposit"))

    @discord.ui.button(label="Забрать вклад", style=discord.ButtonStyle.success, row=1)
    async def claim_dep_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            now = datetime.now(timezone.utc)
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                snap = deposit_snapshot(user, now)
                if not snap["active"]:
                    await interaction.response.send_message("У тебя сейчас нет активного вклада.", ephemeral=True)
                    return
                if not snap["ready"]:
                    await interaction.response.send_message(
                        f"Вклад ещё не созрел. Завершение: {format_deadline_ts(snap['end_at'])}.",
                        ephemeral=True,
                    )
                    return
                payout = _settle_matured_deposit_unlocked(user, now)
                await db.update_user(
                    self.user_id,
                    self.guild_id,
                    {
                        "bank": user["bank"],
                        "deposit": 0,
                        "deposit_end": None,
                        "total_earned": user["total_earned"],
                        "bank_history": user.get("bank_history", []),
                        "game_stats": user.get("game_stats", {}),
                    },
                )
            await interaction.response.send_message(f"Вклад закрыт! На банковский счёт зачислено **{format_money(payout)}**.", ephemeral=True)
            await self.refresh_panel(interaction)


class BankCog(commands.Cog, name="Bank"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="bank", description="Открыть банковский терминал, вклады и историю")
    async def bank(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        now = datetime.now(timezone.utc)
        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            matured = _settle_matured_deposit_unlocked(user, now)
            if matured > 0:
                await db.update_user(
                    interaction.user.id,
                    interaction.guild_id,
                    {
                        "bank": user["bank"],
                        "deposit": 0,
                        "deposit_end": None,
                        "total_earned": user["total_earned"],
                        "bank_history": user.get("bank_history", []),
                        "game_stats": user.get("game_stats", {}),
                    },
                )

        view = BankView(interaction.user.id, interaction.guild_id or 0)
        embed = view.build_embed(user, interaction.user)
        await safe_edit_original_response(interaction, embed=embed, view=view)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass

    @app_commands.command(name="transfer", description="Перевести деньги другому игроку")
    async def transfer(self, interaction: discord.Interaction, member: discord.Member, amount: int):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if member.id == interaction.user.id:
            await interaction.response.send_message("Нельзя переводить деньги самому себе.", ephemeral=True)
            return
        if member.bot:
            await interaction.response.send_message("Нельзя переводить деньги ботам.", ephemeral=True)
            return
        if amount <= 0:
            await interaction.response.send_message("Сумма перевода должна быть больше нуля.", ephemeral=True)
            return
        if not await safe_defer(interaction):
            return

        now = datetime.now(timezone.utc)
        async with acquire_two_user_locks(interaction.user.id, member.id):
            sender = await db.get_user(interaction.user.id, interaction.guild_id)
            recipient = await db.get_user(member.id, interaction.guild_id)
            sender_wallet = int(sender.get("balance", 0) or 0)
            if amount > sender_wallet:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(
                        title="❌ Перевод отклонён",
                        description=f"Недостаточно наличных! На руках: **{format_money(sender_wallet)}**.",
                        color="danger",
                    ),
                )
                return

            sender["balance"] = sender_wallet - amount
            recipient["balance"] = int(recipient.get("balance", 0) or 0) + amount
            Database.append_bank_history(sender, "transfer_out", amount, f"Перевод -> {member.display_name}", now=now)
            Database.append_bank_history(recipient, "transfer_in", amount, f"Перевод от {interaction.user.display_name}", now=now)

            await db.update_user(
                interaction.user.id,
                interaction.guild_id,
                {
                    "balance": sender["balance"],
                    "bank_history": sender.get("bank_history", []),
                    "game_stats": sender.get("game_stats", {}),
                },
            )
            await db.update_user(
                member.id,
                interaction.guild_id,
                {
                    "balance": recipient["balance"],
                    "bank_history": recipient.get("bank_history", []),
                    "game_stats": recipient.get("game_stats", {}),
                },
            )

        embed = make_embed(
            title="💸 Перевод выполнен",
            description=(
                f"Отправитель: {interaction.user.mention}\n"
                f"Получатель: {member.mention}\n"
                f"Сумма: **{format_money(amount)}**\n\n"
                f"Остаток на руках: **{format_money(sender['balance'])}**"
            ),
            color="success",
            author=interaction.user,
        )
        await safe_edit_original_response(interaction, embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(BankCog(bot))
