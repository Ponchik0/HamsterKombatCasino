from __future__ import annotations

from datetime import datetime, timezone

import discord

from config import COLORS
from core.locks import acquire_two_user_locks, get_user_lock
from database import db
from game_logic import calculate_hand_value, create_deck, format_hand
from ui.cards import render_blackjack_table
from ui.components import BaseView
from ui.theme import format_money, make_embed
from utils import add_xp_unlocked, check_quest_progress_unlocked, update_game_stats_unlocked


class BlackjackGame:
    """Solo Blackjack state machine."""

    def __init__(self, user_id: int, guild_id: int, bet: int):
        self.user_id = int(user_id)
        self.guild_id = int(guild_id)
        self.bet = int(bet)
        self.deck = create_deck(2)
        self.player_hand: list[tuple[str, str]] = [self.deck.pop(), self.deck.pop()]
        self.dealer_hand: list[tuple[str, str]] = [self.deck.pop(), self.deck.pop()]
        self.doubled = False
        self.finished = False
        self.outcome_text = ""

    @property
    def player_score(self) -> int:
        return calculate_hand_value(self.player_hand)

    @property
    def dealer_score(self) -> int:
        return calculate_hand_value(self.dealer_hand)

    def hit(self) -> tuple[str, str]:
        card = self.deck.pop()
        self.player_hand.append(card)
        return card

    def dealer_play(self) -> None:
        while self.dealer_score < 17:
            self.dealer_hand.append(self.deck.pop())


