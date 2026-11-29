from __future__ import annotations

import io

import discord
from PIL import Image

from cogs.bank import BankView
from cogs.business import BusinessMarketView, MyBusinessesView
from cogs.cases import CasesMenuView
from cogs.economy import EconomyCog, ProfileView
from cogs.fishing import FishingView, ensure_fishing_state
from cogs.help import HelpView
from cogs.house import HouseView
from cogs.inventory import InventoryView
from cogs.shop import UnifiedShopView
from cogs.systems import BlackMarketView, ContractsView
from cogs.updates import UpdatesView
from cogs.user import BattlePassView, ServerSettingsView
from cogs.views import BlackjackGame, BlackjackView
from core.config import OWNER_IDS
from core.database import Database
from economy_events import CRIME_POOL, SLUT_POOL, WORK_POOL
from inventory_system import get_fish_items
import main
from ui.cards import render_blackjack_table, render_profile_card
from utils import is_bot_owner


class _DummyAvatar:
    url = "https://cdn.discordapp.com/embed/avatars/0.png"


class _DummyActor:
    id = 123
    display_name = "HamsterKing"
    display_avatar = _DummyAvatar()


def _dummy_user() -> dict:
    user = {
        "user_id": 123,
        "guild_id": 456,
        **{k: (v.copy() if isinstance(v, (dict, list)) else v) for k, v in Database.NEW_USER_TEMPLATE.items()},
    }
    ensure_fishing_state(user)
    return user


async def test_all_cogs_load_cleanly_without_easter_or_duplicates():
    bot = main.CasinoBot()
    try:
        await bot.setup_hook()

        cmd_names = {cmd.name for cmd in bot.tree.get_commands()}
        assert "easter" not in cmd_names
        assert "eggcollection" not in cmd_names
        assert "quest" not in cmd_names

        expected = {
            "profile", "daily", "hourly", "work", "crime", "slut",
            "bank", "transfer", "businesses", "mybusinesses",
            "blackjack", "bj", "roulette", "slots", "dice",
            "fish", "dig", "dive", "house", "cases", "opencase", "fortunewheel",
            "shop", "inventory", "steal", "duel",
            "create_clan", "clan_info", "clan_invite",
            "top", "stats", "quests", "contracts", "blackmarket",
            "battlepass", "bp", "timers", "setting",
            "lottery", "buy_ticket", "draw_lottery", "rank",
            "hohelp", "updates", "give_money", "give_gems", "set_vip", "reset_profile",
        }
        missing = expected - cmd_names
        assert not missing, f"Missing expected commands: {missing}"
    finally:
        for cog_name in list(bot.cogs):
            await bot.remove_cog(cog_name)
        await bot.close()


async def test_standard_views_instantiate_under_discord_limits():
    user = _dummy_user()
    bot = main.CasinoBot()
    actor = _DummyActor()
    try:
        eco_cog = EconomyCog(bot)
        bj_game = BlackjackGame(123, 456, 5_000)
        bj_view = BlackjackView(bj_game, actor)  # type: ignore[arg-type]
        house_view = HouseView(123, 456, actor, user)  # type: ignore[arg-type]

        views: list[discord.ui.View] = [
            BankView(123, 456),
            BusinessMarketView(123, 456),
            MyBusinessesView(None, 123, 456),  # type: ignore[arg-type]
            CasesMenuView(123, 456),
            FishingView(None, 123, 456, user),  # type: ignore[arg-type]
            InventoryView(123, 456, user),
            UnifiedShopView(123, 456, user),
            ContractsView(123, 456),
            BlackMarketView(123, 456, user),
            BattlePassView(123, 456, user),
            ServerSettingsView(123, 456, {"allowed_channel_id": None, "activity_role_id": None}),
            ProfileView(eco_cog, 123, 456, 123),
            bj_view,
            house_view,
            HelpView(123, actor),  # type: ignore[arg-type]
            UpdatesView(123, actor),  # type: ignore[arg-type]
        ]
        for view in views:
            assert not view.has_components_v2()
            assert 1 <= len(view.children) <= 25
            for child in view.children:
                if child.row is not None:
                    assert 0 <= child.row <= 4
                if isinstance(child, discord.ui.Select):
                    assert 1 <= len(child.options) <= 25
                    for opt in child.options:
                        assert opt.label and opt.label != "??"
                        if opt.emoji is not None:
                            assert str(opt.emoji) not in {"?", "??"}

        bj_embed, bj_files = bj_view.build_payload()
        assert bj_embed.image.url == "attachment://bj_table.png"
        assert len(bj_files) == 1 and bj_files[0].filename == "bj_table.png"

        assert house_view.build_embed().title
        assert HelpView(123, actor).build_embed().title  # type: ignore[arg-type]
        assert UpdatesView(123, actor).build_embed().title  # type: ignore[arg-type]
    finally:
        await bot.close()


