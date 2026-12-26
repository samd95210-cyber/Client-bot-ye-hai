#!/usr/bin/env python3
"""Aniverse Arena Telegram Bot — Production Single-File Async Implementation.

Upgraded from Node.js (Telegraf + Mongoose) to Python 3.11+ using
``python-telegram-bot`` v21+ and ``motor`` (async MongoDB).

Logical sections inside this file:
  1. Configuration & Logging
  2. Game Constants & Catalogs (Cards, Jackpot, Quiz, Store, Guild Titles)
  3. Formatting, Timezone & Pure Helpers
  4. Async MongoDB Repository Layer
  5. Rate Limiting, Locks, Auto-Delete & Session Manager
  6. Telegram Resilience Helpers (Safe Reply / Edit / Photo / Error Handler)
  7. UI View Builders (Start, Rank, Leaderboard, Guide, Store, Guild, Games)
  8. Command Handlers (All 17 Commands + Group XP Listener)
  9. Callback Query Router
 10. Application Bootstrap & Graceful Shutdown
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
import random
import re
import secrets
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from bson import ObjectId
from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection, AsyncIOMotorDatabase
from pymongo import ASCENDING, DESCENDING, ReturnDocument
from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
    User as TgUser,
)
from telegram.constants import ChatType, ParseMode
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TimedOut
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ============================================================================
# 1. CONFIGURATION & LOGGING
# ============================================================================

load_dotenv()

IST = ZoneInfo("Asia/Kolkata")
TOP_DIV = "══════════▫▣▫══════════"
MID_DIV = "──────────▫▣▫──────────"
ANON_GROUP_ID = "1087968824"
EXCLUDED_USER_FILTER: dict[str, Any] = {
    "telegramId": {"$ne": ANON_GROUP_ID},
    "username": {"$ne": "groupanonymousbot"},
}


@dataclass(frozen=True)
class Settings:
    """Runtime configuration loaded strictly from environment variables."""

    bot_token: str
    mongo_uri: str
    mongo_db_name: str
    owner_ids: frozenset[str]
    log_level: str = "INFO"
    command_cooldown_sec: float = 1.0

    @classmethod
    def from_env(cls) -> Settings:
        """Load and validate required environment variables."""
        bot_token = os.getenv("BOT_TOKEN", "").strip()
        mongo_uri = os.getenv("MONGO_URI", "").strip()
        if not bot_token:
            raise SystemExit("ERROR: BOT_TOKEN is missing in your .env file.")
        if not mongo_uri:
            raise SystemExit("ERROR: MONGO_URI is missing in your .env file.")

        explicit_db = os.getenv("MONGO_DB_NAME", "").strip()
        if explicit_db:
            db_name = explicit_db
        else:
            parsed_path = urlparse(mongo_uri).path.lstrip("/").split("?")[0]
            db_name = parsed_path or "aniverse_arena"

        raw_owners = os.getenv("OWNER_ID", "")
        owner_ids = frozenset(part.strip() for part in raw_owners.split(",") if part.strip())

        try:
            cooldown = max(0.0, float(os.getenv("COMMAND_COOLDOWN_SEC", "1.0")))
        except ValueError:
            cooldown = 1.0

        return cls(
            bot_token=bot_token,
            mongo_uri=mongo_uri,
            mongo_db_name=db_name,
            owner_ids=owner_ids,
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            command_cooldown_sec=cooldown,
        )

    def is_owner(self, user_id: int | str) -> bool:
        """Return True if the given Telegram user ID has owner permissions."""
        return str(user_id) in self.owner_ids


def configure_logging(level_name: str) -> logging.Logger:
    """Configure structured console logging and quiet noisy HTTP loggers."""
    level = getattr(logging, level_name, logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    return logging.getLogger("aniverse_arena")


SETTINGS = Settings.from_env()
logger = configure_logging(SETTINGS.log_level)


# ============================================================================
# 2. GAME CONSTANTS & CATALOGS
# ============================================================================

CONFIG: dict[str, Any] = {
    "START_BALANCE": 0,
    "CHECKIN_REWARD": 1000,
    "DICE_DAILY_LIMIT": 20,
    "DICE_MIN_BET": 1000,
    "JACKPOT_DAILY_LIMIT": 10,
    "JACKPOT_WIN_3": 50000,
    "JACKPOT_WIN_2": 20000,
    "QUIZ_DAILY_LIMIT": 10,
    "QUIZ_MIN_BET": 1000,
    "QUIZ_MULTIPLIERS": {"easy": 2, "medium": 3, "hard": 4},
    "ATTACK_DAILY_LIMIT": 10,
    "ATTACK_MIN_BAL": 100000,
    "ATTACK_REJECT_PENALTY": 0.05,
    "ATTACK_STEAL_PERCENT": 0.25,
    "ATTACK_PENDING_EXPIRE_SEC": 300,
    "ATTACK_PLAY_TIMEOUT_SEC": 600,
    "TRANSFER_MIN_AMOUNT": 1,
    "TRANSFER_TAX_PERCENT": 0.05,
    "TRANSFER_CONFIRM_EXPIRE_SEC": 120,
    "BID_MIN_BET": 1000,
    "BID_MAX_BET": 100000,
    "BID_MODES": {
        "easy": {"label": "EASY", "icon": "🟢", "bombs": 1, "step_mult": 0.3},
        "medium": {"label": "MEDIUM", "icon": "🟡", "bombs": 2, "step_mult": 0.6},
        "hard": {"label": "HARD", "icon": "🔴", "bombs": 3, "step_mult": 1.0},
    },
    "GUILD_CREATE_COST": 100000,
    "GUILD_MAX_MEMBERS": 10,
    "GUILD_INVITE_EXPIRE_SEC": 300,
    "XP": {
        "MSG": 10,
        "CHECKIN": 50,
        "GAME_PLAY": 20,
        "GAME_WIN": 40,
        "AUCTION_WIN": 100,
    },
    "MSG_COOLDOWN_SEC": 5.0,
    "AUCTION_DURATION_MINS": 60,
    "AUTO_DELETE_SEC": 30.0,
    "MAX_SAFE_INT": 9_007_199_254_740_991,
}

ANIME_CARDS: tuple[dict[str, Any], ...] = (
    {"id": "C01", "name": "Monkey D. Luffy (Gear 5)", "anime": "One Piece", "rarity": "Mythic", "emoji": "👒", "basePrice": 25000},
    {"id": "C02", "name": "Son Goku (Ultra Instinct)", "anime": "Dragon Ball", "rarity": "Mythic", "emoji": "🐉", "basePrice": 30000},
    {"id": "C03", "name": "Satoru Gojo", "anime": "Jujutsu Kaisen", "rarity": "Mythic", "emoji": "👁️", "basePrice": 28000},
    {"id": "C04", "name": "Naruto Uzumaki (Baryon)", "anime": "Naruto", "rarity": "Mythic", "emoji": "🍥", "basePrice": 25000},
    {"id": "C05", "name": "Sung Jinwoo", "anime": "Solo Leveling", "rarity": "Legendary", "emoji": "👑", "basePrice": 22000},
    {"id": "C06", "name": "Roronoa Zoro", "anime": "One Piece", "rarity": "Legendary", "emoji": "⚔️", "basePrice": 18000},
    {"id": "C07", "name": "Itachi Uchiha", "anime": "Naruto", "rarity": "Legendary", "emoji": "🐦‍⬛", "basePrice": 20000},
    {"id": "C08", "name": "Ryomen Sukuna", "anime": "Jujutsu Kaisen", "rarity": "Mythic", "emoji": "🔥", "basePrice": 27000},
    {"id": "C09", "name": "Ichigo Kurosaki", "anime": "Bleach", "rarity": "Legendary", "emoji": "🌙", "basePrice": 18000},
    {"id": "C10", "name": "Levi Ackerman", "anime": "Attack on Titan", "rarity": "Epic", "emoji": "🗡️", "basePrice": 15000},
    {"id": "C11", "name": "Madara Uchiha", "anime": "Naruto", "rarity": "Mythic", "emoji": "🌀", "basePrice": 26000},
    {"id": "C12", "name": "Vegeta (Ultra Ego)", "anime": "Dragon Ball", "rarity": "Legendary", "emoji": "⚡", "basePrice": 22000},
    {"id": "C13", "name": "Tanjiro Kamado", "anime": "Demon Slayer", "rarity": "Epic", "emoji": "🌊", "basePrice": 12000},
    {"id": "C14", "name": "Saitama", "anime": "One Punch Man", "rarity": "Divine", "emoji": "🥊", "basePrice": 40000},
    {"id": "C15", "name": "Sosuke Aizen", "anime": "Bleach", "rarity": "Mythic", "emoji": "🦋", "basePrice": 26000},
)

JACKPOT_ICONS: tuple[str, ...] = ("👒", "🍥", "🐉", "👁️", "⚔️", "🔥", "👑", "⚡")

QUIZ_MODE_ICON: dict[str, str] = {"easy": "🟢", "medium": "🟡", "hard": "🔴"}

QUIZ_BANK: dict[str, tuple[dict[str, Any], ...]] = {
    "easy": (
        {"q": "Naruto Uzumaki ka favorite food kya hai?", "o": ("Sushi", "Ramen", "Burger", "Curry"), "a": 1},
        {"q": "One Piece me Monkey D. Luffy kis cheez ka raja banna chahta hai?", "o": ("Hokage", "Pirate King", "Wizard King", "Soul King"), "a": 1},
        {"q": "Dragon Ball me Goku ki species kya hai?", "o": ("Namekian", "Saiyan", "Human", "Frieza Race"), "a": 1},
        {"q": "Jujutsu Kaisen me Satoru Gojo ka signature eye power kaunsa hai?", "o": ("Sharingan", "Six Eyes", "Byakugan", "Geass"), "a": 1},
        {"q": "Demon Slayer me Tanjiro ki choti behen ka naam kya hai?", "o": ("Nezuko", "Shinobu", "Mitsuri", "Kanao"), "a": 0},
        {"q": "Death Note ka main protagonist kaun hai?", "o": ("L Lawliet", "Light Yagami", "Ryuk", "Near"), "a": 1},
        {"q": "One Piece me Zoro kitni swords use karta hai?", "o": ("1", "2", "3", "4"), "a": 2},
        {"q": "Attack on Titan me Eren ke dost aur blonde strategist ka naam kya hai?", "o": ("Levi", "Armin", "Jean", "Erwin"), "a": 1},
        {"q": "One Punch Man me Saitama hero kyun bana?", "o": ("Paise ke liye", "Fame ke liye", "Fun/Hobby ke liye", "Badle ke liye"), "a": 2},
        {"q": "Solo Leveling ke main character ka naam kya hai?", "o": ("Sung Jinwoo", "Cha Hae-In", "Go Gunhee", "Igris"), "a": 0},
    ),
    "medium": (
        {"q": "Naruto me Kakashi ko dusre villages me kis nickname se jana jata tha?", "o": ("Yellow Flash", "Copy Ninja", "White Fang", "Red Hot Habanero"), "a": 1},
        {"q": "One Piece me Luffy ka Devil Fruit asliyat me kaunsa Mythical Zoan hai?", "o": ("Uta Uta no Mi", "Hito Hito no Mi, Model: Nika", "Ope Ope no Mi", "Gura Gura no Mi"), "a": 1},
        {"q": "Jujutsu Kaisen me Sukuna ke Domain Expansion ka naam kya hai?", "o": ("Unlimited Void", "Malevolent Shrine", "Coffin of the Iron Mountain", "Chimera Shadow Garden"), "a": 1},
        {"q": "Bleach me Ichigo ki Zanpakuto ka naam kya hai?", "o": ("Senbonzakura", "Zangetsu", "Kyoka Suigetsu", "Hyorinmaru"), "a": 1},
        {"q": "Dragon Ball Z me Cell ko final Kamehameha se kisne haraya tha?", "o": ("Goku", "Vegeta", "Gohan", "Trunks"), "a": 2},
        {"q": "Hunter x Hunter me Killua ki family kaunsa kaam karti hai?", "o": ("Bounty Hunters", "Assassins", "Pirates", "Alchemists"), "a": 1},
        {"q": "Fullmetal Alchemist me Edward Elric ne apna haath aur pair kyun khoya?", "o": ("War me", "Human Transmutation", "Curse ki wajah se", "Duel me"), "a": 1},
        {"q": "Attack on Titan me Levi kis squad ka captain hai?", "o": ("Garrison", "Military Police", "Special Operations Squad", "Marley Warriors"), "a": 2},
        {"q": "Solo Leveling me Jinwoo ka pehla loyal red-armored shadow knight kaun tha?", "o": ("Beru", "Tank", "Igris", "Bellion"), "a": 2},
        {"q": "Naruto me Akatsuki ke rings total kitne hote hain?", "o": ("8", "9", "10", "12"), "a": 2},
    ),
    "hard": (
        {"q": "One Piece me Gol D. Roger ko kis island par execute kiya gaya tha?", "o": ("Marineford", "Loguetown", "Water 7", "Sabaody"), "a": 1},
        {"q": "Bleach me Sosuke Aizen ki Zanpakuto ka Shikai release command kya hai?", "o": ("Roar", "Shatter", "Scatter", "Burn"), "a": 1},
        {"q": "Jujutsu Kaisen me Kenjaku ne Shibuya Incident me Gojo ko kis cursed object me seal kiya?", "o": ("Inverted Spear", "Prison Realm", "Playful Cloud", "Black Rope"), "a": 1},
        {"q": "Dragon Ball Super me Tournament of Power kitne minutes ka tha?", "o": ("30 mins", "48 mins", "60 mins", "90 mins"), "a": 1},
        {"q": "Naruto me Fourth Great Ninja War ke dauran Ten-Tails ka pehla Jinchuriki kaun bana?", "o": ("Madara", "Obito", "Kaguya", "Nagato"), "a": 1},
        {"q": "Hunter x Hunter me Phantom Troupe ke spider tattoo par kitne legs hote hain?", "o": ("8", "10", "12", "13"), "a": 2},
        {"q": "Demon Slayer me Upper Moon One (Kokushibo) ka asli insaan wala naam kya tha?", "o": ("Yoriichi Tsugikuni", "Michikatsu Tsugikuni", "Muzan Kibutsuji", "Hakuji"), "a": 1},
        {"q": "Death Note me Shinigami King ko L nahi, par kaunsa Shinigami Misa ko bachakar mara tha?", "o": ("Ryuk", "Rem", "Gelus", "Sidoh"), "a": 2},
        {"q": "One Piece me Trafalgar Law ki submarine ka naam kya hai?", "o": ("Thousand Sunny", "Polar Tang", "Oro Jackson", "Red Force"), "a": 1},
        {"q": "Solo Leveling me Ant King (Beru) kis island ke S-Rank Gate me paida hua tha?", "o": ("Jeju Island", "Okinawa", "Busan Gate", "Tokyo Gate"), "a": 0},
    ),
}

GUILD_TITLES: tuple[dict[str, Any], ...] = (
    {"id": "GT1", "name": "Initiate", "emoji": "🛡️", "price": 0},
    {"id": "GT2", "name": "Vanguard", "emoji": "⚔️", "price": 500000},
    {"id": "GT3", "name": "Sovereign", "emoji": "👑", "price": 2000000},
    {"id": "GT4", "name": "Mythic", "emoji": "🌌", "price": 10000000},
)

STORE_CATEGORIES: dict[str, dict[str, str]] = {
    "titles": {"key": "titles", "title": "TITLES", "icon": "👑", "subtitle": "10 prestige titles · equip in /rank"},
    "artifacts": {"key": "artifacts", "title": "ARTIFACTS", "icon": "⚡", "subtitle": "iconic relics & collector items"},
    "auras": {"key": "auras", "title": "AURAS", "icon": "🌀", "subtitle": "visual energy & flex effects"},
    "passes": {"key": "passes", "title": "PASSES", "icon": "🎟️", "subtitle": "arena perks & booster tokens"},
}

STORE_TITLES: tuple[dict[str, Any], ...] = (
    {"id": "T01", "name": "Pirate King", "emoji": "🏴‍☠️", "tier": "Tier 1", "price": 1000000, "desc": "Ruler of uncharted seas."},
    {"id": "T02", "name": "Dragon Lord", "emoji": "🐉", "tier": "Tier 2", "price": 1500000, "desc": "Commands ancient draconic might."},
    {"id": "T03", "name": "Demon Slayer", "emoji": "⚔️", "tier": "Tier 3", "price": 2500000, "desc": "Blade forged in night hunts."},
    {"id": "T04", "name": "Soul Reaper", "emoji": "🗡️", "tier": "Tier 4", "price": 4000000, "desc": "Guides spirits beyond the veil."},
    {"id": "T05", "name": "Saiyan God", "emoji": "🔥", "tier": "Tier 5", "price": 6500000, "desc": "Crimson divinity awakened."},
    {"id": "T06", "name": "Hashira", "emoji": "🌬️", "tier": "Tier 6", "price": 10000000, "desc": "Supreme pillar of the corps."},
    {"id": "T07", "name": "Hokage", "emoji": "🧥", "tier": "Tier 7", "price": 16000000, "desc": "Will of fire carried forward."},
    {"id": "T08", "name": "Celestial God", "emoji": "✨", "tier": "Tier 8", "price": 25000000, "desc": "Radiant authority over stars."},
    {"id": "T09", "name": "Shadow Monarch", "emoji": "🌑", "tier": "Tier 9", "price": 35000000, "desc": "Sovereign of the eternal army."},
    {"id": "T10", "name": "King of Curses", "emoji": "👑", "tier": "Tier 10", "price": 50000000, "desc": "Apex calamity of the arena."},
)

STORE_ITEMS: dict[str, tuple[dict[str, Any], ...]] = {
    "artifacts": (
        {"id": "A01", "name": "Straw Relic", "emoji": "👒", "tier": "Rare", "price": 250000, "desc": "Worn emblem of a grand voyage."},
        {"id": "A02", "name": "Cursed Finger", "emoji": "🩸", "tier": "Epic", "price": 1200000, "desc": "Sealed fragment pulsing with energy."},
        {"id": "A03", "name": "Spirit Blade", "emoji": "🔮", "tier": "Mythic", "price": 5000000, "desc": "Resonates with pure soul pressure."},
    ),
    "auras": (
        {"id": "U01", "name": "Crimson Spark", "emoji": "🔴", "tier": "Rare", "price": 300000, "desc": "Sharp red combat trail."},
        {"id": "U02", "name": "Void Mist", "emoji": "🟣", "tier": "Epic", "price": 1500000, "desc": "Drifting eclipse haze."},
        {"id": "U03", "name": "Astral Crown", "emoji": "🌌", "tier": "Legendary", "price": 8000000, "desc": "Golden starlight halo."},
    ),
    "passes": (
        {"id": "P01", "name": "Arena Voucher", "emoji": "🎫", "tier": "Utility", "price": 100000, "desc": "Collector pass for arena events."},
        {"id": "P02", "name": "Vault Seal", "emoji": "🛡️", "tier": "Utility", "price": 750000, "desc": "Royal crest for vault patrons."},
    ),
}

SMALL_CAPS_MAP: dict[str, str] = str.maketrans(
    "abcdefghijklmnopqrstuvwxyz",
    "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ",
)


# ============================================================================
# 3. FORMATTING, TIMEZONE & PURE HELPERS
# ============================================================================

def esc(value: Any = "") -> str:
    """Safely escape user-supplied strings for Telegram HTML parse mode."""
    return html.escape(str(value), quote=False)


def fmt(number: int | float | None) -> str:
    """Format a number with comma separators."""
    try:
        return f"{int(number or 0):,}"
    except (TypeError, ValueError):
        return "0"


def sc(text: str = "") -> str:
    """Convert ASCII letters to Unicode small caps."""
    return str(text).lower().translate(SMALL_CAPS_MAP)


def sb(text: str = "") -> str:
    """Convert ASCII letters to Unicode mathematical bold serif."""
    out: list[str] = []
    for ch in str(text):
        code = ord(ch)
        if 65 <= code <= 90:
            out.append(chr(0x1D400 + (code - 65)))
        elif 97 <= code <= 122:
            out.append(chr(0x1D41A + (code - 97)))
        else:
            out.append(ch)
    return "".join(out)


def trim_name(text: str | None = "Player", max_len: int = 16) -> str:
    """Collapse whitespace and truncate long display names cleanly."""
    cleaned = re.sub(r"\s+", " ", str(text or "Player")).strip()
    if len(cleaned) <= max_len:
        return cleaned
    return f"{cleaned[: max_len - 1]}…"


def now_ist() -> datetime:
    """Return current timezone-aware IST datetime."""
    return datetime.now(IST)


def get_today_ist() -> str:
    """Return YYYY-MM-DD date string in Asia/Kolkata timezone."""
    return now_ist().strftime("%Y-%m-%d")


def get_week_key_ist() -> str:
    """Return ISO week key (YYYY-Www) in Asia/Kolkata timezone."""
    iso_year, iso_week, _ = now_ist().isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def get_timestamp_ist() -> str:
    """Return human-readable IST timestamp for receipts and leaderboards."""
    return now_ist().strftime("%d-%m-%Y %H:%M IST")


def get_time_until_midnight_ist() -> str:
    """Return remaining hours and minutes until next 12:00 AM IST reset."""
    current = now_ist()
    next_midnight = (current + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    total_mins = max(1, int((next_midnight - current).total_seconds() // 60))
    hrs, mins = divmod(total_mins, 60)
    return f"{hrs}h {mins}m" if hrs > 0 else f"{mins}m"


def gen_short_id(prefix: str = "", byte_len: int = 4) -> str:
    """Generate a compact URL/callback-safe alphanumeric token."""
    return f"{prefix}{secrets.token_hex(byte_len).upper()}"


def is_valid_int_amount(raw: str) -> int | None:
    """Parse strictly non-negative ASCII digits into a safe integer."""
    if not raw or not re.fullmatch(r"\d+", raw):
        return None
    val = int(raw)
    if val > CONFIG["MAX_SAFE_INT"]:
        return None
    return val


def is_anonymous_group_actor(tg_user: TgUser | None) -> bool:
    """Return True for Telegram's anonymous group admin pseudo-account."""
    if tg_user is None:
        return True
    if str(tg_user.id) == ANON_GROUP_ID:
        return True
    if (tg_user.username or "").lower() == "groupanonymousbot":
        return True
    return False


def find_card(card_id: str) -> dict[str, Any] | None:
    """Look up an anime card from the catalog by case-insensitive ID."""
    target = str(card_id).upper()
    return next((c for c in ANIME_CARDS if c["id"].upper() == target), None)


def find_store_item(cat_key: str, item_id: str) -> dict[str, Any] | None:
    """Look up a title or store item by category key and ID."""
    pool = STORE_TITLES if cat_key == "titles" else STORE_ITEMS.get(cat_key, ())
    return next((it for it in pool if it["id"] == item_id), None)


def get_level_info(total_xp: int | float = 0) -> dict[str, int]:
    """Compute level, current XP inside level, and XP required for next level."""
    level = 1
    needed_xp = 100
    remaining = max(0, int(total_xp or 0))
    while remaining >= needed_xp:
        remaining -= needed_xp
        level += 1
        needed_xp *= 2
    return {"level": level, "currentXp": remaining, "neededXp": needed_xp}


def get_display_title(user_doc: dict[str, Any] | None) -> str:
    """Return the user's equipped store title or 'None'."""
    equipped_id = (user_doc or {}).get("equippedTitle") or ""
    if equipped_id:
        found = next((t for t in STORE_TITLES if t["id"] == equipped_id), None)
        if found:
            return f"{found['emoji']} {found['name']}"
    return "None"


def get_guild_title_obj(guild_doc: dict[str, Any] | None) -> dict[str, Any]:
    """Return the guild's equipped title object, defaulting to Initiate."""
    gid = (guild_doc or {}).get("guildTitleId") or "GT1"
    return next((t for t in GUILD_TITLES if t["id"] == gid), GUILD_TITLES[0])


def get_guild_owned_titles(guild_doc: dict[str, Any] | None) -> set[str]:
    """Return set of owned guild title IDs (always includes GT1)."""
    raw = (guild_doc or {}).get("ownedTitles") or []
    result = {str(x) for x in raw}
    result.add("GT1")
    return result


def get_guild_role_label(guild_doc: dict[str, Any], user_id: str) -> str:
    """Format a member's guild role label."""
    uid = str(user_id)
    if str(guild_doc.get("leaderId")) == uid:
        return "👑 Leader"
    if uid in (guild_doc.get("viceLeaderIds") or []):
        return "⚡ Vice-Leader"
    return "🛡️ Member"


def format_win_rate(wins: int = 0, losses: int = 0) -> str:
    """Format wins/losses with rounded percentage."""
    w, l = int(wins or 0), int(losses or 0)
    total = w + l
    pct = f"{round((w / total) * 100)}%" if total > 0 else "—"
    return f"{w}W / {l}L · {pct}"


def build_progress_bar(current: int, needed: int, size: int = 10) -> str:
    """Render a Unicode progress bar with bold percentage."""
    ratio = min(1.0, max(0.0, current / needed)) if needed > 0 else 0.0
    filled = round(ratio * size)
    pct = round(ratio * 100)
    return f"{'▰' * filled}{'▱' * (size - filled)} <b>{pct}%</b>"


def rank_badge(index: int) -> str:
    """Return medal emoji for top 3 or padded numeric rank badge."""
    if index == 0:
        return "🥇"
    if index == 1:
        return "🥈"
    if index == 2:
        return "🥉"
    return f"<code>#{index + 1:02d}</code>"


