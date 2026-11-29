from __future__ import annotations

from datetime import datetime, timezone
import random
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import COLORS, FISH_RARITIES, FISHING_RODS
from core.cooldowns import check_cooldown, format_duration_short, get_fishing_cooldown_seconds
from core.house_data import has_furniture
from core.locks import get_user_lock
from core.modifiers import apply_cash_modifiers, get_effective_vip_level
from database import db
from inventory_system import add_fish_item, add_general_item, ensure_inventory_state
from ui.components import BaseView
from ui.theme import format_deadline_ts, format_money, make_embed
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
from cogs.fishing_world import (
    FISHING_BAITS,
    FISHING_TACKLES,
    FISHING_ZONES,
    describe_world_lines,
    get_world_state,
    roll_catch,
)

ROD_ORDER: tuple[str, ...] = ("none", "wooden", "fiberglass", "carbon", "diamond")
ROD_DESCRIPTIONS: dict[str, str] = {
    "none": "Простой крючок без бонусов, но рыбачить можно сразу.",
    "wooden": "Базовая удочка для уверенного старта и ускорения клёва.",
    "fiberglass": "Надёжная удочка с заметным бустом на редкую рыбу.",
    "carbon": "Сильная удочка для серьёзного улова и короткого кулдауна.",
    "diamond": "Топовая удочка с лучшим шансом на трофеи и быстрейшим клёвом.",
}
BAIT_SHOP_ROTATION_HOURS = 2
BAIT_SHOP_OFFER_COUNT = 6


def ensure_fishing_state(user: dict[str, Any]) -> dict[str, Any]:
    """Ensure fishing progression & gear state inside user['game_stats']['_systems']['fishing']."""
    game_stats = user.setdefault("game_stats", {})
    systems = game_stats.setdefault("_systems", {})
    raw = systems.get("fishing")
    if not isinstance(raw, dict):
        raw = {}
        systems["fishing"] = raw

    unlocked_zones = [z for z in (raw.get("unlocked_zones") or ["river_bank"]) if z in FISHING_ZONES]
    if "river_bank" not in unlocked_zones:
        unlocked_zones.insert(0, "river_bank")
    raw["unlocked_zones"] = unlocked_zones

    unlocked_tackles = [t for t in (raw.get("unlocked_tackles") or ["starter"]) if t in FISHING_TACKLES]
    if "starter" not in unlocked_tackles:
        unlocked_tackles.insert(0, "starter")
    raw["unlocked_tackles"] = unlocked_tackles

    if raw.get("equipped_zone") not in unlocked_zones:
        raw["equipped_zone"] = unlocked_zones[0]
    if raw.get("equipped_tackle") not in unlocked_tackles:
        raw["equipped_tackle"] = unlocked_tackles[0]

    bait_stock = raw.get("bait_stock")
    if not isinstance(bait_stock, dict):
        bait_stock = {}
    clean_stock = {k: max(0, int(bait_stock.get(k, 0) or 0)) for k in FISHING_BAITS}
    raw["bait_stock"] = clean_stock

    eq_bait = raw.get("equipped_bait")
    if eq_bait and (eq_bait not in FISHING_BAITS or clean_stock.get(eq_bait, 0) <= 0):
        raw["equipped_bait"] = None

    raw.setdefault("catches_count", 0)
    raw.setdefault("bosses_caught", 0)
    return raw


