from __future__ import annotations

from datetime import datetime, timedelta, timezone
import random
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from config import BUSINESSES, COLORS, get_next_rank, get_rank
from core.cooldowns import check_command_cooldown, format_duration_short
from core.house_data import get_house_profile_summary
from core.locks import get_user_lock
from core.modifiers import (
    apply_cash_modifiers,
    get_effective_vip_level,
    get_temp_vip_expiry,
    is_money_boost_active,
    is_xp_boost_active,
    parse_iso_datetime,
)
from database import Database, db
from economy_events import CRIME_POOL, SLUT_POOL, WORK_POOL
from inventory_system import find_fish_item, get_fish_items
from progression import (
    PROFILE_THEMES,
    PROFILE_TITLES,
    SEASON_NAME,
    battle_pass_progress_to_next,
    battle_pass_tier,
    get_profile_state,
    get_profile_theme_color,
    get_profile_theme_image,
    get_profile_title_text,
    get_reputation,
    reputation_crime_bonus,
    reputation_label,
    set_active_theme,
    set_active_title,
    set_favorite_catch,
)
from ui.cards import render_profile_card
from ui.components import BaseView
from ui.theme import format_deadline_ts, format_money, format_vip_badge, make_embed
from utils import (
    add_xp_unlocked,
    check_channel,
    check_quest_progress_unlocked,
    safe_defer,
    safe_edit_original_response,
    send_wrong_channel_message,
)


def _rank_ru(rank_key: str, rank_meta: dict[str, Any]) -> str:
    return f"{rank_meta['emoji']} {rank_meta.get('name_ru', rank_key)}"


class FavoriteCatchIdModal(discord.ui.Modal, title="Закрепить трофей в профиле"):
    fish_id_input = discord.ui.TextInput(
        label="ID рыбы из /inventory (или 0 для сброса)",
        placeholder="Например: 12",
        min_length=1,
        max_length=10,
        required=True,
    )

    def __init__(self, custom_view: "ProfileCustomizeView"):
        super().__init__()
        self.custom_view = custom_view

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = str(self.fish_id_input.value or "").strip()
        if not raw.isdigit():
            await interaction.response.send_message("Укажи положительный числовой ID рыбы или `0`.", ephemeral=True)
            return

        fish_id = int(raw)
        async with get_user_lock(self.custom_view.user_id):
            user = await db.get_user(self.custom_view.user_id, self.custom_view.guild_id)
            if fish_id == 0:
                set_favorite_catch(user, None)
                note = "Трофей убран из профиля."
            else:
                fish = find_fish_item(user, fish_id)
                if not fish:
                    await interaction.response.send_message(f"Рыба с ID `#{fish_id}` не найдена.", ephemeral=True)
                    return
                set_favorite_catch(user, fish)
                note = f"Закреплён трофей **{fish.get('name', 'Рыба')}** (`#{fish_id}`)."

            await db.update_user(self.custom_view.user_id, self.custom_view.guild_id, {"game_stats": user["game_stats"]})

        await interaction.response.send_message(note, ephemeral=True)
        await self.custom_view.refresh_customize(interaction)


