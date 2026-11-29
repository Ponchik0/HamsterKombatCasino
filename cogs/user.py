from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.bank import deposit_snapshot
from cogs.fishing_world import describe_world_lines, get_world_state
from core.cooldowns import check_command_cooldown, check_cooldown, format_duration_short, get_fishing_cooldown_seconds
from core.house_data import get_owned_house, house_state
from core.locks import get_user_lock
from core.modifiers import get_effective_vip_level, is_money_boost_active, is_xp_boost_active, parse_iso_datetime
from database import db
from progression import (
    SEASON_MAX_TIERS,
    SEASON_NAME,
    SEASON_PREMIUM_COST,
    battle_pass_progress_to_next,
    battle_pass_tier,
    buy_premium_pass,
    claim_battle_pass_reward,
    ensure_battle_pass_state,
    reward_text,
)
from ui.components import BaseView
from ui.theme import format_deadline_ts, format_money, format_vip_badge, make_embed, progress_bar
from utils import (
    check_channel,
    get_user_preferences,
    is_bot_owner,
    normalize_businesses,
    notification_type_enabled,
    safe_defer,
    safe_edit_original_response,
    send_wrong_channel_message,
)


class BattlePassView(BaseView):
    def __init__(self, user_id: int, guild_id: int, user: dict[str, Any]):
        super().__init__(owner_id=user_id, timeout=180.0, wrong_owner_message="Этот боевой пропуск открыт не тобой.")
        self.user_id = user_id
        self.guild_id = guild_id
        self.tab = "overview"
        self._build_controls(user)

    def _build_controls(self, user: dict[str, Any]) -> None:
        self.clear_items()
        state = ensure_battle_pass_state(user)
        cur_tier = battle_pass_tier(user)
        has_prem = bool(state.get("premium_unlocked"))

        for tid, lbl in (("overview", "Прогресс"), ("missions", "Миссии дня")):
            btn = discord.ui.Button(
                label=lbl,
                style=discord.ButtonStyle.primary if self.tab == tid else discord.ButtonStyle.secondary,
                row=0,
            )
            btn.callback = self._make_tab_cb(tid)
            self.add_item(btn)

        claim_btn = discord.ui.Button(label="Забрать награды", style=discord.ButtonStyle.success, row=0)
        claim_btn.callback = self._on_claim_all
        self.add_item(claim_btn)

        if not has_prem:
            prem_btn = discord.ui.Button(
                label=f"Премиум-ветка ({format_money(SEASON_PREMIUM_COST)})",
                style=discord.ButtonStyle.secondary,
                row=1,
            )
            prem_btn.callback = self._on_buy_premium
            self.add_item(prem_btn)

        # Tier indicator button
        info_btn = discord.ui.Button(
            label=f"Уровень {cur_tier}/{SEASON_MAX_TIERS}",
            style=discord.ButtonStyle.secondary,
            disabled=True,
            row=1,
        )
        self.add_item(info_btn)

    def build_embed(self, user: dict[str, Any], actor: discord.abc.User) -> discord.Embed:
        state = ensure_battle_pass_state(user)
        tier = battle_pass_tier(user)
        cur_xp, need_xp = battle_pass_progress_to_next(user)
        has_prem = bool(state.get("premium_unlocked"))
        claimed_free = len(state.get("claimed_free") or [])
        claimed_prem = len(state.get("claimed_premium") or [])

        if self.tab == "missions":
            missions = state.get("daily_missions") or []
            lines = []
            for m in missions:
                prog = int(m.get("progress", 0) or 0)
                tgt = max(1, int(m.get("target", 1) or 1))
                st = "✅ Завершено" if m.get("completed") else f"{progress_bar(prog, tgt, length=8)} `{prog}/{tgt}`"
                lines.append(f"• **{m['name']}** — {m['description']}\n  {st} • +{m['xp_reward']} БП XP")
            desc = "\n\n".join(lines) if lines else "Миссий дня пока нет."
        else:
            desc = (
                f"Сезон: **{SEASON_NAME}**\n"
                f"Уровень: **{tier}/{SEASON_MAX_TIERS}** • {progress_bar(cur_xp, need_xp, length=12)} `{cur_xp}/{need_xp} XP`\n"
                f"Статус пропуска: **{'👑 Премиум открыт' if has_prem else '🆓 Бесплатный'}**\n\n"
                f"Получено наград:\n"
                f"• Бесплатная ветка: **{claimed_free}/{SEASON_MAX_TIERS}**\n"
                f"• Премиум-ветка: **{claimed_prem}/{SEASON_MAX_TIERS}**"
            )
        return make_embed(title=f"🎖️ Боевой пропуск — {SEASON_NAME}", description=desc, color="gold", author=actor)

    def _make_tab_cb(self, tid: str):
        async def cb(interaction: discord.Interaction) -> None:
            async with self._view_lock:
                self.tab = tid
                user = await db.get_user(self.user_id, self.guild_id)
                self._build_controls(user)
                await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)
        return cb

    async def _on_buy_premium(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                ok, msg = buy_premium_pass(user)
                if not ok:
                    await interaction.response.send_message(msg, ephemeral=True)
                    return
                await db.update_user(
                    self.user_id,
                    self.guild_id,
                    {"balance": user["balance"], "game_stats": user["game_stats"]},
                )
                await db.sync_battle_pass_state(self.user_id, self.guild_id, user)
            self._build_controls(user)
            await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)
            await interaction.followup.send("👑 Премиум-ветка боевого пропуска открыта!", ephemeral=True)

    async def _on_claim_all(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            claimed: list[str] = []
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                state = ensure_battle_pass_state(user)
                max_t = battle_pass_tier(user)
                for t in range(1, max_t + 1):
                    ok, res = claim_battle_pass_reward(user, t, premium=False)
                    if ok and isinstance(res, dict):
                        claimed.append(f"Беспл. #{t}: {reward_text(res)}")
                    if state.get("premium_unlocked"):
                        ok_p, res_p = claim_battle_pass_reward(user, t, premium=True)
                        if ok_p and isinstance(res_p, dict):
                            claimed.append(f"Прем. #{t}: {reward_text(res_p)}")
                if not claimed:
                    await interaction.response.send_message("Сейчас нет новых открытых наград!", ephemeral=True)
                    return
                await db.update_user(
                    self.user_id,
                    self.guild_id,
                    {
                        "balance": user["balance"],
                        "gems": user["gems"],
                        "buff_xp_until": user.get("buff_xp_until"),
                        "buff_money_until": user.get("buff_money_until"),
                        "game_stats": user["game_stats"],
                    },
                )
                await db.sync_battle_pass_state(self.user_id, self.guild_id, user)
            self._build_controls(user)
            await self.update_message(interaction, embed=self.build_embed(user, interaction.user), view=self)
            await interaction.followup.send("🎁 Получены награды:\n" + "\n".join(claimed[:15]), ephemeral=True)


class UserPreferencesView(BaseView):
    def __init__(self, user_id: int, guild_id: int, user: dict[str, Any]):
        super().__init__(owner_id=user_id, timeout=120.0)
        self.user_id = user_id
        self.guild_id = guild_id
        self._build_buttons(user)

    def _build_buttons(self, user: dict[str, Any]) -> None:
        self.clear_items()
        prefs = get_user_preferences(user)
        items = [
            ("smart_notifications", "🔔 Уведомления в ЛС"),
            ("notify_daily", "🎁 Напоминание /daily"),
            ("notify_deposit", "🏦 Вклад созрел"),
            ("notify_business", "💼 Напоминание бизнесов"),
        ]
        for idx, (key, label) in enumerate(items):
            enabled = bool(prefs.get(key, True))
            btn = discord.ui.Button(
                label=f"{label}: {'ВКЛ' if enabled else 'ВЫКЛ'}",
                style=discord.ButtonStyle.success if enabled else discord.ButtonStyle.secondary,
                row=idx // 2,
            )
            btn.callback = self._make_toggle(key)
            self.add_item(btn)

    def build_embed(self, user: dict[str, Any]) -> discord.Embed:
        prefs = get_user_preferences(user)
        return make_embed(
            title="⚙️ Персональные настройки уведомлений",
            description=(
                f"• ЛС-уведомления: **{'ВКЛ' if prefs['smart_notifications'] else 'ВЫКЛ'}**\n"
                f"• Напоминание `/daily`: **{'ВКЛ' if prefs['notify_daily'] else 'ВЫКЛ'}**\n"
                f"• Уведомление о вкладе: **{'ВКЛ' if prefs['notify_deposit'] else 'ВЫКЛ'}**\n"
                f"• Бизнес-напоминания: **{'ВКЛ' if prefs['notify_business'] else 'ВЫКЛ'}**"
            ),
            color="primary",
        )

    def _make_toggle(self, key: str):
        async def cb(interaction: discord.Interaction) -> None:
            async with self._view_lock:
                async with get_user_lock(self.user_id):
                    user = await db.get_user(self.user_id, self.guild_id)
                    stats = user.setdefault("stats", {})
                    prefs = stats.setdefault("_preferences", {})
                    cur = bool(get_user_preferences(user).get(key, True))
                    prefs[key] = not cur
                    await db.update_user(self.user_id, self.guild_id, {"stats": stats})
                self._build_buttons(user)
                await self.update_message(interaction, embed=self.build_embed(user), view=self)
        return cb


class RoleShopPriceModal(discord.ui.Modal, title="Настройка роли в магазине"):
    price_input = discord.ui.TextInput(
        label="Цена роли",
        placeholder="Например: 50000",
        required=True,
        max_length=15,
    )
    currency_input = discord.ui.TextInput(
        label="Валюта: money ($) или gems (гемы)",
        placeholder="money или gems",
        required=True,
        max_length=10,
    )
    description_input = discord.ui.TextInput(
        label="Описание в магазине (необязательно)",
        placeholder="Краткое описание бонуса или смысла роли",
        required=False,
        max_length=120,
    )

    def __init__(self, parent_view: "ServerSettingsView", role: discord.Role, existing_item: dict[str, Any] | None = None):
        super().__init__()
        self.parent_view = parent_view
        self.role = role
        self.price_input.default = str(existing_item["price"]) if existing_item else "50000"
        self.currency_input.default = str(existing_item.get("currency", "money")) if existing_item else "money"
        if existing_item and existing_item.get("description"):
            self.description_input.default = str(existing_item["description"])[:120]

    @staticmethod
    def _parse_currency(raw: str) -> str | None:
        cleaned = str(raw or "").strip().lower()
        if cleaned in {"money", "$", "cash", "деньги", "м", "usd"}:
            return "money"
        if cleaned in {"gems", "gem", "гемы", "гем", "г"}:
            return "gems"
        return None

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw_price = str(self.price_input.value or "").strip().replace(",", "").replace(" ", "")
        if not raw_price.isdigit() or int(raw_price) <= 0:
            await interaction.response.send_message("Цена должна быть положительным целым числом.", ephemeral=True)
            return
        currency = self._parse_currency(self.currency_input.value)
        if currency is None:
            await interaction.response.send_message("Укажи валюту `money` (деньги) или `gems` (гемы).", ephemeral=True)
            return

        desc = str(self.description_input.value or "").strip()
        price = int(raw_price)
        saved, err = await db.upsert_shop_role_item(
            self.parent_view.guild_id,
            role_id=self.role.id,
            name=self.role.name,
            price=price,
            currency=currency,
            description=desc,
        )
        if err or saved is None:
            await interaction.response.send_message(err or "Не удалось сохранить роль.", ephemeral=True)
            return

        self.parent_view.shop_items = await db.get_shop_items(self.parent_view.guild_id)
        self.parent_view.selected_role_id = self.role.id
        self.parent_view._build_controls()
        if self.parent_view.message is not None:
            try:
                await self.parent_view.message.edit(embed=self.parent_view.build_embed(interaction.guild), view=self.parent_view)
            except Exception:
                pass
        price_str = f"{price:,} гем." if currency == "gems" else format_money(price)
        await interaction.response.send_message(f"Роль {self.role.mention} добавлена в `/shop` за **{price_str}**.", ephemeral=True)


class ServerSettingsView(BaseView):
    """Owner-only guild channel & custom role shop configuration UI."""

    def __init__(
        self,
        owner_id: int,
        guild_id: int,
        settings: dict[str, Any],
        shop_items: list[dict[str, Any]] | None = None,
        *,
        bot: commands.Bot | None = None,
    ):
        super().__init__(owner_id=owner_id, timeout=240.0, wrong_owner_message="Настройки может менять только владелец бота.")
        self.bot = bot
        self.guild_id = guild_id
        self.settings = settings
        self.shop_items: list[dict[str, Any]] = list(shop_items or [])
        self.tab = "general"
        self.selected_role_id: int | None = None
        self._build_controls()

    def _find_shop_item(self, role_id: int | None) -> dict[str, Any] | None:
        if role_id is None:
            return None
        for item in self.shop_items:
            if int(item.get("role_id") or 0) == int(role_id):
                return item
        return None

    def _build_controls(self) -> None:
        self.clear_items()

        for tab_id, label in (("general", "Чат и активность"), ("roles", "Магазин ролей")):
            btn = discord.ui.Button(
                label=label,
                style=discord.ButtonStyle.primary if self.tab == tab_id else discord.ButtonStyle.secondary,
                row=0,
            )
            btn.callback = self._make_tab_cb(tab_id)
            self.add_item(btn)

        if self.tab == "general":
            ch_sel = discord.ui.ChannelSelect(
                placeholder="Выбрать игровой чат для команд...",
                channel_types=[discord.ChannelType.text],
                min_values=1,
                max_values=1,
                row=1,
            )
            ch_sel.callback = self._on_channel_select
            self.add_item(ch_sel)

            role_sel = discord.ui.RoleSelect(
                placeholder="Выбрать роль активности (необязательно)...",
                min_values=1,
                max_values=1,
                row=2,
            )
            role_sel.callback = self._on_role_select
            self.add_item(role_sel)

            clear_ch_btn = discord.ui.Button(
                label="Сбросить чат",
                style=discord.ButtonStyle.secondary,
                disabled=not bool(self.settings.get("allowed_channel_id")),
                row=3,
            )
            clear_ch_btn.callback = self._on_clear_channel
            self.add_item(clear_ch_btn)

            clear_role_btn = discord.ui.Button(
                label="Сбросить роль активности",
                style=discord.ButtonStyle.secondary,
                disabled=not bool(self.settings.get("activity_role_id")),
                row=3,
            )
            clear_role_btn.callback = self._on_clear_role
            self.add_item(clear_role_btn)
            return

        role_picker = discord.ui.RoleSelect(
            placeholder="Выбрать любую роль сервера для магазина...",
            min_values=1,
            max_values=1,
            row=1,
        )
        role_picker.callback = self._on_pick_shop_role
        self.add_item(role_picker)

        role_items = [it for it in self.shop_items if it.get("role_id")]
        if role_items:
            opts = [
                discord.SelectOption(
                    label=f"{it['name']} — {it['price']:,} {'гем.' if it.get('currency') == 'gems' else '$'}"[:100],
                    value=str(it["role_id"]),
                    description=(it.get("description") or "Нажми, чтобы изменить цену или удалить")[:100],
                    default=(self.selected_role_id is not None and int(it["role_id"]) == int(self.selected_role_id)),
                )
                for it in role_items[:25]
            ]
            existing_sel = discord.ui.Select(placeholder="Выбрать добавленную роль...", options=opts, row=2)
            existing_sel.callback = self._on_pick_existing_shop_role
            self.add_item(existing_sel)

        existing = self._find_shop_item(self.selected_role_id)
        edit_btn = discord.ui.Button(
            label="Изменить цену" if existing else "Добавить в магазин",
            style=discord.ButtonStyle.success if existing else discord.ButtonStyle.primary,
            disabled=(self.selected_role_id is None),
            row=3,
        )
        edit_btn.callback = self._on_configure_shop_role
        self.add_item(edit_btn)

        del_btn = discord.ui.Button(
            label="Удалить из магазина",
            style=discord.ButtonStyle.danger,
            disabled=(existing is None),
            row=3,
        )
        del_btn.callback = self._on_delete_shop_role
        self.add_item(del_btn)

    def build_embed(self, guild: discord.Guild | None) -> discord.Embed:
        guild_name = guild.name if guild else str(self.guild_id)
        role_items = [it for it in self.shop_items if it.get("role_id")]

        if self.tab == "general":
            ch_id = self.settings.get("allowed_channel_id")
            role_id = self.settings.get("activity_role_id")
            ch_text = f"<#{ch_id}>" if ch_id else "Не выбран (команды заблокированы до выбора чата)"
            role_text = f"<@&{role_id}>" if role_id else "Не назначена"
            embed = make_embed(
                title=f"Настройки владельца — {guild_name}",
                description="Управление игровым чатом, ролью активности и кастомным магазином ролей.",
                color="primary",
                footer="Только для владельца бота",
            )
            embed.add_field(name="Игровой чат", value=ch_text, inline=True)
            embed.add_field(name="Роль активности", value=role_text, inline=True)
            embed.add_field(name="Ролей в /shop", value=f"**{len(role_items)}** шт.", inline=True)
            return embed

        lines: list[str] = []
        for it in role_items[:20]:
            rid = int(it["role_id"])
            price_str = f"{int(it['price']):,} гем." if it.get("currency") == "gems" else format_money(it["price"])
            role_ref = f"<@&{rid}>" if guild and guild.get_role(rid) else f"`{it['name']}` (`{rid}`)"
            extra = f" — {it['description']}" if it.get("description") else ""
            lines.append(f"• {role_ref} — **{price_str}**{extra}")
        if len(role_items) > 20:
            lines.append(f"...и ещё {len(role_items) - 20}")

        selected_note = "Выбери роль в списке ниже, чтобы добавить её в `/shop` или изменить цену."
        if self.selected_role_id is not None:
            role_obj = guild.get_role(self.selected_role_id) if guild else None
            existing = self._find_shop_item(self.selected_role_id)
            role_label = role_obj.mention if role_obj else f"`{self.selected_role_id}`"
            warn = ""
            if guild and role_obj:
                if role_obj.is_default() or role_obj.managed:
                    warn = "\n⚠️ Нельзя продавать `@everyone` или системную роль интеграции."
                elif guild.me and (not guild.me.guild_permissions.manage_roles or role_obj >= guild.me.top_role):
                    warn = "\n⚠️ Роль бота ниже выбранной роли или нет права `Управление ролями` — выдача при покупке не сработает."
            if existing:
                cur_price = f"{int(existing['price']):,} гем." if existing.get("currency") == "gems" else format_money(existing["price"])
                selected_note = f"Выбрана: {role_label} • В магазине за **{cur_price}**{warn}"
            else:
                selected_note = f"Выбрана: {role_label} • Ещё не в магазине{warn}"

        embed = make_embed(
            title=f"Магазин ролей — {guild_name}",
            description="\n".join(lines) if lines else "В магазине ролей пока пусто.",
            color="primary",
            footer="Роли покупаются игроками в /shop -> Роли",
        )
        embed.add_field(name="Выбранная роль", value=selected_note, inline=False)
        return embed

    def _make_tab_cb(self, tab_id: str):
        async def cb(interaction: discord.Interaction) -> None:
            async with self._view_lock:
                self.tab = tab_id
                if tab_id == "roles":
                    self.shop_items = await db.get_shop_items(self.guild_id)
                self._build_controls()
                await self.update_message(interaction, embed=self.build_embed(interaction.guild), view=self)
        return cb

    async def _on_channel_select(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            ch = interaction.data["values"][0]
            self.settings = await db.upsert_guild_settings(
                self.guild_id,
                allowed_channel_id=int(ch),
                activity_role_id=self.settings.get("activity_role_id"),
            )
            self._build_controls()
            await self.update_message(interaction, embed=self.build_embed(interaction.guild), view=self)

    async def _on_clear_channel(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            self.settings = await db.upsert_guild_settings(
                self.guild_id,
                allowed_channel_id=None,
                activity_role_id=self.settings.get("activity_role_id"),
            )
            self._build_controls()
            await self.update_message(interaction, embed=self.build_embed(interaction.guild), view=self)

    async def _on_role_select(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            vals = interaction.data.get("values") or []
            role_id = int(vals[0]) if vals else None
            self.settings = await db.upsert_guild_settings(
                self.guild_id,
                allowed_channel_id=self.settings.get("allowed_channel_id"),
                activity_role_id=role_id,
            )
            self._build_controls()
            await self.update_message(interaction, embed=self.build_embed(interaction.guild), view=self)

    async def _on_clear_role(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            self.settings = await db.upsert_guild_settings(
                self.guild_id,
                allowed_channel_id=self.settings.get("allowed_channel_id"),
                activity_role_id=None,
            )
            self._build_controls()
            await self.update_message(interaction, embed=self.build_embed(interaction.guild), view=self)

    async def _on_pick_shop_role(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            vals = interaction.data.get("values") or []
            self.selected_role_id = int(vals[0]) if vals else None
            self._build_controls()
            await self.update_message(interaction, embed=self.build_embed(interaction.guild), view=self)

    async def _on_pick_existing_shop_role(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            vals = interaction.data.get("values") or []
            self.selected_role_id = int(vals[0]) if vals else None
            self._build_controls()
            await self.update_message(interaction, embed=self.build_embed(interaction.guild), view=self)

    async def _on_configure_shop_role(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or self.selected_role_id is None:
            await interaction.response.send_message("Сначала выбери роль.", ephemeral=True)
            return
        role = interaction.guild.get_role(self.selected_role_id)
        if role is None:
            await interaction.response.send_message("Выбранная роль больше не найдена на сервере.", ephemeral=True)
            return
        if role.is_default() or role.managed:
            await interaction.response.send_message("Нельзя добавить `@everyone` или управляемую роль интеграции.", ephemeral=True)
            return
        existing = self._find_shop_item(role.id)
        await interaction.response.send_modal(RoleShopPriceModal(self, role, existing))

    async def _on_delete_shop_role(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            if self.selected_role_id is None:
                await interaction.response.send_message("Роль не выбрана.", ephemeral=True)
                return
            ok = await db.delete_shop_item(self.guild_id, role_id=self.selected_role_id)
            if ok:
                self.shop_items = await db.get_shop_items(self.guild_id)
            self._build_controls()
            await self.update_message(interaction, embed=self.build_embed(interaction.guild), view=self)
            await interaction.followup.send(
                "Роль убрана из магазина `/shop`." if ok else "Не удалось удалить роль из базы.",
                ephemeral=True,
            )


class UserCog(commands.Cog, name="User"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._sent_notif_markers: dict[tuple[int, str], str] = {}
        self.smart_notifications_loop.start()

    async def cog_unload(self) -> None:
        self.smart_notifications_loop.cancel()

    async def open_user_preferences_ephemeral(self, interaction: discord.Interaction) -> None:
        user = await db.get_user(interaction.user.id, interaction.guild_id)
        view = UserPreferencesView(interaction.user.id, interaction.guild_id or 0, user)
        await interaction.response.send_message(embed=view.build_embed(user), view=view, ephemeral=True)

    @tasks.loop(minutes=15)
    async def smart_notifications_loop(self) -> None:
        now = datetime.now(timezone.utc)
        rows = await db.list_all_user_ids_for_notifications()
        for row in rows:
            uid = int(row.get("user_id") or 0)
            if not uid:
                continue
            try:
                async with get_user_lock(uid):
                    user = await db.get_user(uid, row.get("guild_id"))
                    if not notification_type_enabled(user, "notify_deposit"):
                        continue
                    snap = deposit_snapshot(user, now)
                    if snap["active"] and snap["ready"]:
                        marker = f"dep:{snap['payout']}"
                        if self._sent_notif_markers.get((uid, "deposit")) != marker:
                            self._sent_notif_markers[(uid, "deposit")] = marker
                            target = self.bot.get_user(uid)
                            if target:
                                try:
                                    await target.send(f"🏦 Твой вклад в **HamsterKombat Casino** созрел! Забери **{format_money(snap['payout'])}** в `/bank`.")
                                except Exception:
                                    pass
            except Exception:
                pass

    @smart_notifications_loop.before_loop
    async def before_smart_loop(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command(name="battlepass", description="Открыть сезонный боевой пропуск и миссии дня")
    async def battlepass(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return
        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            ensure_battle_pass_state(user)
            await db.update_user(interaction.user.id, interaction.guild_id, {"game_stats": user["game_stats"]})
        view = BattlePassView(interaction.user.id, interaction.guild_id or 0, user)
        await safe_edit_original_response(interaction, embed=view.build_embed(user, interaction.user), view=view)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass

    @app_commands.command(name="bp", description="Быстро открыть боевой пропуск")
    async def bp(self, interaction: discord.Interaction):
        await self.battlepass.callback(self, interaction)

    @app_commands.command(name="timers", description="Показать все перезарядки, баффы и мировые события")
    async def timers(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        now = datetime.now(timezone.utc)
        user = await db.get_user(interaction.user.id, interaction.guild_id)
        eff_vip = get_effective_vip_level(user, now=now)

        cmd_entries = [
            ("🎁 /daily", "daily", "last_daily"),
            ("⏱️ /hourly", "hourly", "last_hourly"),
            ("💼 /work", "work", "last_work"),
            ("🕶️ /crime", "crime", "last_crime"),
            ("🎭 /slut", "slut", "last_slut"),
            ("🥷 /steal", "steal", "last_steal"),
            ("⛏️ /dig", "dig", "last_dig"),
            ("🤿 /dive", "dive", "last_dive"),
        ]
        cd_lines: list[str] = []
        for label, ckey, field in cmd_entries:
            ready, next_dt, rem = check_command_cooldown(user, ckey, field, now=now)
            cd_lines.append(f"• {label} — {'✅ Готово' if ready else f'⏳ {format_deadline_ts(next_dt)} (`{format_duration_short(rem)}`)'}")

        rod = str(user.get("rod_level") or "none")
        f_secs = get_fishing_cooldown_seconds(rod, user, now=now)
        f_ready, f_next, f_rem = check_cooldown(user, "last_fish", f_secs, now=now)
        cd_lines.append(f"• 🎣 /fish — {'✅ Готово' if f_ready else f'⏳ {format_deadline_ts(f_next)} (`{format_duration_short(f_rem)}`)'}")

        buffs: list[str] = []
        if is_xp_boost_active(user, now=now):
            buffs.append(f"⚡ x2 Опыт: до {format_deadline_ts(parse_iso_datetime(user.get('buff_xp_until')))}")
        if is_money_boost_active(user, now=now):
            buffs.append(f"💵 x2 Деньги: до {format_deadline_ts(parse_iso_datetime(user.get('buff_money_until')))}")
        dep = deposit_snapshot(user, now)
        if dep["active"]:
            buffs.append(f"🏦 Вклад: {'✅ Готов' if dep['ready'] else format_deadline_ts(dep['end_at'])}")
        hid, hdata = get_owned_house(user)
        if hdata:
            rental = house_state(user).get("active_rental")
            if isinstance(rental, dict):
                buffs.append(f"🤝 Аренда: {format_deadline_ts(parse_iso_datetime(rental['ends_at']))}")
        biz_cnt = sum(normalize_businesses(user.get("businesses")).values())
        if biz_cnt > 0:
            buffs.append(f"💼 Бизнесов: **{biz_cnt}** (управление в `/mybusinesses`)")

        fishing_world = get_world_state(now)
        world_desc = "\n".join(describe_world_lines(fishing_world))
        if fishing_world["active_event"] is not None:
            event_status = f"Активен `{fishing_world['active_event']['name']}` до {format_deadline_ts(fishing_world['active_event']['end_at'])}"
        else:
            event_status = f"Следующее событие: {format_deadline_ts(fishing_world['next_event_window']['start_at'])}"

        embed = make_embed(
            title="⏱️ Таймеры и статусы систем",
            description=f"Эффективный статус: **{format_vip_badge(eff_vip)}**",
            color="info",
            author=interaction.user,
        )
        embed.add_field(name="🔄 Команды и вылазки", value="\n".join(cd_lines), inline=False)
        embed.add_field(name="⚡ Баффы и процессы", value="\n".join(buffs) if buffs else "Нет активных баффов", inline=False)
        embed.add_field(
            name="🌊 Мир рыбалки",
            value=(
                f"{world_desc}\n"
                f"• Смена фазы: {format_deadline_ts(fishing_world['next_phase_change_at'])}\n"
                f"• Погода/спот: {format_deadline_ts(fishing_world['next_hotspot_change_at'])}\n"
                f"• Ивент: {event_status}"
            ),
            inline=False,
        )
        await safe_edit_original_response(interaction, embed=embed)

    @app_commands.command(name="setting", description="Настройки владельца: игровой чат, роль активности и магазин ролей")
    async def setting(self, interaction: discord.Interaction):
        if not await is_bot_owner(self.bot, interaction.user):
            await interaction.response.send_message("Менять настройки бота может только владелец.", ephemeral=True)
            return
        if not interaction.guild_id:
            await interaction.response.send_message("Команда работает только на сервере.", ephemeral=True)
            return
        if not await safe_defer(interaction, ephemeral=True):
            return

        settings = await db.get_guild_settings(interaction.guild_id)
        shop_items = await db.get_shop_items(interaction.guild_id)
        view = ServerSettingsView(interaction.user.id, interaction.guild_id, settings, shop_items, bot=self.bot)
        if await safe_edit_original_response(interaction, embed=view.build_embed(interaction.guild), view=view):
            try:
                view.message = await interaction.original_response()
            except Exception:
                pass


async def setup(bot: commands.Bot):
    await bot.add_cog(UserCog(bot))
