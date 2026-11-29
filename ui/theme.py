from __future__ import annotations

from datetime import datetime, timezone
import discord

from core.config import COLORS, VIP_LEVELS


def format_money(value: int | float) -> str:
    """Format an integer currency amount with commas and dollar sign."""
    return f"${int(round(float(value or 0))):,}"


def format_gems(value: int | float) -> str:
    """Format gem balance consistently."""
    return f"{int(round(float(value or 0))):,} гем."


def progress_bar(current: int | float, total: int | float, *, length: int = 10, style: str = "blocks") -> str:
    """Render a crisp progress bar cleanly without floating overflow."""
    safe_total = max(1.0, float(total or 1.0))
    safe_cur = max(0.0, min(float(current or 0.0), safe_total))
    filled = max(0, min(length, round((safe_cur / safe_total) * length)))
    if style == "pills":
        return "▰" * filled + "▱" * (length - filled)
    return "█" * filled + "░" * (length - filled)


def format_vip_badge(vip_level: int) -> str:
    """Return Russian VIP label with emoji."""
    meta = VIP_LEVELS.get(int(vip_level or 0), VIP_LEVELS[0])
    if int(vip_level or 0) <= 0:
        return meta["name_ru"]
    return f"{meta['emoji']} {meta['name_ru']}"


def format_deadline_ts(dt: datetime | None, *, style: str = "R") -> str:
    """Format a UTC datetime into Discord dynamic timestamp markup."""
    if dt is None:
        return "Сейчас"
    aware = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    return f"<t:{int(aware.timestamp())}:{style}>"


def make_embed(
    *,
    title: str,
    description: str | None = None,
    color: int | str = "primary",
    author: discord.abc.User | None = None,
    footer: str | None = None,
    thumbnail: str | None = None,
    image: str | None = None,
    with_timestamp: bool = False,
) -> discord.Embed:
    """Create a consistently styled embed across the entire bot."""
    resolved_color = COLORS.get(color, COLORS["primary"]) if isinstance(color, str) else int(color)
    embed = discord.Embed(
        title=title,
        description=description,
        color=resolved_color,
        timestamp=datetime.now(timezone.utc) if with_timestamp else None,
    )
    if author is not None:
        embed.set_author(name=author.display_name, icon_url=author.display_avatar.url)
    if thumbnail:
        embed.set_thumbnail(url=thumbnail)
    if image:
        embed.set_image(url=image)
    if footer:
        embed.set_footer(text=footer)
    return embed
