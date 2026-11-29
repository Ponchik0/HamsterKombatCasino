from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.bank import deposit_snapshot
from cogs.fishing_world import describe_world_lines, get_world_state
from config import ADMIN_IDS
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


class ServerSettingsView(BaseView):
    """Native ChannelSelect + RoleSelect guild configuration UI."""

    def __init__(self, admin_id: int, guild_id: int, settings: dict[str, Any]):
        super().__init__(owner_id=admin_id, timeout=180.0, wrong_owner_message="Настройки сервера может менять только администратор, открывший меню.")
        self.guild_id = guild_id
        self.settings = settings
        self._build_controls()

    def _build_controls(self) -> None:
        self.clear_items()
        ch_sel = discord.ui.ChannelSelect(
            placeholder="Выбери игровой канал для команд казино...",
            channel_types=[discord.ChannelType.text],
            min_values=1,
            max_values=1,
            row=0,
        )
        ch_sel.callback = self._on_channel_select
        self.add_item(ch_sel)

        role_sel = discord.ui.RoleSelect(
            placeholder="Выбери роль активности (необязательно)...",
            min_values=0,
            max_values=1,
            row=1,
        )
        role_sel.callback = self._on_role_select
        self.add_item(role_sel)

        clear_role_btn = discord.ui.Button(label="🧹 Сбросить роль активности", style=discord.ButtonStyle.secondary, row=2)
        clear_role_btn.callback = self._on_clear_role
        self.add_item(clear_role_btn)

    def build_embed(self, guild: discord.Guild | None) -> discord.Embed:
        ch_id = self.settings.get("allowed_channel_id")
        role_id = self.settings.get("activity_role_id")
        ch_text = f"<#{ch_id}>" if ch_id else "❌ Не выбран (бот заблокирован до настройки)"
        role_text = f"<@&{role_id}>" if role_id else "Не назначена"
        return make_embed(
            title=f"🛠️ Настройки сервера — {guild.name if guild else self.guild_id}",
            description=(
                f"**Игровой канал:** {ch_text}\n"
                f"**Роль активности:** {role_text}\n\n"
                "Используй выпадающие списки ниже — выбор сохраняется мгновенно."
            ),
            color="primary",
        )

    async def _on_channel_select(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            ch = interaction.data["values"][0]
            self.settings = await db.upsert_guild_settings(
                self.guild_id,
                allowed_channel_id=int(ch),
                activity_role_id=self.settings.get("activity_role_id"),
            )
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
            await self.update_message(interaction, embed=self.build_embed(interaction.guild), view=self)

    async def _on_clear_role(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            self.settings = await db.upsert_guild_settings(
                self.guild_id,
                allowed_channel_id=self.settings.get("allowed_channel_id"),
                activity_role_id=None,
            )
            await self.update_message(interaction, embed=self.build_embed(interaction.guild), view=self)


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

    @app_commands.command(name="setting", description="Настроить игровой канал и роль активности для сервера")
    async def setting(self, interaction: discord.Interaction):
        is_admin = interaction.user.id in ADMIN_IDS or (
            interaction.guild is not None and interaction.user.guild_permissions.administrator
        )
        if not is_admin:
            await interaction.response.send_message("Менять настройки сервера может только администратор.", ephemeral=True)
            return
        if not interaction.guild_id:
            await interaction.response.send_message("Команда работает только на сервере.", ephemeral=True)
            return
        if not await safe_defer(interaction, ephemeral=True):
            return

        settings = await db.get_guild_settings(interaction.guild_id)
        view = ServerSettingsView(interaction.user.id, interaction.guild_id, settings)
        await safe_edit_original_response(interaction, embed=view.build_embed(interaction.guild), view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(UserCog(bot))
