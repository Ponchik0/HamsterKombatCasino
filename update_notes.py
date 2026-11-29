from __future__ import annotations

import discord

from core.config import COLORS
from ui.theme import make_embed

LATEST_UPDATE_ID = "season-1-reset"
UPDATE_PING_ROLE_ID: int | None = None
UPDATE_CHANNEL_ID: int | None = None

UPDATE_TITLE = "Обновление — Сезон 1 и вайп"

LATEST_UPDATE_TEXT = """
Пасхальный ивент завершён и убран из игры. Сервер перезапущен с чистого листа — стартует **Сезон 1**.

**Что изменилось:**
• **Полный вайп:** балансы, банки, дома, бизнесы, кланы и статистика обнулены.
• **Единый профиль:** добавлена карточка в `/profile`, где сразу видно уровень, XP, баланс и активные бусты.
• **Бусты и VIP:** `x2 опыта` и `x2 денег` из кейсов и колеса реально удваивают награды и суммируются по времени. Временный VIP больше не перезаписывает постоянный статус и ускоряет перезарядку команд.
• **Банк:** появилась вкладка `История` с последними 20 операциями.
• **Дом (`/house`):** апгрейды дома, подвала и криптокошелька вынесены в отдельную вкладку `Улучшения`.
• **Квесты и вылазки:** команда `/quests` снова работает, `/dig` и `/dive` получили свои таймеры и усиления через `/blackmarket`.
""".strip()

LATEST_FAST_TEXT = (
    "• Завершён и удалён пасхальный ивент, проведён полный вайп.\n"
    "• Обновлён `/profile`, стол `/blackjack` и вкладки `/house`.\n"
    "• Починены `x2` бусты, таймеры VIP и история операций в `/bank`.\n"
    "• Возвращена команда `/quests`, доработаны `/dig` и `/dive`."
)


def _split_update_text(text: str, limit: int = 3800) -> list[str]:
    chunks: list[str] = []
    current = ""
    for block in text.split("\n\n"):
        candidate = f"{current}\n\n{block}".strip() if current else block
        if len(candidate) <= limit:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = block[:limit]
    if current:
        chunks.append(current)
    return chunks or [text[:limit]]


def build_update_embeds() -> list[discord.Embed]:
    chunks = _split_update_text(LATEST_UPDATE_TEXT)
    embeds: list[discord.Embed] = []
    for idx, chunk in enumerate(chunks):
        title = UPDATE_TITLE if idx == 0 else f"{UPDATE_TITLE} ({idx + 1})"
        embeds.append(make_embed(title=title, description=chunk, color=COLORS["gold"]))
    return embeds


def build_fast_update_embeds() -> list[discord.Embed]:
    return [make_embed(title="Краткий список изменений", description=LATEST_FAST_TEXT, color=COLORS["primary"])]


def build_update_embed() -> discord.Embed:
    return build_update_embeds()[0]


def build_fast_update_embed() -> discord.Embed:
    return build_fast_update_embeds()[0]
