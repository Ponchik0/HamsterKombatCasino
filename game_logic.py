from __future__ import annotations

import random
from typing import Iterable

SUITS: tuple[str, ...] = ("♠️", "♥️", "♦️", "♣️")
RANKS: tuple[str, ...] = ("2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A")
ROULETTE_RED_NUMBERS: frozenset[int] = frozenset(
    {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}
)


def create_deck(num_decks: int = 1) -> list[tuple[str, str]]:
    """Build and shuffle a standard 52-card deck."""
    deck = [(rank, suit) for _ in range(max(1, num_decks)) for suit in SUITS for rank in RANKS]
    random.shuffle(deck)
    return deck


def calculate_hand_value(hand: Iterable[tuple[str, str]]) -> int:
    """Calculate optimal blackjack hand score handling soft Aces (11 -> 1)."""
    value = 0
    aces = 0
    for rank, _ in hand:
        if rank in ("J", "Q", "K"):
            value += 10
        elif rank == "A":
            value += 11
            aces += 1
        else:
            value += int(rank)

    while value > 21 and aces > 0:
        value -= 10
        aces -= 1
    return value


def format_card(card: tuple[str, str]) -> str:
    rank, suit = card
    return f"`{rank}{suit}`"


def format_hand(hand: Iterable[tuple[str, str]], *, hide_second: bool = False) -> str:
    cards = list(hand)
    if not cards:
        return "—"
    if hide_second and len(cards) >= 2:
        return f"{format_card(cards[0])} `[🂠 ?]`"
    return " ".join(format_card(c) for c in cards)


def resolve_roulette_color(number: int) -> str:
    """Return 'green', 'red', or 'black' for European roulette number 0..36."""
    if number == 0:
        return "green"
    return "red" if number in ROULETTE_RED_NUMBERS else "black"


def evaluate_roulette_bet(bet_choice: str, roll: int, bet_amount: int) -> tuple[bool, int, str]:
    """Return (won, payout_total, normalized_choice_label) for European roulette."""
    choice = str(bet_choice or "").strip().lower()
    color = resolve_roulette_color(roll)

    if choice.isdigit():
        num = int(choice)
        if 0 <= num <= 36:
            won = roll == num
            return won, (bet_amount * 36 if won else 0), f"Число {num}"

    aliases = {
        "red": "red",
        "красное": "red",
        "к": "red",
        "black": "black",
        "чёрное": "black",
        "черное": "black",
        "ч": "black",
        "green": "green",
        "зелёное": "green",
        "зеленое": "green",
        "zero": "green",
        "зеро": "green",
        "even": "even",
        "чёт": "even",
        "чет": "even",
        "четное": "even",
        "odd": "odd",
        "нечет": "odd",
        "нечёт": "odd",
        "нечетное": "odd",
        "1-18": "low",
        "low": "low",
        "19-36": "high",
        "high": "high",
    }
    norm = aliases.get(choice, choice)
    if norm == "red":
        won = color == "red"
        return won, (bet_amount * 2 if won else 0), "🔴 Красное"
    if norm == "black":
        won = color == "black"
        return won, (bet_amount * 2 if won else 0), "⚫ Чёрное"
    if norm == "green":
        won = roll == 0
        return won, (bet_amount * 14 if won else 0), "🟢 Зеро (0)"
    if norm == "even":
        won = roll != 0 and roll % 2 == 0
        return won, (bet_amount * 2 if won else 0), "Чётное"
    if norm == "odd":
        won = roll % 2 == 1
        return won, (bet_amount * 2 if won else 0), "Нечётное"
    if norm == "low":
        won = 1 <= roll <= 18
        return won, (bet_amount * 2 if won else 0), "1–18"
    if norm == "high":
        won = 19 <= roll <= 36
        return won, (bet_amount * 2 if won else 0), "19–36"
    raise ValueError(f"Unsupported roulette choice: {bet_choice}")
