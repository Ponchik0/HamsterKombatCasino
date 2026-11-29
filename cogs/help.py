from __future__ import annotations

import discord
from discord import app_commands, ui
from discord.ext import commands

from ui.components import BaseView
from ui.theme import make_embed
from utils import check_channel, safe_defer, safe_edit_original_response, send_wrong_channel_message

HELP_SECTIONS: dict[str, tuple[str, str]] = {
    "overview": (
        "Справочник команд",
        "Выбери нужный раздел в списке ниже:\n\n"
        "• **Экономика и Банк** — заработок, профиль, переводы и вклады\n"
        "• **Казино и Кейсы** — блэкджек, рулетка, слоты, кости, колесо\n"
        "• **Рыбалка и Вылазки** — локации, погода, раскопки и погружения\n"
        "• **Дом и Бизнесы** — криптоподвал, сад, аренда, мебель и биржа\n"
        "• **Прогрессия и Кланы** — боевой пропуск, квесты, контракты, рынок",
    ),
    "economy": (
        "Экономика и Банк",
        "• `/profile [@игрок]` — профиль, баланс, кастомизация и трофей\n"
        "• `/daily` / `/hourly` — регулярные бонусы (ускоряются с VIP)\n"
        "• `/work` / `/crime` / `/slut` — заработок на сменах и рисковых делах\n"
        "• `/bank` — счёт, вклад под +15% за 24ч и история операций\n"
        "• `/transfer @игрок <сумма>` — перевод наличных другому игроку",
    ),
    "casino": (
        "Казино, Кейсы и PvP",
        "• `/blackjack` (`/bj`) — против дилера или `@игрок` в PvP\n"
        "• `/roulette <ставка> <выбор>` — рулетка (`red`, `black`, `green`, `0-36`)\n"
        "• `/slots <ставка>` — игровой автомат\n"
        "• `/dice <ставка> [higher|lower|exact]` — кости (до ×5)\n"
        "• `/cases` / `/opencase` — кейсы с деньгами, гемами и бустами\n"
        "• `/fortunewheel` — ежедневный спин колеса",
    ),
    "fishing": (
        "Рыбалка, Инвентарь и Вылазки",
        "• `/fish` — ловля рыбы со сменой погоды, времени суток и ивентами\n"
        "• `/inventory` — садок (блокировка, продажа), кейсы, предметы и урожай\n"
        "• `/dig` / `/dive` — раскопки и погружения (усиливаются предметами с `/blackmarket`)",
    ),
    "property": (
        "Дом, Магазин и Бизнесы",
        "• `/house` — управление домом, улучшениями, подвалом с GPU, садом и арендой\n"
        "• `/businesses` / `/mybusinesses` — покупка 30 видов бизнесов, сбор и автосбор\n"
        "• `/shop` — VIP, обмен гемов, роли, титулы, темы, дома, снасти, семена и щит",
    ),
    "systems": (
        "Прогрессия, Кланы и Утилиты",
        "• `/battlepass` (`/bp`) • `/quests` • `/contracts` • `/blackmarket`\n"
        "• `/timers` — текущие перезарядки и прогноз клёва\n"
        "• `/top`, `/stats`, `/rank`, `/steal`, `/duel`, `/create_clan`, `/lottery`\n"
        "• `/updates` — список изменений • `/setting` — настройки владельца (чат и роли)",
    ),
}


class HelpView(BaseView):
    """Standard Embed + BaseView interactive command reference."""

    def __init__(self, user_id: int, actor: discord.abc.User):
        super().__init__(owner_id=user_id, timeout=180.0)
        self.actor = actor
        self.section_key = "overview"
        self._build()

    def _build(self) -> None:
        self.clear_items()
        opts = [
            discord.SelectOption(label="Обзор систем", value="overview", default=(self.section_key == "overview")),
            discord.SelectOption(label="Экономика и Банк", value="economy", default=(self.section_key == "economy")),
            discord.SelectOption(label="Казино, Кейсы и PvP", value="casino", default=(self.section_key == "casino")),
            discord.SelectOption(label="Рыбалка и Вылазки", value="fishing", default=(self.section_key == "fishing")),
            discord.SelectOption(label="Дом, Магазин и Бизнесы", value="property", default=(self.section_key == "property")),
            discord.SelectOption(label="Прогрессия, Кланы и Утилиты", value="systems", default=(self.section_key == "systems")),
        ]
        sel = ui.Select(placeholder="Выбрать раздел...", options=opts, row=0)
        sel.callback = self._on_select
        self.add_item(sel)

    def build_embed(self) -> discord.Embed:
        title, desc = HELP_SECTIONS.get(self.section_key, HELP_SECTIONS["overview"])
        return make_embed(
            title=title,
            description=desc,
            color="primary",
            thumbnail=self.actor.display_avatar.url,
            footer="Используй меню ниже для переключения разделов",
        )

    async def _on_select(self, interaction: discord.Interaction) -> None:
        async with self._view_lock:
            self.section_key = interaction.data["values"][0]
            self._build()
            await self.update_message(interaction, embed=self.build_embed(), view=self)


class HelpCog(commands.Cog, name="Help"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="hohelp", description="Справка по командам бота")
    async def hohelp(self, interaction: discord.Interaction):
        if not await check_channel(interaction):
            await send_wrong_channel_message(interaction)
            return
        if not await safe_defer(interaction):
            return
        view = HelpView(interaction.user.id, interaction.user)
        if await safe_edit_original_response(interaction, embed=view.build_embed(), view=view):
            try:
                view.message = await interaction.original_response()
            except Exception:
                pass


async def setup(bot: commands.Bot):
    await bot.add_cog(HelpCog(bot))
