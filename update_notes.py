from __future__ import annotations

import discord

from config import COLORS

LATEST_UPDATE_ID = "2026-04-10-upd-2-multiserver-settings"
UPDATE_PING_ROLE_ID = 1486391112330379304
UPDATE_CHANNEL_ID = 1486032811809964243

LATEST_UPDATE_TEXT = """
- Бот подготовлен к работе на нескольких серверах: серверные настройки больше не завязаны на один старый guild/channel.
- `/setting` теперь позволяет администратору задать игровой канал по ID и роль активности по ID, а также сбросить эти значения.
- Личные настройки игрока перенесены в `/profile` через кнопку `Настройки`: там можно включать и выключать уведомления и автроль активности.
- Починен крэш кнопки `/profile -> Настройки`: новое меню больше не падает с `item would not fit at row ...`, а `Назад к профилю` стабильно возвращает в тот же профиль.
- Добавлен SQL-файл `public/guild_settings.sql`, чтобы таблица `guild_settings` сразу создавалась в том же стиле, что и остальные серверные state-таблицы.
- Если у сервера ещё не настроены канал и роль, бот продолжает работать безопасно и без жёсткой блокировки команд.
"""


def build_update_embed() -> discord.Embed:
    embed = discord.Embed(
        title="UPD 2 (Мультисервер и настройки)",
        description=LATEST_UPDATE_TEXT,
        color=COLORS["info"],
    )
    embed.set_footer(text=f"Update ID: {LATEST_UPDATE_ID}")
    return embed