async def test_profile_payload_attaches_rendered_card(monkeypatch):
    bot = main.CasinoBot()
    fake_user = _dummy_user()
    fake_user["balance"] = 125_000
    fake_user["bank"] = 300_000

    monkeypatch.setattr(
        Database,
        "get_user",
        classmethod(lambda cls, uid, gid=None: _async_return(fake_user)),
    )

    try:
        eco_cog = EconomyCog(bot)
        embed, files = await eco_cog.build_profile_payload(_DummyActor(), 456)  # type: ignore[arg-type]
        assert embed.title and "HamsterKing" in embed.title
        assert embed.image.url == "attachment://profile_card.png"
        assert len(files) == 1 and files[0].filename == "profile_card.png"
    finally:
        await bot.close()


async def _async_return(value):
    return value


def test_pillow_visual_card_generators_render_valid_png():
    avatar_img = Image.new("RGBA", (64, 64), (88, 101, 242, 255))
    avatar_buf = io.BytesIO()
    avatar_img.save(avatar_buf, format="PNG")

    prof_png = render_profile_card(
        display_name="HamsterKing",
        title_label="Мастер сбоя",
        rank_label="Алмаз",
        level=18,
        vip_label="VIP 4",
        xp=31_200,
        xp_progress_ratio=0.65,
        xp_progress_label="31,200 / 50,000 до Мастер",
        balance=125_000,
        bank=300_000,
        deposit=180_000,
        net_worth=2_450_000,
        gems=640,
        accent_color=0x5865F2,
        buffs=("2x Опыт", "2x Деньги"),
        avatar_bytes=avatar_buf.getvalue(),
    )
    assert prof_png is not None
    assert prof_png.getvalue().startswith(b"\x89PNG\r\n\x1a\n")

    bj_png = render_blackjack_table(
        player_name="HamsterKing",
        player_hand=[("A", "♠️"), ("10", "♥️")],
        dealer_hand=[("K", "♦️"), ("7", "♣️")],
        player_score=21,
        dealer_score=17,
        bet=10_000,
        hide_dealer=True,
        status_banner="Блэкджек!",
        status_color=0xD4A843,
    )
    assert bj_png is not None
    assert bj_png.getvalue().startswith(b"\x89PNG\r\n\x1a\n")


def test_economy_event_pools_render_clean_russian_strings():
    for entry in WORK_POOL:
        assert isinstance(entry.get("summary"), str) and entry["summary"].strip()
    for entry in CRIME_POOL:
        assert isinstance(entry.get("success_text"), str) and entry["success_text"].strip()
        assert isinstance(entry.get("fail_text"), str) and entry["fail_text"].strip()
    for entry in SLUT_POOL:
        assert isinstance(entry.get("success_text"), str) and entry["success_text"].strip()
        assert isinstance(entry.get("fail_text"), str) and entry["fail_text"].strip()