class BlackjackView(BaseView):
    """Standard Embed + BaseView Blackjack table with rendered PNG table image."""

    def __init__(self, game: BlackjackGame, player_user: discord.abc.User):
        super().__init__(owner_id=game.user_id, timeout=180.0, wrong_owner_message="Это чужой стол блэкджека.")
        self.game = game
        self.player_user = player_user
        self._settled = False

    def build_payload(
        self,
        *,
        hide_dealer: bool = True,
        color: int = COLORS["primary"],
        status_banner: str = "Твой ход",
    ) -> tuple[discord.Embed, list[discord.File]]:
        dealer_score_text = "?" if hide_dealer else str(self.game.dealer_score)
        desc = self.game.outcome_text or "Выбери действие: добрать (`Ещё`), остановиться (`Хватит`) или удвоить (`Удвоить`)."
        embed = make_embed(
            title=f"Блэкджек • Ставка {format_money(self.game.bet)}",
            description=desc,
            color=color,
            author=self.player_user,
        )
        table_buf = render_blackjack_table(
            player_name=self.player_user.display_name,
            player_hand=self.game.player_hand,
            dealer_hand=self.game.dealer_hand,
            player_score=self.game.player_score,
            dealer_score=self.game.dealer_score,
            bet=self.game.bet,
            hide_dealer=hide_dealer,
            status_banner=status_banner,
            status_color=color,
        )
        files: list[discord.File] = []
        if table_buf is not None:
            files.append(discord.File(table_buf, filename="bj_table.png"))
            embed.set_image(url="attachment://bj_table.png")
        else:
            embed.add_field(name=f"Твоя рука ({self.game.player_score})", value=format_hand(self.game.player_hand), inline=True)
            embed.add_field(
                name=f"Дилер ({dealer_score_text})",
                value=format_hand(self.game.dealer_hand, hide_second=hide_dealer),
                inline=True,
            )
        return embed, files

    async def finish_game(self, interaction: discord.Interaction | None = None, *, natural_bj: bool = False) -> None:
        if self._settled:
            return
        self._settled = True
        self.game.finished = True
        for child in self.children:
            if hasattr(child, "disabled"):
                child.disabled = True

        p_score = self.game.player_score
        if p_score <= 21 and not natural_bj:
            self.game.dealer_play()
        d_score = self.game.dealer_score
        bet = self.game.bet
        now = datetime.now(timezone.utc)

        if natural_bj and p_score == 21 and d_score != 21:
            payout = int(round(bet * 2.5))
            profit = payout - bet
            won, push = True, False
            color, banner = COLORS["gold"], "Блэкджек"
            self.game.outcome_text = f"Блэкджек (3:2). Выплата: **{format_money(payout)}** (чистыми +{format_money(profit)})."
        elif p_score > 21:
            payout, won, push = 0, False, False
            color, banner = COLORS["danger"], "Перебор"
            self.game.outcome_text = f"Перебор ({p_score}). Ставка {format_money(bet)} проиграна."
        elif d_score > 21 or p_score > d_score:
            payout, won, push = bet * 2, True, False
            color, banner = COLORS["success"], "Победа"
            self.game.outcome_text = f"Победа. Зачислено **{format_money(payout)}**."
        elif p_score == d_score:
            payout, won, push = bet, False, True
            color, banner = COLORS["warning"], "Ничья"
            self.game.outcome_text = f"Ничья. Ставка {format_money(bet)} возвращена."
        else:
            payout, won, push = 0, False, False
            color, banner = COLORS["danger"], "Поражение"
            self.game.outcome_text = f"Дилер победил ({d_score} против {p_score})."

        async with get_user_lock(self.game.user_id):
            user = await db.get_user(self.game.user_id, self.game.guild_id)
            if payout > 0:
                user["balance"] = int(user.get("balance", 0) or 0) + payout

            if not push:
                net_gain = max(0, payout - bet) if won else 0
                update_game_stats_unlocked(user, "blackjack", won=won, bet=bet, money_earned=net_gain)
                add_xp_unlocked(user, 35 if won else 12, now=now)
            else:
                check_quest_progress_unlocked(user, "play", 1, now=now)
                add_xp_unlocked(user, 15, now=now)

            await db.update_user(
                self.game.user_id,
                self.game.guild_id,
                {
                    "balance": user["balance"],
                    "games_played": user.get("games_played", 0),
                    "games_won": user.get("games_won", 0),
                    "win_streak": user.get("win_streak", 0),
                    "max_win_streak": user.get("max_win_streak", 0),
                    "total_earned": user.get("total_earned", 0),
                    "total_lost": user.get("total_lost", 0),
                    "xp": user.get("xp", 0),
                    "level": user.get("level", 1),
                    "rank": user.get("rank", "Bronze"),
                    "stats": user.get("stats", {}),
                    "quests": user.get("quests", {}),
                    "daily_quests": user.get("daily_quests", []),
                    "weekly_quests": user.get("weekly_quests", []),
                    "game_stats": user.get("game_stats", {}),
                },
            )

        embed, files = self.build_payload(hide_dealer=False, color=color, status_banner=banner)
        if interaction is not None:
            await self.update_message(interaction, embed=embed, view=None, attachments=files)

    @discord.ui.button(label="Ещё", style=discord.ButtonStyle.primary, row=0)
    async def hit_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            if self.game.finished:
                return
            self.double_btn.disabled = True
            self.game.hit()
            if self.game.player_score >= 21:
                await self.finish_game(interaction)
                return
            embed, files = self.build_payload(hide_dealer=True)
            await self.update_message(interaction, embed=embed, view=self, attachments=files)

    @discord.ui.button(label="Хватит", style=discord.ButtonStyle.secondary, row=0)
    async def stand_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            if self.game.finished:
                return
            await self.finish_game(interaction)

    @discord.ui.button(label="Удвоить", style=discord.ButtonStyle.secondary, row=0)
    async def double_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            if self.game.finished or self.game.doubled or len(self.game.player_hand) != 2:
                return
            extra = self.game.bet
            async with get_user_lock(self.game.user_id):
                user = await db.get_user(self.game.user_id, self.game.guild_id)
                wallet = int(user.get("balance", 0) or 0)
                if wallet < extra:
                    await interaction.response.send_message(
                        f"Для удвоения нужно ещё **{format_money(extra)}** на руках.",
                        ephemeral=True,
                    )
                    return
                user["balance"] = wallet - extra
                await db.update_user(self.game.user_id, self.game.guild_id, {"balance": user["balance"]})

            self.game.bet *= 2
            self.game.doubled = True
            self.game.hit()
            await self.finish_game(interaction)


