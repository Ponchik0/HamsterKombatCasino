from __future__ import annotations

import asyncio
from typing import Any

import discord


class BaseView(discord.ui.View):
    """Hardened interactive View with owner check, interaction lock, timeout disable, and safe errors."""

    def __init__(
        self,
        *,
        owner_id: int | None = None,
        timeout: float | None = 180.0,
        wrong_owner_message: str = "Это меню открыто для другого игрока.",
    ):
        super().__init__(timeout=timeout)
        self.owner_id = int(owner_id) if owner_id is not None else None
        self.wrong_owner_message = wrong_owner_message
        self.message: discord.Message | None = None
        self._view_lock = asyncio.Lock()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.owner_id is not None and interaction.user.id != self.owner_id:
            if not interaction.response.is_done():
                await interaction.response.send_message(self.wrong_owner_message, ephemeral=True)
            else:
                await interaction.followup.send(self.wrong_owner_message, ephemeral=True)
            return False
        return True

    async def ensure_deferred(self, interaction: discord.Interaction, *, ephemeral: bool = False) -> bool:
        if interaction.response.is_done():
            return True
        try:
            await interaction.response.defer(ephemeral=ephemeral)
            return True
        except (discord.InteractionResponded, discord.HTTPException):
            return False

    async def update_message(
        self,
        interaction: discord.Interaction,
        *,
        embed: discord.Embed | None = None,
        content: str | None = None,
        view: discord.ui.View | None = ...,
        attachments: list[discord.File | discord.Attachment] | None = None,
    ) -> None:
        """Edit the bound interaction message safely."""
        target_view = self if view is ... else view
        kwargs: dict[str, Any] = {"view": target_view}
        if embed is not None:
            kwargs["embed"] = embed
        if content is not None:
            kwargs["content"] = content
        if attachments is not None:
            kwargs["attachments"] = attachments

        try:
            if not interaction.response.is_done():
                await interaction.response.edit_message(**kwargs)
                if self.message is None:
                    self.message = interaction.message
                return
            await interaction.edit_original_response(**kwargs)
            if self.message is None:
                try:
                    self.message = await interaction.original_response()
                except Exception:
                    self.message = interaction.message
        except discord.NotFound:
            pass
        except discord.HTTPException:
            if self.message is not None:
                try:
                    await self.message.edit(**kwargs)
                except Exception:
                    pass

    async def on_timeout(self) -> None:
        for child in self.children:
            if hasattr(child, "disabled"):
                child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
        item: discord.ui.Item[Any],
    ) -> None:
        print(f"UI error in {self.__class__.__name__} ({type(item).__name__}): {error}")
        msg = "Произошла ошибка при обработке кнопки. Попробуй открыть меню заново."
        try:
            if not interaction.response.is_done():
                await interaction.response.send_message(msg, ephemeral=True)
            else:
                await interaction.followup.send(msg, ephemeral=True)
        except Exception:
            pass


class AmountModal(discord.ui.Modal):
    """Reusable validated positive-integer modal."""

    def __init__(
        self,
        *,
        title: str,
        label: str = "Сумма",
        placeholder: str = "Например: 5000",
        min_value: int = 1,
        max_value: int = 1_000_000_000,
    ):
        super().__init__(title=title)
        self.min_value = min_value
        self.max_value = max_value
        self.amount_input = discord.ui.TextInput(
            label=label,
            placeholder=placeholder,
            min_length=1,
            max_length=18,
            required=True,
        )
        self.add_item(self.amount_input)

    def parse_amount(self) -> int | None:
        raw = str(self.amount_input.value or "").strip().replace(",", "").replace(" ", "").replace("$", "")
        if not raw.isdigit():
            return None
        val = int(raw)
        if val < self.min_value or val > self.max_value:
            return None
        return val