class ProfileCustomizeView(BaseView):
    def __init__(self, parent: "ProfileView", user: dict[str, Any]):
        super().__init__(owner_id=parent.user_id, timeout=180.0, wrong_owner_message="Это меню настройки открыто не тобой.")
        self.parent = parent
        self.user_id = parent.user_id
        self.guild_id = parent.guild_id
        self._build(user)

    def _build(self, user: dict[str, Any]) -> None:
        self.clear_items()
        pstate = get_profile_state(user)
        unlocked_titles = list(pstate.get("unlocked_titles") or ["rookie"])
        unlocked_themes = list(pstate.get("unlocked_themes") or ["classic"])
        active_title = str(pstate.get("title") or "rookie")
        active_theme = str(pstate.get("theme") or "classic")

        title_opts = [
            discord.SelectOption(
                label=PROFILE_TITLES[k]["name"][:100],
                value=k,
                description=(PROFILE_TITLES[k]["display"] or "Базовый титул")[:100],
                default=(k == active_title),
            )
            for k in unlocked_titles
            if k in PROFILE_TITLES
        ][:25]
        if title_opts:
            t_select = discord.ui.Select(placeholder="Выбрать титул...", options=title_opts, row=0)
            t_select.callback = self._on_title_select
            self.add_item(t_select)

        theme_opts = [
            discord.SelectOption(
                label=PROFILE_THEMES[k]["name"][:100],
                value=k,
                description=f"Тема: {PROFILE_THEMES[k]['name']}"[:100],
                default=(k == active_theme),
            )
            for k in unlocked_themes
            if k in PROFILE_THEMES
        ][:25]
        if theme_opts:
            th_select = discord.ui.Select(placeholder="Выбрать тему...", options=theme_opts, row=1)
            th_select.callback = self._on_theme_select
            self.add_item(th_select)

        trophy_btn = discord.ui.Button(label="Установить трофей", style=discord.ButtonStyle.secondary, row=2)
        trophy_btn.callback = self._on_trophy_btn
        self.add_item(trophy_btn)

        back_btn = discord.ui.Button(label="Назад к профилю", style=discord.ButtonStyle.primary, row=2)
        back_btn.callback = self._on_back
        self.add_item(back_btn)

    def build_embed(self, user: dict[str, Any], member: discord.abc.User) -> discord.Embed:
        pstate = get_profile_state(user)
        title_meta = PROFILE_TITLES.get(str(pstate.get("title") or "rookie"), PROFILE_TITLES["rookie"])
        theme_meta = PROFILE_THEMES.get(str(pstate.get("theme") or "classic"), PROFILE_THEMES["classic"])
        fav = pstate.get("favorite_catch")
        fav_text = f"**{fav['name']}** ({fav['weight_kg']} кг, ${int(fav['price']):,})" if isinstance(fav, dict) else "Не выбран"

        embed = make_embed(
            title="Кастомизация профиля",
            description="Выбери титул, тему оформления или закрепи рыбу-трофей из инвентаря.",
            color=get_profile_theme_color(user, COLORS["primary"]),
            author=member,
            footer=f"Открыто титулов: {len(pstate.get('unlocked_titles', []))} • Тем: {len(pstate.get('unlocked_themes', []))}",
        )
        embed.add_field(name="Титул", value=f"**{title_meta['name']}**\n`{title_meta['display'] or 'Без префикса'}`", inline=True)
        embed.add_field(name="Тема", value=f"**{theme_meta['name']}**", inline=True)
        embed.add_field(name="Трофей", value=fav_text, inline=False)
        img = get_profile_theme_image(user)
        if img:
            embed.set_image(url=img)
        return embed

    async def refresh_customize(self, interaction: discord.Interaction) -> None:
        user = await db.get_user(self.user_id, self.guild_id)
        self._build(user)
        member = interaction.guild.get_member(self.user_id) if interaction.guild else interaction.user
        embed = self.build_embed(user, member or interaction.user)
        await self.update_message(interaction, embed=embed, view=self)

    async def _on_title_select(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            selected = interaction.data["values"][0]
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                set_active_title(user, selected)
                await db.update_user(self.user_id, self.guild_id, {"game_stats": user["game_stats"]})
            await self.refresh_customize(interaction)

    async def _on_theme_select(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            selected = interaction.data["values"][0]
            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                set_active_theme(user, selected)
                await db.update_user(self.user_id, self.guild_id, {"game_stats": user["game_stats"]})
            await self.refresh_customize(interaction)

    async def _on_trophy_btn(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(FavoriteCatchIdModal(self))

    async def _on_back(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            member = interaction.guild.get_member(self.user_id) if interaction.guild else interaction.user
            embed, files = await self.parent.cog.build_profile_payload(member or interaction.user, self.guild_id)
            await self.update_message(interaction, embed=embed, view=self.parent, attachments=files)


class ProfileView(BaseView):
    def __init__(self, cog: "EconomyCog", user_id: int, guild_id: int, target_id: int):
        super().__init__(owner_id=user_id, timeout=180.0, wrong_owner_message="Это меню профиля открыто не тобой.")
        self.cog = cog
        self.user_id = user_id
        self.guild_id = guild_id
        self.target_id = target_id
        is_self = user_id == target_id
        self.customize_btn.disabled = not is_self
        self.settings_btn.disabled = not is_self

    @discord.ui.button(label="Кастомизация", style=discord.ButtonStyle.primary, row=0)
    async def customize_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            user = await db.get_user(self.target_id, self.guild_id)
            custom_view = ProfileCustomizeView(self, user)
            custom_view.message = self.message
            member = interaction.guild.get_member(self.target_id) if interaction.guild else interaction.user
            await self.update_message(
                interaction,
                embed=custom_view.build_embed(user, member or interaction.user),
                view=custom_view,
                attachments=[],
            )

    @discord.ui.button(label="Дом", style=discord.ButtonStyle.secondary, row=0)
    async def house_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            user = await db.get_user(self.target_id, self.guild_id)
            summary = get_house_profile_summary(user)
            member = interaction.guild.get_member(self.target_id) if interaction.guild else interaction.user
            embed = make_embed(
                title=f"Недвижимость — {(member or interaction.user).display_name}",
                description=(
                    f"**Дом:** {summary['house_name']}\n"
                    f"**Подвал:** ур. {summary['basement_level']} • Карты `{summary['gpu_count']}/{summary['gpu_capacity']}`\n"
                    f"**Майнинг:** `{summary['hourly_crypto']:,}/ч` • Кошелёк ур. `{summary['wallet_level']}`\n\n"
                    "Управление домом: `/house`"
                ),
                color=COLORS["info"],
                author=member or interaction.user,
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Бизнесы", style=discord.ButtonStyle.secondary, row=0)
    async def business_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            user = await db.get_user(self.target_id, self.guild_id)
            biz = user.get("businesses") or {}
            lines: list[str] = []
            total_hourly = 0
            for raw_id, raw_cnt in sorted(biz.items(), key=lambda x: int(x[0]) if str(x[0]).isdigit() else 0):
                if not str(raw_id).isdigit() or int(raw_cnt or 0) <= 0:
                    continue
                meta = BUSINESSES.get(int(raw_id))
                if not meta:
                    continue
                cnt = int(raw_cnt)
                per_hour = int(meta["income"] / max(1, int(meta["time"]))) * cnt
                total_hourly += per_hour
                lines.append(f"• {meta['name']} ×{cnt} — ~**{format_money(per_hour)}/ч**")
            text = "\n".join(lines[:12]) if lines else "Бизнесов пока нет. Биржа: `/businesses`."
            if len(lines) > 12:
                text += f"\n...и ещё {len(lines) - 12}"
            embed = make_embed(
                title="Портфель бизнесов",
                description=f"{text}\n\n**Суммарный доход:** ~**{format_money(total_hourly)}/ч**\nУправление: `/mybusinesses`",
                color=COLORS["success"],
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Настройки", style=discord.ButtonStyle.secondary, row=0)
    async def settings_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            user_cog = self.cog.bot.get_cog("User")
            if user_cog is not None and hasattr(user_cog, "open_user_preferences_ephemeral"):
                await user_cog.open_user_preferences_ephemeral(interaction)
                return
            await interaction.response.send_message("Персональные настройки временно недоступны.", ephemeral=True)


class CrimeChoiceView(BaseView):
    def __init__(self, cog: "EconomyCog", user_id: int, guild_id: int):
        super().__init__(owner_id=user_id, timeout=60.0, wrong_owner_message="Это меню выбора дела открыто не тобой.")
        self.cog = cog
        self.user_id = user_id
        self.guild_id = guild_id
        self._resolved = False

    async def _execute_choice(self, interaction: discord.Interaction, risk_tier: str) -> None:
        async with self._view_lock:
            if self._resolved:
                return
            self._resolved = True
            for child in self.children:
                child.disabled = True
            await interaction.response.defer()

            tiers = {
                "safe": {"title": "Карманная кража", "chance": 0.68, "min": 450, "max": 1100, "fine": 0.08, "xp": 25},
                "mid": {"title": "Взлом терминала", "chance": 0.52, "min": 1100, "max": 2600, "fine": 0.14, "xp": 40},
                "high": {"title": "Ограбление хранилища", "chance": 0.36, "min": 2800, "max": 6500, "fine": 0.22, "xp": 65},
            }
            cfg = tiers[risk_tier]
            now = datetime.now(timezone.utc)
            systems_cog = self.cog.bot.get_cog("Systems")
            market_mult = systems_cog.get_market_multiplier(self.guild_id, "crime") if systems_cog and hasattr(systems_cog, "get_market_multiplier") else 1.0

            async with get_user_lock(self.user_id):
                user = await db.get_user(self.user_id, self.guild_id)
                ready, next_dt, rem = check_command_cooldown(user, "crime", "last_crime", now=now)
                if not ready:
                    await safe_edit_original_response(
                        interaction,
                        embed=make_embed(
                            title="Перезарядка /crime",
                            description=f"Следующая попытка {format_deadline_ts(next_dt)} (`{format_duration_short(rem)}`).",
                            color="warning",
                        ),
                        view=None,
                    )
                    return

                rep = get_reputation(user)
                success_chance = min(0.88, max(0.20, cfg["chance"] + reputation_crime_bonus(rep)))
                scenario = random.choice(CRIME_POOL)
                won = random.random() < success_chance

                user["last_crime"] = now.isoformat()
                xp_res = add_xp_unlocked(user, cfg["xp"] if won else 10, now=now)

                if won:
                    base_cash = random.randint(cfg["min"], cfg["max"])
                    payout = apply_cash_modifiers(user, base_cash, market_multiplier=market_mult, apply_vip=False, now=now)
                    final_cash = payout["final"]
                    user["balance"] = int(user.get("balance", 0) or 0) + final_cash
                    user["total_earned"] = int(user.get("total_earned", 0) or 0) + final_cash
                    check_quest_progress_unlocked(user, "earn", final_cash, now=now)
                    check_quest_progress_unlocked(user, "crime", 1, now=now)
                    buff_note = "\nАктивен буст x2 денег." if payout["money_mult"] > 1 else ""
                    embed = make_embed(
                        title=f"{cfg['title']} — Успех",
                        description=f"{scenario['success_text']}\n\nДобыча: **{format_money(final_cash)}** • Опыт: **+{xp_res['gained']} XP**{buff_note}",
                        color="success",
                        author=interaction.user,
                        footer=f"Шанс успеха: {int(round(success_chance * 100))}%",
                    )
                else:
                    wallet = int(user.get("balance", 0) or 0)
                    fine = min(wallet, max(150, int(round(wallet * cfg["fine"])))) if wallet > 0 else 0
                    user["balance"] = max(0, wallet - fine)
                    user["total_lost"] = int(user.get("total_lost", 0) or 0) + fine
                    embed = make_embed(
                        title=f"{cfg['title']} — Провал",
                        description=f"{scenario['fail_text']}\n\nШтраф: **{format_money(fine)}** • Опыт: **+{xp_res['gained']} XP**",
                        color="danger",
                        author=interaction.user,
                        footer=f"На руках: {format_money(user['balance'])}",
                    )

                await db.update_user(
                    self.user_id,
                    self.guild_id,
                    {
                        "balance": user["balance"],
                        "total_earned": user["total_earned"],
                        "total_lost": user["total_lost"],
                        "xp": user["xp"],
                        "level": user["level"],
                        "rank": user["rank"],
                        "last_crime": user["last_crime"],
                        "quests": user.get("quests"),
                        "daily_quests": user.get("daily_quests"),
                        "weekly_quests": user.get("weekly_quests"),
                        "game_stats": user.get("game_stats"),
                    },
                )

            await safe_edit_original_response(interaction, embed=embed, view=None)

    @discord.ui.button(label="Карманка (68%)", style=discord.ButtonStyle.secondary, row=0)
    async def safe_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._execute_choice(interaction, "safe")

    @discord.ui.button(label="Терминал (52%)", style=discord.ButtonStyle.primary, row=0)
    async def mid_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._execute_choice(interaction, "mid")

    @discord.ui.button(label="Сейф (36%)", style=discord.ButtonStyle.danger, row=0)
    async def high_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._execute_choice(interaction, "high")


class EconomyCog(commands.Cog, name="Economy"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def build_profile_payload(
        self,
        member: discord.abc.User,
        guild_id: int | None,
    ) -> tuple[discord.Embed, list[discord.File]]:
        user = await db.get_user(member.id, guild_id)
        now = datetime.now(timezone.utc)

        balance = int(user.get("balance", 0) or 0)
        bank = int(user.get("bank", 0) or 0)
        deposit = int(user.get("deposit", 0) or 0)
        gems = int(user.get("gems", 0) or 0)
        xp = int(user.get("xp", 0) or 0)
        level = int(user.get("level", 1) or 1)
        net_worth = Database._build_live_user_net_worth(user)

        rank_key, rank_meta = get_rank(xp)
        next_rank = get_next_rank(xp)
        if next_rank:
            nr_name, nr_meta = next_rank
            span = max(1, nr_meta["min"] - rank_meta["min"])
            ratio = (xp - rank_meta["min"]) / span
            xp_label = f"{xp:,} / {nr_meta['min']:,} до {nr_meta.get('name_ru', nr_name)}"
        else:
            ratio = 1.0
            xp_label = "Макс. ранг"

        eff_vip = get_effective_vip_level(user, now=now)
        temp_vip_dt = get_temp_vip_expiry(user, now=now)
        vip_text = format_vip_badge(eff_vip)
        if temp_vip_dt:
            vip_text += f" (до {format_deadline_ts(temp_vip_dt)})"

        buffs: list[str] = []
        card_buffs: list[str] = []
        if is_xp_boost_active(user, now=now):
            xp_dt = parse_iso_datetime(user.get("buff_xp_until"))
            buffs.append(f"x2 Опыт ({format_deadline_ts(xp_dt)})")
            card_buffs.append("2x Опыт")
        if is_money_boost_active(user, now=now):
            m_dt = parse_iso_datetime(user.get("buff_money_until"))
            buffs.append(f"x2 Деньги ({format_deadline_ts(m_dt)})")
            card_buffs.append("2x Деньги")

        pstate = get_profile_state(user)
        title_display = get_profile_title_text(user)
        title_name = PROFILE_TITLES.get(str(pstate.get("title") or "rookie"), PROFILE_TITLES["rookie"])["name"]
        bp_tier = battle_pass_tier(user)
        bp_cur, bp_need = battle_pass_progress_to_next(user)
        rep_score = get_reputation(user)
        house_sum = get_house_profile_summary(user, now=now)
        biz_count = sum(int(v or 0) for v in (user.get("businesses") or {}).values())
        fish_count = len(get_fish_items(user))
        fav = pstate.get("favorite_catch")
        fav_line = f"{fav['name']} ({fav['weight_kg']} кг)" if isinstance(fav, dict) else "Нет"
        theme_color = get_profile_theme_color(user, rank_meta["color"])

        avatar_bytes: bytes | None = None
        try:
            avatar_asset = member.display_avatar
            if hasattr(avatar_asset, "read"):
                avatar_bytes = await avatar_asset.with_size(128).read()
        except Exception:
            avatar_bytes = None

        card_buf = render_profile_card(
            display_name=member.display_name,
            title_label=title_name,
            rank_label=rank_meta.get("name_ru", rank_key),
            level=level,
            vip_label=f"VIP {eff_vip}" if eff_vip > 0 else "Игрок",
            xp=xp,
            xp_progress_ratio=ratio,
            xp_progress_label=xp_label,
            balance=balance,
            bank=bank,
            deposit=deposit,
            net_worth=net_worth,
            gems=gems,
            accent_color=theme_color,
            buffs=card_buffs,
            avatar_bytes=avatar_bytes,
        )

        files: list[discord.File] = []
        title_line = f"`{title_display}` • " if title_display else ""
        embed = make_embed(
            title=f"Профиль — {member.display_name}",
            description=f"{title_line}**{_rank_ru(rank_key, rank_meta)}** • Ур. **{level}** • {vip_text}",
            color=theme_color,
            footer=f"{SEASON_NAME} • Трофей: {fav_line}",
        )

        if card_buf is not None:
            files.append(discord.File(card_buf, filename="profile_card.png"))
            embed.set_image(url="attachment://profile_card.png")
            embed.add_field(
                name="Прогресс",
                value=f"БП: **Ур. {bp_tier}** (`{bp_cur}/{bp_need}`)\nРепутация: **{rep_score}** ({reputation_label(rep_score)})",
                inline=True,
            )
            embed.add_field(
                name="Имущество",
                value=f"Дом: **{house_sum['house_name']}**\nБизнесы: **{biz_count}** • Садок: **{fish_count}**",
                inline=True,
            )
            if buffs:
                embed.add_field(name="Бусты", value=" • ".join(buffs), inline=False)
        else:
            embed.set_thumbnail(url=member.display_avatar.url)
            embed.add_field(
                name="Финансы",
                value=f"На руках: **{format_money(balance)}**\nБанк: **{format_money(bank)}** • Вклад: **{format_money(deposit)}**\nГемы: **{gems:,}** • Капитал: **{format_money(net_worth)}**",
                inline=True,
            )
            embed.add_field(
                name="Имущество и БП",
                value=f"БП: **Ур. {bp_tier}** (`{bp_cur}/{bp_need}`)\nРепутация: **{rep_score}**\nДом: **{house_sum['house_name']}** • Бизнесов: **{biz_count}**",
                inline=True,
            )
            if buffs:
                embed.add_field(name="Бусты", value=" • ".join(buffs), inline=False)

        return embed, files

    @app_commands.command(name="profile", description="Показать игровой профиль и капитал")
    async def profile(self, interaction: discord.Interaction, member: discord.Member | None = None):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        target = member or interaction.user
        embed, files = await self.build_profile_payload(target, interaction.guild_id)
        view = ProfileView(self, interaction.user.id, interaction.guild_id or 0, target.id)
        await safe_edit_original_response(interaction, embed=embed, view=view, attachments=files)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass

    @app_commands.command(name="daily", description="Забрать ежедневную награду и поддержать серию")
    async def daily(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        now = datetime.now(timezone.utc)
        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            ready, next_dt, rem = check_command_cooldown(user, "daily", "last_daily", now=now)
            if not ready:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(
                        title="Ежедневная награда на перезарядке",
                        description=f"Будет доступна {format_deadline_ts(next_dt)} (`{format_duration_short(rem)}`).",
                        color="warning",
                    ),
                )
                return

            last_dt = parse_iso_datetime(user.get("last_daily"))
            old_streak = int(user.get("daily_streak", 0) or 0)
            new_streak = old_streak + 1 if (last_dt and (now - last_dt) <= timedelta(hours=48)) else 1

            base_money = 1_500 + min(new_streak, 30) * 250
            payout = apply_cash_modifiers(user, base_money, apply_vip=True, apply_money_buff=True, now=now)
            gems_gain = 5 + min(15, new_streak // 2)

            user["balance"] = int(user.get("balance", 0) or 0) + payout["final"]
            user["gems"] = int(user.get("gems", 0) or 0) + gems_gain
            user["daily_streak"] = new_streak
            user["last_daily"] = now.isoformat()
            user["total_earned"] = int(user.get("total_earned", 0) or 0) + payout["final"]
            xp_res = add_xp_unlocked(user, 60 + min(new_streak, 20) * 5, now=now)
            check_quest_progress_unlocked(user, "earn", payout["final"], now=now)

            await db.update_user(
                interaction.user.id,
                interaction.guild_id,
                {
                    "balance": user["balance"],
                    "gems": user["gems"],
                    "daily_streak": new_streak,
                    "last_daily": user["last_daily"],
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

        mods: list[str] = []
        if payout["vip_mult"] > 1:
            mods.append(f"VIP ×{payout['vip_mult']:.2g}")
        if payout["money_mult"] > 1:
            mods.append("Буст ×2")
        mod_line = f"\nБонусы: **{' • '.join(mods)}**" if mods else ""

        embed = make_embed(
            title="Ежедневная награда",
            description=(
                f"Серия: **{new_streak} дн.**\n"
                f"Деньги: **+{format_money(payout['final'])}** • Гемы: **+{gems_gain}** • Опыт: **+{xp_res['gained']} XP**"
                f"{mod_line}"
            ),
            color="success",
            author=interaction.user,
            footer=f"На руках: {format_money(user['balance'])}",
        )
        await safe_edit_original_response(interaction, embed=embed)

    @app_commands.command(name="hourly", description="Забрать почасовой бонус")
    async def hourly(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        now = datetime.now(timezone.utc)
        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            ready, next_dt, rem = check_command_cooldown(user, "hourly", "last_hourly", now=now)
            if not ready:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(
                        title="Почасовой бонус перезаряжается",
                        description=f"Будет готов {format_deadline_ts(next_dt)} (`{format_duration_short(rem)}`).",
                        color="warning",
                    ),
                )
                return

            base_money = random.randint(350, 750)
            payout = apply_cash_modifiers(user, base_money, apply_vip=True, apply_money_buff=True, now=now)
            user["balance"] = int(user.get("balance", 0) or 0) + payout["final"]
            user["total_earned"] = int(user.get("total_earned", 0) or 0) + payout["final"]
            user["last_hourly"] = now.isoformat()
            xp_res = add_xp_unlocked(user, 20, now=now)
            check_quest_progress_unlocked(user, "hourly", 1, now=now)
            check_quest_progress_unlocked(user, "earn", payout["final"], now=now)

            await db.update_user(
                interaction.user.id,
                interaction.guild_id,
                {
                    "balance": user["balance"],
                    "total_earned": user["total_earned"],
                    "last_hourly": user["last_hourly"],
                    "xp": user["xp"],
                    "level": user["level"],
                    "rank": user["rank"],
                    "quests": user.get("quests"),
                    "daily_quests": user.get("daily_quests"),
                    "weekly_quests": user.get("weekly_quests"),
                    "game_stats": user.get("game_stats"),
                },
            )

        embed = make_embed(
            title="Почасовой бонус",
            description=(
                f"Получено: **+{format_money(payout['final'])}** • Опыт: **+{xp_res['gained']} XP**\n"
                f"На руках: {format_money(user['balance'])}"
            ),
            color="success",
            author=interaction.user,
        )
        await safe_edit_original_response(interaction, embed=embed)

    @app_commands.command(name="work", description="Выйти на смену и заработать денег")
    async def work(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        now = datetime.now(timezone.utc)
        systems_cog = self.bot.get_cog("Systems")
        market_mult = systems_cog.get_market_multiplier(interaction.guild_id, "work") if systems_cog and hasattr(systems_cog, "get_market_multiplier") else 1.0

        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            ready, next_dt, rem = check_command_cooldown(user, "work", "last_work", now=now)
            if not ready:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(
                        title="Отдых после смены",
                        description=f"Следующая смена {format_deadline_ts(next_dt)} (`{format_duration_short(rem)}`).",
                        color="warning",
                    ),
                )
                return

            level = max(1, int(user.get("level", 1) or 1))
            base_salary = random.randint(700, 1400) + min(level * 45, 2500)
            payout = apply_cash_modifiers(user, base_salary, market_multiplier=market_mult, apply_vip=True, now=now)
            scenario = random.choice(WORK_POOL)

            user["balance"] = int(user.get("balance", 0) or 0) + payout["final"]
            user["total_earned"] = int(user.get("total_earned", 0) or 0) + payout["final"]
            user["last_work"] = now.isoformat()
            xp_res = add_xp_unlocked(user, 35, now=now)
            check_quest_progress_unlocked(user, "work", 1, now=now)
            check_quest_progress_unlocked(user, "earn", payout["final"], now=now)

            await db.update_user(
                interaction.user.id,
                interaction.guild_id,
                {
                    "balance": user["balance"],
                    "total_earned": user["total_earned"],
                    "last_work": user["last_work"],
                    "xp": user["xp"],
                    "level": user["level"],
                    "rank": user["rank"],
                    "quests": user.get("quests"),
                    "daily_quests": user.get("daily_quests"),
                    "weekly_quests": user.get("weekly_quests"),
                    "game_stats": user.get("game_stats"),
                },
            )

        note = "\nАктивен буст x2 денег." if payout["money_mult"] > 1 else ""
        embed = make_embed(
            title="Рабочая смена",
            description=f"{scenario['summary']}\n\nОплата: **+{format_money(payout['final'])}** • Опыт: **+{xp_res['gained']} XP**{note}",
            color="success",
            author=interaction.user,
            footer=f"На руках: {format_money(user['balance'])}",
        )
        await safe_edit_original_response(interaction, embed=embed)

    @app_commands.command(name="crime", description="Выбрать криминальное дело с риском и наградой")
    async def crime(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        now = datetime.now(timezone.utc)
        user = await db.get_user(interaction.user.id, interaction.guild_id)
        ready, next_dt, rem = check_command_cooldown(user, "crime", "last_crime", now=now)
        if not ready:
            await safe_edit_original_response(
                interaction,
                embed=make_embed(
                    title="Перезарядка /crime",
                    description=f"Доступно {format_deadline_ts(next_dt)} (`{format_duration_short(rem)}`).",
                    color="warning",
                ),
            )
            return

        rep = get_reputation(user)
        rep_bonus_pct = int(round(reputation_crime_bonus(rep) * 100))
        view = CrimeChoiceView(self, interaction.user.id, interaction.guild_id or 0)
        embed = make_embed(
            title="Выбор дела",
            description=(
                "Оцени риск и выбери цель:\n"
                "• **Карманка** — `68%` успеха, `$450 – $1,100`\n"
                "• **Терминал** — `52%` успеха, `$1,100 – $2,600`\n"
                "• **Сейф** — `36%` успеха, `$2,800 – $6,500`\n\n"
                f"Поправка от репутации: `{rep_bonus_pct:+d}%`"
            ),
            color="danger",
            author=interaction.user,
        )
        await safe_edit_original_response(interaction, embed=embed, view=view)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass

    @app_commands.command(name="slut", description="Рискованная подработка за быстрые деньги")
    async def slut(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        now = datetime.now(timezone.utc)
        async with get_user_lock(interaction.user.id):
            user = await db.get_user(interaction.user.id, interaction.guild_id)
            ready, next_dt, rem = check_command_cooldown(user, "slut", "last_slut", now=now)
            if not ready:
                await safe_edit_original_response(
                    interaction,
                    embed=make_embed(
                        title="Перезарядка",
                        description=f"Повторная попытка возможна {format_deadline_ts(next_dt)} (`{format_duration_short(rem)}`).",
                        color="warning",
                    ),
                )
                return

            user["last_slut"] = now.isoformat()
            scenario = random.choice(SLUT_POOL)
            won = random.random() < float(scenario.get("success_rate", 0.62))
            if won:
                base_cash = random.randint(int(scenario.get("reward_min", 900)), int(scenario.get("reward_max", 2300)))
                payout = apply_cash_modifiers(user, base_cash, apply_vip=True, now=now)
                final_cash = payout["final"]
                user["balance"] = int(user.get("balance", 0) or 0) + final_cash
                user["total_earned"] = int(user.get("total_earned", 0) or 0) + final_cash
                xp_res = add_xp_unlocked(user, 30, now=now)
                check_quest_progress_unlocked(user, "earn", final_cash, now=now)
                embed = make_embed(
                    title="Авантюра удалась",
                    description=f"{scenario['success_text']}\n\nЗаработок: **+{format_money(final_cash)}** • Опыт: **+{xp_res['gained']} XP**",
                    color="success",
                    author=interaction.user,
                )
            else:
                wallet = int(user.get("balance", 0) or 0)
                loss = min(wallet, random.randint(int(scenario.get("loss_min", 250)), int(scenario.get("loss_max", 900)))) if wallet > 0 else 0
                user["balance"] = max(0, wallet - loss)
                user["total_lost"] = int(user.get("total_lost", 0) or 0) + loss
                xp_res = add_xp_unlocked(user, 10, now=now)
                embed = make_embed(
                    title="Сделка сорвалась",
                    description=f"{scenario['fail_text']}\n\nПотеряно: **{format_money(loss)}** • Опыт: **+{xp_res['gained']} XP**",
                    color="danger",
                    author=interaction.user,
                )

            await db.update_user(
                interaction.user.id,
                interaction.guild_id,
                {
                    "balance": user["balance"],
                    "total_earned": user["total_earned"],
                    "total_lost": user["total_lost"],
                    "last_slut": user["last_slut"],
                    "xp": user["xp"],
                    "level": user["level"],
                    "rank": user["rank"],
                    "quests": user.get("quests"),
                    "daily_quests": user.get("daily_quests"),
                    "weekly_quests": user.get("weekly_quests"),
                    "game_stats": user.get("game_stats"),
                },
            )

        await safe_edit_original_response(interaction, embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(EconomyCog(bot))