class BlackjackPvpGame:
    """Two-player PvP Blackjack state machine."""

    def __init__(self, p1_id: int, p2_id: int, guild_id: int, bet: int):
        self.p1_id = int(p1_id)
        self.p2_id = int(p2_id)
        self.guild_id = int(guild_id)
        self.bet = int(bet)
        self.deck = create_deck(2)
        self.hands: dict[int, list[tuple[str, str]]] = {
            self.p1_id: [self.deck.pop(), self.deck.pop()],
            self.p2_id: [self.deck.pop(), self.deck.pop()],
        }
        self.stood: set[int] = set()
        self.turn = self.p1_id
        self.finished = False

    def score(self, uid: int) -> int:
        return calculate_hand_value(self.hands[uid])

    def advance_turn(self) -> None:
        other = self.p2_id if self.turn == self.p1_id else self.p1_id
        if other not in self.stood and self.score(other) < 21:
            self.turn = other
        elif self.turn not in self.stood and self.score(self.turn) < 21:
            pass
        else:
            self.finished = True


class BlackjackPvpInviteView(BaseView):
    def __init__(self, p1: discord.abc.User, p2: discord.abc.User, guild_id: int, bet: int):
        super().__init__(owner_id=None, timeout=90.0)
        self.p1 = p1
        self.p2 = p2
        self.guild_id = int(guild_id)
        self.bet = int(bet)
        self._resolved = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id not in (self.p1.id, self.p2.id):
            await interaction.response.send_message("Этот вызов адресован другим игрокам.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Принять", style=discord.ButtonStyle.success, row=0)
    async def accept_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            if interaction.user.id != self.p2.id:
                await interaction.response.send_message("Принять вызов может только приглашённый игрок.", ephemeral=True)
                return
            if self._resolved:
                return
            self._resolved = True

            async with acquire_two_user_locks(self.p1.id, self.p2.id):
                u1 = await db.get_user(self.p1.id, self.guild_id)
                u2 = await db.get_user(self.p2.id, self.guild_id)
                b1 = int(u1.get("balance", 0) or 0)
                b2 = int(u2.get("balance", 0) or 0)
                if b1 < self.bet or b2 < self.bet:
                    await self.update_message(
                        interaction,
                        embed=make_embed(
                            title="Вызов отменён",
                            description="У одного из игроков недостаточно средств для ставки.",
                            color="danger",
                        ),
                        view=None,
                    )
                    return

                u1["balance"] = b1 - self.bet
                u2["balance"] = b2 - self.bet
                await db.update_user(self.p1.id, self.guild_id, {"balance": u1["balance"]})
                await db.update_user(self.p2.id, self.guild_id, {"balance": u2["balance"]})

            game = BlackjackPvpGame(self.p1.id, self.p2.id, self.guild_id, self.bet)
            pvp_view = BlackjackPvpView(game, self.p1, self.p2)
            pvp_view.message = self.message
            await self.update_message(interaction, embed=pvp_view.build_embed(), view=pvp_view)

    @discord.ui.button(label="Отклонить", style=discord.ButtonStyle.danger, row=0)
    async def decline_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            if self._resolved:
                return
            self._resolved = True
            await self.update_message(
                interaction,
                embed=make_embed(
                    title="Вызов отклонён",
                    description=f"{interaction.user.mention} отклонил партию.",
                    color="warning",
                ),
                view=None,
            )


