"""Compatibility facade re-exporting database and lock primitives from core."""

from core.database import DISCORD_TOKEN, Database, db, supabase
from core.house_data import FURNITURE_ITEMS, GPU_MODELS, HOUSE_TYPES
from core.locks import acquire_two_user_locks, get_user_lock

__all__ = [
    "DISCORD_TOKEN",
    "Database",
    "FURNITURE_ITEMS",
    "GPU_MODELS",
    "HOUSE_TYPES",
    "acquire_two_user_locks",
    "db",
    "get_user_lock",
    "supabase",
]