def get_transfer_tax_pct_text() -> str:
    """Format the transfer tax percentage string."""
    pct = float(CONFIG["TRANSFER_TAX_PERCENT"]) * 100
    if pct <= 0:
        return "0%"
    return f"{int(pct)}%" if pct.is_integer() else f"{pct:.1f}%"


def get_transfer_fee(amount: int) -> tuple[int, str]:
    """Calculate integer basis-point transfer tax routed to the global vault."""
    pct = float(CONFIG["TRANSFER_TAX_PERCENT"])
    if pct <= 0:
        return 0, "Free (0%)"
    safe_amt = max(0, int(amount))
    bps = round(pct * 10_000)
    tax = min(safe_amt, max(0, (safe_amt * bps) // 10_000))
    pct_text = get_transfer_tax_pct_text()
    label = f"-${fmt(tax)} ({pct_text} → Vault)" if tax > 0 else f"$0 ({pct_text})"
    return tax, label


def calc_bid_multiplier(game: dict[str, Any]) -> float:
    """Return current Mines multiplier rounded to 1 decimal place."""
    return round(len(game["opened"]) * game["step_mult"], 1)


def calc_bid_payout(game: dict[str, Any]) -> int:
    """Return integer cashout amount for the active Mines board."""
    return int(game["bet"] * calc_bid_multiplier(game))


def fresh_daily_doc(today: str) -> dict[str, Any]:
    """Return a clean daily quota subdocument for IST date rollover."""
    return {
        "date": today,
        "checkedIn": False,
        "diceUsed": 0,
        "jackpotUsed": 0,
        "quizUsed": 0,
        "attackUsed": 0,
        "msgs": 0,
    }


# ============================================================================
# 4. ASYNC MONGODB REPOSITORY LAYER
# ============================================================================

class Database:
    """Async MongoDB wrapper managing users, guilds, trades, and global vault."""

    def __init__(self, uri: str, db_name: str) -> None:
        self.client: AsyncIOMotorClient = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=10_000)
        self.db: AsyncIOMotorDatabase = self.client[db_name]
        self.users: AsyncIOMotorCollection = self.db["users"]
        self.guilds: AsyncIOMotorCollection = self.db["guilds"]
        self.global_state: AsyncIOMotorCollection = self.db["globalstates"]
        self.trades: AsyncIOMotorCollection = self.db["trades"]

    async def connect_and_init(self) -> None:
        """Verify connection, create indexes, and purge anonymous group artifacts."""
        await self.client.admin.command("ping")
        await self.users.create_index([("telegramId", ASCENDING)], unique=True)
        await self.users.create_index([("username", ASCENDING)])
        await self.users.create_index([("guildId", ASCENDING)])
        await self.users.create_index([("balance", DESCENDING), ("xp", DESCENDING)])
        await self.users.create_index([("xp", DESCENDING), ("balance", DESCENDING)])
        await self.users.create_index([("daily.date", ASCENDING), ("daily.msgs", DESCENDING)])
        await self.users.create_index([("weekly.weekKey", ASCENDING), ("weekly.msgs", DESCENDING)])
        await self.guilds.create_index([("name", ASCENDING)], unique=True)
        await self.trades.create_index([("listingId", ASCENDING)], unique=True)
        await self.users.delete_many(
            {"$or": [{"telegramId": ANON_GROUP_ID}, {"username": "groupanonymousbot"}]}
        )
        await self.get_global_state()
        logger.info("MongoDB connected and indexes verified (db=%s).", self.db.name)

    def close(self) -> None:
        """Close the Motor client cleanly."""
        self.client.close()

    async def get_global_state(self) -> dict[str, Any]:
        """Fetch or lazily initialize the singleton global vault document."""
        state = await self.global_state.find_one_and_update(
            {"_id": "main"},
            {"$setOnInsert": {"vault": 0, "auctionIndex": 0}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return state or {"_id": "main", "vault": 0, "auctionIndex": 0}

    async def add_to_vault(self, amount: int) -> None:
        """Atomically credit taxes, penalties, or store revenue to the global vault."""
        if amount > 0:
            await self.global_state.update_one(
                {"_id": "main"},
                {"$inc": {"vault": int(amount)}},
                upsert=True,
            )

    async def get_user(self, tg_user: TgUser) -> dict[str, Any]:
        """Fetch or create a player profile and roll over daily/weekly IST counters."""
        tid = str(tg_user.id)
        today = get_today_ist()
        this_week = get_week_key_ist()
        clean_name = tg_user.first_name or "Player"
        clean_uname = (tg_user.username or "").lower()

        doc = await self.users.find_one({"telegramId": tid})
        if doc is None:
            new_doc: dict[str, Any] = {
                "telegramId": tid,
                "name": clean_name,
                "username": clean_uname,
                "balance": CONFIG["START_BALANCE"],
                "xp": 0,
                "wins": 0,
                "losses": 0,
                "bidWins": 0,
                "bidLosses": 0,
                "attackWins": 0,
                "attackLosses": 0,
                "cards": [],
                "ownedTitles": [],
                "equippedTitle": "",
                "inventory": [],
                "guildId": None,
                "daily": fresh_daily_doc(today),
                "weekly": {"weekKey": this_week, "msgs": 0},
                "createdAt": datetime.utcnow(),
                "updatedAt": datetime.utcnow(),
            }
            await self.users.insert_one(new_doc)
            return new_doc

        updates: dict[str, Any] = {}
        if doc.get("name") != clean_name:
            updates["name"] = clean_name
        if clean_uname and doc.get("username") != clean_uname:
            updates["username"] = clean_uname

        for field_name in ("xp", "wins", "losses", "bidWins", "bidLosses", "attackWins", "attackLosses"):
            if not isinstance(doc.get(field_name), (int, float)):
                updates[field_name] = 0
        for list_field in ("cards", "ownedTitles", "inventory"):
            if not isinstance(doc.get(list_field), list):
                updates[list_field] = []
        if not isinstance(doc.get("equippedTitle"), str):
            updates["equippedTitle"] = ""

        daily = doc.get("daily")
        if not isinstance(daily, dict) or daily.get("date") != today:
            updates["daily"] = fresh_daily_doc(today)
        else:
            for d_key in ("diceUsed", "jackpotUsed", "quizUsed", "attackUsed", "msgs"):
                if not isinstance(daily.get(d_key), (int, float)):
                    updates[f"daily.{d_key}"] = 0

        weekly = doc.get("weekly")
        if not isinstance(weekly, dict) or weekly.get("weekKey") != this_week:
            updates["weekly"] = {"weekKey": this_week, "msgs": 0}
        elif not isinstance(weekly.get("msgs"), (int, float)):
            updates["weekly.msgs"] = 0

        if updates:
            updates["updatedAt"] = datetime.utcnow()
            refreshed = await self.users.find_one_and_update(
                {"telegramId": tid},
                {"$set": updates},
                return_document=ReturnDocument.AFTER,
            )
            return refreshed or doc
        return doc

    async def find_user_by_id(self, telegram_id: str) -> dict[str, Any] | None:
        """Fetch an existing non-anonymous player by Telegram ID."""
        return await self.users.find_one({"telegramId": str(telegram_id), **EXCLUDED_USER_FILTER})

    async def find_user_by_username(self, username: str) -> dict[str, Any] | None:
        """Fetch an existing non-anonymous player by lowercase username."""
        uname = username.lstrip("@").lower()
        return await self.users.find_one({"username": uname, **EXCLUDED_USER_FILTER})

    async def get_global_rank(self, user_doc: dict[str, Any]) -> int:
        """Compute 1-indexed wealth rank across all players."""
        bal = int(user_doc.get("balance") or 0)
        xp = int(user_doc.get("xp") or 0)
        ahead = await self.users.count_documents(
            {
                **EXCLUDED_USER_FILTER,
                "$or": [{"balance": {"$gt": bal}}, {"balance": bal, "xp": {"$gt": xp}}],
            }
        )
        return ahead + 1

    async def get_level_rank(self, user_doc: dict[str, Any]) -> int:
        """Compute 1-indexed XP/level rank across all players."""
        xp = int(user_doc.get("xp") or 0)
        bal = int(user_doc.get("balance") or 0)
        ahead = await self.users.count_documents(
            {
                **EXCLUDED_USER_FILTER,
                "$or": [{"xp": {"$gt": xp}}, {"xp": xp, "balance": {"$gt": bal}}],
            }
        )
        return ahead + 1

    async def get_guild_leaderboard(self) -> list[dict[str, Any]]:
        """Aggregate all guilds ranked by combined member balance."""
        pipeline: list[dict[str, Any]] = [
            {
                "$lookup": {
                    "from": "users",
                    "let": {"gid": "$_id"},
                    "pipeline": [
                        {
                            "$match": {
                                "$expr": {"$eq": ["$guildId", "$$gid"]},
                                "telegramId": {"$ne": ANON_GROUP_ID},
                                "username": {"$ne": "groupanonymousbot"},
                            }
                        }
                    ],
                    "as": "members",
                }
            },
            {
                "$addFields": {
                    "memberCount": {"$size": "$members"},
                    "combinedBalance": {"$sum": "$members.balance"},
                }
            },
            {"$sort": {"combinedBalance": -1, "memberCount": -1}},
            {"$project": {"members": 0}},
        ]
        return await self.guilds.aggregate(pipeline).to_list(length=500)

    async def find_guild(self, guild_id: str | ObjectId | None) -> dict[str, Any] | None:
        """Safely fetch a guild document by ObjectId or hex string."""
        if not guild_id:
            return None
        try:
            oid = guild_id if isinstance(guild_id, ObjectId) else ObjectId(str(guild_id))
        except Exception:
            return None
        return await self.guilds.find_one({"_id": oid})

    async def get_guild_members(self, guild_oid: ObjectId) -> list[dict[str, Any]]:
        """Return sorted guild member roster (richest first)."""
        return (
            await self.users.find({"guildId": guild_oid, **EXCLUDED_USER_FILTER})
            .sort("balance", DESCENDING)
            .to_list(length=CONFIG["GUILD_MAX_MEMBERS"] + 5)
        )


# ============================================================================
# 5. RATE LIMITING, CONCURRENCY LOCKS, AUTO-DELETE & SESSION STORE
# ============================================================================

class RateLimiter:
    """Simple per-user monotonic cooldown guard against command/spam floods."""

    def __init__(self, cooldown_sec: float) -> None:
        self._cooldown = cooldown_sec
        self._last_hit: dict[str, float] = {}

    def allow(self, key: str, custom_cooldown: float | None = None) -> bool:
        """Return True and record hit if cooldown has elapsed."""
        cd = self._cooldown if custom_cooldown is None else custom_cooldown
        if cd <= 0:
            return True
        now = time.monotonic()
        prev = self._last_hit.get(key, 0.0)
        if now - prev < cd:
            return False
        self._last_hit[key] = now
        if len(self._last_hit) > 50_000:
            cutoff = now - 300.0
            self._last_hit = {k: v for k, v in self._last_hit.items() if v >= cutoff}
        return True


class AutoDeleteManager:
    """Track non-game message auto-delete tasks and cancel cleanly on shutdown."""

    def __init__(self) -> None:
        self._tasks: dict[tuple[int, int], asyncio.Task[None]] = {}

    def clear(self, chat_id: int | None, message_id: int | None) -> None:
        """Cancel a scheduled deletion for a specific message if present."""
        if not chat_id or not message_id:
            return
        task = self._tasks.pop((chat_id, message_id), None)
        if task and not task.done():
            task.cancel()

    def schedule(self, app: Application, chat_id: int, message_id: int, delay_sec: float | None = None) -> None:
        """Schedule (or reset) message auto-deletion after inactivity."""
        delay = float(CONFIG["AUTO_DELETE_SEC"] if delay_sec is None else delay_sec)
        self.clear(chat_id, message_id)

        async def _worker() -> None:
            try:
                await asyncio.sleep(delay)
                await app.bot.delete_message(chat_id=chat_id, message_id=message_id)
            except asyncio.CancelledError:
                return
            except (BadRequest, Forbidden, NetworkError, TimedOut):
                return
            finally:
                self._tasks.pop((chat_id, message_id), None)

        self._tasks[(chat_id, message_id)] = asyncio.create_task(_worker())

    def track(self, app: Application, msg: Message | None, delay_sec: float | None = None) -> Message | None:
        """Convenience wrapper accepting a Telegram Message object."""
        if msg is not None:
            self.schedule(app, msg.chat_id, msg.message_id, delay_sec)
        return msg

    def touch_query(self, app: Application, update: Update, delay_sec: float | None = None) -> None:
        """Reset auto-delete countdown when a user interacts with an inline card."""
        msg = update.callback_query.message if update.callback_query else None
        if isinstance(msg, Message):
            self.schedule(app, msg.chat_id, msg.message_id, delay_sec)

    async def shutdown(self) -> None:
        """Cancel all pending auto-delete tasks cleanly."""
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


@dataclass
class SessionStore:
    """In-memory active game sessions, pending transfers, invites, and locks."""

    active_mines: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_attacks: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_quizzes: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_transfers: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_guild_invites: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_locks: set[str] = field(default_factory=set)
    command_limiter: RateLimiter = field(default_factory=lambda: RateLimiter(SETTINGS.command_cooldown_sec))
    xp_limiter: RateLimiter = field(default_factory=lambda: RateLimiter(CONFIG["MSG_COOLDOWN_SEC"]))
    auto_delete: AutoDeleteManager = field(default_factory=AutoDeleteManager)

    def find_user_active_duel(self, telegram_id: str) -> dict[str, Any] | None:
        """Return any pending or in-progress duel involving telegram_id."""
        for duel in self.active_attacks.values():
            if telegram_id in (duel["p1Id"], duel["p2Id"]) and duel["status"] in ("pending", "locking", "playing"):
                return duel
        return None

    def find_user_pending_transfer(self, telegram_id: str) -> dict[str, Any] | None:
        """Return any unconfirmed transfer initiated by telegram_id."""
        for txn in self.active_transfers.values():
            if txn["senderId"] == telegram_id and txn["status"] == "pending":
                return txn
        return None

    def cleanup_guild_invites(self) -> None:
        """Prune expired guild invitations."""
        now = time.monotonic()
        expired = [k for k, v in self.active_guild_invites.items() if now - v["created_at"] >= CONFIG["GUILD_INVITE_EXPIRE_SEC"]]
        for key in expired:
            self.active_guild_invites.pop(key, None)


# ============================================================================
# 6. TELEGRAM RESILIENCE HELPERS
# ============================================================================

async def with_retry(coro_factory: Callable[[], Awaitable[Any]], retries: int = 2) -> Any:
    """Retry transient Telegram RetryAfter / TimedOut errors gracefully."""
    for attempt in range(retries + 1):
        try:
            return await coro_factory()
        except RetryAfter as exc:
            if attempt >= retries:
                raise
            wait_sec = min(float(exc.retry_after) + 0.3, 10.0)
            logger.warning("Telegram RetryAfter %.1fs (attempt %d).", wait_sec, attempt + 1)
            await asyncio.sleep(wait_sec)
        except (TimedOut, NetworkError):
            if attempt >= retries:
                raise
            await asyncio.sleep(0.5 * (attempt + 1))


async def safe_reply(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    *,
    auto_delete: bool = False,
    reply_to_msg: bool = True,
) -> Message | None:
    """Send an HTML reply resiliently, optionally tracking it for auto-deletion."""
    msg = update.effective_message
    if msg is None:
        return None
    reply_to_id = msg.message_id if (reply_to_msg and update.callback_query is None) else None
    try:
        sent = await with_retry(
            lambda: context.bot.send_message(
                chat_id=msg.chat_id,
                text=text,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
                reply_to_message_id=reply_to_id,
            )
        )
        if auto_delete:
            SESSIONS.auto_delete.track(context.application, sent)
        return sent
    except (BadRequest, Forbidden) as exc:
        logger.debug("safe_reply fallback/skip: %s", exc)
        return None


async def safe_answer(query: Any, text: str | None = None, show_alert: bool = False) -> None:
    """Answer a callback query while ignoring already-expired query errors."""
    try:
        await query.answer(text=text, show_alert=show_alert)
    except (BadRequest, TimedOut, NetworkError):
        return


async def safe_edit(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    toast: str = "↻ Live data updated!",
    *,
    touch_auto_delete: bool = True,
) -> None:
    """Edit callback message text (or caption for photos) with clean fallback."""
    query = update.callback_query
    if query is None:
        return
    try:
        msg = query.message
        if isinstance(msg, Message) and msg.photo:
            await with_retry(
                lambda: query.edit_message_caption(
                    caption=text, parse_mode=ParseMode.HTML, reply_markup=reply_markup
                )
            )
        else:
            await with_retry(
                lambda: query.edit_message_text(
                    text=text, parse_mode=ParseMode.HTML, reply_markup=reply_markup
                )
            )
        if touch_auto_delete:
            SESSIONS.auto_delete.touch_query(context.application, update)
        await safe_answer(query, toast)
    except BadRequest as exc:
        if "message is not modified" in str(exc).lower():
            if touch_auto_delete:
                SESSIONS.auto_delete.touch_query(context.application, update)
            await safe_answer(query, "✅ Already isi page par hain!")
        else:
            logger.debug("safe_edit BadRequest: %s", exc)
            await safe_answer(query)


async def cleanup_expired_duels(app: Application) -> None:
    """Expire stale pending duels and refund both players on play timeout."""
    now = time.monotonic()
    expired_pending: list[dict[str, Any]] = []
    expired_playing: list[dict[str, Any]] = []

    for duel_id, duel in list(SESSIONS.active_attacks.items()):
        if duel["status"] == "pending" and now - duel["created_at"] >= CONFIG["ATTACK_PENDING_EXPIRE_SEC"]:
            duel["status"] = "expired"
            SESSIONS.active_attacks.pop(duel_id, None)
            expired_pending.append(duel)
        elif (
            duel["status"] == "playing"
            and not duel.get("rolling")
            and now - duel.get("last_action_at", duel["created_at"]) >= CONFIG["ATTACK_PLAY_TIMEOUT_SEC"]
        ):
            duel["status"] = "expired"
            SESSIONS.active_attacks.pop(duel_id, None)
            expired_playing.append(duel)

    for duel in expired_pending:
        if duel.get("chatId") and duel.get("msgId"):
            try:
                await app.bot.edit_message_text(
                    chat_id=duel["chatId"],
                    message_id=duel["msgId"],
                    text=(
                        f"『 ⌛ <b>{sb('DUEL EXPIRED')}</b> 』\n{MID_DIV}\n"
                        f"<i>{esc(trim_name(duel['p2Name'], 16))} ne time par respond nahi kiya — limit &amp; balance safe.</i>"
                    ),
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

    for duel in expired_playing:
        await asyncio.gather(
            DB.users.update_one({"telegramId": duel["p1Id"]}, {"$inc": {"balance": duel.get("p1Stake", 0)}}),
            DB.users.update_one({"telegramId": duel["p2Id"]}, {"$inc": {"balance": duel.get("p2Stake", 0)}}),
            return_exceptions=True,
        )
        if duel.get("chatId") and duel.get("msgId"):
            try:
                await app.bot.edit_message_text(
                    chat_id=duel["chatId"],
                    message_id=duel["msgId"],
                    text=(
                        f"『 ⌛ <b>{sb('DUEL TIMEOUT')}</b> 』\n{MID_DIV}\n"
                        "<i>Inactivity ki wajah se duel band ho gaya — dono ke 25% stakes refund ho gaye.</i>"
                    ),
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass


async def cleanup_expired_transfers(app: Application) -> None:
    """Expire unconfirmed transfer tickets older than 2 minutes."""
    now = time.monotonic()
    for txn_id, txn in list(SESSIONS.active_transfers.items()):
        if txn["status"] == "pending" and now - txn["created_at"] >= CONFIG["TRANSFER_CONFIRM_EXPIRE_SEC"]:
            txn["status"] = "expired"
            SESSIONS.active_transfers.pop(txn_id, None)
            if txn.get("chatId") and txn.get("msgId"):
                SESSIONS.auto_delete.clear(txn["chatId"], txn["msgId"])
                try:
                    await app.bot.edit_message_text(
                        chat_id=txn["chatId"],
                        message_id=txn["msgId"],
                        text=(
                            f"『 ⌛ <b>{sb('TRANSFER EXPIRED')}</b> 』\n{MID_DIV}\n"
                            f"<i><code>#{txn['id']}</code> · 2 min me confirm nahi hua — koi $ nahi kata.</i>"
                        ),
                        parse_mode=ParseMode.HTML,
                    )
                    SESSIONS.auto_delete.schedule(app, txn["chatId"], txn["msgId"])
                except Exception:
                    pass


# Module-level singletons (initialized in main / post_init)
DB = Database(SETTINGS.mongo_uri, SETTINGS.mongo_db_name)
SESSIONS = SessionStore()


def allow_command(update: Update) -> bool:
    """Reject anonymous group admins and enforce per-user command rate limiting."""
    user = update.effective_user
    if is_anonymous_group_actor(user):
        return False
    return SESSIONS.command_limiter.allow(str(user.id))


def kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    """Shorthand builder for InlineKeyboardMarkup."""
    return InlineKeyboardMarkup(rows)


def btn(label: str, callback_data: str) -> InlineKeyboardButton:
    """Shorthand builder for a callback button."""
    return InlineKeyboardButton(label, callback_data=callback_data)


# ============================================================================
# 7. UI VIEW BUILDERS
# ============================================================================

async def build_start_view(user: dict[str, Any], bot_username: str | None) -> tuple[str, InlineKeyboardMarkup]:
    """Render the main /start dashboard with live MongoDB stats."""
    this_week = get_week_key_ist()
    weekly = user.get("weekly") or {}
    weekly_msgs = int(weekly.get("msgs") or 0) if weekly.get("weekKey") == this_week else 0
    pos, total_users = await asyncio.gather(
        DB.get_global_rank(user),
        DB.users.count_documents(EXCLUDED_USER_FILTER),
    )
    lv = get_level_info(user.get("xp", 0))

    text = (
        f"● <b>{sb('ANIVERSE ARENA')}</b>\n"
        f"{TOP_DIV}\n"
        f"<i>Welcome {esc(user['name'])} — the multiverse arena starts right here.</i>\n"
        f"➤ <b>{sc('level')}</b> › Lv. {lv['level']} <i>({fmt(lv['currentXp'])}/{fmt(lv['neededXp'])} XP)</i>\n"
        f"➤ <b>{sc('balance')}</b> › <code>${fmt(user['balance'])}</code>\n"
        f"➤ <b>{sc('global')}</b> › #{pos} / {total_users}\n"
        f"➤ <b>{sc('cards')}</b> › {len(user.get('cards', []))} owned\n"
        f"➤ <b>{sc('record')}</b> › {user['wins']}W / {user['losses']}L <i>({weekly_msgs} wk msgs)</i>\n"
        f"{MID_DIV}\n"
        f"💬 <b>{sc('how to play')}</b>\n"
        "<blockquote>• Claim daily <b>$1,000</b> free with /checkin\n"
        "• Play /dice, /jackpot, /bid &amp; /quiz to grow your <b>$</b> &amp; <b>Level</b>\n"
        "• Shop anime titles in /store &amp; manage /guild in DM\n"
        "• /auction &amp; /trade — <i>coming soon!</i></blockquote>\n"
        f"{MID_DIV}\n"
        f"⚔️ <b>{sc('explore')}</b>\n"
        "🎁 /checkin · 🎲 /dice · 🎰 /jackpot\n"
        "💣 /bid · ⚔️ /attack · 🧠 /quiz\n"
        "🛡️ /guild · 🛍️ /store · 💸 /transfer\n"
        "🏛️ /auction <i>(soon)</i> · 🛒 /trade <i>(soon)</i>\n"
        "👤 /rank · 🏆 /leaderboard · 📖 /guide"
    )

    rows = [
        [btn(f"✦ {sc('guide')} ✦", "act_guide"), btn(f"✦ 👤 {sc('profile')} ✦", "act_rank")],
        [btn(f"✦ 🎁 {sc('check-in')} ✦", "act_checkin"), btn(f"✦ 🛍️ {sc('store')} ✦", "act_store")],
        [btn(f"✦ 🏛️ {sc('auction')} · {sc('soon')} ✦", "act_auction"), btn(f"✦ 🛒 {sc('trade')} · {sc('soon')} ✦", "act_trade")],
        [btn(f"✦ 💣 {sc('play bid')} ✦", "act_open_bid"), btn(f"✦ 🧠 {sc('play quiz')} ✦", "act_open_quiz")],
        [btn(f"✦ 🏆 {sc('leaderboard')} ✦", "act_lb"), btn(f"↻ {sc('refresh')}", f"ref_start_{user['telegramId']}")],
    ]
    if bot_username:
        rows.append([
            InlineKeyboardButton(f"✦ 🛡️ {sc('go to anime chat bot')} ✦", url=f"https://t.me/{bot_username}?start=guild"),
            InlineKeyboardButton(f"✦ + {sc('add to group')} ✦", url=f"https://t.me/{bot_username}?startgroup=true"),
        ])
    return text, kb(rows)


async def build_rank_view(user: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    """Render live DP /rank profile card."""
    today = get_today_ist()
    this_week = get_week_key_ist()
    daily = user.get("daily") or {}
    weekly = user.get("weekly") or {}
    today_msgs = int(daily.get("msgs") or 0) if daily.get("date") == today else 0
    weekly_msgs = int(weekly.get("msgs") or 0) if weekly.get("weekKey") == this_week else 0

    pos, total_users = await asyncio.gather(
        DB.get_global_rank(user),
        DB.users.count_documents(EXCLUDED_USER_FILTER),
    )
    today_higher = (
        await DB.users.count_documents({**EXCLUDED_USER_FILTER, "daily.date": today, "daily.msgs": {"$gt": today_msgs}})
        if today_msgs > 0 else None
    )
    weekly_higher = (
        await DB.users.count_documents({**EXCLUDED_USER_FILTER, "weekly.weekKey": this_week, "weekly.msgs": {"$gt": weekly_msgs}})
        if weekly_msgs > 0 else None
    )

    lv = get_level_info(user.get("xp", 0))
    title = get_display_title(user)
    bar = build_progress_bar(lv["currentXp"], lv["neededXp"])
    username_text = f"@{esc(user['username'])}" if user.get("username") else "None"
    today_rank = f"Rank #{today_higher + 1}" if today_higher is not None else "Unranked"
    weekly_rank = f"Rank #{weekly_higher + 1}" if weekly_higher is not None else "Unranked"
    display_name = esc(sb((user.get("name") or "PLAYER").upper()))
    cards_count = len(user.get("cards") or [])

    text = (
        f"《 ⚡ <b>{display_name}</b> 》\n"
        f"{TOP_DIV}\n"
        f"<b>{sc('id')}</b> <code>{user['telegramId']}</code>\n"
        f"➤ <b>{sc('user')}</b> › {username_text}\n"
        f"➤ <b>{sc('title')}</b> › {esc(title)}\n"
        f"➤ <b>{sc('global')}</b> › #{pos} / {total_users}\n"
        f"{MID_DIV}\n"
        f"➤ <b>{sc('balance')}</b> › <code>${fmt(user['balance'])}</code>\n"
        f"➤ <b>{sc('cards')}</b> › {cards_count} owned\n"
        f"➤ <b>{sc('bid winning')}</b> › {format_win_rate(user.get('bidWins', 0), user.get('bidLosses', 0))}\n"
        f"➤ <b>{sc('attack winning')}</b> › {format_win_rate(user.get('attackWins', 0), user.get('attackLosses', 0))}\n"
        f"{MID_DIV}\n"
        f"➤ <b>{sc('level')}</b> › Lv. {lv['level']} <i>({fmt(lv['currentXp'])}/{fmt(lv['neededXp'])} XP)</i>\n"
        f"{bar}\n"
        f"{MID_DIV}\n"
        f"➤ <b>{sc('today')}</b> › <code>{today_msgs}</code> msgs · <i>{today_rank}</i>\n"
        f"➤ <b>{sc('weekly')}</b> › <code>{weekly_msgs}</code> msgs · <i>{weekly_rank}</i>\n"
        f"{MID_DIV}\n"
        f"<i>{sc('aniverse arena · live profile')}</i>"
    )
    markup = kb([
        [btn(f"✦ 🃏 {sc('cards')} ({cards_count}) ✦", f"rank_cards_{user['telegramId']}"), btn(f"✦ 🛍️ {sc('store')} ✦", "act_store")],
        [btn(f"✦ 🏆 {sc('top')} ✦", "act_lb"), btn(f"↻ {sc('refresh')}", f"ref_rank_{user['telegramId']}")],
    ])
    return text, markup


def build_lb_keyboard(page: int) -> InlineKeyboardMarkup:
    """Build navigation keyboard for the 3-page leaderboard."""
    prev_p = 3 if page == 1 else page - 1
    next_p = 1 if page == 3 else page + 1
    return kb([
        [
            btn(f"✦ ‹ {sc('prev')} ✦", f"lb_p_{prev_p}"),
            btn(f"↻ {sc('page')} {page}/3", f"lb_p_{page}"),
            btn(f"✦ {sc('next')} › ✦", f"lb_p_{next_p}"),
        ],
        [
            btn(f"• 💰 {sc('rich')}" if page == 1 else f"💰 {sc('rich')}", "lb_p_1"),
            btn(f"• 🛡️ {sc('guild')}" if page == 2 else f"🛡️ {sc('guild')}", "lb_p_2"),
            btn(f"• ⚡ {sc('level')}" if page == 3 else f"⚡ {sc('level')}", "lb_p_3"),
        ],
    ])


async def build_leaderboard_view(page_num: int = 1, caller_id: int | str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    """Render page 1 (Richest), page 2 (Guilds), or page 3 (Level & XP)."""
    page = page_num if page_num in (1, 2, 3) else 1
    ts = get_timestamp_ist()
    markup = build_lb_keyboard(page)
    valid_caller = caller_id is not None and str(caller_id) != ANON_GROUP_ID
    caller = await DB.find_user_by_id(str(caller_id)) if valid_caller else None

    if page == 1:
        top10 = await DB.users.find(EXCLUDED_USER_FILTER).sort([("balance", DESCENDING), ("xp", DESCENDING)]).limit(10).to_list(10)
        total_users, state = await asyncio.gather(
            DB.users.count_documents(EXCLUDED_USER_FILTER),
            DB.get_global_state(),
        )
        lines = [
            f"{rank_badge(i)} <b>{esc(trim_name(u.get('name'), 16))}</b> › <code>${fmt(u.get('balance', 0))}</code>"
            for i, u in enumerate(top10)
        ] or ["<i>Abhi koi player registered nahi hai.</i>"]
        my_pos = await DB.get_global_rank(caller) if caller else "—"
        my_bal = caller.get("balance", 0) if caller else 0
        text = (
            f"● 💰 <b>{sb('RICHEST LEADERBOARD')}</b>\n{TOP_DIV}\n"
            f"<i>top 10 richest players globally</i>\n" + "\n".join(lines) + f"\n{MID_DIV}\n"
            f"📍 <b>{sc('your rank')}</b> › #{my_pos} / {total_users} · <code>${fmt(my_bal)}</code>\n"
            f"🏦 <b>{sc('global vault')}</b> › <code>${fmt(state.get('vault', 0))}</code>\n"
            f"<i>{sc('aniverse arena')} · {ts}</i>"
        )
        return text, markup

    if page == 2:
        stats = await DB.get_guild_leaderboard()
        top10 = stats[:10]
        lines = []
        for i, g in enumerate(top10):
            gt = get_guild_title_obj(g)
            lines.append(
                f"{rank_badge(i)} {g.get('emoji') or '🛡️'} <b>{esc(trim_name(g.get('name'), 14))}</b> "
                f"<i>({gt['emoji']} {gt['name']})</i>\n"
                f"     👥 {g['memberCount']}/{CONFIG['GUILD_MAX_MEMBERS']} · <code>${fmt(g['combinedBalance'])}</code>"
            )
        if not lines:
            lines = ["<i>Abhi koi guild create nahi hui hai.</i>", "<i>DM me /guild create &lt;name&gt; se guild banayein!</i>"]

        my_guild_line = f"📍 <b>{sc('your guild')}</b> › None"
        if caller and caller.get("guildId"):
            idx = next((i for i, g in enumerate(stats) if str(g["_id"]) == str(caller["guildId"])), -1)
            if idx != -1:
                my_guild_line = (
                    f"📍 <b>{sc('your guild')}</b> › #{idx + 1} / {len(stats)} · "
                    f"<code>${fmt(stats[idx]['combinedBalance'])}</code>"
                )
        text = (
            f"● 🛡️ <b>{sb('GUILD LEADERBOARD')}</b>\n{TOP_DIV}\n"
            f"<i>ranked by combined members balance</i>\n" + "\n".join(lines) + f"\n{MID_DIV}\n"
            f"{my_guild_line}\n🛡️ <b>{sc('total guilds')}</b> › {len(stats)}\n"
            f"<i>{sc('aniverse arena')} · {ts}</i>"
        )
        return text, markup

    top10 = await DB.users.find(EXCLUDED_USER_FILTER).sort([("xp", DESCENDING), ("balance", DESCENDING)]).limit(10).to_list(10)
    total_users = await DB.users.count_documents(EXCLUDED_USER_FILTER)
    lines = []
    for i, u in enumerate(top10):
        lv = get_level_info(u.get("xp", 0))
        lines.append(
            f"{rank_badge(i)} <b>{esc(trim_name(u.get('name'), 14))}</b> › "
            f"<b>Lv.{lv['level']}</b> <i>({fmt(u.get('xp', 0))} XP)</i>"
        )
    if not lines:
        lines = ["<i>Abhi koi player registered nahi hai.</i>"]
    my_lv_pos = await DB.get_level_rank(caller) if caller else "—"
    my_lv = get_level_info(caller.get("xp", 0) if caller else 0)
    text = (
        f"● ⚡ <b>{sb('LEVEL LEADERBOARD')}</b>\n{TOP_DIV}\n"
        f"<i>top 10 players by level &amp; xp</i>\n" + "\n".join(lines) + f"\n{MID_DIV}\n"
        f"📍 <b>{sc('your rank')}</b> › #{my_lv_pos} / {total_users} · Lv.{my_lv['level']} <i>({fmt(caller.get('xp', 0) if caller else 0)} XP)</i>\n"
        f"👥 <b>{sc('players')}</b> › {total_users}\n"
        f"<i>{sc('aniverse arena')} · {ts}</i>"
    )
    return text, markup


def build_guide_view(page_num: int = 1) -> tuple[str, InlineKeyboardMarkup]:
    """Render the 4-page interactive command guide."""
    page = page_num if page_num in (1, 2, 3, 4) else 1
    prev_p = 4 if page == 1 else page - 1
    next_p = 1 if page == 4 else page + 1
    markup = kb([
        [btn(f"✦ ‹ {sc('prev')} ✦", f"gd_p_{prev_p}"), btn(f"{sc('page')} {page}/4", f"gd_p_{page}"), btn(f"✦ {sc('next')} › ✦", f"gd_p_{next_p}")],
        [
            btn(f"• 🏠 {sc('start')}" if page == 1 else f"🏠 {sc('start')}", "gd_p_1"),
            btn(f"• 🎲 {sc('games')}" if page == 2 else f"🎲 {sc('games')}", "gd_p_2"),
        ],
        [
            btn(f"• 🃏 {sc('pvp & cards')}" if page == 3 else f"🃏 {sc('pvp & cards')}", "gd_p_3"),
            btn(f"• ⚡ {sc('level & rules')}" if page == 4 else f"⚡ {sc('level & rules')}", "gd_p_4"),
        ],
    ])
    tax_pct = get_transfer_tax_pct_text()
    if page == 1:
        text = (
            f"● 📖 <b>{sb('GUIDE — QUICK START')}</b>\n{TOP_DIV}\n<i>naye players ke liye easy start guide</i>\n\n"
            f"🚀 <b>{sc('shuru kaise karein')}</b>\n"
            "<blockquote>1. <b>/checkin</b> se apna pehla <b>$1,000</b> &amp; 50 XP lein\n"
            "2. <b>/jackpot</b> aur <b>/quiz</b> khelkar balance badhayein\n"
            "3. <b>/dice</b>, <b>/bid</b> &amp; <b>/attack</b> se dollar multiply karein\n"
            "4. <b>/store</b> se titles lein &amp; <b>/guild</b> DM me manage karein</blockquote>\n"
            f"{MID_DIV}\n📌 <b>{sc('core commands')}</b>\n"
            "➤ <b>/start</b> › <i>main dashboard aur quick buttons</i>\n"
            "➤ <b>/checkin</b> › <i>roz free</i> <code>$1,000</code> <i>+ 50 XP (1/day)</i>\n"
            "➤ <b>/rank</b> › <i>DP profile, title, level &amp; msg rank</i>\n"
            "➤ <b>/store</b> › <i>10 anime titles, artifacts, auras &amp; passes</i>\n"
            f"➤ <b>/transfer</b> › <i>unlimited $ bhejein ({tax_pct} tax · min ${fmt(CONFIG['TRANSFER_MIN_AMOUNT'])})</i>\n"
            "➤ <b>/leaderboard</b> › <i>Top 10 (Richest · Guild · Level)</i>\n"
            f"{MID_DIV}\n<i>{sc('aniverse arena · page 1/4')}</i>"
        )
    elif page == 2:
        qm, bm = CONFIG["QUIZ_MULTIPLIERS"], CONFIG["BID_MODES"]
        text = (
            f"● 🎲 <b>{sb('GUIDE — BETTING GAMES')}</b>\n{TOP_DIV}\n<i>dollar ($) earn aur multiply karne ke games</i>\n\n"
            f"🎲 <b>/dice 1000</b> · <i>{CONFIG['DICE_DAILY_LIMIT']}/day · Min: ${fmt(CONFIG['DICE_MIN_BET'])}</i>\n"
            "<blockquote>Jo dice number aayega, bet utna multiply hoga\n(1 = 1x same return · 2 = 2x ... 6 = 6x win!)</blockquote>\n\n"
            f"🎰 <b>/jackpot</b> · <i>{CONFIG['JACKPOT_DAILY_LIMIT']}/day · Free spin</i>\n"
            "<blockquote>3 anime icons roll honge:\n3/3 match = <b>$50,000</b> · 2/3 match = <b>$20,000</b></blockquote>\n\n"
            f"🧠 <b>/quiz easy 1000</b> · <i>{CONFIG['QUIZ_DAILY_LIMIT']}/day · Min: ${fmt(CONFIG['QUIZ_MIN_BET'])}</i>\n"
            f"<blockquote>🟢 Easy: <b>{qm['easy']}x</b> · 🟡 Med: <b>{qm['medium']}x</b> · 🔴 Hard: <b>{qm['hard']}x</b>\n"
            "<i>Syntax:</i> <code>/quiz [easy|medium|hard] [amount]</code></blockquote>\n\n"
            f"💣 <b>/bid 1000 hard</b> · <i>Min: ${fmt(CONFIG['BID_MIN_BET'])} · Max: ${fmt(CONFIG['BID_MAX_BET'])}</i>\n"
            f"<blockquote>🟢 Easy (1 Bomb): <b>+{bm['easy']['step_mult']:.1f}×/gem</b>\n"
            f"🟡 Med (2 Bombs): <b>+{bm['medium']['step_mult']:.1f}×/gem</b>\n"
            f"🔴 Hard (3 Bombs): <b>+{bm['hard']['step_mult']:.1f}×/gem</b>\n"
            "<i>Syntax:</i> <code>/bid [amount] [easy|medium|hard]</code></blockquote>\n"
            f"{MID_DIV}\n<i>{sc('aniverse arena · page 2/4')}</i>"
        )
    elif page == 3:
        ex_tax, _ = get_transfer_fee(10000)
        text = (
            f"● ⚔️ <b>{sb('GUIDE — PVP & GUILDS')}</b>\n{TOP_DIV}\n<i>doston se duel, transfer aur guilds</i>\n\n"
            f"⚔️ <b>/attack @user</b> · <i>{CONFIG['ATTACK_DAILY_LIMIT']}/day · Min: ${fmt(CONFIG['ATTACK_MIN_BAL'])}</i>\n"
            "<blockquote>Reply ya <code>/attack @user</code> (accept hone par hi limit count).\n"
            "Reject = <b>-5%</b> balance (Vault). 5 rounds dice (tie → Overtime);\n"
            "winner steals <b>25%</b> of loser's total balance!</blockquote>\n\n"
            f"🛡️ <b>/guild</b> · <i>DM Management · Max {CONFIG['GUILD_MAX_MEMBERS']} Members</i>\n"
            f"<blockquote><code>/guild create Name</code> (<code>${fmt(CONFIG['GUILD_CREATE_COST'])}</code>) · <code>/guild invite @user</code>\n"
            "Leaderboard ranking = sab members ka combined $!</blockquote>\n\n"
            f"💸 <b>/transfer @user 10000</b> · <i>Unlimited · Min: ${fmt(CONFIG['TRANSFER_MIN_AMOUNT'])}</i>\n"
            f"<blockquote>Reply karke <code>/transfer 10000</code> bhi bhej sakte hain (<b>{tax_pct} tax</b> → Vault).\n"
            f"Example: <code>$10,000</code> → Tax <code>${fmt(ex_tax)}</code> · Receiver <code>${fmt(10000 - ex_tax)}</code>!</blockquote>\n\n"
            "🏛️ <b>/auction</b> &amp; 🛒 <b>/trade</b>\n<blockquote><i>Coming Soon — naye updates me open honge.</i></blockquote>\n"
            f"{MID_DIV}\n<i>{sc('aniverse arena · page 3/4')}</i>"
        )
    else:
        text = (
            f"● ⚡ <b>{sb('GUIDE — LEVEL & RULES')}</b>\n{TOP_DIV}\n<i>doubling XP, titles aur reset timings</i>\n\n"
            f"📈 <b>{sc('doubling xp system')}</b>\n"
            "<blockquote>Lv. 1 → <b>100 XP</b> · Lv. 2 → <b>200 XP</b> · Lv. 3 → <b>400 XP</b>\n"
            "Lv. 4 → <b>800 XP</b> · Lv. 5 → <b>1,600 XP</b> <i>(har level 2x)</i></blockquote>\n\n"
            f"⭐ <b>{sc('xp kaise milta hai')}</b>\n"
            "<blockquote>• Group message › <b>+10 XP</b> <i>(5 sec cooldown)</i>\n"
            "• Daily /checkin › <b>+50 XP</b>\n"
            "• Game play / loss › <b>+20 XP</b> · Game win › <b>+40 XP</b>\n"
            "• Auction win › <b>+100 XP</b></blockquote>\n\n"
            f"👑 <b>{sc('profile title')}</b>\n"
            "<blockquote>Default <b>None</b> — /store se title buy karte hi auto-update.</blockquote>\n\n"
            f"⏳ <b>{sc('auto-reset timings')}</b>\n"
            "<blockquote>• Daily limits, /checkin &amp; today msgs › <b>12:00 AM IST</b>\n"
            "• Weekly msgs › <b>Monday 12:00 AM IST</b>\n"
            "• Starting balance › <b>$0</b> <i>(live MongoDB data)</i></blockquote>\n"
            f"{MID_DIV}\n<i>{sc('aniverse arena · page 4/4')}</i>"
        )
    return text, markup


def build_coming_soon_view(title: str, description: str) -> tuple[str, InlineKeyboardMarkup]:
    """Render standardized Coming Soon card for Auction / Betcard / Trade."""
    text = (
        f"『 {title} 』\n{TOP_DIV}\n"
        f"⏳ <b>{sb('COMING SOON')}</b>\n"
        f"<blockquote><i>{esc(description)}</i></blockquote>\n{MID_DIV}\n"
        f"<i>{sc('aniverse arena')} · {get_timestamp_ist()}</i>"
    )
    markup = kb([[btn(f"✦ 🛍️ {sc('store')} ✦", "act_store"), btn(f"✦ 👤 {sc('profile')} ✦", "act_rank")]])
    return text, markup


def build_store_main_view(user: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    """Render Store home view with category buttons."""
    text = (
        f"『 🛍️ <b>{sb('ANIVERSE STORE')}</b> 』\n{TOP_DIV}\n"
        f"▸ <b>{sc('balance')}</b> › <code>${fmt(user['balance'])}</code>\n"
        f"▸ <b>{sc('equipped')}</b> › <b>{esc(get_display_title(user))}</b>\n"
        f"▸ <b>{sc('titles')}</b> › <code>{len(user.get('ownedTitles', []))}/{len(STORE_TITLES)}</code> · "
        f"<b>{sc('items')}</b> › <code>{len(user.get('inventory', []))}</code>\n"
        f"{MID_DIV}\n<i>Category chunein aur items inspect ya buy karein:</i>"
    )
    markup = kb([
        [btn(f"✦ 👑 {sc('titles')} (10) ✦", "st_cat_titles"), btn(f"✦ ⚡ {sc('artifacts')} ✦", "st_cat_artifacts")],
        [btn(f"✦ 🌀 {sc('auras')} ✦", "st_cat_auras"), btn(f"✦ 🎟️ {sc('passes')} ✦", "st_cat_passes")],
        [btn(f"✦ 👤 {sc('profile')} ✦", "act_rank"), btn(f"↻ {sc('refresh')}", "st_home")],
    ])
    return text, markup


def build_store_category_view(cat_key: str, user: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    """Render items inside a selected Store category."""
    cat = STORE_CATEGORIES.get(cat_key, STORE_CATEGORIES["titles"])
    items = STORE_TITLES if cat_key == "titles" else STORE_ITEMS.get(cat_key, ())
    owned = set(user.get("ownedTitles", []) if cat_key == "titles" else user.get("inventory", []))
    text = (
        f"『 {cat['icon']} <b>{sb(cat['title'])}</b> 』\n{TOP_DIV}\n"
        f"▸ <b>{sc('balance')}</b> › <code>${fmt(user['balance'])}</code>\n"
        f"▸ <b>{sc('equipped')}</b> › <b>{esc(get_display_title(user))}</b>\n"
        f"<i>{esc(cat['subtitle'])}</i>\n{MID_DIV}\n"
        "<i>Item par tap karke details, equip ya buy dekhein:</i>"
    )
    rows: list[list[InlineKeyboardButton]] = []
    for it in items:
        if cat_key == "titles" and user.get("equippedTitle") == it["id"]:
            tag = "EQUIPPED"
        elif it["id"] in owned:
            tag = "OWNED"
        else:
            tag = f"${fmt(it['price'])}"
        rows.append([btn(f"✦ {it['emoji']} {it['name']} — {tag} ✦", f"st_itm_{cat_key}_{it['id']}")])
    rows.append([btn(f"‹ {sc('back to store')}", "st_home"), btn(f"↻ {sc('refresh')}", f"st_cat_{cat_key}")])
    return text, kb(rows)


def build_store_item_view(cat_key: str, item_id: str, user: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    """Render item detail card with Buy / Equip action."""
    cat = STORE_CATEGORIES.get(cat_key, STORE_CATEGORIES["titles"])
    item = find_store_item(cat_key, item_id)
    if not item:
        return build_store_main_view(user)
    is_title = cat_key == "titles"
    owned = item["id"] in (user.get("ownedTitles", []) if is_title else user.get("inventory", []))
    equipped = is_title and user.get("equippedTitle") == item["id"]
    status = "✅ Equipped" if equipped else ("🎒 Owned" if owned else "🔒 Locked")

    text = (
        f"『 {item['emoji']} <b>{sb(item['name'].upper())}</b> 』\n{TOP_DIV}\n"
        f"▸ <b>{sc('category')}</b> › {cat['icon']} {esc(cat['title'])}\n"
        f"▸ <b>{sc('tier')}</b> › <code>{esc(item['tier'])}</code>\n"
        f"▸ <b>{sc('price')}</b> › <code>${fmt(item['price'])}</code>\n"
        f"▸ <b>{sc('status')}</b> › <b>{status}</b>\n{MID_DIV}\n"
        f"<blockquote><i>{esc(item['desc'])}</i></blockquote>\n"
        f"▸ <b>{sc('balance')}</b> › <code>${fmt(user['balance'])}</code>"
    )
    rows: list[list[InlineKeyboardButton]] = []
    if is_title and owned and not equipped:
        rows.append([btn(f"✦ ⚡ {sc('equip title')} ✦", f"st_eq_{item['id']}")])
    elif not owned:
        rows.append([btn(f"✦ 💳 {sc('buy')} · ${fmt(item['price'])} ✦", f"st_buy_{cat_key}_{item['id']}")])
    rows.append([btn(f"‹ {sc('back to')} {sc(cat['title'])}", f"st_cat_{cat_key}")])
    return text, kb(rows)


async def build_guild_panel_view(guild: dict[str, Any], actor_id: int | str) -> tuple[str, InlineKeyboardMarkup]:
    """Render live Guild dashboard with roster, XP level, and controls."""
    members = await DB.get_guild_members(guild["_id"])
    total_money = sum(int(m.get("balance") or 0) for m in members)
    total_xp = sum(int(m.get("xp") or 0) for m in members)
    lv = get_level_info(total_xp)
    g_title = get_guild_title_obj(guild)
    is_leader = str(guild["leaderId"]) == str(actor_id)
    gid = str(guild["_id"])

    roster = [
        f"{i + 1}. {get_guild_role_label(guild, m['telegramId'])} <b>{esc(trim_name(m.get('name'), 14))}</b> "
        f"{'<code>@' + esc(m['username']) + '</code>' if m.get('username') else '<code>#' + m['telegramId'] + '</code>'} · "
        f"<code>${fmt(m.get('balance', 0))}</code>"
        for i, m in enumerate(members)
    ] or ["<i>No members</i>"]

    text = (
        f"『 {guild.get('emoji') or '🛡️'} <b>{sb(guild['name'].upper())}</b> 』\n{TOP_DIV}\n"
        f"▸ <b>{sc('guild title')}</b> › {g_title['emoji']} <b>{esc(g_title['name'])}</b>\n"
        f"▸ <b>{sc('level')}</b> › Lv. {lv['level']} <i>({fmt(lv['currentXp'])}/{fmt(lv['neededXp'])} XP)</i>\n"
        f"{build_progress_bar(lv['currentXp'], lv['neededXp'])}\n"
        f"▸ <b>{sc('your role')}</b> › <b>{get_guild_role_label(guild, str(actor_id))}</b>\n"
        f"▸ <b>{sc('members')}</b> › <code>{len(members)}/{CONFIG['GUILD_MAX_MEMBERS']}</code>\n"
        f"▸ <b>{sc('combined $')}</b> › <b>${fmt(total_money)}</b>\n{MID_DIV}\n"
        f"<b>{sc('member roster')}</b>\n<blockquote>" + "\n".join(roster) + f"</blockquote>\n{MID_DIV}\n"
        "<i>Invite:</i> <code>/guild invite @user</code> <i>(ya reply/ID)</i>"
    )
    rows = [[btn(f"✦ 🏅 {sc('guild titles')} ✦", f"gld_titles_{gid}")]]
    if is_leader:
        rows.append([btn(f"✦ ⚙️ {sc('manage roles')} ✦", f"gld_roles_{gid}_0")])
        rows.append([btn(f"🗑️ {sc('disband guild')}", f"gld_disband_{gid}")])
    else:
        rows.append([btn(f"🚪 {sc('leave guild')}", f"gld_leave_{gid}")])
    rows.append([btn(f"↻ {sc('refresh')}", f"gld_panel_{gid}")])
    return text, kb(rows)


def build_guild_titles_view(guild: dict[str, Any], total_money: int, actor_id: int | str) -> tuple[str, InlineKeyboardMarkup]:
    """Render Guild Title purchase & equip menu."""
    is_leader = str(guild["leaderId"]) == str(actor_id)
    current_id = guild.get("guildTitleId") or "GT1"
    owned = get_guild_owned_titles(guild)
    gid = str(guild["_id"])
    lines = [
        f"{t['emoji']} <b>{esc(t['name'])}</b> · Price <code>${fmt(t['price'])}</code> · "
        f"<b>{'✅ EQUIPPED' if current_id == t['id'] else ('🎒 OWNED' if t['id'] in owned else '🔒 LOCKED')}</b>"
        for t in GUILD_TITLES
    ]
    text = (
        f"『 🏅 <b>{sb('GUILD TITLES')}</b> 』\n{TOP_DIV}\n"
        f"▸ <b>{sc('guild')}</b> › {esc(guild['name'])}\n"
        f"▸ <b>{sc('combined $')}</b> › <b>${fmt(total_money)}</b>\n{MID_DIV}\n"
        "<blockquote>" + "\n".join(lines) + f"</blockquote>\n{MID_DIV}\n"
        f"<i>{'Leader chaaron titles me se buy ya equip kar sakta hai:' if is_leader else 'Sirf Leader guild title buy/equip kar sakta hai.'}</i>"
    )
    rows: list[list[InlineKeyboardButton]] = []
    if is_leader:
        for i in range(0, len(GUILD_TITLES), 2):
            pair: list[InlineKeyboardButton] = []
            for t in GUILD_TITLES[i : i + 2]:
                if current_id == t["id"]:
                    pair.append(btn(f"• {t['emoji']} {t['name']}", f"gld_settitle_{gid}_{t['id']}"))
                elif t["id"] in owned:
                    pair.append(btn(f"Equip {t['emoji']} {t['name']}", f"gld_settitle_{gid}_{t['id']}"))
                else:
                    pair.append(btn(f"Buy {t['emoji']} {t['name']} (${fmt(t['price'])})", f"gld_buytitle_{gid}_{t['id']}"))
            rows.append(pair)
    rows.append([btn(f"‹ {sc('back to guild')}", f"gld_panel_{gid}")])
    return text, kb(rows)


async def build_guild_roles_view(guild: dict[str, Any], page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    """Render paginated Guild role management panel."""
    members = await DB.get_guild_members(guild["_id"])
    per_page = 4
    total_pages = max(1, (len(members) + per_page - 1) // per_page)
    p = max(0, min(page, total_pages - 1))
    gid = str(guild["_id"])
    text = (
        f"『 ⚙️ <b>{sb('MANAGE ROLES')}</b> 』\n{TOP_DIV}\n"
        f"▸ <b>{sc('guild')}</b> › {esc(guild['name'])} (<code>{len(members)}/{CONFIG['GUILD_MAX_MEMBERS']}</code>)\n"
        "<i>10 members me kisi ko bhi Leader, Vice-Leader ya Kick karein:</i>\n"
        f"{MID_DIV}\n<i>Page {p + 1}/{total_pages}</i>"
    )
    rows: list[list[InlineKeyboardButton]] = []
    for m in members[p * per_page : (p + 1) * per_page]:
        mid = str(m["telegramId"])
        short = trim_name(m.get("name"), 10)
        if mid == str(guild["leaderId"]):
            rows.append([btn(f"👑 {short} (Leader)", "gld_noop")])
        else:
            is_vice = mid in (guild.get("viceLeaderIds") or [])
            rows.append([
                btn(f"⬇️ Demote {short}" if is_vice else f"⚡ Vice {short}", f"gld_vice_{gid}_{mid}_{p}"),
                btn(f"👑 Leader {short}", f"gld_lead_{gid}_{mid}"),
                btn("✕ Kick", f"gld_kick_{gid}_{mid}_{p}"),
            ])
    if total_pages > 1:
        rows.append([
            btn("‹ Prev", f"gld_roles_{gid}_{(p - 1) % total_pages}"),
            btn("Next ›", f"gld_roles_{gid}_{(p + 1) % total_pages}"),
        ])
    rows.append([btn(f"‹ {sc('back to guild')}", f"gld_panel_{gid}")])
    return text, kb(rows)


def build_quiz_syntax_text(user: dict[str, Any], error_msg: str = "") -> str:
    """Render /quiz usage help card."""
    left = max(0, CONFIG["QUIZ_DAILY_LIMIT"] - int((user.get("daily") or {}).get("quizUsed", 0)))
    qm = CONFIG["QUIZ_MULTIPLIERS"]
    err = f"⚠️ <i>{esc(error_msg)}</i>\n" if error_msg else ""
    return (
        f"● 🧠 <b>{sb('QUIZ BET')}</b>\n{TOP_DIV}\n{err}"
        f"➤ <b>{sc('syntax')}</b> › <code>/quiz [mode] [amount]</code>\n"
        f"➤ <b>{sc('example')}</b> › <code>/quiz easy 1000</code>\n{MID_DIV}\n"
        f"🟢 <b>{sc('easy')}</b> › <b>{qm['easy']}x</b>  ·  🟡 <b>{sc('med')}</b> › <b>{qm['medium']}x</b>  ·  🔴 <b>{sc('hard')}</b> › <b>{qm['hard']}x</b>\n"
        f"{MID_DIV}\n"
        f"➤ <b>{sc('min bet')}</b> › <code>${fmt(CONFIG['QUIZ_MIN_BET'])}</code> · <b>{sc('limit')}</b> › <code>{CONFIG['QUIZ_DAILY_LIMIT']}/day</code>\n"
        f"➤ <b>{sc('left today')}</b> › <code>{left}/{CONFIG['QUIZ_DAILY_LIMIT']}</code> · <b>{sc('balance')}</b> › <code>${fmt(user['balance'])}</code>"
    )


def build_bid_usage_text(user: dict[str, Any], error_msg: str = "") -> str:
    """Render /bid Mines Arena usage help card."""
    bm = CONFIG["BID_MODES"]
    err = f"⚠️ <i>{esc(error_msg)}</i>\n" if error_msg else ""
    return (
        f"『 💣 <b>{sb('MINES ARENA')}</b> 』\n{TOP_DIV}\n{err}"
        f"▸ <b>{sc('syntax')}</b> › <code>/bid [amount] [mode]</code>\n"
        f"▸ <b>{sc('example')}</b> › <code>/bid 1000 hard</code>\n{MID_DIV}\n"
        f"🟢 <b>{sc('easy')}</b> › <code>1 Bomb</code> · <code>+{bm['easy']['step_mult']:.1f}× / gem</code>\n"
        f"🟡 <b>{sc('medium')}</b> › <code>2 Bombs</code> · <code>+{bm['medium']['step_mult']:.1f}× / gem</code>\n"
        f"🔴 <b>{sc('hard')}</b> › <code>3 Bombs</code> · <code>+{bm['hard']['step_mult']:.1f}× / gem</code>\n"
        f"{MID_DIV}\n"
        f"▸ <b>{sc('min')}</b> › <code>${fmt(CONFIG['BID_MIN_BET'])}</code> · <b>{sc('max')}</b> › <code>${fmt(CONFIG['BID_MAX_BET'])}</code>\n"
        f"▸ <b>{sc('balance')}</b> › <code>${fmt(user['balance'])}</code>"
    )


def build_mine_board_text(game: dict[str, Any]) -> str:
    """Render live 3x3 Mines Arena status header."""
    mult = calc_bid_multiplier(game)
    payout = calc_bid_payout(game)
    return (
        f"『 💣 <b>{sb('MINES · ' + game['modeLabel'])}</b> 』 {game['modeIcon']}\n{TOP_DIV}\n"
        f"<b>{esc(trim_name(game['name'], 14))}</b> · <i><code>{len(game['bombs'])}</code> bombs · <code>{game['safeTotal']}</code> safe cells</i>\n"
        f"<blockquote>▸ <b>{sc('stake')}</b> › <code>${fmt(game['bet'])}</code> · <b>{sc('step')}</b> › <code>+{game['step_mult']:.1f}×/gem</code>\n"
        f"▸ <b>{sc('cleared')}</b> › <code>{len(game['opened'])}/{game['safeTotal']}</code> · <b>{sc('mult')}</b> › <b>{mult:.1f}×</b>\n"
        f"▸ <b>{sc('cashout')}</b> › <b>${fmt(payout)}</b></blockquote>\n{MID_DIV}\n"
        "<i>Safe tile kholein — kabhi bhi cashout lock karein.</i>"
    )


def build_mine_keyboard(game: dict[str, Any], reveal_all: bool = False) -> InlineKeyboardMarkup:
    """Build 3x3 interactive Mines grid + cashout button."""
    rows: list[list[InlineKeyboardButton]] = []
    for r in range(3):
        row: list[InlineKeyboardButton] = []
        for c in range(3):
            idx = r * 3 + c
            if idx in game["opened"]:
                label = "💎"
            elif reveal_all and idx in game["bombs"]:
                label = "💥"
            else:
                label = "⬜"
            row.append(btn(label, f"bid_c_{game['id']}_{idx}"))
        rows.append(row)
    if not reveal_all:
        rows.append([btn(f"✦ 💸 {sc('cashout')} · ${fmt(calc_bid_payout(game))} ✦", f"bid_out_{game['id']}")])
    return kb(rows)


def build_attack_usage_text(user: dict[str, Any], error_msg: str = "") -> str:
    """Render /attack duel usage card."""
    today = get_today_ist()
    daily = user.get("daily") or {}
    used = int(daily.get("attackUsed", 0)) if daily.get("date") == today else 0
    left = max(0, CONFIG["ATTACK_DAILY_LIMIT"] - used)
    err = f"⚠️ <i>{esc(error_msg)}</i>\n" if error_msg else ""
    return (
        f"『 ⚔️ <b>{sb('ARENA DUEL')}</b> 』\n{TOP_DIV}\n{err}"
        f"▸ <b>{sc('syntax')}</b> › <code>/attack @user</code> <i>(ya reply)</i>\n"
        f"▸ <b>{sc('with bet')}</b> › <code>/attack @user {CONFIG['ATTACK_MIN_BAL']}</code>\n{MID_DIV}\n"
        f"▸ <b>{sc('min bal')}</b> › <code>${fmt(CONFIG['ATTACK_MIN_BAL'])}</code> · <b>{sc('limit')}</b> › <code>{CONFIG['ATTACK_DAILY_LIMIT']}/day</code>\n"
        "▸ <b>victory</b> › <b>+25%</b> of rival's balance\n"
        "▸ <b>reject</b> › <b>-5%</b> if declined <i>(→ Vault)</i>\n"
        f"{MID_DIV}\n"
        f"▸ <b>{sc('left today')}</b> › <code>{left}/{CONFIG['ATTACK_DAILY_LIMIT']}</code> · <b>{sc('balance')}</b> › <code>${fmt(user['balance'])}</code>"
    )


def build_attack_challenge_card(duel: dict[str, Any], left_today: int) -> str:
    """Render pending PvP duel summons card."""
    p1_h = f"<code>@{esc(duel['p1Username'])}</code> · " if duel.get("p1Username") else ""
    p2_h = f"<code>@{esc(duel['p2Username'])}</code> · " if duel.get("p2Username") else ""
    return (
        f"『 ⚔️ <b>{sb('DUEL SUMMONS')}</b> 』\n{TOP_DIV}\n"
        f"<blockquote>⚡ <b>{esc(trim_name(duel['p1Name'], 14))}</b> · <i>Lv.{duel['p1Level']} {esc(duel['p1Title'])}</i>\n"
        f"   ↳ {p1_h}Stake <code>${fmt(duel['p1Preview'])}</code>\n\n"
        "⬦ ───── ⚔ ───── ⬦\n\n"
        f"🔥 <b>{esc(trim_name(duel['p2Name'], 14))}</b> · <i>Lv.{duel['p2Level']} {esc(duel['p2Title'])}</i>\n"
        f"   ↳ {p2_h}Stake <code>${fmt(duel['p2Preview'])}</code></blockquote>\n{MID_DIV}\n"
        f"▸ <b>{sc('format')}</b> › 5-Round Dice <i>(Tie → Overtime)</i>\n"
        f"▸ <b>{sc('victory')}</b> › <b>+25%</b> of rival's balance\n"
        f"▸ <b>{sc('reject')}</b> › <b>-5%</b> if declined <i>(→ Vault · 0 limit)</i>\n"
        f"▸ <b>{sc('expires')}</b> › <code>5m</code> · <i>{sc('left')}: {left_today}/{CONFIG['ATTACK_DAILY_LIMIT']}</i>\n"
        f"{MID_DIV}\n<i>{esc(trim_name(duel['p2Name'], 14))} — ACCEPT ya REJECT chunein:</i>"
    )


def build_attack_board(duel: dict[str, Any]) -> str:
    """Render live 5-round dice duel scoreboard."""
    is_ot = duel["round"] > 5
    p1_s = esc(trim_name(duel["p1Name"], 11))
    p2_s = esc(trim_name(duel["p2Name"], 11))
    total_pot = duel.get("p1Stake", 0) + duel.get("p2Stake", 0)
    title = f"『 ⚡ <b>{sb('OVERTIME · ROUND ' + str(duel['round']))}</b> 』" if is_ot else f"『 ⚔️ <b>{sb('ARENA · ROUND ' + str(duel['round']) + '/5')}</b> 』"
    done = min(5, len(duel["history"]))
    pips = f"⚡ <i>{sc('tie — continuing until winner')}</i>" if is_ot else ("■ " * done + "□ " * (5 - done)).strip()
    lines = list(duel["history"])
    if duel["turn"] == 2 and duel["p1Roll"] is not None:
        lines.append(f"<code>R{duel['round']}</code> · <b>{duel['p1Roll']}</b> ▸ … · <i>{p2_s} rolling</i>")
    log_block = f"<blockquote>{chr(10).join(lines[-8:])}</blockquote>\n" if lines else f"<blockquote><i>{sc('waiting for first dice roll…')}</i></blockquote>\n"
    turn_name = p1_s if duel["turn"] == 1 else p2_s
    return (
        f"{title}\n{TOP_DIV}\n"
        f"<b>{p1_s}</b>  <code>[ {duel['p1Score']} ]</code>  ━━  <code>[ {duel['p2Score']} ]</code>  <b>{p2_s}</b>\n"
        f"▸ <b>{sc('rounds')}</b> › {pips}\n{log_block}{MID_DIV}\n"
        f"▸ <b>{sc('pot')}</b> › <code>${fmt(total_pot)}</code> <i>(25% each)</i>\n"
        f"▸ <b>{sc('turn')}</b> › <b>{turn_name}</b> — button dabakar dice roll karein!"
    )


def build_transfer_usage_text(user: dict[str, Any], error_msg: str = "") -> str:
    """Render /transfer usage help card."""
    err = f"⚠️ <i>{esc(error_msg)}</i>\n" if error_msg else ""
    return (
        f"『 💸 <b>{sb('TRANSFER')}</b> 』\n{TOP_DIV}\n{err}"
        f"▸ <b>{sc('syntax')}</b> › <code>/transfer @user [amount]</code>\n"
        f"▸ <b>{sc('reply')}</b> › <code>/transfer [amount]</code>\n"
        f"▸ <b>{sc('example')}</b> › <code>/transfer @lucius 10000</code>\n{MID_DIV}\n"
        f"▸ <b>{sc('min')}</b> › <code>${fmt(CONFIG['TRANSFER_MIN_AMOUNT'])}</code> · <b>{sc('max')}</b> › <i>Unlimited</i>\n"
        f"▸ <b>{sc('tax')}</b> › <b>{get_transfer_tax_pct_text()}</b> <i>(→ Vault)</i> · <b>{sc('limit')}</b> › <i>None</i>\n"
        f"▸ <b>{sc('balance')}</b> › <code>${fmt(user['balance'])}</code>"
    )


def build_transfer_confirm_card(txn: dict[str, Any]) -> str:
    """Render pending transfer confirmation ticket."""
    tax, fee_label = get_transfer_fee(txn["amount"])
    s_h = f"<code>@{esc(txn['senderUsername'])}</code> · " if txn.get("senderUsername") else ""
    r_h = f"<code>@{esc(txn['receiverUsername'])}</code> · " if txn.get("receiverUsername") else ""
    return (
        f"『 💸 <b>{sb('TRANSFER CONFIRM')}</b> 』\n{TOP_DIV}\n"
        f"<blockquote>📤 <b>{esc(trim_name(txn['senderName'], 14))}</b> · <i>Lv.{txn['senderLevel']} {esc(txn['senderTitle'])}</i>\n"
        f"   ↳ {s_h}Bal <code>${fmt(txn['senderBalPreview'])}</code>\n\n"
        "⬦ ───── 💸 ───── ⬦\n\n"
        f"📥 <b>{esc(trim_name(txn['receiverName'], 14))}</b> · <i>Lv.{txn['receiverLevel']} {esc(txn['receiverTitle'])}</i>\n"
        f"   ↳ {r_h}Bal <code>${fmt(txn['receiverBalPreview'])}</code></blockquote>\n{MID_DIV}\n"
        f"▸ <b>{sc('amount')}</b> › <code>${fmt(txn['amount'])}</code>\n"
        f"▸ <b>{sc('tax')}</b> › {fee_label}\n"
        f"▸ <b>{sc('receives')}</b> › <code>${fmt(txn['amount'] - tax)}</code>\n"
        f"▸ <b>{sc('expires')}</b> › <code>2m</code> · <i>{sc('unlimited')}</i>\n"
        f"{MID_DIV}\n<i>{esc(trim_name(txn['senderName'], 14))} — confirm karne ke liye niche click karein.</i>"
    )


# ============================================================================
# 8. COMMAND HANDLERS (ALL 17 COMMANDS + GROUP XP LISTENER)
# ============================================================================

async def send_rank_card(update: Update, context: ContextTypes.DEFAULT_TYPE, target_user: dict[str, Any]) -> None:
    """Send /rank card with live Telegram profile photo (graceful text fallback)."""
    text, markup = await build_rank_view(target_user)
    msg = update.effective_message
    if msg is None:
        return
    reply_id = msg.message_id if update.callback_query is None else None
    try:
        photos = await context.bot.get_user_profile_photos(int(target_user["telegramId"]), offset=0, limit=1)
        if photos.total_count > 0 and photos.photos and photos.photos[0]:
            best_file_id = photos.photos[0][-1].file_id
            sent = await with_retry(
                lambda: context.bot.send_photo(
                    chat_id=msg.chat_id,
                    photo=best_file_id,
                    caption=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                    reply_to_message_id=reply_id,
                )
            )
            SESSIONS.auto_delete.track(context.application, sent)
            return
    except Exception:
        pass
    await safe_reply(update, context, text, markup, auto_delete=True)


async def handle_checkin_logic(tg_user: TgUser) -> tuple[bool, str, InlineKeyboardMarkup, str]:
    """Claim daily IST check-in reward atomically."""
    existing = await DB.get_user(tg_user)
    today = get_today_ist()
    next_in = get_time_until_midnight_ist()
    ts = get_timestamp_ist()

    updated = await DB.users.find_one_and_update(
        {"telegramId": str(tg_user.id), "daily.date": today, "daily.checkedIn": False},
        {"$set": {"daily.checkedIn": True}, "$inc": {"balance": CONFIG["CHECKIN_REWARD"], "xp": CONFIG["XP"]["CHECKIN"]}},
        return_document=ReturnDocument.AFTER,
    )
    if updated is None:
        lv = get_level_info(existing.get("xp", 0))
        text = (
            f"● ⏳ <b>{sb('ALREADY CLAIMED')}</b>\n{TOP_DIV}\n"
            f"<i>{esc(trim_name(existing['name'], 18))} — aaj ka bonus pehle hi mil chuka hai.</i>\n"
            f"➤ <b>{sc('status')}</b> › ✅ Claimed Today\n"
            f"➤ <b>{sc('balance')}</b> › <code>${fmt(existing['balance'])}</code>\n"
            f"➤ <b>{sc('level')}</b> › Lv. {lv['level']} <i>({fmt(lv['currentXp'])}/{fmt(lv['neededXp'])} XP)</i>\n"
            f"{MID_DIV}\n⏳ <b>{sc('next claim')}</b> › <code>{next_in}</code> <i>(12:00 AM IST)</i>\n"
            f"<i>{sc('aniverse arena')} · {ts}</i>"
        )
        return False, text, kb([[btn(f"✦ 👤 {sc('profile')} ✦", "act_rank"), btn(f"✦ 🏆 {sc('top')} ✦", "act_lb")]]), next_in

    before_lv = get_level_info(updated["xp"] - CONFIG["XP"]["CHECKIN"])
    lv = get_level_info(updated["xp"])
    lvl_up = f"\n🎉 <b>{sc('level up')}</b> › Lv. {before_lv['level']} → <b>Lv. {lv['level']}</b>" if lv["level"] > before_lv["level"] else ""
    text = (
        f"● 🎁 <b>{sb('DAILY CHECK-IN')}</b>\n{TOP_DIV}\n"
        f"<i>{esc(trim_name(updated['name'], 18))} — aaj ka daily bonus add ho gaya.</i>\n"
        f"➤ <b>{sc('reward')}</b> › <code>+${fmt(CONFIG['CHECKIN_REWARD'])}</code>\n"
        f"➤ <b>{sc('bonus xp')}</b> › <code>+{CONFIG['XP']['CHECKIN']} XP</code>\n"
        f"➤ <b>{sc('balance')}</b> › <code>${fmt(updated['balance'])}</code>\n{MID_DIV}\n"
        f"➤ <b>{sc('level')}</b> › Lv. {lv['level']} <i>({fmt(lv['currentXp'])}/{fmt(lv['neededXp'])} XP)</i>\n"
        f"{build_progress_bar(lv['currentXp'], lv['neededXp'])}{lvl_up}\n{MID_DIV}\n"
        f"⏳ <b>{sc('next claim')}</b> › <code>{next_in}</code> <i>(12:00 AM IST)</i>\n"
        f"<i>{sc('aniverse arena')} · {ts}</i>"
    )
    markup = kb([
        [btn(f"✦ 👤 {sc('profile')} ✦", "act_rank"), btn(f"✦ 🏆 {sc('top')} ✦", "act_lb")],
        [btn(f"✦ 🛍️ {sc('store')} ✦", "act_store"), btn(f"✦ 💣 {sc('play bid')} ✦", "act_open_bid")],
    ])
    return True, text, markup, next_in


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /start dashboard and ?start=guild deep link."""
    if not update.effective_user or is_anonymous_group_actor(update.effective_user):
        await safe_reply(update, context, "⚠️ Group anonymous mode me commands nahi chalte — apni personal profile se /start karein.", auto_delete=True)
        return
    if not SESSIONS.command_limiter.allow(str(update.effective_user.id)):
        return
    user = await DB.get_user(update.effective_user)
    payload = (context.args[0] if context.args else "").lower()
    if payload == "guild" and update.effective_chat and update.effective_chat.type == ChatType.PRIVATE:
        guild = await DB.find_guild(user.get("guildId"))
        if guild:
            text, markup = await build_guild_panel_view(guild, user["telegramId"])
            await safe_reply(update, context, text, markup, auto_delete=True)
            return
        await safe_reply(
            update, context,
            f"『 🛡️ <b>{sb('GUILD SYSTEM')}</b> 』\n{TOP_DIV}\n<i>Aap abhi kisi guild me nahi hain.</i>\n"
            f"▸ <b>{sc('create cost')}</b> › <code>${fmt(CONFIG['GUILD_CREATE_COST'])}</code>\n"
            f"▸ <b>{sc('max members')}</b> › <code>{CONFIG['GUILD_MAX_MEMBERS']}</code>\n"
            f"▸ <b>{sc('ranking')}</b> › <i>Members ka combined $</i>\n{MID_DIV}\n"
            "Create: <code>/guild create DragonClan</code>",
            auto_delete=True,
        )
        return
    text, markup = await build_start_view(user, context.bot.username)
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_rank(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /rank for self, reply target, @username, or Telegram ID."""
    if not update.effective_message or not update.effective_user:
        return
    if not SESSIONS.command_limiter.allow(str(update.effective_user.id)):
        return
    reply = update.effective_message.reply_to_message
    arg = (context.args[0] if context.args else "").strip()
    target: dict[str, Any] | None = None

    if reply and reply.from_user and not reply.from_user.is_bot:
        if str(reply.from_user.id) == ANON_GROUP_ID:
            await safe_reply(update, context, "❌ Anonymous group ka rank card nahi banta.", auto_delete=True)
            return
        target = await DB.get_user(reply.from_user)
    elif arg.startswith("@"):
        if arg.lstrip("@").lower() == "groupanonymousbot":
            await safe_reply(update, context, "❌ Anonymous group ka rank card nahi banta.", auto_delete=True)
            return
        target = await DB.find_user_by_username(arg)
        if not target:
            await safe_reply(update, context, "❌ Ye user abhi bot me registered nahi hai.", auto_delete=True)
            return
    elif arg.isdigit():
        if arg == ANON_GROUP_ID:
            await safe_reply(update, context, "❌ Anonymous group ka rank card nahi banta.", auto_delete=True)
            return
        target = await DB.find_user_by_id(arg)
        if not target:
            await safe_reply(update, context, "❌ Ye Telegram ID bot me registered nahi hai.", auto_delete=True)
            return
    else:
        if is_anonymous_group_actor(update.effective_user):
            await safe_reply(update, context, "⚠️ Group anonymous mode me /rank nahi chalega — apni profile se try karein.", auto_delete=True)
            return
        target = await DB.get_user(update.effective_user)
    await send_rank_card(update, context, target)


async def cmd_leaderboard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /leaderboard [1|2|3|rich|guild|level]."""
    if not update.effective_user or not SESSIONS.command_limiter.allow(str(update.effective_user.id)):
        return
    if not is_anonymous_group_actor(update.effective_user):
        await DB.get_user(update.effective_user)
    arg = (context.args[0] if context.args else "").lower()
    page = 2 if arg in ("2", "guild", "guilds") else (3 if arg in ("3", "level", "xp") else 1)
    text, markup = await build_leaderboard_view(page, update.effective_user.id)
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_checkin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /checkin daily $1,000 + 50 XP reward."""
    if not allow_command(update):
        return
    _, text, markup, _ = await handle_checkin_logic(update.effective_user)
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_guide(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /guide [1|2|3|4]."""
    if not update.effective_user or not SESSIONS.command_limiter.allow(str(update.effective_user.id)):
        return
    arg = (context.args[0] if context.args else "").lower()
    page = 2 if arg in ("2", "game", "games") else (3 if arg in ("3", "card", "cards", "pvp") else (4 if arg in ("4", "level", "xp", "rules") else 1))
    text, markup = build_guide_view(page)
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_dice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /dice <amount> multiplier game (1x–6x)."""
    if not allow_command(update):
        return
    user_id = str(update.effective_user.id)
    lock_key = f"dice_{user_id}"
    if lock_key in SESSIONS.active_locks:
        await safe_reply(update, context, f"⏳ <i>{sc('wait')} — pehla roll khatam hone dein.</i>")
        return
    amount = is_valid_int_amount(context.args[0]) if context.args else None
    if amount is None or amount < CONFIG["DICE_MIN_BET"]:
        await safe_reply(
            update, context,
            f"● 🎲 <b>{sb('DICE BET')}</b>\n{MID_DIV}\n"
            f"➤ <b>{sc('usage')}</b> › <code>/dice 1000</code>\n"
            f"➤ <b>{sc('min bet')}</b> › <code>${fmt(CONFIG['DICE_MIN_BET'])}</code> · <b>{sc('limit')}</b> › <code>{CONFIG['DICE_DAILY_LIMIT']}/day</code>",
        )
        return
    user = await DB.get_user(update.effective_user)
    if user["daily"]["diceUsed"] >= CONFIG["DICE_DAILY_LIMIT"]:
        await safe_reply(
            update, context,
            f"● 🚫 <b>{sb('LIMIT REACHED')}</b>\n{MID_DIV}\n"
            f"➤ <b>{sc('rolls left')}</b> › <code>0/{CONFIG['DICE_DAILY_LIMIT']}</code>\n"
            f"➤ <b>{sc('reset')}</b> › <code>{get_time_until_midnight_ist()}</code> <i>(12:00 AM IST)</i>",
        )
        return
    locked = await DB.users.find_one_and_update(
        {"telegramId": user_id, "balance": {"$gte": amount}, "daily.date": get_today_ist(), "daily.diceUsed": {"$lt": CONFIG["DICE_DAILY_LIMIT"]}},
        {"$inc": {"balance": -amount, "daily.diceUsed": 1}},
        return_document=ReturnDocument.AFTER,
    )
    if not locked:
        await safe_reply(update, context, f"● ❌ <b>{sb('LOW BALANCE')}</b>\n{MID_DIV}\n➤ <b>{sc('balance')}</b> › <code>${fmt(user['balance'])}</code>")
        return

    SESSIONS.active_locks.add(lock_key)
    try:
        dice_msg = await context.bot.send_dice(
            chat_id=update.effective_chat.id,
            reply_to_message_id=update.effective_message.message_id,
        )
        rolled = dice_msg.dice.value if dice_msg.dice else random.randint(1, 6)
        await asyncio.sleep(3.2)
        payout = amount * rolled
        xp_gain = CONFIG["XP"]["GAME_WIN"] if rolled > 1 else CONFIG["XP"]["GAME_PLAY"]
        final = await DB.users.find_one_and_update(
            {"telegramId": user_id},
            {"$inc": {"balance": payout, "wins": 1 if rolled > 1 else 0, "xp": xp_gain}},
            return_document=ReturnDocument.AFTER,
        )
        left = max(0, CONFIG["DICE_DAILY_LIMIT"] - final["daily"]["diceUsed"])
        lv = get_level_info(final["xp"])
        status = f"😐 <b>1x · {sc('same return')}</b> <i>(+{xp_gain} XP)</i>" if rolled == 1 else f"🔥 <b>{rolled}x · {sc('win')}</b> <i>(+{xp_gain} XP)</i>"
        await safe_reply(
            update, context,
            f"● 🎲 <b>{sb('DICE')} · {rolled}</b>\n{MID_DIV}\n{status}\n"
            f"➤ <b>{sc('bet')}</b> › <code>${fmt(amount)}</code> → <b>${fmt(payout)}</b>\n"
            f"➤ <b>{sc('balance')}</b> › <code>${fmt(final['balance'])}</code> · Lv.{lv['level']}\n"
            f"➤ <b>{sc('rolls left')}</b> › <code>{left}/{CONFIG['DICE_DAILY_LIMIT']}</code>",
        )
    except Exception as exc:
        logger.exception("Dice error for %s: %s", user_id, exc)
        await DB.users.update_one({"telegramId": user_id}, {"$inc": {"balance": amount, "daily.diceUsed": -1}})
    finally:
        SESSIONS.active_locks.discard(lock_key)


async def run_jackpot_spin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Execute animated 3-reel anime jackpot spin with atomic quota deduction."""
    tg_user = update.effective_user
    if not tg_user or is_anonymous_group_actor(tg_user):
        return
    user_id = str(tg_user.id)
    lock_key = f"jp_{user_id}"
    query = update.callback_query
    if lock_key in SESSIONS.active_locks:
        if query:
            await safe_answer(query, "⏳ Spin chal raha hai, thoda rukiyega!", show_alert=True)
        else:
            await safe_reply(update, context, f"⏳ <i>{sc('wait')} — pehla spin khatam hone dein.</i>")
        return

    existing = await DB.get_user(tg_user)
    locked = await DB.users.find_one_and_update(
        {"telegramId": user_id, "daily.date": get_today_ist(), "daily.jackpotUsed": {"$lt": CONFIG["JACKPOT_DAILY_LIMIT"]}},
        {"$inc": {"daily.jackpotUsed": 1}},
        return_document=ReturnDocument.AFTER,
    )
    if not locked:
        reset_in = get_time_until_midnight_ist()
        if query:
            await safe_answer(query, f"🚫 Limit reached! Reset in {reset_in}", show_alert=True)
        await safe_reply(
            update, context,
            f"● 🚫 <b>{sb('JACKPOT LIMIT REACHED')}</b>\n{TOP_DIV}\n"
            f"<i>{esc(trim_name(existing['name'], 18))} — aaj ke saare spins khatam ho gaye.</i>\n"
            f"➤ <b>{sc('spins left')}</b> › <code>0/{CONFIG['JACKPOT_DAILY_LIMIT']}</code>\n"
            f"➤ <b>{sc('balance')}</b> › <code>${fmt(existing['balance'])}</code>\n{MID_DIV}\n"
            f"⏳ <b>{sc('next reset')}</b> › <code>{reset_in}</code> <i>(12:00 AM IST)</i>",
        )
        return

    if query:
        await safe_answer(query, "🎰 Jackpot spinning...")

    SESSIONS.active_locks.add(lock_key)
    length = len(JACKPOT_ICONS)
    icon_at = lambda idx: JACKPOT_ICONS[idx % length]
    spin_num = locked["daily"]["jackpotUsed"]
    pname = esc(trim_name(locked["name"], 18))

    def render_frame(reels: list[int], locked_flags: list[bool], status_txt: str, pct: int) -> str:
        top = [icon_at(i - 1) for i in reels]
        mid = [f"【{icon_at(i)}】" if locked_flags[pos] else f" {icon_at(i)} " for pos, i in enumerate(reels)]
        bot = [icon_at(i + 1) for i in reels]
        locks = " · ".join("🔒" if f else "↻" for f in locked_flags)
        return (
            f"● 🎰 <b>{sb('ANIME JACKPOT')}</b>\n{TOP_DIV}\n"
            f"<i>{pname} · {sc('spin')} #{spin_num}/{CONFIG['JACKPOT_DAILY_LIMIT']}</i>\n{MID_DIV}\n"
            f"▫   {top[0]}   ·   {top[1]}   ·   {top[2]}   ▫\n"
            f"▸ {mid[0]} ┃ {mid[1]} ┃ {mid[2]} ◂\n"
            f"▫   {bot[0]}   ·   {bot[1]}   ·   {bot[2]}   ▫\n{MID_DIV}\n"
            f"[ {locks} ] <i>{status_txt}</i>\n{build_progress_bar(pct, 100, 10)}\n"
            f"<i>3/3 = ${fmt(CONFIG['JACKPOT_WIN_3'])} · 2/3 = ${fmt(CONFIG['JACKPOT_WIN_2'])}</i>"
        )

    sent_msg: Message | None = None
    try:
        r1, r2, r3 = random.randrange(length), random.randrange(length), random.randrange(length)
        near_win = r1 == r2
        sent_msg = await safe_reply(
            update, context,
            render_frame([random.randrange(length) for _ in range(3)], [False, False, False], sc("starting reels..."), 10),
        )

        async def edit_frame(text: str) -> None:
            if sent_msg is None:
                return
            try:
                await with_retry(lambda: context.bot.edit_message_text(chat_id=sent_msg.chat_id, message_id=sent_msg.message_id, text=text, parse_mode=ParseMode.HTML), retries=1)
            except Exception:
                pass

        await asyncio.sleep(0.75)
        await edit_frame(render_frame([random.randrange(length) for _ in range(3)], [False, False, False], sc("spinning fast..."), 30))
        await asyncio.sleep(0.8)
        await edit_frame(render_frame([r1, random.randrange(length), random.randrange(length)], [True, False, False], f"{sc('reel 1 locked')} · {icon_at(r1)}", 55))
        await asyncio.sleep(0.85)
        st3 = f"⚡ {sc('2/3 matched! slowing reel 3...')}" if near_win else f"{sc('reel 2 locked')} · {icon_at(r1)} {icon_at(r2)}"
        await edit_frame(render_frame([r1, r2, random.randrange(length)], [True, True, False], st3, 80))
        if near_win:
            await asyncio.sleep(0.8)
            await edit_frame(render_frame([r1, r2, random.randrange(length)], [True, True, False], f"🔥 {sc('mega jackpot tension...')}", 92))
            await asyncio.sleep(0.9)
        else:
            await asyncio.sleep(0.85)

        if r1 == r2 == r3:
            reward = CONFIG["JACKPOT_WIN_3"]
            header = f"🏆 <b>{sb('MEGA JACKPOT')}</b>"
            banner = f"<blockquote>🎆 <b>3/3 · {sc('all icons matched')}!</b>\n🔥 <b>{sc('mega prize')} › +${fmt(reward)}</b></blockquote>"
        elif r1 == r2 or r2 == r3 or r1 == r3:
            reward = CONFIG["JACKPOT_WIN_2"]
            header = f"✨ <b>{sb('DOUBLE MATCH')}</b>"
            banner = f"<blockquote>✨ <b>2/3 · {sc('icons matched')}!</b>\n💵 <b>{sc('win prize')} › +${fmt(reward)}</b></blockquote>"
        else:
            reward = 0
            header = f"💀 <b>{sb('NO MATCH')}</b>"
            banner = f"<blockquote>💀 <b>{sc('all icons different')}</b>\n<i>Better luck on the next spin!</i></blockquote>"

        xp_gain = CONFIG["XP"]["GAME_WIN"] if reward > 0 else CONFIG["XP"]["GAME_PLAY"]
        final = await DB.users.find_one_and_update(
            {"telegramId": user_id},
            {"$inc": {"balance": reward, "wins": 1 if reward > 0 else 0, "losses": 1 if reward == 0 else 0, "xp": xp_gain}},
            return_document=ReturnDocument.AFTER,
        )
        before_lv = get_level_info(final["xp"] - xp_gain)
        lv = get_level_info(final["xp"])
        left = max(0, CONFIG["JACKPOT_DAILY_LIMIT"] - final["daily"]["jackpotUsed"])
        lvl_up = f"\n🎉 <b>{sc('level up')}</b> › Lv. {before_lv['level']} → <b>Lv. {lv['level']}</b>" if lv["level"] > before_lv["level"] else ""
        final_text = (
            f"● {header}\n{TOP_DIV}\n<i>{pname} · {sc('spin')} #{spin_num}/{CONFIG['JACKPOT_DAILY_LIMIT']}</i>\n{MID_DIV}\n"
            f"▫   {icon_at(r1 - 1)}   ·   {icon_at(r2 - 1)}   ·   {icon_at(r3 - 1)}   ▫\n"
            f"▸ 【{icon_at(r1)}】 ┃ 【{icon_at(r2)}】 ┃ 【{icon_at(r3)}】 ◂\n"
            f"▫   {icon_at(r1 + 1)}   ·   {icon_at(r2 + 1)}   ·   {icon_at(r3 + 1)}   ▫\n{MID_DIV}\n{banner}\n"
            f"➤ <b>{sc('prize')}</b> › <code>+${fmt(reward)}</code>  |  <b>{sc('bonus')}</b> › <code>+{xp_gain} XP</code>\n"
            f"➤ <b>{sc('balance')}</b> › <code>${fmt(final['balance'])}</code> · Lv.{lv['level']}{lvl_up}\n"
            f"➤ <b>{sc('spins left')}</b> › <code>{left}/{CONFIG['JACKPOT_DAILY_LIMIT']}</code>\n{MID_DIV}\n"
            f"<i>{sc('aniverse arena')} · {get_timestamp_ist()}</i>"
        )
        rows = [[btn(f"✦ 🎰 {sc('spin again')} ({left}) ✦", f"jp_again_{user_id}")]] if left > 0 else []
        rows.append([btn(f"✦ 👤 {sc('profile')} ✦", "act_rank"), btn(f"✦ 🏆 {sc('top')} ✦", "act_lb")])
        markup = kb(rows)
        if sent_msg:
            try:
                await context.bot.edit_message_text(chat_id=sent_msg.chat_id, message_id=sent_msg.message_id, text=final_text, parse_mode=ParseMode.HTML, reply_markup=markup)
                return
            except Exception:
                pass
        await safe_reply(update, context, final_text, markup)
    except Exception as exc:
        if sent_msg is None:
            await DB.users.update_one({"telegramId": user_id}, {"$inc": {"daily.jackpotUsed": -1}})
        logger.exception("Jackpot error: %s", exc)
    finally:
        SESSIONS.active_locks.discard(lock_key)


async def cmd_jackpot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /jackpot spin."""
    if not allow_command(update):
        return
    await run_jackpot_spin(update, context)


async def cmd_quiz(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /quiz <easy|medium|hard> <amount>."""
    if not allow_command(update):
        return
    user_id = str(update.effective_user.id)
    lock_key = f"quiz_{user_id}"
    if lock_key in SESSIONS.active_locks:
        await safe_reply(update, context, f"⏳ <i>{sc('wait')} — aapka quiz start ho raha hai.</i>")
        return
    user = await DB.get_user(update.effective_user)
    args = context.args or []
    if not args:
        await safe_reply(update, context, build_quiz_syntax_text(user))
        return
    mode = args[0].lower()
    amount = is_valid_int_amount(args[1]) if len(args) == 2 else None
    if len(args) != 2 or mode not in QUIZ_MODE_ICON or amount is None:
        await safe_reply(update, context, build_quiz_syntax_text(user, "Invalid syntax — sahi format follow karein."))
        return
    if amount < CONFIG["QUIZ_MIN_BET"]:
        await safe_reply(update, context, build_quiz_syntax_text(user, f"Minimum bet ${fmt(CONFIG['QUIZ_MIN_BET'])} honi chahiye."))
        return
    if user["daily"]["quizUsed"] >= CONFIG["QUIZ_DAILY_LIMIT"]:
        await safe_reply(update, context, f"● 🚫 <b>{sb('QUIZ LIMIT REACHED')}</b>\n{MID_DIV}\n➤ <b>{sc('left today')}</b> › <code>0/{CONFIG['QUIZ_DAILY_LIMIT']}</code>\n➤ <b>{sc('reset')}</b> › <code>{get_time_until_midnight_ist()}</code>")
        return

    SESSIONS.active_locks.add(lock_key)
    try:
        locked = await DB.users.find_one_and_update(
            {"telegramId": user_id, "balance": {"$gte": amount}, "daily.date": get_today_ist(), "daily.quizUsed": {"$lt": CONFIG["QUIZ_DAILY_LIMIT"]}},
            {"$inc": {"balance": -amount, "daily.quizUsed": 1}},
            return_document=ReturnDocument.AFTER,
        )
        if not locked:
            await safe_reply(update, context, f"● ❌ <b>{sb('LOW BALANCE')}</b>\n{MID_DIV}\n➤ <b>{sc('balance')}</b> › <code>${fmt(user['balance'])}</code>")
            return
        item = random.choice(QUIZ_BANK[mode])
        mult = CONFIG["QUIZ_MULTIPLIERS"][mode]
        payout = amount * mult
        qz_id = gen_short_id(byte_len=4)
        SESSIONS.active_quizzes[qz_id] = {
            "userId": user_id, "mode": mode, "bet": amount, "mult": mult, "payout": payout,
            "correctIndex": item["a"], "correctText": item["o"][item["a"]], "answered": False,
        }
        letters = ("A", "B", "C", "D")
        markup = kb([[btn(f"{letters[i]}. {opt}", f"qz_ans_{qz_id}_{i}")] for i, opt in enumerate(item["o"])])
        text = (
            f"● 🧠 <b>{sb('QUIZ · ' + mode.upper())}</b> {QUIZ_MODE_ICON[mode]}\n{TOP_DIV}\n"
            f"➤ <b>{sc('player')}</b> › {esc(trim_name(locked['name'], 16))}\n"
            f"➤ <b>{sc('bet')}</b> › <code>${fmt(amount)}</code> → <b>{sc('payout')}</b> › <code>${fmt(payout)}</code> <i>({mult}x)</i>\n"
            f"{MID_DIV}\n❓ <b>{esc(item['q'])}</b>\n{MID_DIV}\n"
            f"<i>Sahi option chunein ({sc('question')} #{locked['daily']['quizUsed']}/{CONFIG['QUIZ_DAILY_LIMIT']}):</i>"
        )
        sent = await safe_reply(update, context, text, markup)
        if sent is None:
            SESSIONS.active_quizzes.pop(qz_id, None)
            await DB.users.update_one({"telegramId": user_id}, {"$inc": {"balance": amount, "daily.quizUsed": -1}})
    finally:
        SESSIONS.active_locks.discard(lock_key)


async def cmd_bid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /bid <amount> <easy|medium|hard> 3x3 Mines Arena."""
    if not allow_command(update):
        return
    user_id = str(update.effective_user.id)
    lock_key = f"bid_cmd_{user_id}"
    if lock_key in SESSIONS.active_locks:
        await safe_reply(update, context, f"⏳ <i>{sc('wait')} — game start ho raha hai.</i>")
        return
    SESSIONS.active_locks.add(lock_key)
    try:
        user = await DB.get_user(update.effective_user)
        args = context.args or []
        if not args:
            await safe_reply(update, context, build_bid_usage_text(user))
            return
        amount = is_valid_int_amount(args[0])
        mode_key = args[1].lower() if len(args) == 2 else ""
        mode = CONFIG["BID_MODES"].get(mode_key)
        if len(args) != 2 or amount is None or not mode:
            await safe_reply(update, context, build_bid_usage_text(user, "Invalid syntax — sahi format follow karein."))
            return
        if amount < CONFIG["BID_MIN_BET"]:
            await safe_reply(update, context, build_bid_usage_text(user, f"Minimum bet ${fmt(CONFIG['BID_MIN_BET'])} hai."))
            return
        if amount > CONFIG["BID_MAX_BET"]:
            await safe_reply(update, context, build_bid_usage_text(user, f"Maximum bet ${fmt(CONFIG['BID_MAX_BET'])} (1 lakh) hai."))
            return
        locked = await DB.users.find_one_and_update(
            {"telegramId": user_id, "balance": {"$gte": amount}},
            {"$inc": {"balance": -amount}},
            return_document=ReturnDocument.AFTER,
        )
        if not locked:
            await safe_reply(update, context, f"『 ❌ <b>{sb('LOW BALANCE')}</b> 』\n{MID_DIV}\n▸ <b>{sc('required')}</b> › <code>${fmt(amount)}</code>\n▸ <b>{sc('balance')}</b> › <code>${fmt(user['balance'])}</code>")
            return
        bombs = random.sample(range(9), k=mode["bombs"])
        game_id = gen_short_id(byte_len=4)
        game = {
            "id": game_id, "userId": user_id, "name": locked["name"], "modeKey": mode_key,
            "modeLabel": mode["label"], "modeIcon": mode["icon"], "bet": amount,
            "step_mult": mode["step_mult"], "bombs": bombs, "safeTotal": 9 - mode["bombs"],
            "opened": [], "active": True, "busy": False,
        }
        SESSIONS.active_mines[game_id] = game
        sent = await safe_reply(update, context, build_mine_board_text(game), build_mine_keyboard(game))
        if sent is None:
            SESSIONS.active_mines.pop(game_id, None)
            await DB.users.update_one({"telegramId": user_id}, {"$inc": {"balance": amount}})
    finally:
        SESSIONS.active_locks.discard(lock_key)


async def cmd_attack(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /attack @user [min_bet] or reply."""
    if not allow_command(update):
        return
    p1_id = str(update.effective_user.id)
    lock_key = f"atk_cmd_{p1_id}"
    if lock_key in SESSIONS.active_locks:
        await safe_reply(update, context, f"⏳ <i>{sc('wait')} — pehla challenge bhej rahe hain.</i>")
        return
    SESSIONS.active_locks.add(lock_key)
    try:
        await cleanup_expired_duels(context.application)
        p1 = await DB.get_user(update.effective_user)
        args = context.args or []
        reply = update.effective_message.reply_to_message
        target: dict[str, Any] | None = None
        raw_amount: str | None = None

        if reply and reply.from_user:
            if reply.from_user.is_bot or str(reply.from_user.id) == ANON_GROUP_ID:
                await safe_reply(update, context, build_attack_usage_text(p1, "Is target par attack nahi kar sakte."))
                return
            target = await DB.get_user(reply.from_user)
            raw_amount = args[0] if args else None
        elif args and args[0].startswith("@"):
            target = await DB.find_user_by_username(args[0])
            if not target:
                await safe_reply(update, context, build_attack_usage_text(p1, "Ye user bot me registered nahi hai. Unke msg par reply karein."))
                return
            raw_amount = args[1] if len(args) > 1 else None
        else:
            await safe_reply(update, context, build_attack_usage_text(p1))
            return

        if target["telegramId"] == p1["telegramId"]:
            await safe_reply(update, context, build_attack_usage_text(p1, "Khud par attack nahi kar sakte."))
            return
        requested_bet = CONFIG["ATTACK_MIN_BAL"]
        if raw_amount is not None:
            parsed = is_valid_int_amount(raw_amount)
            if parsed is None or parsed < CONFIG["ATTACK_MIN_BAL"]:
                await safe_reply(update, context, build_attack_usage_text(p1, f"Minimum attack bet ${fmt(CONFIG['ATTACK_MIN_BAL'])} hai."))
                return
            requested_bet = parsed
        if SESSIONS.find_user_active_duel(p1["telegramId"]):
            await safe_reply(update, context, f"『 ⏳ <b>{sb('BUSY IN DUEL')}</b> 』\n{MID_DIV}\n<i>Aap pehle se ek battle me hain!</i>")
            return
        if SESSIONS.find_user_active_duel(target["telegramId"]):
            await safe_reply(update, context, f"『 ⏳ <b>{sb('RIVAL BUSY')}</b> 』\n{MID_DIV}\n<i>{esc(trim_name(target['name'], 16))} abhi kisi aur duel me busy hain!</i>")
            return
        if p1["balance"] < requested_bet:
            await safe_reply(update, context, f"『 ❌ <b>{sb('LOW BALANCE')}</b> 』\n{MID_DIV}\n▸ <b>{sc('required')}</b> › <code>${fmt(requested_bet)}</code>\n▸ <b>{sc('balance')}</b> › <code>${fmt(p1['balance'])}</code>")
            return
        if target["balance"] < requested_bet:
            await safe_reply(update, context, f"『 ❌ <b>{sb('RIVAL LOW BALANCE')}</b> 』\n{MID_DIV}\n<i>{esc(trim_name(target['name'], 16))} ke paas minimum <code>${fmt(requested_bet)}</code> nahi hain.</i>")
            return
        used = int(p1["daily"].get("attackUsed", 0))
        if used >= CONFIG["ATTACK_DAILY_LIMIT"]:
            await safe_reply(update, context, f"『 🚫 <b>{sb('LIMIT REACHED')}</b> 』\n{MID_DIV}\n▸ <b>{sc('left today')}</b> › <code>0/{CONFIG['ATTACK_DAILY_LIMIT']}</code>\n▸ <b>{sc('reset')}</b> › <code>{get_time_until_midnight_ist()}</code>")
            return

        duel_id = gen_short_id(byte_len=4)
        duel = {
            "id": duel_id, "status": "pending", "created_at": time.monotonic(), "last_action_at": time.monotonic(),
            "chatId": update.effective_chat.id, "msgId": None,
            "p1Id": p1["telegramId"], "p1Name": p1["name"], "p1Username": p1.get("username", ""),
            "p1Level": get_level_info(p1["xp"])["level"], "p1Title": get_display_title(p1),
            "p1Preview": int(p1["balance"] * CONFIG["ATTACK_STEAL_PERCENT"]),
            "p2Id": target["telegramId"], "p2Name": target["name"], "p2Username": target.get("username", ""),
            "p2Level": get_level_info(target["xp"])["level"], "p2Title": get_display_title(target),
            "p2Preview": int(target["balance"] * CONFIG["ATTACK_STEAL_PERCENT"]),
            "minBalRequired": requested_bet, "p1Stake": 0, "p2Stake": 0,
            "round": 1, "turn": 1, "p1Score": 0, "p2Score": 0, "p1Roll": None, "history": [], "rolling": False,
        }
        left_today = max(0, CONFIG["ATTACK_DAILY_LIMIT"] - used)
        markup = kb([[btn(f"✦ ⚔️ {sc('accept')} ✦", f"atk_acc_{duel_id}"), btn(f"✦ 🏳️ {sc('reject')} · -5% ✦", f"atk_dec_{duel_id}")]])
        SESSIONS.active_attacks[duel_id] = duel
        sent = await safe_reply(update, context, build_attack_challenge_card(duel, left_today), markup)
        if sent:
            duel["msgId"] = sent.message_id
        else:
            SESSIONS.active_attacks.pop(duel_id, None)
    finally:
        SESSIONS.active_locks.discard(lock_key)


async def cmd_transfer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /transfer @user <amount> or reply /transfer <amount>."""
    if not allow_command(update):
        return
    sender_id = str(update.effective_user.id)
    lock_key = f"txn_cmd_{sender_id}"
    if lock_key in SESSIONS.active_locks:
        await safe_reply(update, context, f"⏳ <i>{sc('wait')} — pehla transfer ticket ban raha hai.</i>", auto_delete=True)
        return
    SESSIONS.active_locks.add(lock_key)
    try:
        await cleanup_expired_transfers(context.application)
        sender = await DB.get_user(update.effective_user)
        args = context.args or []
        reply = update.effective_message.reply_to_message
        if not args:
            await safe_reply(update, context, build_transfer_usage_text(sender), auto_delete=True)
            return

        receiver: dict[str, Any] | None = None
        raw_amount = ""
        if reply and reply.from_user:
            if reply.from_user.is_bot or str(reply.from_user.id) == ANON_GROUP_ID:
                await safe_reply(update, context, build_transfer_usage_text(sender, "Is account ko transfer nahi kar sakte."), auto_delete=True)
                return
            if len(args) != 1:
                await safe_reply(update, context, build_transfer_usage_text(sender, "Reply karke sirf /transfer [amount] likhein."), auto_delete=True)
                return
            receiver = await DB.get_user(reply.from_user)
            raw_amount = args[0]
        elif args[0].startswith("@"):
            if len(args) != 2:
                await safe_reply(update, context, build_transfer_usage_text(sender, "Sahi format: /transfer @user [amount]"), auto_delete=True)
                return
            receiver = await DB.find_user_by_username(args[0])
            if not receiver:
                await safe_reply(update, context, build_transfer_usage_text(sender, "Ye user bot me registered nahi hai. Unke msg par reply karein."), auto_delete=True)
                return
            raw_amount = args[1]
        else:
            await safe_reply(update, context, build_transfer_usage_text(sender, "Kisi ke msg par reply karein ya @username likhein."), auto_delete=True)
            return

        if receiver["telegramId"] == sender["telegramId"]:
            await safe_reply(update, context, build_transfer_usage_text(sender, "Khud ko transfer nahi kar sakte."), auto_delete=True)
            return
        amount = is_valid_int_amount(raw_amount)
        if amount is None or amount < CONFIG["TRANSFER_MIN_AMOUNT"]:
            await safe_reply(update, context, build_transfer_usage_text(sender, f"Minimum transfer ${fmt(CONFIG['TRANSFER_MIN_AMOUNT'])} hai."), auto_delete=True)
            return
        pending = SESSIONS.find_user_pending_transfer(sender["telegramId"])
        if pending:
            await safe_reply(update, context, f"『 ⏳ <b>{sb('PENDING TRANSFER')}</b> 』\n{MID_DIV}\n<i>Aapka <code>#{pending['id']}</code> abhi pending hai — pehle use Confirm ya Cancel karein.</i>", auto_delete=True)
            return
        if sender["balance"] < amount:
            await safe_reply(update, context, f"『 ❌ <b>{sb('LOW BALANCE')}</b> 』\n{MID_DIV}\n▸ <b>{sc('required')}</b> › <code>${fmt(amount)}</code>\n▸ <b>{sc('balance')}</b> › <code>${fmt(sender['balance'])}</code>", auto_delete=True)
            return

        txn_id = gen_short_id("TX", byte_len=3)
        txn = {
            "id": txn_id, "status": "pending", "created_at": time.monotonic(),
            "chatId": update.effective_chat.id, "msgId": None,
            "senderId": sender["telegramId"], "senderName": sender["name"], "senderUsername": sender.get("username", ""),
            "senderLevel": get_level_info(sender["xp"])["level"], "senderTitle": get_display_title(sender), "senderBalPreview": sender["balance"],
            "receiverId": receiver["telegramId"], "receiverName": receiver["name"], "receiverUsername": receiver.get("username", ""),
            "receiverLevel": get_level_info(receiver["xp"])["level"], "receiverTitle": get_display_title(receiver), "receiverBalPreview": receiver["balance"],
            "amount": amount,
        }
        markup = kb([[btn(f"✦ ✓ {sc('confirm send')} ✦", f"txn_ok_{txn_id}")], [btn(f"✕ {sc('cancel')}", f"txn_no_{txn_id}")]])
        SESSIONS.active_transfers[txn_id] = txn
        sent = await safe_reply(update, context, build_transfer_confirm_card(txn), markup, auto_delete=True)
        if sent:
            txn["msgId"] = sent.message_id
        else:
            SESSIONS.active_transfers.pop(txn_id, None)
    finally:
        SESSIONS.active_locks.discard(lock_key)


async def cmd_store(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /store catalog."""
    if not allow_command(update):
        return
    user = await DB.get_user(update.effective_user)
    text, markup = build_store_main_view(user)
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_auction(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /auction (Coming Soon)."""
    if update.effective_user and not is_anonymous_group_actor(update.effective_user):
        await DB.get_user(update.effective_user)
    text, markup = build_coming_soon_view(f"🏛️ <b>{sb('CARD AUCTION')}</b>", "Live anime card auctions & bidding abhi under construction hain. Baad me naye updates ke saath open honge.")
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_betcard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /betcard (Coming Soon)."""
    if update.effective_user and not is_anonymous_group_actor(update.effective_user):
        await DB.get_user(update.effective_user)
    text, markup = build_coming_soon_view(f"🏛️ <b>{sb('BET CARD')}</b>", "Live anime card auctions & bidding abhi under construction hain. Baad me naye updates ke saath open honge.")
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_trade(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /trade (Coming Soon)."""
    if update.effective_user and not is_anonymous_group_actor(update.effective_user):
        await DB.get_user(update.effective_user)
    text, markup = build_coming_soon_view(f"🛒 <b>{sb('TRADE MARKET')}</b>", "Player-to-player card trading abhi under construction hai. Baad me naye updates ke saath open hoga.")
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_guild(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /guild [create|invite|leave|disband|panel]."""
    if not allow_command(update):
        return
    SESSIONS.cleanup_guild_invites()
    user = await DB.get_user(update.effective_user)
    args = context.args or []
    sub = args[0].lower() if args else ""
    is_private = update.effective_chat.type == ChatType.PRIVATE

    if not is_private and sub in ("", "panel", "create"):
        uname = context.bot.username
        markup = kb([[InlineKeyboardButton(f"✦ 🛡️ {sc('go to anime chat bot')} ✦", url=f"https://t.me/{uname}?start=guild")]]) if uname else None
        await safe_reply(
            update, context,
            f"『 🛡️ <b>{sb('GO TO ANIME CHAT BOT')}</b> 』\n{TOP_DIV}\n"
            "<i>Guild create &amp; manage karne ke liye bot DM me redirect karein.</i>\n"
            f"▸ <b>{sc('dm create')}</b> › <code>/guild create Name</code> <i>(${fmt(CONFIG['GUILD_CREATE_COST'])})</i>",
            markup, auto_delete=True,
        )
        return

    if sub == "create":
        raw_name = re.sub(r"\s+", " ", " ".join(args[1:])).strip()
        if not (2 <= len(raw_name) <= 15):
            await safe_reply(update, context, "❌ Guild naam 2–15 characters ka hona chahiye. Example: <code>/guild create ShadowClan</code>", auto_delete=True)
            return
        if user.get("guildId"):
            await safe_reply(update, context, "❌ Aap pehle se ek guild me hain. Pehle <code>/guild leave</code> karein.", auto_delete=True)
            return
        if await DB.guilds.find_one({"name": re.compile(f"^{re.escape(raw_name)}$", re.IGNORECASE)}):
            await safe_reply(update, context, "❌ Ye guild naam pehle se taken hai.", auto_delete=True)
            return
        charged = await DB.users.find_one_and_update(
            {"telegramId": user["telegramId"], "guildId": None, "balance": {"$gte": CONFIG["GUILD_CREATE_COST"]}},
            {"$inc": {"balance": -CONFIG["GUILD_CREATE_COST"]}},
            return_document=ReturnDocument.AFTER,
        )
        if not charged:
            await safe_reply(update, context, f"❌ Guild banane ke liye <code>${fmt(CONFIG['GUILD_CREATE_COST'])}</code> chahiye (Aapka balance: <code>${fmt(user['balance'])}</code>).", auto_delete=True)
            return
        try:
            res = await DB.guilds.insert_one({
                "name": raw_name, "emoji": "🛡️", "leaderId": user["telegramId"],
                "viceLeaderIds": [], "ownedTitles": ["GT1"], "guildTitleId": "GT1", "level": 1,
                "createdAt": datetime.utcnow(),
            })
        except Exception:
            await DB.users.update_one({"telegramId": user["telegramId"]}, {"$inc": {"balance": CONFIG["GUILD_CREATE_COST"]}})
            await safe_reply(update, context, "❌ Guild create nahi ho saki (duplicate name?). Refunded.", auto_delete=True)
            return
        await DB.users.update_one({"telegramId": user["telegramId"]}, {"$set": {"guildId": res.inserted_id}})
        guild = await DB.find_guild(res.inserted_id)
        if guild:
            text, markup = await build_guild_panel_view(guild, user["telegramId"])
            await safe_reply(update, context, text, markup, auto_delete=True)
        return

    if sub == "invite":
        guild = await DB.find_guild(user.get("guildId"))
        if not guild:
            await safe_reply(update, context, "❌ Aap kisi guild me nahi hain.", auto_delete=True)
            return
        if user["telegramId"] != str(guild["leaderId"]) and user["telegramId"] not in (guild.get("viceLeaderIds") or []):
            await safe_reply(update, context, "❌ Sirf Leader ya Vice-Leader invite bhej sakte hain.", auto_delete=True)
            return
        count = await DB.users.count_documents({"guildId": guild["_id"], **EXCLUDED_USER_FILTER})
        if count >= CONFIG["GUILD_MAX_MEMBERS"]:
            await safe_reply(update, context, f"❌ Guild full hai ({CONFIG['GUILD_MAX_MEMBERS']}/{CONFIG['GUILD_MAX_MEMBERS']}).", auto_delete=True)
            return
        reply = update.effective_message.reply_to_message
        arg = args[1].strip() if len(args) > 1 else ""
        target: dict[str, Any] | None = None
        if reply and reply.from_user and not reply.from_user.is_bot:
            target = await DB.get_user(reply.from_user)
        elif arg.startswith("@"):
            target = await DB.find_user_by_username(arg)
        elif arg.isdigit():
            target = await DB.find_user_by_id(arg)
        if not target:
            await safe_reply(update, context, "Format: <code>/guild invite @username</code> ya <code>/guild invite USER_ID</code> ya reply.", auto_delete=True)
            return
        if target["telegramId"] == user["telegramId"]:
            await safe_reply(update, context, "❌ Khud ko invite nahi kar sakte.", auto_delete=True)
            return
        if target.get("guildId"):
            await safe_reply(update, context, "❌ Ye user pehle se kisi guild me hai.", auto_delete=True)
            return
        inv_id = gen_short_id(byte_len=4)
        SESSIONS.active_guild_invites[inv_id] = {
            "id": inv_id, "guildId": str(guild["_id"]), "guildName": guild["name"],
            "inviterId": user["telegramId"], "targetId": target["telegramId"], "created_at": time.monotonic(),
        }
        markup = kb([[btn(f"✦ ✓ {sc('accept')} ✦", f"gld_inv_ok_{inv_id}"), btn(f"✕ {sc('decline')}", f"gld_inv_no_{inv_id}")]])
        invite_text = (
            f"『 ✉️ <b>{sb('GUILD INVITE')}</b> 』\n{TOP_DIV}\n"
            f"▸ <b>{sc('guild')}</b> › {guild.get('emoji') or '🛡️'} <b>{esc(guild['name'])}</b>\n"
            f"▸ <b>{sc('invited by')}</b> › {esc(user['name'])}\n"
            f"▸ <b>{sc('slots')}</b> › <code>{count}/{CONFIG['GUILD_MAX_MEMBERS']}</code>\n{MID_DIV}\n"
            f"<i>{esc(target['name'])} — join karne ke liye Accept dabayein (5m).</i>"
        )
        try:
            await context.bot.send_message(chat_id=int(target["telegramId"]), text=invite_text, parse_mode=ParseMode.HTML, reply_markup=markup)
        except Exception:
            await safe_reply(update, context, "⚠️ Target ko DM nahi ja saka — user ko bot start karna hoga.", auto_delete=True)
            return
        await safe_reply(update, context, f"✅ Invite bhej diya gaya <b>{esc(target['name'])}</b> ko!", auto_delete=True)
        return

    if sub == "leave":
        guild = await DB.find_guild(user.get("guildId"))
        if not guild:
            await DB.users.update_one({"telegramId": user["telegramId"]}, {"$set": {"guildId": None}})
            await safe_reply(update, context, "❌ Aap kisi guild me nahi hain.", auto_delete=True)
            return
        members = await DB.get_guild_members(guild["_id"])
        if str(guild["leaderId"]) == user["telegramId"]:
            others = [m for m in members if m["telegramId"] != user["telegramId"]]
            if not others:
                await DB.guilds.delete_one({"_id": guild["_id"]})
                await DB.users.update_one({"telegramId": user["telegramId"]}, {"$set": {"guildId": None}})
                await safe_reply(update, context, "🗑️ Aakhiri member ke jaane par guild disband ho gayi.", auto_delete=True)
                return
            next_leader = next((m for m in others if m["telegramId"] in (guild.get("viceLeaderIds") or [])), others[0])
            await DB.guilds.update_one(
                {"_id": guild["_id"]},
                {"$set": {"leaderId": next_leader["telegramId"]}, "$pull": {"viceLeaderIds": next_leader["telegramId"]}},
            )
        await DB.users.update_one({"telegramId": user["telegramId"]}, {"$set": {"guildId": None}})
        await DB.guilds.update_one({"_id": guild["_id"]}, {"$pull": {"viceLeaderIds": user["telegramId"]}})
        await safe_reply(update, context, f"🚪 Aapne <b>{esc(guild['name'])}</b> leave kar di.", auto_delete=True)
        return

    if sub == "disband":
        guild = await DB.find_guild(user.get("guildId"))
        if not guild or str(guild["leaderId"]) != user["telegramId"]:
            await safe_reply(update, context, "❌ Sirf Guild Leader hi guild disband kar sakta hai.", auto_delete=True)
            return
        await DB.users.update_many({"guildId": guild["_id"]}, {"$set": {"guildId": None}})
        await DB.guilds.delete_one({"_id": guild["_id"]})
        await safe_reply(update, context, f"🗑️ Guild <b>{esc(guild['name'])}</b> disband ho gayi.", auto_delete=True)
        return

    guild = await DB.find_guild(user.get("guildId"))
    if not guild:
        await safe_reply(
            update, context,
            f"『 🛡️ <b>{sb('GUILD SYSTEM')}</b> 』\n{TOP_DIV}\n<i>Aap abhi kisi guild me nahi hain.</i>\n"
            f"▸ <b>{sc('create')}</b> › <code>/guild create Name</code> <i>(${fmt(CONFIG['GUILD_CREATE_COST'])})</i>\n"
            f"▸ <b>{sc('max members')}</b> › <code>{CONFIG['GUILD_MAX_MEMBERS']}</code>",
            auto_delete=True,
        )
        return
    text, markup = await build_guild_panel_view(guild, user["telegramId"])
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_gift(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner-only /gift command to grant unlimited balance (0% tax)."""
    if not update.effective_user or not SETTINGS.is_owner(update.effective_user.id):
        return
    args = context.args or []
    reply = update.effective_message.reply_to_message
    target: dict[str, Any] | None = None
    raw_amount = ""

    if reply and reply.from_user:
        if reply.from_user.is_bot or str(reply.from_user.id) == ANON_GROUP_ID:
            await safe_reply(update, context, "❌ Bot ya anonymous group ko gift nahi kar sakte.", auto_delete=True)
            return
        target = await DB.get_user(reply.from_user)
        raw_amount = args[0] if args else ""
    elif len(args) >= 2 and args[0].startswith("@"):
        target = await DB.find_user_by_username(args[0])
        raw_amount = args[1]
    elif len(args) >= 2 and args[0].isdigit():
        if args[0] == ANON_GROUP_ID:
            await safe_reply(update, context, "❌ Anonymous group ID ko gift nahi kar sakte.", auto_delete=True)
            return
        target = await DB.find_user_by_id(args[0])
        raw_amount = args[1]
    else:
        await safe_reply(
            update, context,
            f"『 ✦ 🎁 <b>{sb('OWNER GIFT')}</b> ✦ 』\n{TOP_DIV}\n"
            f"▸ {sc('reply')}: <code>/gift 50000</code>\n"
            f"▸ {sc('user')}: <code>/gift @username 50000</code>\n"
            f"▸ {sc('id')}: <code>/gift 123456789 50000</code>",
            auto_delete=True,
        )
        return

    if not target:
        await safe_reply(update, context, "❌ Ye user bot me registered nahi hai.", auto_delete=True)
        return
    amount = is_valid_int_amount(raw_amount)
    if amount is None or amount <= 0:
        await safe_reply(update, context, "❌ Valid positive amount likhein.", auto_delete=True)
        return
    updated = await DB.users.find_one_and_update(
        {"telegramId": target["telegramId"]},
        {"$inc": {"balance": amount}},
        return_document=ReturnDocument.AFTER,
    )
    ts = get_timestamp_ist()
    try:
        await context.bot.send_message(
            chat_id=int(updated["telegramId"]),
            text=(
                f"『 ✦ 🎁 <b>{sb('GIFT RECEIVED')}</b> ✦ 』\n{TOP_DIV}\n"
                f"▸ <b>{sc('amount')}</b> › <b>+${fmt(amount)}</b> · <i>Free (0%)</i>\n"
                f"▸ <b>{sc('new bal')}</b> › <b>${fmt(updated['balance'])}</b>\n{MID_DIV}\n<i>{ts} · Aniverse Arena</i>"
            ),
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass
    await safe_reply(
        update, context,
        f"『 ✦ 🎁 <b>{sb('GIFT SENT')}</b> ✦ 』\n{TOP_DIV}\n"
        f"▸ <b>{sc('recipient')}</b> › <b>{esc(trim_name(updated['name'], 16))}</b> <code>(#{updated['telegramId']})</code>\n"
        f"▸ <b>{sc('amount')}</b> › <b>+${fmt(amount)}</b> · <i>Free (0%)</i>\n"
        f"▸ <b>{sc('new bal')}</b> › <b>${fmt(updated['balance'])}</b>\n{MID_DIV}\n<i>{ts} · Aniverse Arena</i>",
        auto_delete=True,
    )


async def handle_group_text_xp(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Award +10 XP and count daily/weekly messages on group chat activity."""
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not msg or not user or not chat or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return
    if not msg.text or msg.text.startswith("/") or is_anonymous_group_actor(user):
        return
    uid = str(user.id)
    if not SESSIONS.xp_limiter.allow(uid):
        return
    today = get_today_ist()
    this_week = get_week_key_ist()
    await DB.get_user(user)
    await DB.users.update_one(
        {"telegramId": uid, "daily.date": today, "weekly.weekKey": this_week},
        {"$inc": {"daily.msgs": 1, "weekly.msgs": 1, "xp": CONFIG["XP"]["MSG"]}},
    )


# ============================================================================
# 9. CALLBACK QUERY ROUTER
# ============================================================================

async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Dispatch all inline button callbacks to their dedicated async handlers."""
    query = update.callback_query
    if query is None or query.data is None:
        return
    data = query.data
    tg_user = update.effective_user
    if tg_user is None:
        return

    # --- Dashboard / Profile / Leaderboard / Guide / Checkin ---
    if m := re.fullmatch(r"ref_start_(\d+)", data):
        if str(tg_user.id) != m.group(1):
            await safe_answer(query, "Apna khud ka /start open karein!", show_alert=True)
            return
        user = await DB.get_user(tg_user)
        text, markup = await build_start_view(user, context.bot.username)
        await safe_edit(update, context, text, markup)
        return

    if data == "act_rank":
        if is_anonymous_group_actor(tg_user):
            await safe_answer(query, "Anonymous group profile supported nahi hai.", show_alert=True)
            return
        user = await DB.get_user(tg_user)
        await safe_answer(query)
        await send_rank_card(update, context, user)
        return

    if m := re.fullmatch(r"ref_rank_(\d+)", data):
        user = await DB.find_user_by_id(m.group(1))
        if not user:
            await safe_answer(query, "User not found.", show_alert=True)
            return
        text, markup = await build_rank_view(user)
        await safe_edit(update, context, text, markup)
        return

    if m := re.fullmatch(r"rank_cards_(\d+)", data):
        user = await DB.users.find_one({"telegramId": m.group(1)})
        if not user:
            await safe_answer(query, "User not found.", show_alert=True)
            return
        listed = await DB.trades.count_documents({"sellerId": m.group(1)})
        SESSIONS.auto_delete.touch_query(context.application, update)
        await safe_answer(query)
        counts: dict[str, int] = {}
        for cid in user.get("cards") or []:
            counts[cid] = counts.get(cid, 0) + 1
        lines: list[str] = []
        for cid, qty in counts.items():
            card = find_card(cid)
            q_tag = f" <b>x{qty}</b>" if qty > 1 else ""
            if card:
                lines.append(f"{card['emoji']} <b>{esc(card['name'])}</b> (<code>{card['id']}</code>){q_tag}\n   <i>{esc(card['anime'])} · ⭐ {card['rarity']}</i>")
            else:
                lines.append(f"🃏 <code>{esc(cid)}</code>{q_tag}")
        card_body = "\n".join(lines) if lines else "<i>Abhi koi card own nahi kiya hai. /auction &amp; /trade jald aa rahe hain!</i>"
        trade_note = f"\n🛒 <i>In Trade Market: {listed} listed</i>\n" if listed else "\n"
        await safe_reply(
            update, context,
            f"🃏 <b>{esc(sb((user.get('name') or 'PLAYER').upper()))} — {sc('cards')} ({len(user.get('cards') or [])})</b>\n"
            f"{MID_DIV}\n{card_body}{trade_note}{MID_DIV}\n<i>Trade Market:</i> <b>{sc('coming soon')}</b>",
            auto_delete=True, reply_to_msg=False,
        )
        return

    if data == "act_lb":
        if not is_anonymous_group_actor(tg_user):
            await DB.get_user(tg_user)
        SESSIONS.auto_delete.touch_query(context.application, update)
        await safe_answer(query)
        text, markup = await build_leaderboard_view(1, tg_user.id)
        await safe_reply(update, context, text, markup, auto_delete=True, reply_to_msg=False)
        return

    if data == "ref_lb" or re.fullmatch(r"lb_p_([123])", data):
        page = 1 if data == "ref_lb" else int(data.rsplit("_", 1)[1])
        if not is_anonymous_group_actor(tg_user):
            await DB.get_user(tg_user)
        text, markup = await build_leaderboard_view(page, tg_user.id)
        await safe_edit(update, context, text, markup, f"Page {page}/3 · Live")
        return

    if data == "act_checkin":
        if is_anonymous_group_actor(tg_user):
            await safe_answer(query, "Anonymous group supported nahi hai.")
            return
        SESSIONS.auto_delete.touch_query(context.application, update)
        ok, text, markup, next_in = await handle_checkin_logic(tg_user)
        await safe_answer(query, f"✅ +${fmt(CONFIG['CHECKIN_REWARD'])} & +{CONFIG['XP']['CHECKIN']} XP added!" if ok else f"⏳ Already claimed! Next in {next_in}", show_alert=True)
        if ok:
            await safe_reply(update, context, text, markup, auto_delete=True, reply_to_msg=False)
        return

    if data == "act_guide":
        SESSIONS.auto_delete.touch_query(context.application, update)
        await safe_answer(query)
        text, markup = build_guide_view(1)
        await safe_reply(update, context, text, markup, auto_delete=True, reply_to_msg=False)
        return

    if m := re.fullmatch(r"gd_p_([1234])", data):
        page = int(m.group(1))
        text, markup = build_guide_view(page)
        await safe_edit(update, context, text, markup, f"Guide · Page {page}/4")
        return

    # --- Coming Soon (Auction / Trade) ---
    if data in ("act_auction", "ref_auction", "act_trade", "ref_trade"):
        is_trade = "trade" in data
        title = f"🛒 <b>{sb('TRADE MARKET')}</b>" if is_trade else f"🏛️ <b>{sb('CARD AUCTION')}</b>"
        desc = "Player-to-player card trading abhi under construction hai." if is_trade else "Live anime card auctions & bidding abhi under construction hain."
        text, markup = build_coming_soon_view(title, desc)
        if data.startswith("ref_"):
            await safe_edit(update, context, text, markup, "⏳ Coming Soon")
        else:
            SESSIONS.auto_delete.touch_query(context.application, update)
            await safe_answer(query, "⏳ Coming Soon!")
            await safe_reply(update, context, text, markup, auto_delete=True, reply_to_msg=False)
        return

    if re.fullmatch(r"trd_buy_T\d+", data):
        SESSIONS.auto_delete.touch_query(context.application, update)
        await safe_answer(query, "⏳ Trade Market Coming Soon!", show_alert=True)
        return

    # --- Games: Jackpot, Quiz, Mines (/bid), Attack ---
    if m := re.fullmatch(r"jp_again_(\d+)", data):
        if str(tg_user.id) != m.group(1):
            await safe_answer(query, "Apna khud ka /jackpot start karein!", show_alert=True)
            return
        await run_jackpot_spin(update, context)
        return

    if data == "act_open_quiz":
        if is_anonymous_group_actor(tg_user):
            await safe_answer(query, "Anonymous group supported nahi hai.")
            return
        user = await DB.get_user(tg_user)
        await safe_answer(query)
        await safe_reply(update, context, build_quiz_syntax_text(user), reply_to_msg=False)
        return

    if m := re.fullmatch(r"qz_ans_([A-Za-z0-9]+)_(\d)", data):
        await _cb_quiz_answer(update, context, m.group(1), int(m.group(2)))
        return

    if data == "act_open_bid":
        if is_anonymous_group_actor(tg_user):
            await safe_answer(query, "Anonymous group supported nahi hai.")
            return
        user = await DB.get_user(tg_user)
        await safe_answer(query)
        await safe_reply(update, context, build_bid_usage_text(user), reply_to_msg=False)
        return

    if m := re.fullmatch(r"bid_c_([A-Za-z0-9]+)_(\d)", data):
        await _cb_bid_cell(update, context, m.group(1), int(m.group(2)))
        return

    if m := re.fullmatch(r"bid_out_([A-Za-z0-9]+)", data):
        await _cb_bid_cashout(update, context, m.group(1))
        return

    if m := re.fullmatch(r"atk_dec_([A-Za-z0-9]+)", data):
        await _cb_attack_decline(update, context, m.group(1))
        return

    if m := re.fullmatch(r"atk_acc_([A-Za-z0-9]+)", data):
        await _cb_attack_accept(update, context, m.group(1))
        return

    if m := re.fullmatch(r"atk_roll_([A-Za-z0-9]+)", data):
        await _cb_attack_roll(update, context, m.group(1))
        return

    # --- Transfer ---
    if m := re.fullmatch(r"txn_no_(TX[A-Z0-9]+)", data):
        await _cb_transfer_cancel(update, context, m.group(1))
        return

    if m := re.fullmatch(r"txn_ok_(TX[A-Z0-9]+)", data):
        await _cb_transfer_confirm(update, context, m.group(1))
        return

    # --- Store ---
    if data in ("act_store", "st_home"):
        if is_anonymous_group_actor(tg_user):
            await safe_answer(query, "Anonymous group supported nahi hai.")
            return
        user = await DB.get_user(tg_user)
        text, markup = build_store_main_view(user)
        if data == "act_store":
            SESSIONS.auto_delete.touch_query(context.application, update)
            await safe_answer(query)
            await safe_reply(update, context, text, markup, auto_delete=True, reply_to_msg=False)
        else:
            await safe_edit(update, context, text, markup, "Store updated")
        return

    if m := re.fullmatch(r"st_cat_(titles|artifacts|auras|passes)", data):
        user = await DB.get_user(tg_user)
        text, markup = build_store_category_view(m.group(1), user)
        await safe_edit(update, context, text, markup, STORE_CATEGORIES[m.group(1)]["title"])
        return

    if m := re.fullmatch(r"st_itm_(titles|artifacts|auras|passes)_([A-Z]\d+)", data):
        user = await DB.get_user(tg_user)
        text, markup = build_store_item_view(m.group(1), m.group(2), user)
        await safe_edit(update, context, text, markup, "Item details")
        return

    if m := re.fullmatch(r"st_eq_(T\d+)", data):
        await _cb_store_equip(update, context, m.group(1))
        return

    if m := re.fullmatch(r"st_buy_(titles|artifacts|auras|passes)_([A-Z]\d+)", data):
        await _cb_store_buy(update, context, m.group(1), m.group(2))
        return

    # --- Guild ---
    if data == "gld_noop":
        await safe_answer(query)
        return

    await _cb_guild_router(update, context, data)


async def _cb_quiz_answer(update: Update, context: ContextTypes.DEFAULT_TYPE, qz_id: str, chosen: int) -> None:
    query = update.callback_query
    quiz = SESSIONS.active_quizzes.get(qz_id)
    if not quiz or quiz["answered"]:
        await safe_answer(query, "Ye question khatam ho chuka hai.")
        return
    if str(update.effective_user.id) != quiz["userId"]:
        await safe_answer(query, "Ye kisi aur player ka quiz hai!", show_alert=True)
        return
    quiz["answered"] = True
    SESSIONS.active_quizzes.pop(qz_id, None)
    is_right = chosen == quiz["correctIndex"]
    xp_gain = CONFIG["XP"]["GAME_WIN"] if is_right else CONFIG["XP"]["GAME_PLAY"]
    if is_right:
        updated = await DB.users.find_one_and_update(
            {"telegramId": quiz["userId"]},
            {"$inc": {"balance": quiz["payout"], "wins": 1, "xp": xp_gain}},
            return_document=ReturnDocument.AFTER,
        )
    else:
        updated, _ = await asyncio.gather(
            DB.users.find_one_and_update(
                {"telegramId": quiz["userId"]},
                {"$inc": {"losses": 1, "xp": xp_gain}},
                return_document=ReturnDocument.AFTER,
            ),
            DB.add_to_vault(quiz["bet"]),
        )
    before_lv = get_level_info(updated["xp"] - xp_gain)
    lv = get_level_info(updated["xp"])
    left = max(0, CONFIG["QUIZ_DAILY_LIMIT"] - updated["daily"]["quizUsed"])
    lvl_up = f"\n🎉 <b>{sc('level up')}</b> › Lv. {before_lv['level']} → <b>Lv. {lv['level']}</b>" if lv["level"] > before_lv["level"] else ""
    markup = kb([[btn(f"✦ 👤 {sc('profile')} ✦", "act_rank"), btn(f"✦ 🏆 {sc('top')} ✦", "act_lb")]])
    if is_right:
        await safe_answer(query, f"✅ Correct! +${fmt(quiz['payout'])} ({quiz['mult']}x)", show_alert=True)
        text = (
            f"● ✅ <b>{sb('SAHI JAWAAB')}</b>\n{TOP_DIV}\n"
            f"➤ <b>{sc('bet')}</b> › <code>${fmt(quiz['bet'])}</code> → <b>${fmt(quiz['payout'])}</b> <i>({quiz['mult']}x)</i>\n"
            f"➤ <b>{sc('bonus xp')}</b> › <code>+{xp_gain} XP</code>\n"
            f"➤ <b>{sc('balance')}</b> › <code>${fmt(updated['balance'])}</code> · Lv.{lv['level']}{lvl_up}\n"
            f"➤ <b>{sc('left today')}</b> › <code>{left}/{CONFIG['QUIZ_DAILY_LIMIT']}</code>\n{MID_DIV}\n"
            f"<i>Next: <code>/quiz easy 1000</code> · {get_timestamp_ist()}</i>"
        )
    else:
        await safe_answer(query, f"❌ Galat jawaab! (-${fmt(quiz['bet'])})", show_alert=True)
        text = (
            f"● ❌ <b>{sb('GALAT JAWAAB')}</b>\n{TOP_DIV}\n"
            f"✔️ <b>{sc('answer')}</b> › <b>{esc(quiz['correctText'])}</b>\n"
            f"➤ <b>{sc('lost bet')}</b> › <code>-${fmt(quiz['bet'])}</code> <i>(Vault)</i>\n"
            f"➤ <b>{sc('bonus xp')}</b> › <code>+{xp_gain} XP</code>\n"
            f"➤ <b>{sc('balance')}</b> › <code>${fmt(updated['balance'])}</code> · Lv.{lv['level']}{lvl_up}\n"
            f"➤ <b>{sc('left today')}</b> › <code>{left}/{CONFIG['QUIZ_DAILY_LIMIT']}</code>\n{MID_DIV}\n"
            f"<i>Next: <code>/quiz easy 1000</code> · {get_timestamp_ist()}</i>"
        )
    await safe_edit(update, context, text, markup, toast="", touch_auto_delete=False)


async def _cb_bid_cell(update: Update, context: ContextTypes.DEFAULT_TYPE, game_id: str, idx: int) -> None:
    query = update.callback_query
    game = SESSIONS.active_mines.get(game_id)
    if not game or not game["active"]:
        await safe_answer(query, "Ye game band ho chuka hai.")
        return
    if game["busy"]:
        await safe_answer(query, "⏳ Wait karein...")
        return
    if str(update.effective_user.id) != game["userId"]:
        await safe_answer(query, "Ye game kisi aur player ka hai!", show_alert=True)
        return
    if idx in game["opened"]:
        await safe_answer(query, "Ye tile pehle se khula hai!")
        return
    game["busy"] = True
    try:
        if idx in game["bombs"]:
            game["active"] = False
            SESSIONS.active_mines.pop(game_id, None)
            updated, _ = await asyncio.gather(
                DB.users.find_one_and_update(
                    {"telegramId": game["userId"]},
                    {"$inc": {"losses": 1, "bidLosses": 1, "xp": CONFIG["XP"]["GAME_PLAY"]}},
                    return_document=ReturnDocument.AFTER,
                ),
                DB.add_to_vault(game["bet"]),
            )
            await safe_answer(query, "💥 BOOM! Bomb par click ho gaya!", show_alert=True)
            text = (
                f"『 💥 <b>{sb('BOOM · GAME OVER')}</b> 』\n{TOP_DIV}\n"
                f"<b>{esc(trim_name(game['name'], 14))}</b> · {game['modeIcon']} <i>{game['modeLabel']}</i>\n"
                f"<blockquote>▸ <b>{sc('lost stake')}</b> › <code>-${fmt(game['bet'])}</code> <i>(→ Vault)</i>\n"
                f"▸ <b>{sc('cleared')}</b> › <code>{len(game['opened'])}/{game['safeTotal']}</code>\n"
                f"▸ <b>{sc('bonus xp')}</b> › <code>+{CONFIG['XP']['GAME_PLAY']} XP</code></blockquote>\n{MID_DIV}\n"
                f"▸ <b>{sc('balance')}</b> › <code>${fmt(updated['balance'])}</code>\n"
                f"<i>Again: <code>/bid {game['bet']} {game['modeKey']}</code></i>"
            )
            await safe_edit(update, context, text, build_mine_keyboard(game, reveal_all=True), toast="", touch_auto_delete=False)
            return

        game["opened"].append(idx)
        mult, payout = calc_bid_multiplier(game), calc_bid_payout(game)
        if len(game["opened"]) == game["safeTotal"]:
            game["active"] = False
            SESSIONS.active_mines.pop(game_id, None)
            updated = await DB.users.find_one_and_update(
                {"telegramId": game["userId"]},
                {"$inc": {"balance": payout, "wins": 1, "bidWins": 1, "xp": CONFIG["XP"]["GAME_WIN"]}},
                return_document=ReturnDocument.AFTER,
            )
            await safe_answer(query, f"🏆 ALL CLEAR! Won ${fmt(payout)} ({mult:.1f}×)", show_alert=True)
            text = (
                f"『 🏆 <b>{sb('PERFECT CLEAR')}</b> 』\n{TOP_DIV}\n"
                f"<b>{esc(trim_name(game['name'], 14))}</b> · {game['modeIcon']} <i>{game['modeLabel']}</i>\n"
                f"<blockquote>▸ <b>{sc('stake')}</b> › <code>${fmt(game['bet'])}</code> → <b>{mult:.1f}×</b>\n"
                f"▸ <b>{sc('auto cashout')}</b> › <code>+${fmt(payout)}</code>\n"
                f"▸ <b>{sc('bonus xp')}</b> › <code>+{CONFIG['XP']['GAME_WIN']} XP</code></blockquote>\n{MID_DIV}\n"
                f"▸ <b>{sc('balance')}</b> › <code>${fmt(updated['balance'])}</code>\n"
                f"<i>Again: <code>/bid {game['bet']} {game['modeKey']}</code></i>"
            )
            await safe_edit(update, context, text, build_mine_keyboard(game, reveal_all=True), toast="", touch_auto_delete=False)
            return
        await safe_edit(update, context, build_mine_board_text(game), build_mine_keyboard(game), toast=f"💎 {mult:.1f}× · ${fmt(payout)}", touch_auto_delete=False)
    finally:
        game["busy"] = False


async def _cb_bid_cashout(update: Update, context: ContextTypes.DEFAULT_TYPE, game_id: str) -> None:
    query = update.callback_query
    game = SESSIONS.active_mines.get(game_id)
    if not game or not game["active"]:
        await safe_answer(query, "Game already ended.")
        return
    if game["busy"]:
        await safe_answer(query, "⏳ Wait karein...")
        return
    if str(update.effective_user.id) != game["userId"]:
        await safe_answer(query, "Ye game kisi aur player ka hai!", show_alert=True)
        return
    if not game["opened"]:
        await safe_answer(query, "Kam se kam 1 safe tile kholein pehle!", show_alert=True)
        return
    game["busy"] = True
    game["active"] = False
    SESSIONS.active_mines.pop(game_id, None)
    try:
        mult, payout = calc_bid_multiplier(game), calc_bid_payout(game)
        updated = await DB.users.find_one_and_update(
            {"telegramId": game["userId"]},
            {"$inc": {"balance": payout, "wins": 1, "bidWins": 1, "xp": CONFIG["XP"]["GAME_WIN"]}},
            return_document=ReturnDocument.AFTER,
        )
        await safe_answer(query, f"💸 Cashed out ${fmt(payout)} ({mult:.1f}×)!", show_alert=True)
        text = (
            f"『 ✅ <b>{sb('CASHOUT LOCKED')}</b> 』\n{TOP_DIV}\n"
            f"<b>{esc(trim_name(game['name'], 14))}</b> · {game['modeIcon']} <i>{game['modeLabel']}</i>\n"
            f"<blockquote>▸ <b>{sc('stake')}</b> › <code>${fmt(game['bet'])}</code> → <b>{mult:.1f}×</b>\n"
            f"▸ <b>{sc('payout')}</b> › <code>+${fmt(payout)}</code>\n"
            f"▸ <b>{sc('gems')}</b> › <code>{len(game['opened'])}/{game['safeTotal']}</code> · <code>+{CONFIG['XP']['GAME_WIN']} XP</code></blockquote>\n{MID_DIV}\n"
            f"▸ <b>{sc('balance')}</b> › <code>${fmt(updated['balance'])}</code>\n"
            f"<i>Again: <code>/bid {game['bet']} {game['modeKey']}</code></i>"
        )
        await safe_edit(update, context, text, build_mine_keyboard(game, reveal_all=True), toast="", touch_auto_delete=False)
    finally:
        game["busy"] = False


async def _cb_attack_decline(update: Update, context: ContextTypes.DEFAULT_TYPE, duel_id: str) -> None:
    query = update.callback_query
    await cleanup_expired_duels(context.application)
    duel = SESSIONS.active_attacks.get(duel_id)
    if not duel or duel["status"] != "pending":
        await safe_answer(query, "Duel expire ya khatam ho chuka hai.", show_alert=True)
        return
    if str(update.effective_user.id) != duel["p2Id"]:
        await safe_answer(query, f"Sirf {trim_name(duel['p2Name'], 14)} hi reject kar sakte hain!", show_alert=True)
        return
    duel["status"] = "rejecting"
    SESSIONS.active_attacks.pop(duel_id, None)
    penalty = 0
    updated_def: dict[str, Any] | None = None
    for _ in range(2):
        fresh = await DB.find_user_by_id(duel["p2Id"])
        if not fresh:
            break
        calc = int(max(0, fresh["balance"]) * CONFIG["ATTACK_REJECT_PENALTY"])
        if calc <= 0:
            updated_def = fresh
            break
        res = await DB.users.find_one_and_update(
            {"telegramId": duel["p2Id"], "balance": {"$gte": calc}},
            {"$inc": {"balance": -calc}},
            return_document=ReturnDocument.AFTER,
        )
        if res:
            penalty, updated_def = calc, res
            break
    await DB.add_to_vault(penalty)
    await safe_answer(query, f"🏳️ Rejected! -${fmt(penalty)} (5% penalty)" if penalty > 0 else "🏳️ Duel rejected!", show_alert=True)
    text = (
        f"『 🏳️ <b>{sb('DUEL REJECTED')}</b> 』\n{TOP_DIV}\n"
        f"<i>{esc(trim_name(duel['p2Name'], 16))} ne duel reject kiya — limit count nahi laga.</i>\n"
        f"▸ <b>{sc('penalty')}</b> › <code>-${fmt(penalty)}</code> <i>(5% → Vault)</i>\n"
        f"▸ <b>{sc('balance')}</b> › <code>${fmt((updated_def or {}).get('balance', 0))}</code>"
    )
    await safe_edit(update, context, text, toast="", touch_auto_delete=False)


async def _cb_attack_accept(update: Update, context: ContextTypes.DEFAULT_TYPE, duel_id: str) -> None:
    query = update.callback_query
    await cleanup_expired_duels(context.application)
    duel = SESSIONS.active_attacks.get(duel_id)
    if not duel or duel["status"] != "pending":
        await safe_answer(query, "Duel expire ya khatam ho chuka hai.", show_alert=True)
        return
    if str(update.effective_user.id) != duel["p2Id"]:
        await safe_answer(query, f"Sirf {trim_name(duel['p2Name'], 14)} hi duel accept kar sakte hain!", show_alert=True)
        return
    duel["status"] = "locking"
    try:
        p1_f, p2_f = await asyncio.gather(DB.find_user_by_id(duel["p1Id"]), DB.find_user_by_id(duel["p2Id"]))
        if not p1_f or not p2_f or p1_f["balance"] < duel["minBalRequired"] or p2_f["balance"] < duel["minBalRequired"]:
            SESSIONS.active_attacks.pop(duel_id, None)
            await safe_answer(query, f"Balance ${fmt(duel['minBalRequired'])} se kam ho gaya!", show_alert=True)
            await safe_edit(update, context, f"『 ❌ <b>{sb('DUEL CANCELLED')}</b> 』\n{MID_DIV}\n<i>Minimum <code>${fmt(duel['minBalRequired'])}</code> balance requirement poori nahi hui.</i>", toast="", touch_auto_delete=False)
            return

        today = get_today_ist()
        if (p1_f.get("daily") or {}).get("date") != today:
            await DB.users.update_one({"telegramId": duel["p1Id"]}, {"$set": {"daily": fresh_daily_doc(today)}})

        counted_p1 = await DB.users.find_one_and_update(
            {"telegramId": duel["p1Id"], "daily.date": today, "daily.attackUsed": {"$lt": CONFIG["ATTACK_DAILY_LIMIT"]}},
            {"$inc": {"daily.attackUsed": 1}},
            return_document=ReturnDocument.AFTER,
        )
        if not counted_p1:
            SESSIONS.active_attacks.pop(duel_id, None)
            await safe_answer(query, "Challenger ki daily attack limit poori ho gayi!", show_alert=True)
            await safe_edit(update, context, f"『 🚫 <b>{sb('LIMIT REACHED')}</b> 』", toast="", touch_auto_delete=False)
            return

        p1_stake = int(p1_f["balance"] * CONFIG["ATTACK_STEAL_PERCENT"])
        p2_stake = int(p2_f["balance"] * CONFIG["ATTACK_STEAL_PERCENT"])
        p1_locked = await DB.users.find_one_and_update(
            {"telegramId": duel["p1Id"], "balance": {"$gte": p1_stake}},
            {"$inc": {"balance": -p1_stake}},
            return_document=ReturnDocument.AFTER,
        )
        if not p1_locked:
            await DB.users.update_one({"telegramId": duel["p1Id"], "daily.attackUsed": {"$gt": 0}}, {"$inc": {"daily.attackUsed": -1}})
            SESSIONS.active_attacks.pop(duel_id, None)
            await safe_edit(update, context, f"『 ❌ <b>{sb('DUEL CANCELLED')}</b> 』\n{MID_DIV}\n<i>Challenger ka balance kam pad gaya!</i>", toast="", touch_auto_delete=False)
            return
        p2_locked = await DB.users.find_one_and_update(
            {"telegramId": duel["p2Id"], "balance": {"$gte": p2_stake}},
            {"$inc": {"balance": -p2_stake}},
            return_document=ReturnDocument.AFTER,
        )
        if not p2_locked:
            await asyncio.gather(
                DB.users.update_one({"telegramId": duel["p1Id"]}, {"$inc": {"balance": p1_stake}}),
                DB.users.update_one({"telegramId": duel["p1Id"], "daily.attackUsed": {"$gt": 0}}, {"$inc": {"daily.attackUsed": -1}}),
            )
            SESSIONS.active_attacks.pop(duel_id, None)
            await safe_edit(update, context, f"『 ❌ <b>{sb('DUEL CANCELLED')}</b> 』\n{MID_DIV}\n<i>Rival ka balance kam pad gaya!</i>", toast="", touch_auto_delete=False)
            return

        duel.update({"p1Name": p1_locked["name"], "p2Name": p2_locked["name"], "p1Stake": p1_stake, "p2Stake": p2_stake, "status": "playing", "last_action_at": time.monotonic()})
        markup = kb([[btn(f"✦ 🎲 {sc('roll')} · {trim_name(duel['p1Name'], 12)} ✦", f"atk_roll_{duel_id}")]])
        await safe_edit(update, context, build_attack_board(duel), markup, toast="⚔️ Duel Accepted — Round 1 Started!", touch_auto_delete=False)
    except Exception:
        if duel["status"] == "locking":
            duel["status"] = "pending"
        raise


async def _cb_attack_roll(update: Update, context: ContextTypes.DEFAULT_TYPE, duel_id: str) -> None:
    query = update.callback_query
    duel = SESSIONS.active_attacks.get(duel_id)
    if not duel or duel["status"] != "playing":
        await safe_answer(query, "Duel khatam ho chuka hai.", show_alert=True)
        return
    if duel.get("rolling"):
        await safe_answer(query, "⏳ Dice roll ho raha hai, wait karein...")
        return
    expected_id = duel["p1Id"] if duel["turn"] == 1 else duel["p2Id"]
    if str(update.effective_user.id) != expected_id:
        await safe_answer(query, "Abhi aapki turn nahi hai!", show_alert=True)
        return
    duel["rolling"] = True
    duel["last_action_at"] = time.monotonic()
    await safe_answer(query, "🎲 Dice rolling...")
    try:
        dice_msg = await context.bot.send_dice(chat_id=duel["chatId"], reply_to_message_id=duel.get("msgId"))
        val = dice_msg.dice.value if dice_msg.dice else random.randint(1, 6)
        await asyncio.sleep(3.0)
        duel["last_action_at"] = time.monotonic()

        if duel["turn"] == 1:
            duel["p1Roll"], duel["turn"], duel["rolling"] = val, 2, False
            markup = kb([[btn(f"✦ 🎲 {sc('roll')} · {trim_name(duel['p2Name'], 12)} ✦", f"atk_roll_{duel_id}")]])
            await safe_edit(update, context, build_attack_board(duel), markup, toast="", touch_auto_delete=False)
            return

        p1_v, p2_v = duel["p1Roll"], val
        if p1_v > p2_v:
            duel["p1Score"] += 1
            win_lbl = f"<b>{esc(trim_name(duel['p1Name'], 10))}</b>"
        elif p2_v > p1_v:
            duel["p2Score"] += 1
            win_lbl = f"<b>{esc(trim_name(duel['p2Name'], 10))}</b>"
        else:
            win_lbl = f"<i>{sc('tie')}</i>"
        duel["history"].append(f"<code>R{duel['round']}</code> · {p1_v} ▸ {p2_v} · {win_lbl}")
        duel["p1Roll"] = None

        if duel["round"] >= 5 and duel["p1Score"] != duel["p2Score"]:
            duel["status"] = "finishing"
            SESSIONS.active_attacks.pop(duel_id, None)
            p1_won = duel["p1Score"] > duel["p2Score"]
            w_id, l_id = (duel["p1Id"], duel["p2Id"]) if p1_won else (duel["p2Id"], duel["p1Id"])
            w_name, l_name = (duel["p1Name"], duel["p2Name"]) if p1_won else (duel["p2Name"], duel["p1Name"])
            w_score, l_score = (duel["p1Score"], duel["p2Score"]) if p1_won else (duel["p2Score"], duel["p1Score"])
            refund, stolen = (duel["p1Stake"], duel["p2Stake"]) if p1_won else (duel["p2Stake"], duel["p1Stake"])

            w_user, l_user = await asyncio.gather(
                DB.users.find_one_and_update({"telegramId": w_id}, {"$inc": {"balance": refund + stolen, "wins": 1, "attackWins": 1, "xp": CONFIG["XP"]["GAME_WIN"]}}, return_document=ReturnDocument.AFTER),
                DB.users.find_one_and_update({"telegramId": l_id}, {"$inc": {"losses": 1, "attackLosses": 1, "xp": CONFIG["XP"]["GAME_PLAY"]}}, return_document=ReturnDocument.AFTER),
            )
            w_before, w_lv, l_lv = get_level_info(w_user["xp"] - CONFIG["XP"]["GAME_WIN"]), get_level_info(w_user["xp"]), get_level_info(l_user["xp"])
            lvl_up = " <i>(Lv Up!)</i>" if w_lv["level"] > w_before["level"] else ""
            text = (
                f"『 🏆 <b>{sb('CLASH VICTORY')}</b> 』\n{TOP_DIV}\n"
                f"<blockquote>👑 <b>{esc(trim_name(w_name, 14))}</b> <i>defeated</i> <b>{esc(trim_name(l_name, 14))}</b>\n"
                f"▸ <b>{sc('score')}</b> › <code>{w_score} – {l_score}</code>\n"
                f"▸ <b>{sc('stolen')}</b> › <code>+${fmt(stolen)}</code> <i>(25%)</i>\n"
                f"▸ <b>{sc('reward')}</b> › <code>+{CONFIG['XP']['GAME_WIN']} XP</code>{lvl_up}</blockquote>\n{MID_DIV}\n"
                + "\n".join(duel["history"][-8:]) + f"\n{MID_DIV}\n"
                f"▸ <b>{esc(trim_name(w_name, 12))}</b> › <code>${fmt(w_user['balance'])}</code> · Lv.{w_lv['level']}\n"
                f"▸ <b>{esc(trim_name(l_name, 12))}</b> › <code>${fmt(l_user['balance'])}</code> · Lv.{l_lv['level']}"
            )
            markup = kb([[btn(f"✦ 👤 {sc('profile')} ✦", "act_rank"), btn(f"✦ 🏆 {sc('top')} ✦", "act_lb")]])
            await safe_edit(update, context, text, markup, toast="", touch_auto_delete=False)
            return

        duel["round"] += 1
        duel["turn"] = 1
        duel["rolling"] = False
        markup = kb([[btn(f"✦ 🎲 {sc('roll')} · {trim_name(duel['p1Name'], 12)} ✦", f"atk_roll_{duel_id}")]])
        await safe_edit(update, context, build_attack_board(duel), markup, toast="", touch_auto_delete=False)
    except Exception:
        if duel["status"] == "playing":
            duel["rolling"] = False
        raise


async def _cb_transfer_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE, txn_id: str) -> None:
    query = update.callback_query
    await cleanup_expired_transfers(context.application)
    txn = SESSIONS.active_transfers.get(txn_id)
    if not txn or txn["status"] != "pending":
        await safe_answer(query, "Ye transfer expire ya complete ho chuka hai.", show_alert=True)
        return
    if str(update.effective_user.id) != txn["senderId"]:
        await safe_answer(query, "Sirf sender hi cancel kar sakte hain!", show_alert=True)
        return
    txn["status"] = "cancelled"
    SESSIONS.active_transfers.pop(txn_id, None)
    await safe_edit(update, context, f"『 ✕ <b>{sb('TRANSFER CANCELLED')}</b> 』\n{MID_DIV}\n<i><code>#{txn_id}</code> cancel ho gaya — koi $ nahi kata.</i>", toast="Transfer cancelled.")


async def _cb_transfer_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE, txn_id: str) -> None:
    query = update.callback_query
    await cleanup_expired_transfers(context.application)
    txn = SESSIONS.active_transfers.get(txn_id)
    if not txn or txn["status"] != "pending":
        await safe_answer(query, "Ye transfer expire ya complete ho chuka hai.", show_alert=True)
        return
    if str(update.effective_user.id) != txn["senderId"]:
        await safe_answer(query, "Sirf sender hi confirm kar sakte hain!", show_alert=True)
        return
    txn["status"] = "processing"
    SESSIONS.active_transfers.pop(txn_id, None)

    tax, fee_label = get_transfer_fee(txn["amount"])
    received = txn["amount"] - tax
    sender = await DB.users.find_one_and_update(
        {"telegramId": txn["senderId"], "balance": {"$gte": txn["amount"]}},
        {"$inc": {"balance": -txn["amount"]}},
        return_document=ReturnDocument.AFTER,
    )
    if not sender:
        await safe_answer(query, "Balance kam pad gaya!", show_alert=True)
        await safe_edit(update, context, f"『 ❌ <b>{sb('TRANSFER FAILED')}</b> 』\n{MID_DIV}\n<i>Sender ka balance ab sufficient nahi hai.</i>", toast="")
        return
    receiver = await DB.users.find_one_and_update(
        {"telegramId": txn["receiverId"]},
        {"$inc": {"balance": received}},
        return_document=ReturnDocument.AFTER,
    )
    if not receiver:
        await DB.users.update_one({"telegramId": txn["senderId"]}, {"$inc": {"balance": txn["amount"]}})
        await safe_answer(query, "Receiver account nahi mila — $ refund ho gaye.", show_alert=True)
        await safe_edit(update, context, f"『 ❌ <b>{sb('TRANSFER FAILED')}</b> 』\n{MID_DIV}\n<i>Refunded <code>${fmt(txn['amount'])}</code>.</i>", toast="")
        return
    await DB.add_to_vault(tax)
    s_name, r_name = esc(trim_name(sender["name"], 14)), esc(trim_name(receiver["name"], 14))
    try:
        await context.bot.send_message(
            chat_id=int(txn["receiverId"]),
            text=(
                f"『 📥 <b>{sb('MONEY RECEIVED')}</b> 』\n{MID_DIV}\n"
                f"<b>{s_name}</b> ne aapko <code>+${fmt(received)}</code> transfer kiye!\n"
                f"▸ <b>{sc('sent')}</b> › <code>${fmt(txn['amount'])}</code> · <b>{sc('tax')}</b> › {fee_label}\n"
                f"▸ <b>{sc('receipt')}</b> › <code>#{txn_id}</code>\n"
                f"▸ <b>{sc('balance')}</b> › <code>${fmt(receiver['balance'])}</code>"
            ),
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass
    receipt = (
        f"『 ✅ <b>{sb('TRANSFER COMPLETE')}</b> 』\n{TOP_DIV}\n<b>{sc('receipt')}</b> <code>#{txn_id}</code>\n"
        f"<blockquote>📤 <b>{s_name}</b> → 📥 <b>{r_name}</b>\n"
        f"▸ <b>{sc('amount')}</b> › <code>${fmt(txn['amount'])}</code>\n"
        f"▸ <b>{sc('tax')}</b> › {fee_label}\n"
        f"▸ <b>{sc('received')}</b> › <code>+${fmt(received)}</code></blockquote>\n{MID_DIV}\n"
        f"▸ <b>{sc('your balance')}</b> › <code>${fmt(sender['balance'])}</code>\n"
        f"▸ <b>{sc('time')}</b> › <code>{get_timestamp_ist()}</code>\n{MID_DIV}\n"
        f"<i>{sc('aniverse arena · verified receipt')}</i>"
    )
    markup = kb([[btn(f"✦ 👤 {sc('profile')} ✦", "act_rank"), btn(f"✦ 🏆 {sc('top')} ✦", "act_lb")]])
    await safe_edit(update, context, receipt, markup, toast=f"✅ ${fmt(received)} sent (Tax ${fmt(tax)})!")


async def _cb_store_equip(update: Update, context: ContextTypes.DEFAULT_TYPE, title_id: str) -> None:
    query = update.callback_query
    title_obj = find_store_item("titles", title_id)
    if not title_obj:
        await safe_answer(query, "Title not found.", show_alert=True)
        return
    updated = await DB.users.find_one_and_update(
        {"telegramId": str(update.effective_user.id), "ownedTitles": title_id},
        {"$set": {"equippedTitle": title_id}},
        return_document=ReturnDocument.AFTER,
    )
    if not updated:
        await safe_answer(query, "Pehle ye title store se buy karein!", show_alert=True)
        return
    text, markup = build_store_item_view("titles", title_id, updated)
    await safe_edit(update, context, text, markup, f"Equipped {title_obj['name']}!")


async def _cb_store_buy(update: Update, context: ContextTypes.DEFAULT_TYPE, cat_key: str, item_id: str) -> None:
    query = update.callback_query
    uid = str(update.effective_user.id)
    lock_key = f"store_{uid}"
    if lock_key in SESSIONS.active_locks:
        await safe_answer(query, "⏳ Purchase chal rahi hai...")
        return
    item = find_store_item(cat_key, item_id)
    if not item:
        await safe_answer(query, "Item not found.", show_alert=True)
        return
    SESSIONS.active_locks.add(lock_key)
    try:
        await DB.get_user(update.effective_user)
        is_title = cat_key == "titles"
        arr_field = "ownedTitles" if is_title else "inventory"
        update_doc: dict[str, Any] = {"$inc": {"balance": -item["price"]}, "$addToSet": {arr_field: item["id"]}}
        if is_title:
            update_doc["$set"] = {"equippedTitle": item["id"]}
        updated = await DB.users.find_one_and_update(
            {"telegramId": uid, "balance": {"$gte": item["price"]}, arr_field: {"$ne": item["id"]}},
            update_doc,
            return_document=ReturnDocument.AFTER,
        )
        if not updated:
            fresh = await DB.find_user_by_id(uid)
            already = item["id"] in ((fresh or {}).get(arr_field) or [])
            await safe_answer(query, "Ye item aapke paas pehle se hai!" if already else f"Kam balance! ${fmt(item['price'])} chahiye.", show_alert=True)
            return
        await DB.add_to_vault(item["price"])
        text, markup = build_store_item_view(cat_key, item["id"], updated)
        await safe_edit(update, context, text, markup, f"Bought & equipped {item['name']}!" if is_title else f"Bought {item['name']}!")
    finally:
        SESSIONS.active_locks.discard(lock_key)


async def _cb_guild_router(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str) -> None:
    query = update.callback_query
    uid = str(update.effective_user.id)
    SESSIONS.cleanup_guild_invites()

    if m := re.fullmatch(r"gld_inv_(ok|no)_([A-Za-z0-9]+)", data):
        action, inv_id = m.group(1), m.group(2)
        inv = SESSIONS.active_guild_invites.get(inv_id)
        if not inv:
            await safe_answer(query, "Invite expire ho chuka hai.", show_alert=True)
            return
        if uid != inv["targetId"]:
            await safe_answer(query, "Ye invite aapke liye nahi hai!", show_alert=True)
            return
        if action == "no":
            SESSIONS.active_guild_invites.pop(inv_id, None)
            await safe_edit(update, context, f"『 ✕ <b>{sb('INVITE DECLINED')}</b> 』", toast="Invite declined.")
            return
        guild = await DB.find_guild(inv["guildId"])
        if not guild:
            SESSIONS.active_guild_invites.pop(inv_id, None)
            await safe_answer(query, "Guild exist nahi karti.", show_alert=True)
            return
        if await DB.users.count_documents({"guildId": guild["_id"], **EXCLUDED_USER_FILTER}) >= CONFIG["GUILD_MAX_MEMBERS"]:
            SESSIONS.active_guild_invites.pop(inv_id, None)
            await safe_answer(query, "Guild already 10/10 full hai!", show_alert=True)
            return
        joined = await DB.users.find_one_and_update({"telegramId": uid, "guildId": None}, {"$set": {"guildId": guild["_id"]}}, return_document=ReturnDocument.AFTER)
        SESSIONS.active_guild_invites.pop(inv_id, None)
        if not joined:
            await safe_answer(query, "Aap pehle se kisi guild me hain!", show_alert=True)
            return
        text, markup = await build_guild_panel_view(guild, uid)
        await safe_edit(update, context, text, markup, f"✅ Joined {guild['name']}!")
        return

    if m := re.fullmatch(r"gld_panel_([a-f0-9]{24})", data):
        guild = await DB.find_guild(m.group(1))
        if not guild:
            await safe_answer(query, "Guild nahi mili.", show_alert=True)
            return
        text, markup = await build_guild_panel_view(guild, uid)
        await safe_edit(update, context, text, markup, "Guild refreshed")
        return

    if m := re.fullmatch(r"gld_titles_([a-f0-9]{24})", data):
        guild = await DB.find_guild(m.group(1))
        if not guild:
            await safe_answer(query, "Guild nahi mili.", show_alert=True)
            return
        members = await DB.get_guild_members(guild["_id"])
        total = sum(int(x.get("balance") or 0) for x in members)
        text, markup = build_guild_titles_view(guild, total, uid)
        await safe_edit(update, context, text, markup, "Guild Titles")
        return

    if m := re.fullmatch(r"gld_(buytitle|settitle)_([a-f0-9]{24})_(GT[1-4])", data):
        action, gid, title_id = m.group(1), m.group(2), m.group(3)
        guild = await DB.find_guild(gid)
        if not guild or str(guild["leaderId"]) != uid:
            await safe_answer(query, "Sirf Leader guild title change kar sakta hai!", show_alert=True)
            return
        t_obj = next((t for t in GUILD_TITLES if t["id"] == title_id), None)
        if not t_obj:
            await safe_answer(query, "Title nahi mila.", show_alert=True)
            return
        owned = get_guild_owned_titles(guild)
        if action == "buytitle":
            if title_id in owned:
                await safe_answer(query, "Ye title already owned hai!", show_alert=True)
                return
            if t_obj["price"] > 0:
                charged = await DB.users.find_one_and_update({"telegramId": uid, "balance": {"$gte": t_obj["price"]}}, {"$inc": {"balance": -t_obj["price"]}}, return_document=ReturnDocument.AFTER)
                if not charged:
                    await safe_answer(query, f"Kam balance! ${fmt(t_obj['price'])} chahiye.", show_alert=True)
                    return
            updated_g = await DB.guilds.find_one_and_update(
                {"_id": guild["_id"], "ownedTitles": {"$ne": title_id}},
                {"$addToSet": {"ownedTitles": title_id}, "$set": {"guildTitleId": title_id}},
                return_document=ReturnDocument.AFTER,
            )
            if not updated_g:
                if t_obj["price"] > 0:
                    await DB.users.update_one({"telegramId": uid}, {"$inc": {"balance": t_obj["price"]}})
                await safe_answer(query, "Title already unlocked!", show_alert=True)
                return
            if t_obj["price"] > 0:
                await DB.add_to_vault(t_obj["price"])
            guild = updated_g
            toast = f"Bought & equipped {t_obj['name']}!"
        else:
            if title_id not in owned:
                await safe_answer(query, "Pehle ye title buy karein!", show_alert=True)
                return
            await DB.guilds.update_one({"_id": guild["_id"]}, {"$set": {"guildTitleId": title_id}})
            guild["guildTitleId"] = title_id
            toast = f"Equipped {t_obj['name']}!"
        members = await DB.get_guild_members(guild["_id"])
        total = sum(int(x.get("balance") or 0) for x in members)
        text, markup = build_guild_titles_view(guild, total, uid)
        await safe_edit(update, context, text, markup, toast)
        return

    if m := re.fullmatch(r"gld_roles_([a-f0-9]{24})_(\d+)", data):
        guild = await DB.find_guild(m.group(1))
        if not guild or str(guild["leaderId"]) != uid:
            await safe_answer(query, "Sirf Leader roles manage kar sakta hai!", show_alert=True)
            return
        text, markup = await build_guild_roles_view(guild, int(m.group(2)))
        await safe_edit(update, context, text, markup, "Roles")
        return

    if m := re.fullmatch(r"gld_vice_([a-f0-9]{24})_(\d+)_(\d+)", data):
        gid, target_id, page = m.group(1), m.group(2), int(m.group(3))
        guild = await DB.find_guild(gid)
        if not guild or str(guild["leaderId"]) != uid:
            await safe_answer(query, "Sirf Leader roles change kar sakta hai!", show_alert=True)
            return
        vices = set(guild.get("viceLeaderIds") or [])
        if target_id in vices:
            await DB.guilds.update_one({"_id": guild["_id"]}, {"$pull": {"viceLeaderIds": target_id}})
            toast = "Demoted to Member"
        else:
            await DB.guilds.update_one({"_id": guild["_id"]}, {"$addToSet": {"viceLeaderIds": target_id}})
            toast = "Promoted to Vice-Leader"
        fresh = await DB.find_guild(guild["_id"])
        text, markup = await build_guild_roles_view(fresh or guild, page)
        await safe_edit(update, context, text, markup, toast)
        return

    if m := re.fullmatch(r"gld_lead_([a-f0-9]{24})_(\d+)", data):
        gid, target_id = m.group(1), m.group(2)
        guild = await DB.find_guild(gid)
        if not guild or str(guild["leaderId"]) != uid:
            await safe_answer(query, "Sirf current Leader ownership transfer kar sakta hai!", show_alert=True)
            return
        updated_g = await DB.guilds.find_one_and_update(
            {"_id": guild["_id"]},
            {"$set": {"leaderId": target_id}, "$pull": {"viceLeaderIds": target_id}},
            return_document=ReturnDocument.AFTER,
        )
        text, markup = await build_guild_panel_view(updated_g or guild, uid)
        await safe_edit(update, context, text, markup, "New Leader assigned!")
        return

    if m := re.fullmatch(r"gld_kick_([a-f0-9]{24})_(\d+)_(\d+)", data):
        gid, target_id, page = m.group(1), m.group(2), int(m.group(3))
        guild = await DB.find_guild(gid)
        if not guild or str(guild["leaderId"]) != uid:
            await safe_answer(query, "Sirf Leader kisi ko kick kar sakta hai!", show_alert=True)
            return
        if target_id == str(guild["leaderId"]):
            await safe_answer(query, "Leader ko kick nahi kar sakte.", show_alert=True)
            return
        await DB.users.update_one({"telegramId": target_id, "guildId": guild["_id"]}, {"$set": {"guildId": None}})
        updated_g = await DB.guilds.find_one_and_update({"_id": guild["_id"]}, {"$pull": {"viceLeaderIds": target_id}}, return_document=ReturnDocument.AFTER)
        text, markup = await build_guild_roles_view(updated_g or guild, page)
        await safe_edit(update, context, text, markup, "Member kicked!")
        return

    if m := re.fullmatch(r"gld_leave_([a-f0-9]{24})", data):
        guild = await DB.find_guild(m.group(1))
        if not guild:
            await safe_answer(query, "Guild nahi mili.", show_alert=True)
            return
        if str(guild["leaderId"]) == uid:
            await safe_answer(query, "Leader pehle kisi aur ko Leader banayein ya Disband karein.", show_alert=True)
            return
        await DB.users.update_one({"telegramId": uid, "guildId": guild["_id"]}, {"$set": {"guildId": None}})
        await DB.guilds.update_one({"_id": guild["_id"]}, {"$pull": {"viceLeaderIds": uid}})
        await safe_edit(update, context, f"🚪 Aapne <b>{esc(guild['name'])}</b> leave kar di.", toast="Guild left!")
        return

    if m := re.fullmatch(r"gld_disband_([a-f0-9]{24})", data):
        guild = await DB.find_guild(m.group(1))
        if not guild or str(guild["leaderId"]) != uid:
            await safe_answer(query, "Sirf Leader disband kar sakta hai!", show_alert=True)
            return
        await DB.users.update_many({"guildId": guild["_id"]}, {"$set": {"guildId": None}})
        await DB.guilds.delete_one({"_id": guild["_id"]})
        await safe_edit(update, context, f"🗑️ Guild <b>{esc(guild['name'])}</b> disband ho gayi.", toast="Guild disbanded!")


# ============================================================================
# 10. ERROR HANDLER, BACKGROUND SWEEP & APPLICATION BOOTSTRAP
# ============================================================================

async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log unhandled exceptions cleanly without crashing the polling loop."""
    logger.exception("Unhandled bot error (update=%s): %s", type(update).__name__, context.error)


async def periodic_cleanup_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Sweep expired duels, transfers, and guild invites every 30 seconds."""
    await cleanup_expired_duels(context.application)
    await cleanup_expired_transfers(context.application)
    SESSIONS.cleanup_guild_invites()


async def post_init(app: Application) -> None:
    """Connect MongoDB, register Telegram commands, and schedule sweep job."""
    await DB.connect_and_init()
    commands = [
        BotCommand("start", "🌌 ᴡᴇʟᴄᴏᴍᴇ"),
        BotCommand("checkin", "🎁 ᴅᴀɪʟʏ ʙᴏɴᴜꜱ"),
        BotCommand("rank", "👤 ᴘʀᴏꜰɪʟᴇ"),
        BotCommand("leaderboard", "🏆 ᴛᴏᴘ ʀᴀɴᴋꜱ"),
        BotCommand("dice", "🎲 ᴅɪᴄᴇ ʙᴇᴛ"),
        BotCommand("jackpot", "🎰 ᴊᴀᴄᴋᴘᴏᴛ"),
        BotCommand("quiz", "🧠 ᴀɴɪᴍᴇ ǫᴜɪᴢ"),
        BotCommand("bid", "💣 ᴍɪɴᴇꜱ"),
        BotCommand("attack", "⚔️ ᴀᴛᴛᴀᴄᴋ ᴜꜱᴇʀ"),
        BotCommand("transfer", "💸 ꜱᴇɴᴅ ᴍᴏɴᴇʏ"),
        BotCommand("guild", "🛡️ ɢᴜɪʟᴅ ʜᴜʙ"),
        BotCommand("auction", "🏛 ᴀᴜᴄᴛɪᴏɴ"),
        BotCommand("betcard", "🃏 ʙɪᴅ ᴄᴀʀᴅ"),
        BotCommand("trade", "🛒 ᴄᴀʀᴅ ᴍᴀʀᴋᴇᴛ"),
        BotCommand("guide", "📖 ɢᴜɪᴅᴇ"),
        BotCommand("store", "🛍 ꜱᴛᴏʀᴇ"),
    ]
    try:
        await app.bot.set_my_commands(commands)
    except Exception as exc:
        logger.warning("Could not register bot commands: %s", exc)
    if app.job_queue is not None:
        app.job_queue.run_repeating(periodic_cleanup_job, interval=30.0, first=30.0)
    logger.info("Aniverse Arena Bot is live (owners=%d).", len(SETTINGS.owner_ids))


async def post_shutdown(app: Application) -> None:
    """Cancel auto-delete tasks and close MongoDB connections gracefully."""
    await SESSIONS.auto_delete.shutdown()
    DB.close()
    logger.info("Aniverse Arena Bot shut down cleanly.")


def build_application() -> Application:
    """Wire all command, callback, message, and error handlers onto Application."""
    app = (
        ApplicationBuilder()
        .token(SETTINGS.bot_token)
        .concurrent_updates(True)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    command_map: dict[str, Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[None]]] = {
        "start": cmd_start,
        "rank": cmd_rank,
        "leaderboard": cmd_leaderboard,
        "checkin": cmd_checkin,
        "guide": cmd_guide,
        "dice": cmd_dice,
        "jackpot": cmd_jackpot,
        "quiz": cmd_quiz,
        "bid": cmd_bid,
        "attack": cmd_attack,
        "transfer": cmd_transfer,
        "store": cmd_store,
        "guild": cmd_guild,
        "auction": cmd_auction,
        "betcard": cmd_betcard,
        "trade": cmd_trade,
        "gift": cmd_gift,
    }
    for name, handler in command_map.items():
        app.add_handler(CommandHandler(name, handler))

    app.add_handler(CallbackQueryHandler(handle_callback_query))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_group_text_xp))
    app.add_error_handler(global_error_handler)
    return app


def main() -> None:
    """Run the bot with long polling."""
    application = build_application()
    application.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
