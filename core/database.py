from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import os
import time
from typing import Any

from core.config import BUSINESSES, CRYPTO_TYPES, DISCORD_TOKEN, SUPABASE_KEY, SUPABASE_URL
from core.house_data import calculate_house_net_worth
from core.locks import get_user_lock  # noqa: F401 - re-exported cleanly
from core.modifiers import get_effective_vip_level

try:
    from supabase import Client, create_client
except ImportError:  # pragma: no cover - local test environment without supabase package
    Client = Any  # type: ignore[misc, assignment]
    create_client = None  # type: ignore[assignment]


def _init_supabase_client() -> Any | None:
    url = os.getenv("SUPABASE_URL") or SUPABASE_URL
    key = os.getenv("SUPABASE_KEY") or SUPABASE_KEY
    if not url or not key or create_client is None:
        return None
    try:
        return create_client(url, key)
    except Exception:
        return None


supabase: Any | None = _init_supabase_client()
_GUILD_SETTINGS_TTL_SECONDS = 60.0


class Database:
    """Canonical Supabase database access layer with TTL caches and resilient fallbacks."""

    UNSUPPORTED_USER_FIELDS: set[str] = set()
    SYNC_BACKOFF_UNTIL: dict[str, datetime] = {}
    SYNC_DISABLED_FEATURES: set[str] = set()
    SYNC_WARNED_MESSAGES: set[str] = set()
    GUILD_SETTINGS_CACHE: dict[int, tuple[float, dict[str, Any]]] = {}
    SHOP_ITEMS_CACHE: dict[int, tuple[float, list[dict[str, Any]]]] = {}
    SHOP_ITEMS_MEMORY: dict[int, list[dict[str, Any]]] = {}
    _NEXT_SHOP_MEMORY_ID: int = 1

    USER_FIELDS: tuple[str, ...] = (
        "user_id",
        "guild_id",
        "balance",
        "bank",
        "deposit",
        "deposit_end",
        "gems",
        "xp",
        "level",
        "rank",
        "vip_level",
        "daily_streak",
        "last_daily",
        "last_hourly",
        "last_work",
        "last_crime",
        "last_slut",
        "last_steal",
        "last_wheel",
        "last_fish",
        "last_dig",
        "last_dive",
        "total_earned",
        "total_lost",
        "games_played",
        "games_won",
        "win_streak",
        "max_win_streak",
        "inventory",
        "businesses",
        "crypto",
        "quests",
        "daily_quests",
        "weekly_quests",
        "stats",
        "game_stats",
        "clan_id",
        "rod_level",
        "buff_xp_until",
        "buff_money_until",
        "temp_vip_until",
        "bank_history",
        "business_autocollect",
        "created_at",
    )

    NEW_USER_TEMPLATE: dict[str, Any] = {
        "balance": 1000,
        "bank": 0,
        "deposit": 0,
        "deposit_end": None,
        "gems": 0,
        "xp": 0,
        "level": 1,
        "rank": "Bronze",
        "vip_level": 0,
        "daily_streak": 0,
        "last_daily": None,
        "last_hourly": None,
        "last_work": None,
        "last_crime": None,
        "last_slut": None,
        "last_steal": None,
        "last_wheel": None,
        "last_fish": None,
        "last_dig": None,
        "last_dive": None,
        "total_earned": 0,
        "total_lost": 0,
        "games_played": 0,
        "games_won": 0,
        "win_streak": 0,
        "max_win_streak": 0,
        "inventory": {"fish_items": [], "general_items": [], "next_item_id": 1},
        "businesses": {},
        "crypto": {},
        "quests": {},
        "daily_quests": [],
        "weekly_quests": [],
        "stats": {},
        "game_stats": {},
        "clan_id": None,
        "rod_level": "none",
        "buff_xp_until": None,
        "buff_money_until": None,
        "temp_vip_until": None,
        "bank_history": [],
        "business_autocollect": False,
    }

    @classmethod
    def get_client(cls) -> Any:
        global supabase
        if supabase is None:
            supabase = _init_supabase_client()
        if supabase is None:
            raise RuntimeError("Supabase client is not initialized (missing credentials or package).")
        return supabase

    @classmethod
    def sync_feature_enabled(cls, feature: str) -> bool:
        if feature in cls.SYNC_DISABLED_FEATURES:
            return False
        until = cls.SYNC_BACKOFF_UNTIL.get(feature)
        if until and until > datetime.now(timezone.utc):
            return False
        return True

    @classmethod
    def _set_sync_backoff(cls, feature: str, seconds: int = 30) -> None:
        cls.SYNC_BACKOFF_UNTIL[feature] = datetime.now(timezone.utc) + timedelta(seconds=seconds)

    @classmethod
    def _disable_sync_feature(cls, feature: str, reason: str) -> None:
        cls.SYNC_DISABLED_FEATURES.add(feature)
        if reason not in cls.SYNC_WARNED_MESSAGES:
            cls.SYNC_WARNED_MESSAGES.add(reason)
            print(reason)

    @classmethod
    def _is_transient_sync_error(cls, exc: Exception) -> bool:
        message = str(exc).lower()
        return any(
            token in message
            for token in (
                "temporarily unavailable",
                "readerror",
                "connecterror",
                "remoteprotocolerror",
                "timeout",
                "timed out",
                "connection reset",
                "connection closed",
                "ssl",
                "502",
                "503",
                "504",
            )
        )

    @classmethod
    def _mark_user_field_unsupported(cls, exc: Exception) -> str | None:
        msg = str(exc)
        for field in cls.USER_FIELDS:
            if (f"'{field}'" in msg or f'"{field}"' in msg or f".{field}" in msg) and (
                "column" in msg.lower() or "schema cache" in msg.lower() or "could not find" in msg.lower()
            ):
                cls.UNSUPPORTED_USER_FIELDS.add(field)
                return field
        return None

    @classmethod
    def user_field_supported(cls, field: str) -> bool:
        return field not in cls.UNSUPPORTED_USER_FIELDS

    @classmethod
    def _filter_user_payload(cls, data: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in data.items() if k not in cls.UNSUPPORTED_USER_FIELDS}

    @classmethod
    def _normalize_loaded_user(cls, row: dict[str, Any], guild_id: int | None = None) -> dict[str, Any]:
        user = {**cls.NEW_USER_TEMPLATE, **row}
        if guild_id is not None:
            user.setdefault("guild_id", int(guild_id))

        for dict_field in ("businesses", "crypto", "quests", "stats", "game_stats"):
            if not isinstance(user.get(dict_field), dict):
                user[dict_field] = {}
        for list_field in ("daily_quests", "weekly_quests", "bank_history"):
            if not isinstance(user.get(list_field), list):
                user[list_field] = []
        if not isinstance(user.get("inventory"), dict):
            user["inventory"] = {"fish_items": [], "general_items": [], "next_item_id": 1}

        # Mirror bank_history into _systems cleanly if the DB row didn't have dedicated column
        systems = user["game_stats"].setdefault("_systems", {})
        if isinstance(systems, dict):
            sys_history = systems.get("bank_history")
            if isinstance(sys_history, list) and not user["bank_history"]:
                user["bank_history"] = list(sys_history)
            elif user["bank_history"] and not isinstance(sys_history, list):
                systems["bank_history"] = list(user["bank_history"])

        return user

    @classmethod
    def get_bank_history(cls, user: dict[str, Any]) -> list[dict[str, Any]]:
        history = user.get("bank_history")
        if isinstance(history, list) and history:
            return list(history)
        systems = (user.get("game_stats") or {}).get("_systems", {})
        if isinstance(systems, dict) and isinstance(systems.get("bank_history"), list):
            return list(systems["bank_history"])
        return []

    @classmethod
    def append_bank_history(
        cls,
        user: dict[str, Any],
        entry_type: str,
        amount: int,
        note: str = "",
        *,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        current = now or datetime.now(timezone.utc)
        entry = {
            "ts": current.isoformat(),
            "type": str(entry_type),
            "amount": int(amount),
            "note": str(note or "")[:120],
        }
        history = cls.get_bank_history(user)
        updated = [entry] + history[:19]
        user["bank_history"] = updated
        if isinstance(user.get("game_stats"), dict):
            systems = user["game_stats"].setdefault("_systems", {})
            if isinstance(systems, dict):
                systems["bank_history"] = updated
        return updated

    @classmethod
    def _build_live_user_net_worth(cls, user: dict[str, Any]) -> int:
        balance = int(user.get("balance", 0) or 0)
        bank = int(user.get("bank", 0) or 0)
        deposit = int(user.get("deposit", 0) or 0)

        crypto_value = 0.0
        for coin, amount in (user.get("crypto") or {}).items():
            coin_meta = CRYPTO_TYPES.get(str(coin))
            if coin_meta:
                try:
                    crypto_value += float(amount or 0) * float(coin_meta["base_price"])
                except (TypeError, ValueError):
                    pass

        biz_value = 0
        for biz_key, raw_count in (user.get("businesses") or {}).items():
            try:
                biz_id = int(biz_key)
                count = int(raw_count or 0)
            except (TypeError, ValueError):
                continue
            if biz_id in BUSINESSES and count > 0:
                biz_value += int(BUSINESSES[biz_id]["cost"]) * count

        house_value = calculate_house_net_worth(user)
        return max(0, balance + bank + deposit + int(round(crypto_value)) + biz_value + house_value)

    @classmethod
    async def get_user(cls, user_id: int, guild_id: int | None = None) -> dict[str, Any]:
        """Fetch canonical global user profile, creating it if absent."""
        client = cls.get_client()
        uid = int(user_id)

        try:
            res = await asyncio.to_thread(
                lambda: client.table("users").select("*").eq("user_id", uid).limit(1).execute()
            )
            rows = list(res.data or [])
            if rows:
                return cls._normalize_loaded_user(rows[0], guild_id=guild_id)

            new_user = {
                "user_id": uid,
                "guild_id": int(guild_id or 0),
                **{k: (v.copy() if isinstance(v, (dict, list)) else v) for k, v in cls.NEW_USER_TEMPLATE.items()},
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            for _ in range(8):
                payload = cls._filter_user_payload(new_user)
                try:
                    await asyncio.to_thread(lambda p=payload: client.table("users").insert(p).execute())
                    return cls._normalize_loaded_user(new_user, guild_id=guild_id)
                except Exception as insert_exc:
                    unsupported = cls._mark_user_field_unsupported(insert_exc)
                    if unsupported:
                        continue
                    # Concurrent insert race guard: re-select row
                    retry = await asyncio.to_thread(
                        lambda: client.table("users").select("*").eq("user_id", uid).limit(1).execute()
                    )
                    if retry.data:
                        return cls._normalize_loaded_user(retry.data[0], guild_id=guild_id)
                    raise insert_exc
            return cls._normalize_loaded_user(new_user, guild_id=guild_id)
        except Exception as exc:
            print(f"Database get_user error ({uid}): {exc}")
            raise

    @classmethod
    async def update_user(
        cls,
        user_id: int,
        guild_id: int | None,
        data: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Persist targeted user fields cleanly for a canonical global profile."""
        if not data:
            return None
        client = cls.get_client()
        uid = int(user_id)
        patch = {k: v for k, v in data.items() if k not in {"user_id", "created_at"}}
        if "bank_history" in patch and isinstance(patch["bank_history"], list):
            patch["bank_history"] = patch["bank_history"][:20]

        for _ in range(8):
            filtered = cls._filter_user_payload(patch)
            if not filtered:
                return None
            try:
                res = await asyncio.to_thread(
                    lambda f=filtered: client.table("users").update(f).eq("user_id", uid).execute()
                )
                return res.data[0] if res.data else None
            except Exception as exc:
                unsupported = cls._mark_user_field_unsupported(exc)
                if unsupported:
                    continue
                print(f"Database update_user error ({uid}): {exc}")
                return None
        return None

    @classmethod
    async def sync_house_state(cls, user_id: int, guild_id: int | None, user: dict[str, Any]) -> None:
        """Optionally mirror house state to house_states table when available."""
        if not cls.sync_feature_enabled("house_states"):
            return
        try:
            client = cls.get_client()
            systems = (user.get("game_stats") or {}).get("_systems", {})
            state = systems.get("house") if isinstance(systems, dict) else {}
            if not isinstance(state, dict):
                return
            payload = {
                "user_id": int(user_id),
                "guild_id": int(guild_id or 0),
                "owned_house_id": state.get("owned_house_id"),
                "basement_level": int(state.get("basement_level", 1) or 1),
                "wallet_level": int(state.get("wallet_level", 1) or 1),
                "installed_gpus": state.get("installed_gpus") or [],
                "furniture": state.get("furniture") or {},
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            await asyncio.to_thread(lambda: client.table("house_states").upsert(payload, on_conflict="user_id").execute())
        except Exception as exc:
            msg = str(exc).lower()
            if "could not find" in msg or "does not exist" in msg:
                cls._disable_sync_feature("house_states", "Optional table house_states missing; sync disabled.")
            elif cls._is_transient_sync_error(exc):
                cls._set_sync_backoff("house_states", 30)

    @classmethod
    async def sync_battle_pass_state(cls, user_id: int, guild_id: int | None, user: dict[str, Any]) -> None:
        """Optionally mirror battle pass progress to battle_pass_states table when available."""
        if not cls.sync_feature_enabled("battle_pass_states"):
            return
        try:
            client = cls.get_client()
            systems = (user.get("game_stats") or {}).get("_systems", {})
            bp = systems.get("battle_pass") if isinstance(systems, dict) else {}
            if not isinstance(bp, dict):
                return
            payload = {
                "user_id": int(user_id),
                "guild_id": int(guild_id or 0),
                "season_id": str(bp.get("season_id") or "spring_2026"),
                "xp": int(bp.get("xp", 0) or 0),
                "premium_unlocked": bool(bp.get("premium_unlocked", False)),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            await asyncio.to_thread(
                lambda: client.table("battle_pass_states").upsert(payload, on_conflict="user_id").execute()
            )
        except Exception as exc:
            msg = str(exc).lower()
            if "could not find" in msg or "does not exist" in msg:
                cls._disable_sync_feature("battle_pass_states", "Optional table battle_pass_states missing; sync disabled.")
            elif cls._is_transient_sync_error(exc):
                cls._set_sync_backoff("battle_pass_states", 30)

    @classmethod
    async def get_guild_settings(cls, guild_id: int) -> dict[str, Any]:
        """Return guild settings using a 60-second in-memory TTL cache."""
        gid = int(guild_id)
        cached = cls.GUILD_SETTINGS_CACHE.get(gid)
        now_mono = time.monotonic()
        if cached and (now_mono - cached[0]) < _GUILD_SETTINGS_TTL_SECONDS:
            return dict(cached[1])

        default = {"guild_id": gid, "allowed_channel_id": None, "activity_role_id": None}
        try:
            client = cls.get_client()
            res = await asyncio.to_thread(
                lambda: client.table("guild_settings").select("*").eq("guild_id", gid).limit(1).execute()
            )
            if res.data:
                row = res.data[0]
                normalized = {
                    "guild_id": gid,
                    "allowed_channel_id": int(row["allowed_channel_id"]) if row.get("allowed_channel_id") else None,
                    "activity_role_id": int(row["activity_role_id"]) if row.get("activity_role_id") else None,
                }
                cls.GUILD_SETTINGS_CACHE[gid] = (now_mono, normalized)
                return dict(normalized)
        except Exception as exc:
            print(f"get_guild_settings error ({gid}): {exc}")

        cls.GUILD_SETTINGS_CACHE[gid] = (now_mono, default)
        return dict(default)

    @classmethod
    async def upsert_guild_settings(
        cls,
        guild_id: int,
        *,
        allowed_channel_id: int | None = None,
        activity_role_id: int | None = None,
    ) -> dict[str, Any]:
        """Persist guild settings and update cache immediately."""
        gid = int(guild_id)
        payload = {
            "guild_id": gid,
            "allowed_channel_id": int(allowed_channel_id) if allowed_channel_id else None,
            "activity_role_id": int(activity_role_id) if activity_role_id else None,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            client = cls.get_client()
            await asyncio.to_thread(lambda: client.table("guild_settings").upsert(payload, on_conflict="guild_id").execute())
        except RuntimeError:
            pass
        normalized = {
            "guild_id": gid,
            "allowed_channel_id": payload["allowed_channel_id"],
            "activity_role_id": payload["activity_role_id"],
        }
        cls.GUILD_SETTINGS_CACHE[gid] = (time.monotonic(), normalized)
        return dict(normalized)

    @classmethod
    async def get_market_guild_state(cls, guild_id: int) -> dict[str, Any]:
        if not cls.sync_feature_enabled("market_guild_states"):
            return {}
        try:
            client = cls.get_client()
            res = await asyncio.to_thread(
                lambda: client.table("market_guild_states").select("*").eq("guild_id", int(guild_id)).limit(1).execute()
            )
            return dict(res.data[0]) if res.data else {}
        except Exception as exc:
            msg = str(exc).lower()
            if "could not find" in msg or "does not exist" in msg:
                cls._disable_sync_feature("market_guild_states", "Optional table market_guild_states missing.")
            return {}

    @classmethod
    async def upsert_market_guild_state(cls, guild_id: int, payload: dict[str, Any]) -> bool:
        if not cls.sync_feature_enabled("market_guild_states"):
            return False
        try:
            client = cls.get_client()
            row = {"guild_id": int(guild_id), **payload, "updated_at": datetime.now(timezone.utc).isoformat()}
            await asyncio.to_thread(
                lambda: client.table("market_guild_states").upsert(row, on_conflict="guild_id").execute()
            )
            return True
        except Exception:
            return False

    @classmethod
    async def get_top_net_worth(
        cls,
        guild_id: int | None = None,
        limit: int = 15,
        requester_id: int | None = None,
    ) -> dict[str, Any]:
        """Return global top net worth entries + requester position."""
        client = cls.get_client()
        res = await asyncio.to_thread(
            lambda: client.table("users")
            .select("user_id,balance,bank,deposit,crypto,businesses,game_stats,vip_level,temp_vip_until,xp,level")
            .execute()
        )
        entries: list[dict[str, Any]] = []
        for row in res.data or []:
            uid = int(row.get("user_id") or 0)
            if not uid:
                continue
            nw = cls._build_live_user_net_worth(row)
            entries.append(
                {
                    "user_id": uid,
                    "net_worth": nw,
                    "balance": int(row.get("balance", 0) or 0),
                    "bank": int(row.get("bank", 0) or 0),
                    "deposit": int(row.get("deposit", 0) or 0),
                    "vip_level": get_effective_vip_level(row),
                    "level": int(row.get("level", 1) or 1),
                    "xp": int(row.get("xp", 0) or 0),
                }
            )
        entries.sort(key=lambda item: item["net_worth"], reverse=True)
        for rank_idx, entry in enumerate(entries, start=1):
            entry["position"] = rank_idx

        requester_entry = None
        if requester_id is not None:
            for entry in entries:
                if entry["user_id"] == int(requester_id):
                    requester_entry = entry
                    break

        return {
            "entries": entries[: max(1, int(limit))],
            "total_players": len(entries),
            "requester_entry": requester_entry,
        }

    @staticmethod
    def _normalize_shop_item(row: dict[str, Any]) -> dict[str, Any]:
        raw_cur = str(row.get("currency") or "money").strip().lower()
        return {
            "id": int(row.get("id") or 0),
            "guild_id": int(row.get("guild_id") or 0),
            "name": str(row.get("name") or "Роль").strip(),
            "description": str(row.get("description") or "").strip(),
            "price": max(1, int(row.get("price") or 1)),
            "role_id": int(row["role_id"]) if row.get("role_id") else None,
            "currency": "gems" if raw_cur in {"gems", "gem", "гемы", "гем"} else "money",
            "item_type": str(row.get("item_type") or ("role" if row.get("role_id") else "custom")),
            "active": bool(row.get("active", True)),
        }

    @classmethod
    async def get_shop_items(cls, guild_id: int | None = None) -> list[dict[str, Any]]:
        """Return active custom shop items for a guild using a 60s TTL cache."""
        gid = int(guild_id or 0)
        cached = cls.SHOP_ITEMS_CACHE.get(gid)
        now_mono = time.monotonic()
        if cached and (now_mono - cached[0]) < _GUILD_SETTINGS_TTL_SECONDS:
            return [dict(item) for item in cached[1]]

        try:
            client = cls.get_client()
        except RuntimeError:
            items = [
                cls._normalize_shop_item(it)
                for it in cls.SHOP_ITEMS_MEMORY.get(gid, [])
                if it.get("active", True)
            ]
            items.sort(key=lambda item: (item["price"], item["id"]))
            cls.SHOP_ITEMS_CACHE[gid] = (now_mono, items)
            return [dict(it) for it in items]

        try:
            def _fetch():
                query = client.table("shop_items").select("*")
                if gid:
                    query = query.eq("guild_id", gid)
                return query.order("price").execute()

            res = await asyncio.to_thread(_fetch)
            items = [
                cls._normalize_shop_item(row)
                for row in (res.data or [])
                if row.get("active", True) is not False
            ]
            items.sort(key=lambda item: (item["price"], item["id"]))
            cls.SHOP_ITEMS_CACHE[gid] = (now_mono, items)
            return [dict(it) for it in items]
        except Exception as exc:
            print(f"get_shop_items error ({gid}): {exc}")
            return []

    @classmethod
    async def upsert_shop_role_item(
        cls,
        guild_id: int,
        *,
        role_id: int,
        name: str,
        price: int,
        currency: str = "money",
        description: str = "",
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Create or update a purchasable Discord role in the guild shop."""
        gid = int(guild_id)
        rid = int(role_id)
        clean_price = max(1, int(price))
        clean_currency = "gems" if str(currency or "money").strip().lower() in {"gems", "gem", "гемы", "гем"} else "money"
        clean_name = str(name or "Роль").strip()[:100]
        clean_desc = str(description or "").strip()[:160]

        payload = {
            "guild_id": gid,
            "name": clean_name,
            "description": clean_desc,
            "price": clean_price,
            "role_id": rid,
            "currency": clean_currency,
            "item_type": "role",
            "active": True,
        }

        try:
            client = cls.get_client()
        except RuntimeError:
            bucket = cls.SHOP_ITEMS_MEMORY.setdefault(gid, [])
            for idx, entry in enumerate(bucket):
                if int(entry.get("role_id") or 0) == rid:
                    updated = cls._normalize_shop_item({"id": entry["id"], **payload})
                    bucket[idx] = updated
                    cls.SHOP_ITEMS_CACHE.pop(gid, None)
                    return dict(updated), None
            new_id = cls._NEXT_SHOP_MEMORY_ID
            cls._NEXT_SHOP_MEMORY_ID += 1
            created = cls._normalize_shop_item({"id": new_id, **payload})
            bucket.append(created)
            cls.SHOP_ITEMS_CACHE.pop(gid, None)
            return dict(created), None

        try:
            existing = await asyncio.to_thread(
                lambda: client.table("shop_items")
                .select("*")
                .eq("guild_id", gid)
                .eq("role_id", rid)
                .limit(1)
                .execute()
            )
            if existing.data:
                item_id = int(existing.data[0]["id"])
                res = await asyncio.to_thread(
                    lambda: client.table("shop_items").update(payload).eq("id", item_id).execute()
                )
            else:
                res = await asyncio.to_thread(lambda: client.table("shop_items").insert(payload).execute())

            cls.SHOP_ITEMS_CACHE.pop(gid, None)
            row = res.data[0] if res.data else payload
            return cls._normalize_shop_item(row), None
        except Exception as exc:
            msg = str(exc).lower()
            if "column" in msg or "schema cache" in msg or "could not find" in msg:
                return None, "В Supabase не хватает новых колонок в таблице `shop_items`. Выполни обновлённый `db/schema.sql` в SQL Editor."
            print(f"upsert_shop_role_item error ({gid}, {rid}): {exc}")
            return None, f"Ошибка сохранения роли: {exc}"

    @classmethod
    async def delete_shop_item(cls, guild_id: int, *, item_id: int | None = None, role_id: int | None = None) -> bool:
        """Remove a custom role/item from the guild shop by item_id or role_id."""
        gid = int(guild_id)
        try:
            client = cls.get_client()
        except RuntimeError:
            bucket = cls.SHOP_ITEMS_MEMORY.get(gid, [])
            before = len(bucket)
            cls.SHOP_ITEMS_MEMORY[gid] = [
                it for it in bucket
                if not ((item_id is not None and int(it.get("id") or 0) == int(item_id)) or (role_id is not None and int(it.get("role_id") or 0) == int(role_id)))
            ]
            cls.SHOP_ITEMS_CACHE.pop(gid, None)
            return len(cls.SHOP_ITEMS_MEMORY[gid]) < before

        try:
            def _delete():
                query = client.table("shop_items").delete().eq("guild_id", gid)
                if item_id is not None:
                    query = query.eq("id", int(item_id))
                elif role_id is not None:
                    query = query.eq("role_id", int(role_id))
                return query.execute()

            await asyncio.to_thread(_delete)
            cls.SHOP_ITEMS_CACHE.pop(gid, None)
            return True
        except Exception as exc:
            print(f"delete_shop_item error ({gid}): {exc}")
            return False

    @classmethod
    async def get_lottery_jackpot(cls) -> int:
        client = cls.get_client()
        res = await asyncio.to_thread(lambda: client.table("lottery_jackpot").select("jackpot").limit(1).execute())
        if res.data:
            return int(res.data[0].get("jackpot", 10_000) or 10_000)
        return 10_000

    @classmethod
    async def get_lottery_ticket_count(cls, user_id: int | None = None) -> int:
        client = cls.get_client()
        query = client.table("lottery").select("id", count="exact")
        if user_id is not None:
            query = query.eq("user_id", int(user_id))
        res = await asyncio.to_thread(lambda: query.execute())
        if res.count is not None:
            return int(res.count)
        return len(res.data or [])

    @classmethod
    async def buy_lottery_ticket(cls, user_id: int, guild_id: int, ticket_price: int = 100) -> bool:
        """Record lottery ticket purchase cleanly and bump progressive jackpot."""
        client = cls.get_client()
        try:
            await asyncio.to_thread(
                lambda: client.table("lottery").insert(
                    {
                        "user_id": int(user_id),
                        "guild_id": int(guild_id),
                        "bought_at": datetime.now(timezone.utc).isoformat(),
                    }
                ).execute()
            )
            current = await cls.get_lottery_jackpot()
            await asyncio.to_thread(
                lambda: client.table("lottery_jackpot").upsert(
                    {"id": 1, "jackpot": current + int(ticket_price * 0.8), "updated_at": datetime.now(timezone.utc).isoformat()},
                    on_conflict="id",
                ).execute()
            )
            return True
        except Exception as exc:
            print(f"buy_lottery_ticket error: {exc}")
            return False

    @classmethod
    async def draw_lottery(cls) -> tuple[int, int] | None:
        client = cls.get_client()
        res = await asyncio.to_thread(lambda: client.table("lottery").select("user_id").execute())
        tickets = list(res.data or [])
        if not tickets:
            return None
        import random
        winner_row = random.choice(tickets)
        winner_id = int(winner_row["user_id"])
        jackpot = await cls.get_lottery_jackpot()
        await asyncio.to_thread(lambda: client.table("lottery").delete().neq("id", 0).execute())
        await asyncio.to_thread(
            lambda: client.table("lottery_jackpot").upsert(
                {"id": 1, "jackpot": 10_000, "updated_at": datetime.now(timezone.utc).isoformat()},
                on_conflict="id",
            ).execute()
        )
        return winner_id, jackpot

    @classmethod
    async def list_autocollect_user_ids(cls) -> list[int]:
        try:
            client = cls.get_client()
            res = await asyncio.to_thread(
                lambda: client.table("users").select("user_id").eq("business_autocollect", True).execute()
            )
            return sorted({int(r["user_id"]) for r in (res.data or []) if r.get("user_id")})
        except Exception:
            return []

    @classmethod
    async def list_all_user_ids_for_notifications(cls) -> list[dict[str, Any]]:
        try:
            client = cls.get_client()
            res = await asyncio.to_thread(
                lambda: client.table("users")
                .select("user_id,guild_id,last_daily,last_wheel,deposit_end,businesses,game_stats")
                .execute()
            )
            return list(res.data or [])
        except Exception:
            return []

    @classmethod
    async def list_clans(cls, guild_id: int) -> list[dict[str, Any]]:
        client = cls.get_client()
        res = await asyncio.to_thread(lambda: client.table("clans").select("*").eq("guild_id", int(guild_id)).execute())
        return list(res.data or [])

    @classmethod
    async def get_clan_by_member(cls, user_id: int, guild_id: int) -> dict[str, Any] | None:
        clans = await cls.list_clans(guild_id)
        uid = int(user_id)
        for clan in clans:
            members = clan.get("members") or []
            if uid in [int(m) for m in members]:
                return clan
        return None

    @classmethod
    async def create_clan(cls, *, name: str, owner_id: int, guild_id: int) -> dict[str, Any]:
        client = cls.get_client()
        payload = {
            "name": name,
            "owner_id": int(owner_id),
            "guild_id": int(guild_id),
            "members": [int(owner_id)],
            "bank": 0,
            "level": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        res = await asyncio.to_thread(lambda: client.table("clans").insert(payload).execute())
        return res.data[0] if res.data else payload

    @classmethod
    async def update_clan_members(cls, clan_id: int, members: list[int]) -> None:
        client = cls.get_client()
        await asyncio.to_thread(
            lambda: client.table("clans").update({"members": [int(m) for m in members]}).eq("id", int(clan_id)).execute()
        )

    @classmethod
    async def clear_all_businesses(cls, guild_id: int | None = None) -> int:
        client = cls.get_client()
        res = await asyncio.to_thread(lambda: client.table("users").select("user_id,businesses").execute())
        cleared = 0
        for row in res.data or []:
            biz = row.get("businesses") or {}
            if biz:
                await cls.update_user(int(row["user_id"]), guild_id, {"businesses": {}})
                cleared += 1
        return cleared

    @classmethod
    async def transfer_balance_rpc(cls, sender_id: int, recipient_id: int, amount: int) -> bool | None:
        """Attempt atomic Postgres RPC transfer; return None if RPC is unavailable."""
        try:
            client = cls.get_client()
            res = await asyncio.to_thread(
                lambda: client.rpc(
                    "rpc_transfer_balance",
                    {"p_sender_id": int(sender_id), "p_recipient_id": int(recipient_id), "p_amount": int(amount)},
                ).execute()
            )
            return bool(res.data)
        except Exception:
            return None


db = Database()
__all__ = ["Database", "DISCORD_TOKEN", "db", "get_user_lock", "supabase"]