async def test_fishing_perform_cast_and_sell_roundtrip(monkeypatch):
    from cogs.fishing import FishingCog

    bot = main.CasinoBot()
    fake_user = _dummy_user()
    updates: list[dict] = []

    async def fake_get_user(uid: int, gid: int | None = None):
        return fake_user

    async def fake_update_user(uid: int, gid: int | None, data: dict):
        updates.append(dict(data))
        return fake_user

    monkeypatch.setattr(Database, "get_user", classmethod(lambda cls, uid, gid=None: fake_get_user(uid, gid)))
    monkeypatch.setattr(Database, "update_user", classmethod(lambda cls, uid, gid, data: fake_update_user(uid, gid, data)))

    async def fake_wait_until_ready():
        return None

    cog = None
    try:
        bot.wait_until_ready = fake_wait_until_ready  # type: ignore[method-assign]
        cog = FishingCog(bot)
        embed, updated_user = await cog.perform_cast(123, 456, _DummyActor())  # type: ignore[arg-type]
        assert embed.title and "Улов" in embed.title
        assert len(get_fish_items(updated_user)) == 1
        assert updates
    finally:
        if cog is not None:
            cog.world_event_loop.cancel()
        await bot.close()


async def test_owner_only_helper_and_role_shop_roundtrip(monkeypatch):
    monkeypatch.setattr("core.database.supabase", None)
    monkeypatch.setattr("core.database._init_supabase_client", lambda: None)
    Database.SHOP_ITEMS_MEMORY.clear()
    Database.SHOP_ITEMS_CACHE.clear()

    class _DummyUser:
        def __init__(self, uid: int):
            self.id = uid

    class _DummyBot:
        async def is_owner(self, user):
            return int(user.id) == 999999

    dummy_bot = _DummyBot()
    assert await is_bot_owner(dummy_bot, _DummyUser(OWNER_IDS[0])) is True  # type: ignore[arg-type]
    assert await is_bot_owner(dummy_bot, _DummyUser(999999)) is True  # type: ignore[arg-type]
    assert await is_bot_owner(dummy_bot, _DummyUser(111111)) is False  # type: ignore[arg-type]

    gid = 777001
    created, err = await Database.upsert_shop_role_item(
        gid,
        role_id=555111,
        name="VIP-Гость",
        price=75_000,
        currency="money",
        description="Доступ к закрытой комнате",
    )
    assert err is None and created is not None
    assert created["role_id"] == 555111 and created["price"] == 75_000 and created["currency"] == "money"

    # Updating the same role_id updates instead of creating duplicate entries
    updated, err2 = await Database.upsert_shop_role_item(
        gid,
        role_id=555111,
        name="VIP-Гость",
        price=120,
        currency="gems",
        description="Обновлено",
    )
    assert err2 is None and updated is not None
    items = await Database.get_shop_items(gid)
    assert len(items) == 1
    assert items[0]["price"] == 120 and items[0]["currency"] == "gems"

    settings_view = ServerSettingsView(OWNER_IDS[0], gid, {"allowed_channel_id": None, "activity_role_id": None}, items)
    settings_view.tab = "roles"
    settings_view.selected_role_id = 555111
    settings_view._build_controls()
    assert 1 <= len(settings_view.children) <= 25
    assert "Магазин ролей" in (settings_view.build_embed(None).title or "")

    user = _dummy_user()
    shop_view = UnifiedShopView(123, gid, user, role_shop_items=items)
    shop_view.category = "roles"
    shop_view._build_controls(user)
    assert 1 <= len(shop_view.children) <= 25
    embed = shop_view.build_embed(user, _DummyActor())  # type: ignore[arg-type]
    assert "VIP-Гость" in (embed.description or "")

    assert await Database.delete_shop_item(gid, role_id=555111) is True
    assert await Database.get_shop_items(gid) == []

    Database.SHOP_ITEMS_MEMORY.clear()
    Database.SHOP_ITEMS_CACHE.clear()