def get_bait_shop_rotation(now: datetime | None = None) -> list[str]:
    """Return deterministic rotating bait keys every BAIT_SHOP_ROTATION_HOURS."""
    current = now or datetime.now(timezone.utc)
    bucket = int(current.timestamp() // (BAIT_SHOP_ROTATION_HOURS * 3600))
    rng = random.Random(f"bait_rot:{bucket}")
    all_keys = list(FISHING_BAITS.keys())
    always = ["worms"] if "worms" in FISHING_BAITS else []
    others = [k for k in all_keys if k not in always]
    picked = rng.sample(others, min(max(0, BAIT_SHOP_OFFER_COUNT - len(always)), len(others)))
    return always + picked


class FishingView(BaseView):
    def __init__(self, cog: "FishingCog", user_id: int, guild_id: int, user: dict[str, Any]):
        super().__init__(owner_id=user_id, timeout=180.0, wrong_owner_message="Это меню рыбалки открыто для другого игрока.")
        self.cog = cog
        self.user_id = user_id
        self.guild_id = guild_id
        self._build_controls(user)

    def _build_controls(self, user: dict[str, Any]) -> None:
        self.clear_items()
        fstate = ensure_fishing_state(user)

        zone_opts = [
            discord.SelectOption(
                label=FISHING_ZONES[k]["name"][:100],
                value=k,
                emoji=FISHING_ZONES[k].get("emoji", "🌊"),
                default=(k == fstate["equipped_zone"]),
            )
            for k in fstate["unlocked_zones"]
            if k in FISHING_ZONES
        ][:25]
        if zone_opts:
            z_sel = discord.ui.Select(placeholder="Локация...", options=zone_opts, row=0)
            z_sel.callback = self._on_zone_select
            self.add_item(z_sel)

        tackle_opts = [
            discord.SelectOption(
                label=FISHING_TACKLES[k]["name"][:100],
                value=k,
                emoji=FISHING_TACKLES[k].get("emoji", "🪝"),
                default=(k == fstate["equipped_tackle"]),
            )
            for k in fstate["unlocked_tackles"]
            if k in FISHING_TACKLES
        ][:25]
        if tackle_opts:
            t_sel = discord.ui.Select(placeholder="Снасть...", options=tackle_opts, row=1)
            t_sel.callback = self._on_tackle_select
            self.add_item(t_sel)

        bait_opts = [
            discord.SelectOption(
                label="Без наживки (обычный крючок)",
                value="__none__",
                default=(fstate.get("equipped_bait") is None),
            )
        ]
        for bk, cnt in fstate["bait_stock"].items():
            if cnt > 0 and bk in FISHING_BAITS:
                bait_opts.append(
                    discord.SelectOption(
                        label=f"{FISHING_BAITS[bk]['name']} (×{cnt})"[:100],
                        value=bk,
                        emoji=FISHING_BAITS[bk].get("emoji", "🪱"),
                        default=(bk == fstate.get("equipped_bait")),
                    )
                )
        b_sel = discord.ui.Select(placeholder="Наживка...", options=bait_opts[:25], row=2)
        b_sel.callback = self._on_bait_select
        self.add_item(b_sel)

        cast_btn = discord.ui.Button(label="🎣 Забросить удочку", style=discord.ButtonStyle.success, row=3)
        cast_btn.callback = self._on_cast
        self.add_item(cast_btn)

    async def _persist_selection(self, interaction: discord.Interaction, field: str, value: Any, label: str) -> None:
        async with get_user_lock(self.user_id):
            user = await db.get_user(self.user_id, self.guild_id)
            fstate = ensure_fishing_state(user)
            fstate[field] = value
            await db.update_user(self.user_id, self.guild_id, {"game_stats": user["game_stats"]})
        self._build_controls(user)
        await self.update_message(interaction, view=self)
        await interaction.followup.send(label, ephemeral=True)

    async def _on_zone_select(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            key = interaction.data["values"][0]
            await self._persist_selection(interaction, "equipped_zone", key, f"Выбрана локация: **{FISHING_ZONES[key]['name']}**.")

    async def _on_tackle_select(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            key = interaction.data["values"][0]
            await self._persist_selection(interaction, "equipped_tackle", key, f"Установлена снасть: **{FISHING_TACKLES[key]['name']}**.")

    async def _on_bait_select(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            raw = interaction.data["values"][0]
            val = None if raw == "__none__" else raw
            name = "без наживки" if val is None else FISHING_BAITS[val]["name"]
            await self._persist_selection(interaction, "equipped_bait", val, f"Выбрана наживка: **{name}**.")

    async def _on_cast(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            await self.ensure_deferred(interaction, ephemeral=False)
            embed, user = await self.cog.perform_cast(self.user_id, self.guild_id, interaction.user)
            self._build_controls(user)
            await self.update_message(interaction, embed=embed, view=self)


class FishingCog(commands.Cog, name="Fishing"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._last_world_event_announced: dict[int, str] = {}
        self.world_event_loop.start()

    async def cog_unload(self) -> None:
        self.world_event_loop.cancel()

    @tasks.loop(minutes=5)
    async def world_event_loop(self) -> None:
        world = get_world_state()
        active = world.get("active_event")
        if not active:
            return
        event_uid = f"{active['key']}:{int(active['start_at'].timestamp())}"
        for guild in self.bot.guilds:
            if self._last_world_event_announced.get(guild.id) == event_uid:
                continue
            allowed = await resolve_allowed_channel_id(guild, guild.id)
            if not allowed:
                continue
            ch = get_preferred_guild_text_channel(self.bot, guild.id, allowed)
            if ch is None:
                continue
            self._last_world_event_announced[guild.id] = event_uid
            embed = make_embed(
                title=f"🌊 Мировое событие рыбалки: {active['name']}",
                description=(
                    f"{active.get('description', 'На водоёмах начался особый клёв!')}\n\n"
                    f"Завершится: {format_deadline_ts(active['end_at'])}\n"
                    "Используй `/fish`, чтобы поймать редких рыб и боссов!"
                ),
                color=COLORS["info"],
            )
            try:
                await ch.send(embed=embed)
            except Exception:
                pass

    @world_event_loop.before_loop
    async def before_world_event_loop(self) -> None:
        await self.bot.wait_until_ready()

    async def perform_cast(
        self,
        user_id: int,
        guild_id: int | None,
        actor: discord.abc.User,
    ) -> tuple[discord.Embed, dict[str, Any]]:
        now = datetime.now(timezone.utc)
        async with get_user_lock(user_id):
            user = await db.get_user(user_id, guild_id)
            fstate = ensure_fishing_state(user)
            rod_key = str(user.get("rod_level") or "none")
            if rod_key not in FISHING_RODS:
                rod_key = "none"

            cd_secs = get_fishing_cooldown_seconds(rod_key, user, now=now)
            ready, next_dt, rem = check_cooldown(user, "last_fish", cd_secs, now=now)
            if not ready:
                world = get_world_state(now)
                embed = make_embed(
                    title="⏳ Удочка перезаряжается",
                    description=(
                        f"Следующий заброс: {format_deadline_ts(next_dt)} (`{format_duration_short(rem)}`).\n\n"
                        + "\n".join(describe_world_lines(world))
                    ),
                    color="warning",
                    author=actor,
                    footer=f"Кулдаун для {FISHING_RODS[rod_key]['name']}: {format_duration_short(cd_secs)}",
                )
                return embed, user

            zone_key = fstate["equipped_zone"]
            tackle_key = fstate["equipped_tackle"]
            bait_key = fstate.get("equipped_bait")
            bait_cfg = None
            consumed_bait_name = "Без наживки"
            if bait_key and fstate["bait_stock"].get(bait_key, 0) > 0 and bait_key in FISHING_BAITS:
                fstate["bait_stock"][bait_key] -= 1
                bait_cfg = FISHING_BAITS[bait_key]
                consumed_bait_name = bait_cfg["name"]
                if fstate["bait_stock"][bait_key] <= 0:
                    fstate["equipped_bait"] = None

            rod_bonus = float(FISHING_RODS[rod_key]["bonus"])
            if has_furniture(user, "aquarium"):
                rod_bonus *= 1.10

            catch = roll_catch(
                rod_bonus=rod_bonus,
                tackle=FISHING_TACKLES[tackle_key],
                bait=bait_cfg,
                zone_key=zone_key,
                now=now,
            )

            ensure_inventory_state(user)
            fish_entry = add_fish_item(
                user,
                species_id=str(catch["species_id"]),
                name=str(catch["name"]),
                emoji=str(catch.get("emoji", "🐟")),
                rarity=str(catch["rarity"]),
                rarity_name=str(catch["rarity_name"]),
                price=int(catch["price"]),
                zone_key=str(catch["zone_key"]),
                zone=str(catch["zone_name"]),
                weight_kg=float(catch["weight_kg"]),
                caught_at=now.isoformat(),
                extra={"boss": bool(catch.get("boss"))},
            )
            fstate["catches_count"] = int(fstate.get("catches_count", 0) or 0) + 1
            if catch.get("boss"):
                fstate["bosses_caught"] = int(fstate.get("bosses_caught", 0) or 0) + 1

            user["last_fish"] = now.isoformat()
            base_xp = {"common": 18, "uncommon": 28, "rare": 45, "epic": 75, "legendary": 130}.get(catch["rarity"], 20)
            xp_res = add_xp_unlocked(user, base_xp + (50 if catch.get("boss") else 0), now=now)
            check_quest_progress_unlocked(user, "fish", 1, now=now)
            if catch["rarity"] == "legendary":
                check_quest_progress_unlocked(user, "fish_legendary", 1, now=now)

            bonus_chest_line = ""
            if random.random() < (0.045 if has_furniture(user, "aquarium") else 0.03):
                chest_payout = apply_cash_modifiers(user, random.randint(2_500, 9_500), now=now)["final"]
                case_item = add_general_item(
                    user,
                    item_type="case",
                    code="rare",
                    name="Затонувший редкий кейс",
                    description="Поднят со дна во время рыбалки. Открой в /inventory!",
                    quantity=1,
                    payload={"case_type": "rare"},
                )
                user["balance"] = int(user.get("balance", 0) or 0) + chest_payout
                user["total_earned"] = int(user.get("total_earned", 0) or 0) + chest_payout
                check_quest_progress_unlocked(user, "earn", chest_payout, now=now)
                bonus_chest_line = (
                    f"\n🧰 **Со дна поднят клад!** +**{format_money(chest_payout)}** "
                    f"и редкий кейс (`#{case_item['id']}`)!"
                )

            await db.update_user(
                user_id,
                guild_id,
                {
                    "balance": user["balance"],
                    "total_earned": user["total_earned"],
                    "last_fish": user["last_fish"],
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

        rarity_info = FISH_RARITIES.get(catch["rarity"], FISH_RARITIES["common"])
        boss_tag = " 👑 **[БОСС]**" if catch.get("boss") else ""
        world_lines = "\n".join(describe_world_lines(catch["world_state"]))
        eff_vip = get_effective_vip_level(user, now=now)
        next_ready = datetime.fromtimestamp(now.timestamp() + cd_secs, tz=timezone.utc)

        embed = make_embed(
            title=f"{catch.get('emoji', rarity_info['emoji'])} Улов: {catch['name']}{boss_tag}",
            description=(
                f"Редкость: **{catch['rarity_name']}** • Вес: **{catch['weight_kg']} кг**\n"
                f"Оценка: **{format_money(catch['price'])}** • ID в `/inventory`: `#{fish_entry['id']}`\n"
                f"Опыт: **+{xp_res['gained']} XP**"
                f"{bonus_chest_line}\n\n"
                f"Локация: **{catch['zone_name']}**\n"
                f"Снасть: **{FISHING_TACKLES[tackle_key]['name']}** • Наживка: **{consumed_bait_name}**\n"
                f"{world_lines}"
            ),
            color=catch.get("color", COLORS["info"]),
            author=actor,
            footer=f"Следующий заброс {format_duration_short(cd_secs)} • VIP ур. {eff_vip} • Следующий: {next_ready.strftime('%H:%M UTC')}",
        )
        return embed, user

    @app_commands.command(name="fish", description="Забросить удочку и выбрать локацию или снасти")
    async def fish(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return

        embed, user = await self.perform_cast(interaction.user.id, interaction.guild_id, interaction.user)
        view = FishingView(self, interaction.user.id, interaction.guild_id or 0, user)
        await safe_edit_original_response(interaction, embed=embed, view=view)
        try:
            view.message = await interaction.original_response()
        except Exception:
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(FishingCog(bot))
