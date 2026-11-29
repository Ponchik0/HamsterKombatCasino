from __future__ import annotations

from cogs.fishing_world import FISHING_BAITS, FISHING_TACKLES, roll_catch
from cogs.views import BlackjackGame
from economy_events import CRIME_POOL, SLUT_POOL, WORK_POOL
from game_logic import calculate_hand_value, evaluate_roulette_bet
from inventory_system import (
    add_fish_item,
    add_general_item,
    consume_case_item,
    get_fish_items,
    sell_fish_items,
    toggle_fish_lock,
)
import pytest


def test_blackjack_hand_scoring_and_deck():
    assert calculate_hand_value([("A", "♠️"), ("K", "♥️")]) == 21
    assert calculate_hand_value([("A", "♠️"), ("A", "♦️")]) == 12
    assert calculate_hand_value([("9", "♣️"), ("8", "♠️"), ("A", "♥️")]) == 18

    game = BlackjackGame(123, 456, 500)
    assert len(game.player_hand) == 2
    assert len(game.dealer_hand) == 2


def test_roulette_evaluation():
    won, payout, _ = evaluate_roulette_bet("red", 1, 500)
    assert won is True and payout == 1000

    won_g, payout_g, _ = evaluate_roulette_bet("green", 0, 100)
    assert won_g is True and payout_g == 1400

    won_n, payout_n, _ = evaluate_roulette_bet("17", 17, 100)
    assert won_n is True and payout_n == 3600

    with pytest.raises(ValueError):
        evaluate_roulette_bet("invalid_sector", 5, 100)


def test_inventory_fish_locking_and_case_consumption():
    user: dict = {"inventory": {"items": [], "fish": [], "next_id": 1}, "game_stats": {}}
    f1 = add_fish_item(
        user,
        species_id="pike",
        name="Щука",
        emoji="🐠",
        rarity="uncommon",
        rarity_name="Необычная",
        price=400,
        zone_key="river_bank",
        zone="Речной берег",
        weight_kg=3.2,
    )
    f2 = add_fish_item(
        user,
        species_id="whale",
        name="Кит",
        emoji="🐋",
        rarity="legendary",
        rarity_name="Легендарная",
        price=8000,
        zone_key="abyss_trench",
        zone="Бездна",
        weight_kg=120.0,
    )

    toggled = toggle_fish_lock(user, f2["id"])
    assert toggled is not None and toggled["locked"] is True

    sold_items, sold_sum = sell_fish_items(user, lambda item: not item.get("locked"))
    assert len(sold_items) == 1 and sold_items[0]["id"] == f1["id"] and sold_sum == 400
    remaining = get_fish_items(user)
    assert len(remaining) == 1 and remaining[0]["id"] == f2["id"]

    c_item = add_general_item(user, item_type="case", code="rare", name="Редкий кейс", description="Тестовый кейс", quantity=1, payload={"case_type": "rare"})
    consumed = consume_case_item(user, item_id=c_item["id"])
    assert consumed is not None
    assert consume_case_item(user, item_id=c_item["id"]) is None


def test_fishing_roll_catch_valid():
    catch = roll_catch(1.5, FISHING_TACKLES["starter"], FISHING_BAITS["worms"], "river_bank")
    assert catch["zone_key"] == "river_bank"
    assert catch["price"] >= 1
    assert catch["weight_kg"] > 0


def test_economy_event_pools_render_clean_russian_strings():
    for entry in WORK_POOL:
        assert isinstance(entry["summary"], str) and entry["summary"].startswith("Ты ")
    for entry in CRIME_POOL:
        assert isinstance(entry["success_text"], str) and "{" not in entry["success_text"]
        assert isinstance(entry["fail_text"], str) and "{" not in entry["fail_text"]
    for entry in SLUT_POOL:
        assert isinstance(entry["success_text"], str) and "{" not in entry["success_text"]
        assert isinstance(entry["fail_text"], str) and "{" not in entry["fail_text"]