class BlackjackPvpView(BaseView):
    def __init__(self, game: BlackjackPvpGame, p1: discord.abc.User, p2: discord.abc.User):
        super().__init__(owner_id=None, timeout=180.0)
        self.game = game
        self.p1 = p1
        self.p2 = p2
        self._settled = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id not in (self.game.p1_id, self.game.p2_id):
            await interaction.response.send_message("Ты не участвуешь в этой партии.", ephemeral=True)
            return False
        if interaction.user.id != self.game.turn:
            await interaction.response.send_message("Сейчас ход другого игрока.", ephemeral=True)
            return False
        return True

    def build_embed(self, *, summary: str | None = None, color: int = COLORS["purple"]) -> discord.Embed:
        turn_user = self.p1 if self.game.turn == self.game.p1_id else self.p2
        desc = summary or f"Сейчас ходит: {turn_user.mention}\nБанк стола: **{format_money(self.game.bet * 2)}**"
        embed = make_embed(
            title="PvP Блэкджек",
            description=desc,
            color=color,
            footer=f"Ставка с каждого: {format_money(self.game.bet)}",
        )
        embed.add_field(
            name=f"{self.p1.display_name} ({self.game.score(self.p1.id)})",
            value=format_hand(self.game.hands[self.p1.id]),
            inline=True,
        )
        embed.add_field(
            name=f"{self.p2.display_name} ({self.game.score(self.p2.id)})",
            value=format_hand(self.game.hands[self.p2.id]),
            inline=True,
        )
        return embed

    async def _finish_game(self, interaction: discord.Interaction) -> None:
        if self._settled:
            return
        self._settled = True
        self.game.finished = True
        for child in self.children:
            child.disabled = True

        s1 = self.game.score(self.p1.id)
        s2 = self.game.score(self.p2.id)
        valid1 = s1 <= 21
        valid2 = s2 <= 21

        pot = self.game.bet * 2
        winner_id: int | None = None
        if valid1 and (not valid2 or s1 > s2):
            winner_id = self.p1.id
        elif valid2 and (not valid1 or s2 > s1):
            winner_id = self.p2.id

        now = datetime.now(timezone.utc)
        async with acquire_two_user_locks(self.p1.id, self.p2.id):
            u1 = await db.get_user(self.p1.id, self.game.guild_id)
            u2 = await db.get_user(self.p2.id, self.game.guild_id)

            if winner_id is None:
                u1["balance"] = int(u1.get("balance", 0) or 0) + self.game.bet
                u2["balance"] = int(u2.get("balance", 0) or 0) + self.game.bet
                check_quest_progress_unlocked(u1, "play", 1, now=now)
                check_quest_progress_unlocked(u2, "play", 1, now=now)
                add_xp_unlocked(u1, 20, now=now)
                add_xp_unlocked(u2, 20, now=now)
                summary = f"Ничья. Оба игрока возвращают по **{format_money(self.game.bet)}**."
                color = COLORS["warning"]
            else:
                winner_user, loser_user = (u1, u2) if winner_id == self.p1.id else (u2, u1)
                winner_obj = self.p1 if winner_id == self.p1.id else self.p2
                winner_user["balance"] = int(winner_user.get("balance", 0) or 0) + pot
                update_game_stats_unlocked(winner_user, "blackjack_pvp", won=True, bet=self.game.bet, money_earned=self.game.bet)
                update_game_stats_unlocked(loser_user, "blackjack_pvp", won=False, bet=self.game.bet, money_earned=0)
                add_xp_unlocked(winner_user, 45, now=now)
                add_xp_unlocked(loser_user, 15, now=now)
                summary = f"Победил {winner_obj.mention} — выигрыш **{format_money(pot)}**."
                color = COLORS["success"]

            for uid, row in ((self.p1.id, u1), (self.p2.id, u2)):
                await db.update_user(
                    uid,
                    self.game.guild_id,
                    {
                        "balance": row["balance"],
                        "games_played": row.get("games_played", 0),
                        "games_won": row.get("games_won", 0),
                        "win_streak": row.get("win_streak", 0),
                        "max_win_streak": row.get("max_win_streak", 0),
                        "total_earned": row.get("total_earned", 0),
                        "total_lost": row.get("total_lost", 0),
                        "xp": row.get("xp", 0),
                        "level": row.get("level", 1),
                        "rank": row.get("rank", "Bronze"),
                        "stats": row.get("stats", {}),
                        "quests": row.get("quests", {}),
                        "daily_quests": row.get("daily_quests", []),
                        "weekly_quests": row.get("weekly_quests", []),
                        "game_stats": row.get("game_stats", {}),
                    },
                )

        await self.update_message(interaction, embed=self.build_embed(summary=summary, color=color), view=None)

    @discord.ui.button(label="Ещё", style=discord.ButtonStyle.primary, row=0)
    async def hit_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            uid = interaction.user.id
            self.game.hands[uid].append(self.game.deck.pop())
            if self.game.score(uid) >= 21:
                self.game.stood.add(uid)
                self.game.advance_turn()
                if self.game.finished or len(self.game.stood) >= 2:
                    await self._finish_game(interaction)
                    return
            await self.update_message(interaction, embed=self.build_embed(), view=self)

    @discord.ui.button(label="Хватит", style=discord.ButtonStyle.secondary, row=0)
    async def stand_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self._view_lock:
            uid = interaction.user.id
            self.game.stood.add(uid)
            self.game.advance_turn()
            if self.game.finished or len(self.game.stood) >= 2:
                await self._finish_game(interaction)
                return
            await self.update_message(interaction, embed=self.build_embed(), view=self)
