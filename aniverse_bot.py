#!/usr/bin/env python3
"""Aniverse Arena Telegram Bot — Production Single-File Async SQLite 3 Edition.

Built with Python 3.11+, ``python-telegram-bot`` v21+, and stdlib ``sqlite3``
(zero MongoDB, zero external database server required).

Key engineering upgrades:
  • Full ACID transactions (``BEGIN IMMEDIATE``) with ``WAL`` mode & foreign keys
  • ``CHECK (balance >= 0)`` database-level anti-negative-balance guarantee
  • 10 normalized relational tables including an immutable ``transactions`` ledger
  • Daily IST check-in streak bonus (+$100/day, capped at +$1,000 extra)
  • New commands: ``/bal`` (wallet), ``/history`` (ledger), ``/stats`` & ``/backup`` (owner)
  • Aliases: ``/daily``, ``/lb``, ``/top``, ``/shop``, ``/wallet``
  • Strict HTML escaping, sliding-window rate limiter, RetryAfter resilience,
    hot online SQLite backup, tracked auto-delete tasks & graceful shutdown.
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
import random
import re
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator

from dotenv import load_dotenv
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
from zoneinfo import ZoneInfo

# ============================================================================
# 1. CONFIGURATION & LOGGING
# ============================================================================

load_dotenv()

IST = ZoneInfo("Asia/Kolkata")
TOP_DIV = "══════════▫▣▫══════════"
MID_DIV = "──────────▫▣▫──────────"
ANON_GROUP_ID = "1087968824"


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded strictly from environment variables."""

    bot_token: str
    db_path: Path
    owner_ids: frozenset[str]
    log_level: str = "INFO"
    command_cooldown_sec: float = 1.0

    @classmethod
    def from_env(cls) -> Settings:
        """Validate and load environment configuration."""
        bot_token = os.getenv("BOT_TOKEN", "").strip()
        if not bot_token:
            raise SystemExit("ERROR: BOT_TOKEN is missing in your .env file.")

        raw_db = os.getenv("DB_PATH", "data/aniverse_arena.db").strip() or "data/aniverse_arena.db"
        raw_owners = os.getenv("OWNER_ID", "")
        owner_ids = frozenset(p.strip() for p in raw_owners.split(",") if p.strip())
        try:
            cooldown = max(0.0, float(os.getenv("COMMAND_COOLDOWN_SEC", "1.0")))
        except ValueError:
            cooldown = 1.0

        return cls(
            bot_token=bot_token,
            db_path=Path(raw_db),
            owner_ids=owner_ids,
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            command_cooldown_sec=cooldown,
        )

    def is_owner(self, user_id: int | str) -> bool:
        """Return True if the Telegram user ID is listed in OWNER_ID."""
        return str(user_id) in self.owner_ids


def configure_logging(level_name: str) -> logging.Logger:
    """Configure structured console logging and suppress noisy library loggers."""
    logging.basicConfig(
        level=getattr(logging, level_name, logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    return logging.getLogger("aniverse_arena")


# ============================================================================
# 2. GAME CONSTANTS & CATALOGS
# ============================================================================

CONFIG: dict[str, Any] = {
    "START_BALANCE": 0,
    "CHECKIN_REWARD": 1000,
    "CHECKIN_STREAK_STEP": 100,
    "CHECKIN_STREAK_CAP": 1000,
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
    "XP": {"MSG": 10, "CHECKIN": 50, "GAME_PLAY": 20, "GAME_WIN": 40, "AUCTION_WIN": 100},
    "MSG_COOLDOWN_SEC": 5.0,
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

SMALL_CAPS_MAP = str.maketrans("abcdefghijklmnopqrstuvwxyz", "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ")

LEDGER_ICONS: dict[str, str] = {
    "checkin": "🎁",
    "dice": "🎲",
    "jackpot": "🎰",
    "quiz": "🧠",
    "bid": "💣",
    "attack": "⚔️",
    "transfer_in": "📥",
    "transfer_out": "📤",
    "store": "🛍️",
    "guild": "🛡️",
    "gift": "🎀",
}


# ============================================================================
# 3. FORMATTING, TIMEZONE & PURE HELPERS
# ============================================================================

def esc(value: Any = "") -> str:
    """Safely escape user input for Telegram HTML parse mode."""
    return html.escape(str(value), quote=False)


def fmt(number: int | float | None) -> str:
    """Format integers with thousands commas."""
    try:
        return f"{int(number or 0):,}"
    except (TypeError, ValueError):
        return "0"


def sc(text: str = "") -> str:
    """Convert ASCII letters to Unicode small caps."""
    return str(text).lower().translate(SMALL_CAPS_MAP)


def sb(text: str = "") -> str:
    """Convert ASCII letters to Unicode bold serif."""
    out: list[str] = []
    for ch in str(text):
        c = ord(ch)
        if 65 <= c <= 90:
            out.append(chr(0x1D400 + c - 65))
        elif 97 <= c <= 122:
            out.append(chr(0x1D41A + c - 97))
        else:
            out.append(ch)
    return "".join(out)


def trim_name(text: str | None = "Player", max_len: int = 16) -> str:
    """Collapse whitespace and truncate display names neatly."""
    clean = re.sub(r"\s+", " ", str(text or "Player")).strip()
    return clean if len(clean) <= max_len else f"{clean[: max_len - 1]}…"


def now_ist() -> datetime:
    """Current timezone-aware IST datetime."""
    return datetime.now(IST)


def get_today_ist() -> str:
    """Return YYYY-MM-DD in Asia/Kolkata timezone."""
    return now_ist().strftime("%Y-%m-%d")


def get_yesterday_ist() -> str:
    """Return yesterday's YYYY-MM-DD in Asia/Kolkata timezone."""
    return (now_ist() - timedelta(days=1)).strftime("%Y-%m-%d")


def get_week_key_ist() -> str:
    """Return ISO week key (YYYY-Www) in IST."""
    y, w, _ = now_ist().isocalendar()
    return f"{y}-W{w:02d}"


def get_timestamp_ist() -> str:
    """Human-readable IST timestamp for receipts and headers."""
    return now_ist().strftime("%d-%m-%Y %H:%M IST")


def get_time_until_midnight_ist() -> str:
    """Time remaining until next 12:00 AM IST reset."""
    cur = now_ist()
    nxt = (cur + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    mins = max(1, int((nxt - cur).total_seconds() // 60))
    h, m = divmod(mins, 60)
    return f"{h}h {m}m" if h else f"{m}m"


def gen_short_id(prefix: str = "", byte_len: int = 4) -> str:
    """Generate compact uppercase alphanumeric callback token."""
    return f"{prefix}{secrets.token_hex(byte_len).upper()}"


def is_valid_int_amount(raw: str | None) -> int | None:
    """Strictly parse positive/zero ASCII digits inside safe bounds."""
    if not raw or not re.fullmatch(r"\d+", raw):
        return None
    val = int(raw)
    return val if val <= CONFIG["MAX_SAFE_INT"] else None


def is_anonymous_group_actor(tg_user: TgUser | None) -> bool:
    """Ignore Telegram's anonymous group admin pseudo-account."""
    return (
        tg_user is None
        or str(tg_user.id) == ANON_GROUP_ID
        or (tg_user.username or "").lower() == "groupanonymousbot"
    )


def find_card(card_id: str) -> dict[str, Any] | None:
    t = str(card_id).upper()
    return next((c for c in ANIME_CARDS if c["id"] == t), None)


def find_store_item(cat_key: str, item_id: str) -> dict[str, Any] | None:
    pool = STORE_TITLES if cat_key == "titles" else STORE_ITEMS.get(cat_key, ())
    return next((it for it in pool if it["id"] == item_id), None)


def find_guild_title(title_id: str | None) -> dict[str, Any]:
    return next((t for t in GUILD_TITLES if t["id"] == (title_id or "GT1")), GUILD_TITLES[0])


def get_level_info(total_xp: int = 0) -> dict[str, int]:
    """Doubling XP level curve: 100 -> 200 -> 400 -> 800 ..."""
    level, needed, rem = 1, 100, max(0, int(total_xp or 0))
    while rem >= needed:
        rem -= needed
        level += 1
        needed *= 2
    return {"level": level, "currentXp": rem, "neededXp": needed}


def get_display_title(equipped_id: str | None) -> str:
    if equipped_id:
        found = next((t for t in STORE_TITLES if t["id"] == equipped_id), None)
        if found:
            return f"{found['emoji']} {found['name']}"
    return "None"


def format_win_rate(wins: int, losses: int) -> str:
    total = wins + losses
    return f"{wins}W / {losses}L · {round((wins / total) * 100)}%" if total else f"{wins}W / {losses}L · —"


def build_progress_bar(current: int, needed: int, size: int = 10) -> str:
    ratio = min(1.0, max(0.0, current / needed)) if needed > 0 else 0.0
    filled = round(ratio * size)
    return f"{'▰' * filled}{'▱' * (size - filled)} <b>{round(ratio * 100)}%</b>"


def rank_badge(index: int) -> str:
    return ("🥇", "🥈", "🥉")[index] if index < 3 else f"<code>#{index + 1:02d}</code>"


def get_transfer_tax_pct_text() -> str:
    pct = float(CONFIG["TRANSFER_TAX_PERCENT"]) * 100
    return f"{int(pct)}%" if pct.is_integer() else f"{pct:.1f}%"


def get_transfer_fee(amount: int) -> tuple[int, str]:
    """Integer basis-point fee calculation routed to the global vault."""
    pct = float(CONFIG["TRANSFER_TAX_PERCENT"])
    if pct <= 0:
        return 0, "Free (0%)"
    amt = max(0, int(amount))
    tax = min(amt, (amt * round(pct * 10_000)) // 10_000)
    pct_txt = get_transfer_tax_pct_text()
    return tax, (f"-${fmt(tax)} ({pct_txt} → Vault)" if tax > 0 else f"$0 ({pct_txt})")


def calc_bid_multiplier(game: dict[str, Any]) -> float:
    return round(len(game["opened"]) * game["step_mult"], 1)


def calc_bid_payout(game: dict[str, Any]) -> int:
    return int(game["bet"] * calc_bid_multiplier(game))


# ============================================================================
# 4. ASYNC SQLITE 3 ACID REPOSITORY LAYER (NO MONGODB)
# ============================================================================

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    telegram_id        TEXT PRIMARY KEY,
    name               TEXT NOT NULL DEFAULT 'Player',
    username           TEXT NOT NULL DEFAULT '',
    balance            INTEGER NOT NULL DEFAULT 0 CHECK (balance >= 0),
    xp                 INTEGER NOT NULL DEFAULT 0 CHECK (xp >= 0),
    wins               INTEGER NOT NULL DEFAULT 0 CHECK (wins >= 0),
    losses             INTEGER NOT NULL DEFAULT 0 CHECK (losses >= 0),
    bid_wins           INTEGER NOT NULL DEFAULT 0 CHECK (bid_wins >= 0),
    bid_losses         INTEGER NOT NULL DEFAULT 0 CHECK (bid_losses >= 0),
    attack_wins        INTEGER NOT NULL DEFAULT 0 CHECK (attack_wins >= 0),
    attack_losses      INTEGER NOT NULL DEFAULT 0 CHECK (attack_losses >= 0),
    equipped_title     TEXT NOT NULL DEFAULT '',
    checkin_streak     INTEGER NOT NULL DEFAULT 0 CHECK (checkin_streak >= 0),
    last_checkin_date  TEXT NOT NULL DEFAULT '',
    daily_date         TEXT NOT NULL DEFAULT '',
    daily_checked_in   INTEGER NOT NULL DEFAULT 0,
    daily_dice_used    INTEGER NOT NULL DEFAULT 0 CHECK (daily_dice_used >= 0),
    daily_jackpot_used INTEGER NOT NULL DEFAULT 0 CHECK (daily_jackpot_used >= 0),
    daily_quiz_used    INTEGER NOT NULL DEFAULT 0 CHECK (daily_quiz_used >= 0),
    daily_attack_used  INTEGER NOT NULL DEFAULT 0 CHECK (daily_attack_used >= 0),
    daily_msgs         INTEGER NOT NULL DEFAULT 0 CHECK (daily_msgs >= 0),
    weekly_key         TEXT NOT NULL DEFAULT '',
    weekly_msgs        INTEGER NOT NULL DEFAULT 0 CHECK (weekly_msgs >= 0),
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_users_username ON users (LOWER(username));
CREATE INDEX IF NOT EXISTS idx_users_rich ON users (balance DESC, xp DESC);
CREATE INDEX IF NOT EXISTS idx_users_xp ON users (xp DESC, balance DESC);
CREATE INDEX IF NOT EXISTS idx_users_daily_msgs ON users (daily_date, daily_msgs DESC);
CREATE INDEX IF NOT EXISTS idx_users_weekly_msgs ON users (weekly_key, weekly_msgs DESC);

CREATE TABLE IF NOT EXISTS guilds (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT NOT NULL UNIQUE COLLATE NOCASE,
    emoji          TEXT NOT NULL DEFAULT '🛡️',
    leader_id      TEXT NOT NULL,
    guild_title_id TEXT NOT NULL DEFAULT 'GT1',
    level          INTEGER NOT NULL DEFAULT 1,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS guild_members (
    guild_id    INTEGER NOT NULL REFERENCES guilds(id) ON DELETE CASCADE,
    telegram_id TEXT NOT NULL UNIQUE REFERENCES users(telegram_id) ON DELETE CASCADE,
    role        TEXT NOT NULL CHECK (role IN ('leader', 'vice', 'member')),
    joined_at   TEXT NOT NULL,
    PRIMARY KEY (guild_id, telegram_id)
);

CREATE INDEX IF NOT EXISTS idx_gm_guild ON guild_members (guild_id);

CREATE TABLE IF NOT EXISTS guild_titles (
    guild_id    INTEGER NOT NULL REFERENCES guilds(id) ON DELETE CASCADE,
    title_id    TEXT NOT NULL,
    unlocked_at TEXT NOT NULL,
    PRIMARY KEY (guild_id, title_id)
);

CREATE TABLE IF NOT EXISTS user_cards (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id TEXT NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    card_id     TEXT NOT NULL,
    acquired_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_uc_user ON user_cards (telegram_id);

CREATE TABLE IF NOT EXISTS user_titles (
    telegram_id TEXT NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    title_id    TEXT NOT NULL,
    unlocked_at TEXT NOT NULL,
    PRIMARY KEY (telegram_id, title_id)
);

CREATE TABLE IF NOT EXISTS user_inventory (
    telegram_id TEXT NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    item_id     TEXT NOT NULL,
    unlocked_at TEXT NOT NULL,
    PRIMARY KEY (telegram_id, item_id)
);

CREATE TABLE IF NOT EXISTS global_state (
    key       TEXT PRIMARY KEY,
    int_value INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS transactions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_ref    TEXT NOT NULL,
    kind       TEXT NOT NULL,
    actor_id   TEXT NOT NULL,
    target_id  TEXT,
    amount     INTEGER NOT NULL,
    tax        INTEGER NOT NULL DEFAULT 0,
    note       TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_txn_actor ON transactions (actor_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_txn_target ON transactions (target_id, id DESC);

CREATE TABLE IF NOT EXISTS trades (
    listing_id TEXT PRIMARY KEY,
    card_id    TEXT NOT NULL,
    seller_id  TEXT NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    price      INTEGER NOT NULL CHECK (price > 0),
    created_at TEXT NOT NULL
);
"""


class SQLiteDatabase:
    """Thread-safe, async-friendly SQLite 3 repository with full ACID transactions."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.RLock()

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("SQLite database is not initialized.")
        return self._conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """Run a multi-statement write safely inside BEGIN IMMEDIATE ... COMMIT."""
        conn = self._require_conn()
        with self._lock:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    @staticmethod
    def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    @staticmethod
    def _ts_now() -> str:
        return get_timestamp_ist()

    def _hydrate_rollover(self, conn: sqlite3.Connection, tid: str, today: str, this_week: str) -> sqlite3.Row | None:
        row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
        if row is None:
            return None
        updates: dict[str, Any] = {}
        if row["daily_date"] != today:
            updates.update({
                "daily_date": today,
                "daily_checked_in": 0,
                "daily_dice_used": 0,
                "daily_jackpot_used": 0,
                "daily_quiz_used": 0,
                "daily_attack_used": 0,
                "daily_msgs": 0,
            })
        if row["weekly_key"] != this_week:
            updates.update({"weekly_key": this_week, "weekly_msgs": 0})
        if updates:
            updates["updated_at"] = self._ts_now()
            cols = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(f"UPDATE users SET {cols} WHERE telegram_id = ?", (*updates.values(), tid))
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
        return row

    def _add_vault(self, conn: sqlite3.Connection, amount: int) -> None:
        if amount > 0:
            conn.execute(
                "INSERT INTO global_state (key, int_value) VALUES ('vault', ?) "
                "ON CONFLICT(key) DO UPDATE SET int_value = int_value + excluded.int_value",
                (int(amount),),
            )

    def _log_txn(
        self,
        conn: sqlite3.Connection,
        kind: str,
        actor_id: str,
        amount: int,
        *,
        target_id: str | None = None,
        tax: int = 0,
        note: str = "",
        txn_ref: str | None = None,
    ) -> str:
        ref = txn_ref or gen_short_id("TX", byte_len=3)
        conn.execute(
            "INSERT INTO transactions (txn_ref, kind, actor_id, target_id, amount, tax, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ref, kind, str(actor_id), str(target_id) if target_id else None, int(amount), int(tax), note, self._ts_now()),
        )
        return ref

    def _attach_relations(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        u = dict(row)
        tid = u["telegram_id"]
        u["cards"] = [r[0] for r in conn.execute("SELECT card_id FROM user_cards WHERE telegram_id = ? ORDER BY id ASC", (tid,)).fetchall()]
        u["owned_titles"] = [r[0] for r in conn.execute("SELECT title_id FROM user_titles WHERE telegram_id = ? ORDER BY title_id ASC", (tid,)).fetchall()]
        u["inventory"] = [r[0] for r in conn.execute("SELECT item_id FROM user_inventory WHERE telegram_id = ? ORDER BY item_id ASC", (tid,)).fetchall()]
        gm = conn.execute("SELECT guild_id, role FROM guild_members WHERE telegram_id = ?", (tid,)).fetchone()
        u["guild_id"] = gm["guild_id"] if gm else None
        u["guild_role"] = gm["role"] if gm else None
        return u

    def _sync_init(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.executescript(SCHEMA_SQL)
        conn.execute("INSERT OR IGNORE INTO global_state (key, int_value) VALUES ('vault', 0), ('auction_index', 0)")
        conn.execute("DELETE FROM users WHERE telegram_id = ? OR LOWER(username) = 'groupanonymousbot'", (ANON_GROUP_ID,))
        self._conn = conn

    async def init(self) -> None:
        await asyncio.to_thread(self._sync_init)

    def _sync_close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.execute("PRAGMA optimize")
                except Exception:
                    pass
                self._conn.close()
                self._conn = None

    async def close(self) -> None:
        await asyncio.to_thread(self._sync_close)

    # --- Users & Profiles ---

    def _sync_get_or_create_user(self, tid: str, name: str, username: str) -> dict[str, Any]:
        today, this_week, ts = get_today_ist(), get_week_key_ist(), self._ts_now()
        clean_name = name or "Player"
        clean_uname = (username or "").lower()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO users (telegram_id, name, username, balance, daily_date, weekly_key, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (tid, clean_name, clean_uname, CONFIG["START_BALANCE"], today, this_week, ts, ts),
                )
                row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            else:
                if row["name"] != clean_name or (clean_uname and row["username"] != clean_uname):
                    conn.execute(
                        "UPDATE users SET name = ?, username = CASE WHEN ? != '' THEN ? ELSE username END, updated_at = ? WHERE telegram_id = ?",
                        (clean_name, clean_uname, clean_uname, ts, tid),
                    )
                row = self._hydrate_rollover(conn, tid, today, this_week)
            return self._attach_relations(conn, row)

    async def get_user(self, tg_user: TgUser) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync_get_or_create_user, str(tg_user.id), tg_user.first_name or "Player", tg_user.username or "")

    def _sync_find_user(self, tid: str | None = None, username: str | None = None) -> dict[str, Any] | None:
        conn = self._require_conn()
        with self._lock:
            if tid is not None:
                row = conn.execute("SELECT * FROM users WHERE telegram_id = ? AND telegram_id != ?", (str(tid), ANON_GROUP_ID)).fetchone()
            elif username is not None:
                uname = username.lstrip("@").lower()
                row = conn.execute("SELECT * FROM users WHERE LOWER(username) = ? AND telegram_id != ?", (uname, ANON_GROUP_ID)).fetchone()
            else:
                return None
            return self._attach_relations(conn, row) if row else None

    async def find_user_by_id(self, tid: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._sync_find_user, tid, None)

    async def find_user_by_username(self, username: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._sync_find_user, None, username)

    def _sync_get_rank_snapshot(self, tid: str) -> dict[str, Any]:
        today, this_week = get_today_ist(), get_week_key_ist()
        conn = self._require_conn()
        with self._lock:
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            if row is None:
                return {}
            u = self._attach_relations(conn, row)
            total_users = conn.execute("SELECT COUNT(*) FROM users WHERE telegram_id != ?", (ANON_GROUP_ID,)).fetchone()[0]
            bal, xp = u["balance"], u["xp"]
            global_pos = conn.execute(
                "SELECT COUNT(*) + 1 FROM users WHERE telegram_id != ? AND (balance > ? OR (balance = ? AND xp > ?))",
                (ANON_GROUP_ID, bal, bal, xp),
            ).fetchone()[0]
            today_msgs = u["daily_msgs"] if u["daily_date"] == today else 0
            weekly_msgs = u["weekly_msgs"] if u["weekly_key"] == this_week else 0
            today_rank = (
                conn.execute("SELECT COUNT(*) + 1 FROM users WHERE telegram_id != ? AND daily_date = ? AND daily_msgs > ?", (ANON_GROUP_ID, today, today_msgs)).fetchone()[0]
                if today_msgs > 0 else None
            )
            weekly_rank = (
                conn.execute("SELECT COUNT(*) + 1 FROM users WHERE telegram_id != ? AND weekly_key = ? AND weekly_msgs > ?", (ANON_GROUP_ID, this_week, weekly_msgs)).fetchone()[0]
                if weekly_msgs > 0 else None
            )
            listed = conn.execute("SELECT COUNT(*) FROM trades WHERE seller_id = ?", (tid,)).fetchone()[0]
            u.update({
                "total_users": total_users, "global_pos": global_pos,
                "today_msgs": today_msgs, "weekly_msgs_cur": weekly_msgs,
                "today_rank": today_rank, "weekly_rank": weekly_rank, "listed_trades": listed,
            })
            return u

    async def get_rank_snapshot(self, tid: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync_get_rank_snapshot, str(tid))

    def _sync_get_vault(self) -> int:
        conn = self._require_conn()
        with self._lock:
            row = conn.execute("SELECT int_value FROM global_state WHERE key = 'vault'").fetchone()
            return int(row[0]) if row else 0

    async def get_vault(self) -> int:
        return await asyncio.to_thread(self._sync_get_vault)

    # --- Leaderboards ---

    def _sync_leaderboard(self, page: int, caller_id: str | None) -> dict[str, Any]:
        conn = self._require_conn()
        with self._lock:
            total_users = conn.execute("SELECT COUNT(*) FROM users WHERE telegram_id != ?", (ANON_GROUP_ID,)).fetchone()[0]
            vault = conn.execute("SELECT int_value FROM global_state WHERE key = 'vault'").fetchone()[0]
            caller = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (caller_id,)).fetchone() if caller_id and caller_id != ANON_GROUP_ID else None

            if page == 1:
                rows = [dict(r) for r in conn.execute("SELECT telegram_id, name, balance, xp FROM users WHERE telegram_id != ? ORDER BY balance DESC, xp DESC LIMIT 10", (ANON_GROUP_ID,)).fetchall()]
                my_pos = conn.execute("SELECT COUNT(*) + 1 FROM users WHERE telegram_id != ? AND (balance > ? OR (balance = ? AND xp > ?))", (ANON_GROUP_ID, caller["balance"], caller["balance"], caller["xp"])).fetchone()[0] if caller else None
                return {"rows": rows, "total_users": total_users, "vault": vault, "my_pos": my_pos, "my_val": caller["balance"] if caller else 0}

            if page == 2:
                rows = [dict(r) for r in conn.execute(
                    """
                    SELECT g.id, g.name, g.emoji, g.guild_title_id,
                           COUNT(gm.telegram_id) AS member_count,
                           COALESCE(SUM(u.balance), 0) AS combined_balance
                    FROM guilds g
                    LEFT JOIN guild_members gm ON gm.guild_id = g.id
                    LEFT JOIN users u ON u.telegram_id = gm.telegram_id AND u.telegram_id != ?
                    GROUP BY g.id
                    ORDER BY combined_balance DESC, member_count DESC
                    """,
                    (ANON_GROUP_ID,),
                ).fetchall()]
                my_gid = conn.execute("SELECT guild_id FROM guild_members WHERE telegram_id = ?", (caller_id,)).fetchone() if caller else None
                my_idx = next((i for i, r in enumerate(rows) if my_gid and r["id"] == my_gid[0]), -1)
                return {"rows": rows[:10], "total_guilds": len(rows), "my_pos": (my_idx + 1) if my_idx >= 0 else None, "my_val": rows[my_idx]["combined_balance"] if my_idx >= 0 else 0}

            rows = [dict(r) for r in conn.execute("SELECT telegram_id, name, xp, balance FROM users WHERE telegram_id != ? ORDER BY xp DESC, balance DESC LIMIT 10", (ANON_GROUP_ID,)).fetchall()]
            my_pos = conn.execute("SELECT COUNT(*) + 1 FROM users WHERE telegram_id != ? AND (xp > ? OR (xp = ? AND balance > ?))", (ANON_GROUP_ID, caller["xp"], caller["xp"], caller["balance"])).fetchone()[0] if caller else None
            return {"rows": rows, "total_users": total_users, "my_pos": my_pos, "my_val": caller["xp"] if caller else 0}

    async def get_leaderboard(self, page: int, caller_id: str | None) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync_leaderboard, page, caller_id)

    # --- Economy: Check-in w/ Streak Bonus ---

    def _sync_claim_checkin(self, tid: str) -> tuple[bool, dict[str, Any], int, int]:
        today, yesterday = get_today_ist(), get_yesterday_ist()
        with self._tx() as conn:
            row = self._hydrate_rollover(conn, tid, today, get_week_key_ist())
            if row is None:
                raise ValueError("User not found")
            if row["daily_checked_in"]:
                return False, self._attach_relations(conn, row), 0, 0
            streak = (row["checkin_streak"] + 1) if row["last_checkin_date"] == yesterday else 1
            streak_bonus = min(CONFIG["CHECKIN_STREAK_CAP"], max(0, (streak - 1) * CONFIG["CHECKIN_STREAK_STEP"]))
            total_reward = CONFIG["CHECKIN_REWARD"] + streak_bonus
            conn.execute(
                "UPDATE users SET daily_checked_in = 1, checkin_streak = ?, last_checkin_date = ?, "
                "balance = balance + ?, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                (streak, today, total_reward, CONFIG["XP"]["CHECKIN"], self._ts_now(), tid),
            )
            self._log_txn(conn, "checkin", tid, total_reward, note=f"Day {streak} streak (+${fmt(streak_bonus)} bonus)")
            updated = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            return True, self._attach_relations(conn, updated), total_reward, streak_bonus

    async def claim_checkin(self, tg_user: TgUser) -> tuple[bool, dict[str, Any], int, int]:
        await self.get_user(tg_user)
        return await asyncio.to_thread(self._sync_claim_checkin, str(tg_user.id))

    # --- Games: Dice, Jackpot, Quiz, Mines (/bid) ---

    def _sync_try_start_dice(self, tid: str, amount: int) -> tuple[str, dict[str, Any]]:
        today = get_today_ist()
        with self._tx() as conn:
            row = self._hydrate_rollover(conn, tid, today, get_week_key_ist())
            if row["daily_dice_used"] >= CONFIG["DICE_DAILY_LIMIT"]:
                return "limit", dict(row)
            if row["balance"] < amount:
                return "balance", dict(row)
            conn.execute(
                "UPDATE users SET balance = balance - ?, daily_dice_used = daily_dice_used + 1, updated_at = ? WHERE telegram_id = ?",
                (amount, self._ts_now(), tid),
            )
            return "ok", dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

    async def try_start_dice(self, tid: str, amount: int) -> tuple[str, dict[str, Any]]:
        return await asyncio.to_thread(self._sync_try_start_dice, tid, amount)

    def _sync_settle_dice(self, tid: str, bet: int, rolled: int) -> dict[str, Any]:
        payout = bet * rolled
        xp_gain = CONFIG["XP"]["GAME_WIN"] if rolled > 1 else CONFIG["XP"]["GAME_PLAY"]
        with self._tx() as conn:
            conn.execute(
                "UPDATE users SET balance = balance + ?, wins = wins + ?, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                (payout, 1 if rolled > 1 else 0, xp_gain, self._ts_now(), tid),
            )
            self._log_txn(conn, "dice", tid, payout - bet, note=f"Rolled {rolled} ({rolled}x on ${fmt(bet)})")
            return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

    async def settle_dice(self, tid: str, bet: int, rolled: int) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync_settle_dice, tid, bet, rolled)

    def _sync_refund_dice(self, tid: str, amount: int) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE users SET balance = balance + ?, daily_dice_used = MAX(0, daily_dice_used - 1) WHERE telegram_id = ?", (amount, tid))

    async def refund_dice(self, tid: str, amount: int) -> None:
        await asyncio.to_thread(self._sync_refund_dice, tid, amount)

    def _sync_try_start_jackpot(self, tid: str) -> tuple[bool, dict[str, Any]]:
        today = get_today_ist()
        with self._tx() as conn:
            row = self._hydrate_rollover(conn, tid, today, get_week_key_ist())
            if row["daily_jackpot_used"] >= CONFIG["JACKPOT_DAILY_LIMIT"]:
                return False, dict(row)
            conn.execute("UPDATE users SET daily_jackpot_used = daily_jackpot_used + 1, updated_at = ? WHERE telegram_id = ?", (self._ts_now(), tid))
            return True, dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

    async def try_start_jackpot(self, tid: str) -> tuple[bool, dict[str, Any]]:
        return await asyncio.to_thread(self._sync_try_start_jackpot, tid)

    def _sync_settle_jackpot(self, tid: str, reward: int, match_label: str) -> dict[str, Any]:
        xp_gain = CONFIG["XP"]["GAME_WIN"] if reward > 0 else CONFIG["XP"]["GAME_PLAY"]
        with self._tx() as conn:
            conn.execute(
                "UPDATE users SET balance = balance + ?, wins = wins + ?, losses = losses + ?, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                (reward, 1 if reward > 0 else 0, 1 if reward == 0 else 0, xp_gain, self._ts_now(), tid),
            )
            if reward > 0:
                self._log_txn(conn, "jackpot", tid, reward, note=match_label)
            return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

    async def settle_jackpot(self, tid: str, reward: int, match_label: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync_settle_jackpot, tid, reward, match_label)

    def _sync_refund_jackpot(self, tid: str) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE users SET daily_jackpot_used = MAX(0, daily_jackpot_used - 1) WHERE telegram_id = ?", (tid,))

    async def refund_jackpot(self, tid: str) -> None:
        await asyncio.to_thread(self._sync_refund_jackpot, tid)

    def _sync_try_start_quiz(self, tid: str, amount: int) -> tuple[str, dict[str, Any]]:
        today = get_today_ist()
        with self._tx() as conn:
            row = self._hydrate_rollover(conn, tid, today, get_week_key_ist())
            if row["daily_quiz_used"] >= CONFIG["QUIZ_DAILY_LIMIT"]:
                return "limit", dict(row)
            if row["balance"] < amount:
                return "balance", dict(row)
            conn.execute("UPDATE users SET balance = balance - ?, daily_quiz_used = daily_quiz_used + 1, updated_at = ? WHERE telegram_id = ?", (amount, self._ts_now(), tid))
            return "ok", dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

    async def try_start_quiz(self, tid: str, amount: int) -> tuple[str, dict[str, Any]]:
        return await asyncio.to_thread(self._sync_try_start_quiz, tid, amount)

    def _sync_settle_quiz(self, tid: str, bet: int, payout: int, is_right: bool, mode: str) -> dict[str, Any]:
        xp_gain = CONFIG["XP"]["GAME_WIN"] if is_right else CONFIG["XP"]["GAME_PLAY"]
        with self._tx() as conn:
            if is_right:
                conn.execute("UPDATE users SET balance = balance + ?, wins = wins + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?", (payout, xp_gain, self._ts_now(), tid))
                self._log_txn(conn, "quiz", tid, payout - bet, note=f"Won {mode} quiz")
            else:
                conn.execute("UPDATE users SET losses = losses + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?", (xp_gain, self._ts_now(), tid))
                self._add_vault(conn, bet)
                self._log_txn(conn, "quiz", tid, -bet, note=f"Lost {mode} quiz")
            return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

    async def settle_quiz(self, tid: str, bet: int, payout: int, is_right: bool, mode: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync_settle_quiz, tid, bet, payout, is_right, mode)

    def _sync_refund_quiz(self, tid: str, amount: int) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE users SET balance = balance + ?, daily_quiz_used = MAX(0, daily_quiz_used - 1) WHERE telegram_id = ?", (amount, tid))

    async def refund_quiz(self, tid: str, amount: int) -> None:
        await asyncio.to_thread(self._sync_refund_quiz, tid, amount)

    def _sync_try_start_bid(self, tid: str, amount: int) -> tuple[bool, dict[str, Any]]:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            if row["balance"] < amount:
                return False, dict(row)
            conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (amount, self._ts_now(), tid))
            return True, dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

    async def try_start_bid(self, tid: str, amount: int) -> tuple[bool, dict[str, Any]]:
        return await asyncio.to_thread(self._sync_try_start_bid, tid, amount)

    def _sync_settle_bid(self, tid: str, bet: int, payout: int, won: bool, mult: float, mode: str) -> dict[str, Any]:
        with self._tx() as conn:
            if won:
                conn.execute(
                    "UPDATE users SET balance = balance + ?, wins = wins + 1, bid_wins = bid_wins + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                    (payout, CONFIG["XP"]["GAME_WIN"], self._ts_now(), tid),
                )
                self._log_txn(conn, "bid", tid, payout - bet, note=f"Mines {mode} cashout {mult:.1f}x")
            else:
                conn.execute(
                    "UPDATE users SET losses = losses + 1, bid_losses = bid_losses + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                    (CONFIG["XP"]["GAME_PLAY"], self._ts_now(), tid),
                )
                self._add_vault(conn, bet)
                self._log_txn(conn, "bid", tid, -bet, note=f"Mines {mode} bomb hit")
            return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

    async def settle_bid(self, tid: str, bet: int, payout: int, won: bool, mult: float, mode: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync_settle_bid, tid, bet, payout, won, mult, mode)

    def _sync_refund_bid(self, tid: str, amount: int) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE users SET balance = balance + ? WHERE telegram_id = ?", (amount, tid))

    async def refund_bid(self, tid: str, amount: int) -> None:
        await asyncio.to_thread(self._sync_refund_bid, tid, amount)


    # --- PvP Attack Duels ---

    def _sync_attack_reject_penalty(self, defender_id: str) -> tuple[int, int]:
        with self._tx() as conn:
            row = conn.execute("SELECT balance FROM users WHERE telegram_id = ?", (defender_id,)).fetchone()
            if row is None:
                return 0, 0
            penalty = int(max(0, row["balance"]) * CONFIG["ATTACK_REJECT_PENALTY"])
            if penalty > 0:
                conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (penalty, self._ts_now(), defender_id))
                self._add_vault(conn, penalty)
                self._log_txn(conn, "attack", defender_id, -penalty, note="Duel reject penalty (5% → Vault)")
            new_bal = conn.execute("SELECT balance FROM users WHERE telegram_id = ?", (defender_id,)).fetchone()[0]
            return penalty, new_bal

    async def apply_attack_reject_penalty(self, defender_id: str) -> tuple[int, int]:
        return await asyncio.to_thread(self._sync_attack_reject_penalty, defender_id)

    def _sync_lock_attack_duel(self, p1_id: str, p2_id: str, min_bal: int) -> tuple[str, dict[str, Any]]:
        today = get_today_ist()
        with self._tx() as conn:
            p1 = self._hydrate_rollover(conn, p1_id, today, get_week_key_ist())
            p2 = self._hydrate_rollover(conn, p2_id, today, get_week_key_ist())
            if not p1 or not p2:
                return "missing", {}
            if p1["balance"] < min_bal or p2["balance"] < min_bal:
                return "balance", {}
            if p1["daily_attack_used"] >= CONFIG["ATTACK_DAILY_LIMIT"]:
                return "limit", {}
            p1_stake = int(p1["balance"] * CONFIG["ATTACK_STEAL_PERCENT"])
            p2_stake = int(p2["balance"] * CONFIG["ATTACK_STEAL_PERCENT"])
            ts = self._ts_now()
            conn.execute("UPDATE users SET balance = balance - ?, daily_attack_used = daily_attack_used + 1, updated_at = ? WHERE telegram_id = ?", (p1_stake, ts, p1_id))
            conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (p2_stake, ts, p2_id))
            return "ok", {"p1_name": p1["name"], "p2_name": p2["name"], "p1_stake": p1_stake, "p2_stake": p2_stake}

    async def lock_attack_duel(self, p1_id: str, p2_id: str, min_bal: int) -> tuple[str, dict[str, Any]]:
        return await asyncio.to_thread(self._sync_lock_attack_duel, p1_id, p2_id, min_bal)

    def _sync_settle_attack_duel(self, w_id: str, l_id: str, refund: int, stolen: int) -> tuple[dict[str, Any], dict[str, Any]]:
        with self._tx() as conn:
            ts = self._ts_now()
            conn.execute(
                "UPDATE users SET balance = balance + ?, wins = wins + 1, attack_wins = attack_wins + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                (refund + stolen, CONFIG["XP"]["GAME_WIN"], ts, w_id),
            )
            conn.execute(
                "UPDATE users SET losses = losses + 1, attack_losses = attack_losses + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                (CONFIG["XP"]["GAME_PLAY"], ts, l_id),
            )
            self._log_txn(conn, "attack", w_id, stolen, target_id=l_id, note="Duel victory (stole 25%)")
            self._log_txn(conn, "attack", l_id, -stolen, target_id=w_id, note="Duel defeat (-25%)")
            w = dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (w_id,)).fetchone())
            l = dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (l_id,)).fetchone())
            return w, l

    async def settle_attack_duel(self, w_id: str, l_id: str, refund: int, stolen: int) -> tuple[dict[str, Any], dict[str, Any]]:
        return await asyncio.to_thread(self._sync_settle_attack_duel, w_id, l_id, refund, stolen)

    def _sync_refund_attack_duel(self, p1_id: str, p1_stake: int, p2_id: str, p2_stake: int) -> None:
        with self._tx() as conn:
            if p1_stake > 0:
                conn.execute("UPDATE users SET balance = balance + ? WHERE telegram_id = ?", (p1_stake, p1_id))
            if p2_stake > 0:
                conn.execute("UPDATE users SET balance = balance + ? WHERE telegram_id = ?", (p2_stake, p2_id))

    async def refund_attack_duel(self, p1_id: str, p1_stake: int, p2_id: str, p2_stake: int) -> None:
        await asyncio.to_thread(self._sync_refund_attack_duel, p1_id, p1_stake, p2_id, p2_stake)

    # --- Transfers (Single Atomic ACID Transaction!) ---

    def _sync_execute_transfer(self, sender_id: str, receiver_id: str, amount: int, tax: int, txn_ref: str) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
        received = amount - tax
        with self._tx() as conn:
            s = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (sender_id,)).fetchone()
            r = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (receiver_id,)).fetchone()
            if not s:
                return "missing_sender", None, None
            if not r:
                return "missing_receiver", None, None
            if s["balance"] < amount:
                return "low_balance", dict(s), None
            ts = self._ts_now()
            conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (amount, ts, sender_id))
            conn.execute("UPDATE users SET balance = balance + ?, updated_at = ? WHERE telegram_id = ?", (received, ts, receiver_id))
            self._add_vault(conn, tax)
            self._log_txn(conn, "transfer_out", sender_id, -amount, target_id=receiver_id, tax=tax, note=f"Sent to {trim_name(r['name'], 12)}", txn_ref=txn_ref)
            self._log_txn(conn, "transfer_in", receiver_id, received, target_id=sender_id, tax=tax, note=f"From {trim_name(s['name'], 12)}", txn_ref=txn_ref)
            s_new = dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (sender_id,)).fetchone())
            r_new = dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (receiver_id,)).fetchone())
            return "ok", s_new, r_new

    async def execute_transfer(self, sender_id: str, receiver_id: str, amount: int, tax: int, txn_ref: str) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
        return await asyncio.to_thread(self._sync_execute_transfer, sender_id, receiver_id, amount, tax, txn_ref)

    # --- Store ---

    def _sync_buy_store_item(self, tid: str, cat_key: str, item: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        is_title = cat_key == "titles"
        table = "user_titles" if is_title else "user_inventory"
        col = "title_id" if is_title else "item_id"
        with self._tx() as conn:
            u = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            if not u:
                return "missing", None
            exists = conn.execute(f"SELECT 1 FROM {table} WHERE telegram_id = ? AND {col} = ?", (tid, item["id"])).fetchone()
            if exists:
                return "owned", self._attach_relations(conn, u)
            if u["balance"] < item["price"]:
                return "balance", self._attach_relations(conn, u)
            ts = self._ts_now()
            conn.execute(f"INSERT INTO {table} (telegram_id, {col}, unlocked_at) VALUES (?, ?, ?)", (tid, item["id"], ts))
            if is_title:
                conn.execute("UPDATE users SET balance = balance - ?, equipped_title = ?, updated_at = ? WHERE telegram_id = ?", (item["price"], item["id"], ts, tid))
            else:
                conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (item["price"], ts, tid))
            self._add_vault(conn, item["price"])
            self._log_txn(conn, "store", tid, -item["price"], note=f"Bought {item['name']}")
            updated = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            return "ok", self._attach_relations(conn, updated)

    async def buy_store_item(self, tid: str, cat_key: str, item: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        return await asyncio.to_thread(self._sync_buy_store_item, tid, cat_key, item)

    def _sync_equip_title(self, tid: str, title_id: str) -> dict[str, Any] | None:
        with self._tx() as conn:
            owned = conn.execute("SELECT 1 FROM user_titles WHERE telegram_id = ? AND title_id = ?", (tid, title_id)).fetchone()
            if not owned:
                return None
            conn.execute("UPDATE users SET equipped_title = ?, updated_at = ? WHERE telegram_id = ?", (title_id, self._ts_now(), tid))
            return self._attach_relations(conn, conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

    async def equip_title(self, tid: str, title_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._sync_equip_title, tid, title_id)

    # --- Guilds (Normalized Foreign-Key Tables) ---

    def _load_guild_dict(self, conn: sqlite3.Connection, guild_id: int) -> dict[str, Any] | None:
        g = conn.execute("SELECT * FROM guilds WHERE id = ?", (int(guild_id),)).fetchone()
        if not g:
            return None
        d = dict(g)
        d["owned_titles"] = [r[0] for r in conn.execute("SELECT title_id FROM guild_titles WHERE guild_id = ?", (guild_id,)).fetchall()]
        if "GT1" not in d["owned_titles"]:
            d["owned_titles"].insert(0, "GT1")
        d["members"] = [
            dict(r)
            for r in conn.execute(
                """
                SELECT u.telegram_id, u.name, u.username, u.balance, u.xp, gm.role
                FROM guild_members gm
                JOIN users u ON u.telegram_id = gm.telegram_id
                WHERE gm.guild_id = ? AND u.telegram_id != ?
                ORDER BY u.balance DESC
                """,
                (guild_id, ANON_GROUP_ID),
            ).fetchall()
        ]
        return d

    async def get_guild(self, guild_id: int | str | None) -> dict[str, Any] | None:
        if guild_id is None:
            return None
        try:
            gid = int(guild_id)
        except (TypeError, ValueError):
            return None
        return await asyncio.to_thread(lambda: self._load_guild_dict_locked(gid))

    def _load_guild_dict_locked(self, gid: int) -> dict[str, Any] | None:
        with self._lock:
            return self._load_guild_dict(self._require_conn(), gid)

    def _sync_create_guild(self, leader_id: str, name: str) -> tuple[str, dict[str, Any] | None]:
        cost = CONFIG["GUILD_CREATE_COST"]
        with self._tx() as conn:
            u = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (leader_id,)).fetchone()
            if not u:
                return "missing", None
            if conn.execute("SELECT 1 FROM guild_members WHERE telegram_id = ?", (leader_id,)).fetchone():
                return "already_in_guild", None
            if conn.execute("SELECT 1 FROM guilds WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
                return "name_taken", None
            if u["balance"] < cost:
                return "balance", None
            ts = self._ts_now()
            conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (cost, ts, leader_id))
            cur = conn.execute("INSERT INTO guilds (name, emoji, leader_id, guild_title_id, level, created_at) VALUES (?, '🛡️', ?, 'GT1', 1, ?)", (name, leader_id, ts))
            gid = int(cur.lastrowid)
            conn.execute("INSERT INTO guild_members (guild_id, telegram_id, role, joined_at) VALUES (?, ?, 'leader', ?)", (gid, leader_id, ts))
            conn.execute("INSERT INTO guild_titles (guild_id, title_id, unlocked_at) VALUES (?, 'GT1', ?)", (gid, ts))
            self._add_vault(conn, cost)
            self._log_txn(conn, "guild", leader_id, -cost, note=f"Created guild {name}")
            return "ok", self._load_guild_dict(conn, gid)

    async def create_guild(self, leader_id: str, name: str) -> tuple[str, dict[str, Any] | None]:
        return await asyncio.to_thread(self._sync_create_guild, leader_id, name)

    def _sync_join_guild(self, guild_id: int, tid: str) -> tuple[str, dict[str, Any] | None]:
        with self._tx() as conn:
            g = conn.execute("SELECT id FROM guilds WHERE id = ?", (guild_id,)).fetchone()
            if not g:
                return "missing", None
            if conn.execute("SELECT 1 FROM guild_members WHERE telegram_id = ?", (tid,)).fetchone():
                return "already_in_guild", None
            cnt = conn.execute("SELECT COUNT(*) FROM guild_members WHERE guild_id = ?", (guild_id,)).fetchone()[0]
            if cnt >= CONFIG["GUILD_MAX_MEMBERS"]:
                return "full", None
            conn.execute("INSERT INTO guild_members (guild_id, telegram_id, role, joined_at) VALUES (?, ?, 'member', ?)", (guild_id, tid, self._ts_now()))
            return "ok", self._load_guild_dict(conn, guild_id)

    async def join_guild(self, guild_id: int, tid: str) -> tuple[str, dict[str, Any] | None]:
        return await asyncio.to_thread(self._sync_join_guild, guild_id, tid)

    def _sync_leave_guild(self, tid: str) -> tuple[str, str]:
        with self._tx() as conn:
            gm = conn.execute("SELECT guild_id, role FROM guild_members WHERE telegram_id = ?", (tid,)).fetchone()
            if not gm:
                return "none", ""
            gid = int(gm["guild_id"])
            gname = conn.execute("SELECT name FROM guilds WHERE id = ?", (gid,)).fetchone()[0]
            if gm["role"] == "leader":
                nxt = conn.execute(
                    "SELECT telegram_id FROM guild_members WHERE guild_id = ? AND telegram_id != ? "
                    "ORDER BY CASE role WHEN 'vice' THEN 0 ELSE 1 END ASC, joined_at ASC LIMIT 1",
                    (gid, tid),
                ).fetchone()
                if nxt is None:
                    conn.execute("DELETE FROM guilds WHERE id = ?", (gid,))
                    return "disbanded", gname
                conn.execute("UPDATE guild_members SET role = 'leader' WHERE guild_id = ? AND telegram_id = ?", (gid, nxt[0]))
                conn.execute("UPDATE guilds SET leader_id = ? WHERE id = ?", (nxt[0], gid))
            conn.execute("DELETE FROM guild_members WHERE telegram_id = ?", (tid,))
            return "left", gname

    async def leave_guild(self, tid: str) -> tuple[str, str]:
        return await asyncio.to_thread(self._sync_leave_guild, tid)

    def _sync_disband_guild(self, actor_id: str, guild_id: int | None = None) -> tuple[str, str]:
        with self._tx() as conn:
            if guild_id is None:
                gm = conn.execute("SELECT guild_id, role FROM guild_members WHERE telegram_id = ?", (actor_id,)).fetchone()
                if not gm:
                    return "none", ""
                guild_id = int(gm["guild_id"])
            g = conn.execute("SELECT id, name, leader_id FROM guilds WHERE id = ?", (guild_id,)).fetchone()
            if not g:
                return "none", ""
            if g["leader_id"] != actor_id:
                return "forbidden", g["name"]
            conn.execute("DELETE FROM guilds WHERE id = ?", (guild_id,))
            return "ok", g["name"]

    async def disband_guild(self, actor_id: str, guild_id: int | None = None) -> tuple[str, str]:
        return await asyncio.to_thread(self._sync_disband_guild, actor_id, guild_id)

    def _sync_toggle_vice(self, actor_id: str, guild_id: int, target_id: str) -> tuple[str, dict[str, Any] | None]:
        with self._tx() as conn:
            g = conn.execute("SELECT leader_id FROM guilds WHERE id = ?", (guild_id,)).fetchone()
            if not g or g["leader_id"] != actor_id:
                return "forbidden", None
            gm = conn.execute("SELECT role FROM guild_members WHERE guild_id = ? AND telegram_id = ?", (guild_id, target_id)).fetchone()
            if not gm or gm["role"] == "leader":
                return "invalid", None
            new_role = "member" if gm["role"] == "vice" else "vice"
            conn.execute("UPDATE guild_members SET role = ? WHERE guild_id = ? AND telegram_id = ?", (new_role, guild_id, target_id))
            return new_role, self._load_guild_dict(conn, guild_id)

    async def toggle_vice(self, actor_id: str, guild_id: int, target_id: str) -> tuple[str, dict[str, Any] | None]:
        return await asyncio.to_thread(self._sync_toggle_vice, actor_id, guild_id, target_id)

    def _sync_transfer_leader(self, actor_id: str, guild_id: int, target_id: str) -> tuple[str, dict[str, Any] | None]:
        with self._tx() as conn:
            g = conn.execute("SELECT leader_id FROM guilds WHERE id = ?", (guild_id,)).fetchone()
            if not g or g["leader_id"] != actor_id:
                return "forbidden", None
            if not conn.execute("SELECT 1 FROM guild_members WHERE guild_id = ? AND telegram_id = ?", (guild_id, target_id)).fetchone():
                return "invalid", None
            conn.execute("UPDATE guild_members SET role = 'member' WHERE guild_id = ? AND telegram_id = ?", (guild_id, actor_id))
            conn.execute("UPDATE guild_members SET role = 'leader' WHERE guild_id = ? AND telegram_id = ?", (guild_id, target_id))
            conn.execute("UPDATE guilds SET leader_id = ? WHERE id = ?", (target_id, guild_id))
            return "ok", self._load_guild_dict(conn, guild_id)

    async def transfer_leader(self, actor_id: str, guild_id: int, target_id: str) -> tuple[str, dict[str, Any] | None]:
        return await asyncio.to_thread(self._sync_transfer_leader, actor_id, guild_id, target_id)

    def _sync_kick_member(self, actor_id: str, guild_id: int, target_id: str) -> tuple[str, dict[str, Any] | None]:
        with self._tx() as conn:
            g = conn.execute("SELECT leader_id FROM guilds WHERE id = ?", (guild_id,)).fetchone()
            if not g or g["leader_id"] != actor_id:
                return "forbidden", None
            if target_id == actor_id:
                return "invalid", None
            conn.execute("DELETE FROM guild_members WHERE guild_id = ? AND telegram_id = ?", (guild_id, target_id))
            return "ok", self._load_guild_dict(conn, guild_id)

    async def kick_member(self, actor_id: str, guild_id: int, target_id: str) -> tuple[str, dict[str, Any] | None]:
        return await asyncio.to_thread(self._sync_kick_member, actor_id, guild_id, target_id)

    def _sync_buy_guild_title(self, actor_id: str, guild_id: int, title_obj: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        with self._tx() as conn:
            g = conn.execute("SELECT leader_id FROM guilds WHERE id = ?", (guild_id,)).fetchone()
            if not g or g["leader_id"] != actor_id:
                return "forbidden", None
            if conn.execute("SELECT 1 FROM guild_titles WHERE guild_id = ? AND title_id = ?", (guild_id, title_obj["id"])).fetchone():
                return "owned", self._load_guild_dict(conn, guild_id)
            if title_obj["price"] > 0:
                bal = conn.execute("SELECT balance FROM users WHERE telegram_id = ?", (actor_id,)).fetchone()[0]
                if bal < title_obj["price"]:
                    return "balance", None
                conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (title_obj["price"], self._ts_now(), actor_id))
                self._add_vault(conn, title_obj["price"])
                self._log_txn(conn, "guild", actor_id, -title_obj["price"], note=f"Guild title {title_obj['name']}")
            conn.execute("INSERT INTO guild_titles (guild_id, title_id, unlocked_at) VALUES (?, ?, ?)", (guild_id, title_obj["id"], self._ts_now()))
            conn.execute("UPDATE guilds SET guild_title_id = ? WHERE id = ?", (title_obj["id"], guild_id))
            return "ok", self._load_guild_dict(conn, guild_id)

    async def buy_guild_title(self, actor_id: str, guild_id: int, title_obj: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        return await asyncio.to_thread(self._sync_buy_guild_title, actor_id, guild_id, title_obj)

    def _sync_set_guild_title(self, actor_id: str, guild_id: int, title_id: str) -> tuple[str, dict[str, Any] | None]:
        with self._tx() as conn:
            g = conn.execute("SELECT leader_id FROM guilds WHERE id = ?", (guild_id,)).fetchone()
            if not g or g["leader_id"] != actor_id:
                return "forbidden", None
            if title_id != "GT1" and not conn.execute("SELECT 1 FROM guild_titles WHERE guild_id = ? AND title_id = ?", (guild_id, title_id)).fetchone():
                return "locked", None
            conn.execute("UPDATE guilds SET guild_title_id = ? WHERE id = ?", (title_id, guild_id))
            return "ok", self._load_guild_dict(conn, guild_id)

    async def set_guild_title(self, actor_id: str, guild_id: int, title_id: str) -> tuple[str, dict[str, Any] | None]:
        return await asyncio.to_thread(self._sync_set_guild_title, actor_id, guild_id, title_id)

    # --- Owner Gift, Ledger History, Stats, Hot Backup, Group XP ---

    def _sync_grant_gift(self, target_id: str, amount: int) -> dict[str, Any] | None:
        with self._tx() as conn:
            if not conn.execute("SELECT 1 FROM users WHERE telegram_id = ?", (target_id,)).fetchone():
                return None
            conn.execute("UPDATE users SET balance = balance + ?, updated_at = ? WHERE telegram_id = ?", (amount, self._ts_now(), target_id))
            self._log_txn(conn, "gift", target_id, amount, note="Owner gift (0% tax)")
            return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (target_id,)).fetchone())

    async def grant_gift(self, target_id: str, amount: int) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._sync_grant_gift, target_id, amount)

    def _sync_get_user_transactions(self, tid: str, limit: int = 8) -> list[dict[str, Any]]:
        conn = self._require_conn()
        with self._lock:
            rows = conn.execute(
                "SELECT txn_ref, kind, amount, tax, note, created_at FROM transactions WHERE actor_id = ? ORDER BY id DESC LIMIT ?",
                (str(tid), limit),
            ).fetchall()
            return [dict(r) for r in rows]

    async def get_user_transactions(self, tid: str, limit: int = 8) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._sync_get_user_transactions, tid, limit)

    def _sync_get_admin_stats(self) -> dict[str, Any]:
        conn = self._require_conn()
        with self._lock:
            users_cnt, total_bal = conn.execute("SELECT COUNT(*), COALESCE(SUM(balance), 0) FROM users WHERE telegram_id != ?", (ANON_GROUP_ID,)).fetchone()
            guilds_cnt = conn.execute("SELECT COUNT(*) FROM guilds").fetchone()[0]
            txns_cnt = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            vault = conn.execute("SELECT int_value FROM global_state WHERE key = 'vault'").fetchone()[0]
            db_bytes = self.db_path.stat().st_size if self.db_path.exists() else 0
            wal_path = self.db_path.with_name(self.db_path.name + "-wal")
            if wal_path.exists():
                db_bytes += wal_path.stat().st_size
            return {
                "users": users_cnt,
                "total_balance": total_bal,
                "guilds": guilds_cnt,
                "txns": txns_cnt,
                "vault": vault,
                "db_bytes": db_bytes,
            }

    async def get_admin_stats(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync_get_admin_stats)

    def _sync_backup_to(self, dest_path: Path) -> Path:
        conn = self._require_conn()
        with self._lock:
            dest = sqlite3.connect(str(dest_path))
            try:
                conn.backup(dest)
            finally:
                dest.close()
        return dest_path

    async def backup_to(self, dest_path: Path) -> Path:
        return await asyncio.to_thread(self._sync_backup_to, dest_path)

    def _sync_record_msg_xp(self, tid: str) -> None:
        today, this_week = get_today_ist(), get_week_key_ist()
        with self._tx() as conn:
            self._hydrate_rollover(conn, tid, today, this_week)
            conn.execute(
                "UPDATE users SET daily_msgs = daily_msgs + 1, weekly_msgs = weekly_msgs + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                (CONFIG["XP"]["MSG"], self._ts_now(), tid),
            )

    async def record_msg_xp(self, tg_user: TgUser) -> None:
        await self.get_user(tg_user)
        await asyncio.to_thread(self._sync_record_msg_xp, str(tg_user.id))


# ============================================================================
# 5. RATE LIMITING, AUTO-DELETE & SESSION STORE
# ============================================================================

class RateLimiter:
    """Sliding-window monotonic cooldown limiter per user."""

    def __init__(self, cooldown_sec: float) -> None:
        self._cd = cooldown_sec
        self._hits: dict[str, float] = {}

    def allow(self, key: str) -> bool:
        if self._cd <= 0:
            return True
        now = time.monotonic()
        if now - self._hits.get(key, 0.0) < self._cd:
            return False
        self._hits[key] = now
        if len(self._hits) > 50_000:
            cutoff = now - 300.0
            self._hits = {k: v for k, v in self._hits.items() if v >= cutoff}
        return True


class AutoDeleteManager:
    """Track non-game message auto-delete tasks and cancel cleanly on exit."""

    def __init__(self) -> None:
        self._tasks: dict[tuple[int, int], asyncio.Task[None]] = {}

    def clear(self, chat_id: int | None, message_id: int | None) -> None:
        if not chat_id or not message_id:
            return
        task = self._tasks.pop((chat_id, message_id), None)
        if task and not task.done():
            task.cancel()

    def schedule(self, app: Application, chat_id: int, message_id: int, delay: float | None = None) -> None:
        self.clear(chat_id, message_id)
        wait_s = float(CONFIG["AUTO_DELETE_SEC"] if delay is None else delay)

        async def _worker() -> None:
            try:
                await asyncio.sleep(wait_s)
                await app.bot.delete_message(chat_id=chat_id, message_id=message_id)
            except (asyncio.CancelledError, BadRequest, Forbidden, NetworkError, TimedOut):
                return
            finally:
                self._tasks.pop((chat_id, message_id), None)

        self._tasks[(chat_id, message_id)] = asyncio.create_task(_worker())

    def track(self, app: Application, msg: Message | None) -> None:
        if msg is not None:
            self.schedule(app, msg.chat_id, msg.message_id)

    def touch_query(self, app: Application, update: Update) -> None:
        msg = update.callback_query.message if update.callback_query else None
        if isinstance(msg, Message):
            self.schedule(app, msg.chat_id, msg.message_id)

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


@dataclass
class SessionStore:
    """In-memory active game sessions, invites, locks, and rate limiters."""

    cooldown_sec: float = 1.0
    active_mines: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_attacks: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_quizzes: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_transfers: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_guild_invites: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_locks: set[str] = field(default_factory=set)
    auto_delete: AutoDeleteManager = field(default_factory=AutoDeleteManager)
    command_limiter: RateLimiter = field(init=False)
    xp_limiter: RateLimiter = field(init=False)

    def __post_init__(self) -> None:
        self.command_limiter = RateLimiter(self.cooldown_sec)
        self.xp_limiter = RateLimiter(CONFIG["MSG_COOLDOWN_SEC"])

    def find_active_duel(self, tid: str) -> dict[str, Any] | None:
        return next(
            (d for d in self.active_attacks.values() if tid in (d["p1Id"], d["p2Id"]) and d["status"] in ("pending", "locking", "playing")),
            None,
        )

    def find_pending_transfer(self, tid: str) -> dict[str, Any] | None:
        return next((t for t in self.active_transfers.values() if t["senderId"] == tid and t["status"] == "pending"), None)

    def cleanup_invites(self) -> None:
        now = time.monotonic()
        for k in [k for k, v in self.active_guild_invites.items() if now - v["created_at"] >= CONFIG["GUILD_INVITE_EXPIRE_SEC"]]:
            self.active_guild_invites.pop(k, None)


@dataclass
class BotRuntime:
    """Container holding live Settings, SQLiteDatabase, SessionStore, and logger."""

    settings: Settings
    db: SQLiteDatabase
    sessions: SessionStore
    log: logging.Logger


# Populated inside build_application() / main() so importing this module for tests is side-effect free!
RT: BotRuntime | None = None


def rt() -> BotRuntime:
    if RT is None:
        raise RuntimeError("BotRuntime has not been initialized.")
    return RT


# ============================================================================
# 6. TELEGRAM RESILIENCE HELPERS
# ============================================================================

def kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(rows)


def btn(label: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(label, callback_data=data)


async def with_retry(coro_factory: Callable[[], Awaitable[Any]], retries: int = 2) -> Any:
    """Retry transient Telegram RetryAfter / TimedOut / NetworkError responses."""
    for attempt in range(retries + 1):
        try:
            return await coro_factory()
        except RetryAfter as exc:
            if attempt >= retries:
                raise
            wait_s = min(float(exc.retry_after) + 0.3, 10.0)
            rt().log.warning("RetryAfter %.1fs (attempt %d)", wait_s, attempt + 1)
            await asyncio.sleep(wait_s)
        except (TimedOut, NetworkError):
            if attempt >= retries:
                raise
            await asyncio.sleep(0.5 * (attempt + 1))


async def safe_reply(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    markup: InlineKeyboardMarkup | None = None,
    *,
    auto_delete: bool = False,
    reply_to_msg: bool = True,
) -> Message | None:
    msg = update.effective_message
    if msg is None:
        return None
    reply_id = msg.message_id if (reply_to_msg and update.callback_query is None) else None
    try:
        sent = await with_retry(
            lambda: context.bot.send_message(
                chat_id=msg.chat_id,
                text=text,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
                reply_to_message_id=reply_id,
            )
        )
        if auto_delete:
            rt().sessions.auto_delete.track(context.application, sent)
        return sent
    except (BadRequest, Forbidden) as exc:
        rt().log.debug("safe_reply skipped: %s", exc)
        return None


async def safe_answer(query: Any, text: str | None = None, show_alert: bool = False) -> None:
    try:
        await query.answer(text=text, show_alert=show_alert)
    except (BadRequest, TimedOut, NetworkError):
        return


async def safe_edit(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    markup: InlineKeyboardMarkup | None = None,
    toast: str = "↻ Live data updated!",
    *,
    touch_auto_delete: bool = True,
) -> None:
    query = update.callback_query
    if query is None:
        return
    try:
        msg = query.message
        if isinstance(msg, Message) and msg.photo:
            await with_retry(lambda: query.edit_message_caption(caption=text, parse_mode=ParseMode.HTML, reply_markup=markup))
        else:
            await with_retry(lambda: query.edit_message_text(text=text, parse_mode=ParseMode.HTML, reply_markup=markup))
        if touch_auto_delete:
            rt().sessions.auto_delete.touch_query(context.application, update)
        await safe_answer(query, toast)
    except BadRequest as exc:
        if "message is not modified" in str(exc).lower():
            if touch_auto_delete:
                rt().sessions.auto_delete.touch_query(context.application, update)
            await safe_answer(query, "✅ Already isi page par hain!")
        else:
            await safe_answer(query)


def allow_cmd(update: Update) -> bool:
    u = update.effective_user
    if is_anonymous_group_actor(u):
        return False
    return rt().sessions.command_limiter.allow(str(u.id))


async def cleanup_expired_duels(app: Application) -> None:
    now = time.monotonic()
    for duel_id, duel in list(rt().sessions.active_attacks.items()):
        if duel["status"] == "pending" and now - duel["created_at"] >= CONFIG["ATTACK_PENDING_EXPIRE_SEC"]:
            duel["status"] = "expired"
            rt().sessions.active_attacks.pop(duel_id, None)
            try:
                await app.bot.edit_message_text(
                    chat_id=duel["chatId"],
                    message_id=duel["msgId"],
                    text=f"『 ⌛ <b>{sb('DUEL EXPIRED')}</b> 』\n{MID_DIV}\n<i>{esc(trim_name(duel['p2Name'], 16))} ne time par respond nahi kiya — balance safe.</i>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
        elif duel["status"] == "playing" and not duel.get("rolling") and now - duel["last_action_at"] >= CONFIG["ATTACK_PLAY_TIMEOUT_SEC"]:
            duel["status"] = "expired"
            rt().sessions.active_attacks.pop(duel_id, None)
            await rt().db.refund_attack_duel(duel["p1Id"], duel.get("p1Stake", 0), duel["p2Id"], duel.get("p2Stake", 0))
            try:
                await app.bot.edit_message_text(
                    chat_id=duel["chatId"],
                    message_id=duel["msgId"],
                    text=f"『 ⌛ <b>{sb('DUEL TIMEOUT')}</b> 』\n{MID_DIV}\n<i>Inactivity timeout — dono ke 25% stakes refund ho gaye.</i>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass


async def cleanup_expired_transfers(app: Application) -> None:
    now = time.monotonic()
    for txn_id, txn in list(rt().sessions.active_transfers.items()):
        if txn["status"] == "pending" and now - txn["created_at"] >= CONFIG["TRANSFER_CONFIRM_EXPIRE_SEC"]:
            txn["status"] = "expired"
            rt().sessions.active_transfers.pop(txn_id, None)
            if txn.get("chatId") and txn.get("msgId"):
                rt().sessions.auto_delete.clear(txn["chatId"], txn["msgId"])
                try:
                    await app.bot.edit_message_text(
                        chat_id=txn["chatId"],
                        message_id=txn["msgId"],
                        text=f"『 ⌛ <b>{sb('TRANSFER EXPIRED')}</b> 』\n{MID_DIV}\n<i><code>#{txn['id']}</code> · 2 min me confirm nahi hua — koi $ nahi kata.</i>",
                        parse_mode=ParseMode.HTML,
                    )
                    rt().sessions.auto_delete.schedule(app, txn["chatId"], txn["msgId"])
                except Exception:
                    pass


# ============================================================================
# 7. UI VIEW BUILDERS
# ============================================================================

async def build_start_view(user: dict[str, Any], bot_username: str | None) -> tuple[str, InlineKeyboardMarkup]:
    snap = await rt().db.get_rank_snapshot(user["telegram_id"])
    lv = get_level_info(snap.get("xp", 0))
    text = (
        f"● <b>{sb('ANIVERSE ARENA')}</b>\n{TOP_DIV}\n"
        f"<i>Welcome {esc(snap['name'])} — powered by fast ACID SQLite 3.</i>\n"
        f"➤ <b>{sc('level')}</b> › Lv. {lv['level']} <i>({fmt(lv['currentXp'])}/{fmt(lv['neededXp'])} XP)</i>\n"
        f"➤ <b>{sc('balance')}</b> › <code>${fmt(snap['balance'])}</code>\n"
        f"➤ <b>{sc('global')}</b> › #{snap['global_pos']} / {snap['total_users']}\n"
        f"➤ <b>{sc('streak')}</b> › 🔥 <code>{snap['checkin_streak']}</code> day(s)\n"
        f"➤ <b>{sc('record')}</b> › {snap['wins']}W / {snap['losses']}L <i>({snap['weekly_msgs_cur']} wk msgs)</i>\n"
        f"{MID_DIV}\n"
        f"💬 <b>{sc('quick guide')}</b>\n"
        "<blockquote>• Daily <b>/checkin</b> pays <b>$1,000 + streak bonus</b>\n"
        "• Play /dice, /jackpot, /bid, /quiz &amp; /attack\n"
        "• Check /bal &amp; /history ledger anytime\n"
        "• Shop titles in /store &amp; manage /guild in DM</blockquote>\n"
        f"{MID_DIV}\n"
        "🎁 /checkin · 💰 /bal · 📜 /history\n"
        "🎲 /dice · 🎰 /jackpot · 💣 /bid · 🧠 /quiz\n"
        "⚔️ /attack · 💸 /transfer · 🛡️ /guild · 🛍️ /store\n"
        "👤 /rank · 🏆 /leaderboard · 📖 /guide"
    )
    rows = [
        [btn(f"✦ {sc('guide')} ✦", "act_guide"), btn(f"✦ 👤 {sc('profile')} ✦", "act_rank")],
        [btn(f"✦ 🎁 {sc('check-in')} ✦", "act_checkin"), btn(f"✦ 🛍️ {sc('store')} ✦", "act_store")],
        [btn(f"✦ 💰 {sc('wallet')} ✦", "act_bal"), btn(f"✦ 📜 {sc('history')} ✦", "act_history")],
        [btn(f"✦ 💣 {sc('play bid')} ✦", "act_open_bid"), btn(f"✦ 🧠 {sc('play quiz')} ✦", "act_open_quiz")],
        [btn(f"✦ 🏆 {sc('leaderboard')} ✦", "act_lb"), btn(f"↻ {sc('refresh')}", f"ref_start_{user['telegram_id']}")],
    ]
    if bot_username:
        rows.append([
            InlineKeyboardButton(f"✦ 🛡️ {sc('manage guild dm')} ✦", url=f"https://t.me/{bot_username}?start=guild"),
            InlineKeyboardButton(f"✦ + {sc('add to group')} ✦", url=f"https://t.me/{bot_username}?startgroup=true"),
        ])
    return text, kb(rows)


async def build_rank_view(tid: str) -> tuple[str, InlineKeyboardMarkup]:
    u = await rt().db.get_rank_snapshot(tid)
    lv = get_level_info(u.get("xp", 0))
    uname = f"@{esc(u['username'])}" if u.get("username") else "None"
    t_rank = f"Rank #{u['today_rank']}" if u["today_rank"] else "Unranked"
    w_rank = f"Rank #{u['weekly_rank']}" if u["weekly_rank"] else "Unranked"
    cards_n = len(u.get("cards", []))
    text = (
        f"《 ⚡ <b>{esc(sb((u['name'] or 'PLAYER').upper()))}</b> 》\n{TOP_DIV}\n"
        f"<b>{sc('id')}</b> <code>{u['telegram_id']}</code>\n"
        f"➤ <b>{sc('user')}</b> › {uname}\n"
        f"➤ <b>{sc('title')}</b> › {esc(get_display_title(u['equipped_title']))}\n"
        f"➤ <b>{sc('global')}</b> › #{u['global_pos']} / {u['total_users']}\n{MID_DIV}\n"
        f"➤ <b>{sc('balance')}</b> › <code>${fmt(u['balance'])}</code>\n"
        f"➤ <b>{sc('streak')}</b> › 🔥 <code>{u['checkin_streak']}</code> day(s)\n"
        f"➤ <b>{sc('cards')}</b> › {cards_n} owned\n"
        f"➤ <b>{sc('bid win')}</b> › {format_win_rate(u['bid_wins'], u['bid_losses'])}\n"
        f"➤ <b>{sc('attack win')}</b> › {format_win_rate(u['attack_wins'], u['attack_losses'])}\n{MID_DIV}\n"
        f"➤ <b>{sc('level')}</b> › Lv. {lv['level']} <i>({fmt(lv['currentXp'])}/{fmt(lv['neededXp'])} XP)</i>\n"
        f"{build_progress_bar(lv['currentXp'], lv['neededXp'])}\n{MID_DIV}\n"
        f"➤ <b>{sc('today')}</b> › <code>{u['today_msgs']}</code> msgs · <i>{t_rank}</i>\n"
        f"➤ <b>{sc('weekly')}</b> › <code>{u['weekly_msgs_cur']}</code> msgs · <i>{w_rank}</i>\n{MID_DIV}\n"
        f"<i>{sc('aniverse arena · sqlite3 live profile')}</i>"
    )
    markup = kb([
        [btn(f"✦ 🃏 {sc('cards')} ({cards_n}) ✦", f"rank_cards_{tid}"), btn(f"✦ 📜 {sc('ledger')} ✦", "act_history")],
        [btn(f"✦ 🛍️ {sc('store')} ✦", "act_store"), btn(f"↻ {sc('refresh')}", f"ref_rank_{tid}")],
    ])
    return text, markup


async def build_wallet_view(tid: str) -> tuple[str, InlineKeyboardMarkup]:
    u = await rt().db.get_rank_snapshot(tid)
    vault = await rt().db.get_vault()
    dice_l = max(0, CONFIG["DICE_DAILY_LIMIT"] - u["daily_dice_used"])
    jp_l = max(0, CONFIG["JACKPOT_DAILY_LIMIT"] - u["daily_jackpot_used"])
    qz_l = max(0, CONFIG["QUIZ_DAILY_LIMIT"] - u["daily_quiz_used"])
    atk_l = max(0, CONFIG["ATTACK_DAILY_LIMIT"] - u["daily_attack_used"])
    text = (
        f"『 💰 <b>{sb('WALLET')}</b> 』\n{TOP_DIV}\n"
        f"▸ <b>{sc('balance')}</b> › <code>${fmt(u['balance'])}</code>\n"
        f"▸ <b>{sc('rank')}</b> › #{u['global_pos']} / {u['total_users']}\n"
        f"▸ <b>{sc('streak')}</b> › 🔥 <code>{u['checkin_streak']}</code> day(s) · "
        f"{'✅ Claimed' if u['daily_checked_in'] else '🎁 Ready'}\n"
        f"▸ <b>{sc('vault')}</b> › <code>${fmt(vault)}</code>\n{MID_DIV}\n"
        f"<b>{sc('today quotas left')}</b> <i>(reset {get_time_until_midnight_ist()})</i>\n"
        f"🎲 Dice: <code>{dice_l}/{CONFIG['DICE_DAILY_LIMIT']}</code> · 🎰 Jackpot: <code>{jp_l}/{CONFIG['JACKPOT_DAILY_LIMIT']}</code>\n"
        f"🧠 Quiz: <code>{qz_l}/{CONFIG['QUIZ_DAILY_LIMIT']}</code> · ⚔️ Attack: <code>{atk_l}/{CONFIG['ATTACK_DAILY_LIMIT']}</code>"
    )
    markup = kb([[btn(f"✦ 📜 {sc('history')} ✦", "act_history"), btn(f"✦ 🎁 {sc('check-in')} ✦", "act_checkin")]])
    return text, markup


async def build_history_view(tid: str, name: str) -> tuple[str, InlineKeyboardMarkup]:
    rows = await rt().db.get_user_transactions(tid, limit=8)
    if not rows:
        body = "<i>Abhi koi transaction recorded nahi hai.</i>"
    else:
        lines = []
        for r in rows:
            icon = LEDGER_ICONS.get(r["kind"], "•")
            amt = int(r["amount"])
            sign = f"+${fmt(amt)}" if amt >= 0 else f"-${fmt(abs(amt))}"
            lines.append(f"{icon} <code>{sign}</code> · {esc(r['note'])}\n   <i>{r['txn_ref']} · {r['created_at']}</i>")
        body = "\n".join(lines)
    text = (
        f"『 📜 <b>{sb('LEDGER HISTORY')}</b> 』\n{TOP_DIV}\n"
        f"<i>{esc(trim_name(name, 16))} — last 8 verified SQLite records</i>\n{MID_DIV}\n{body}"
    )
    return text, kb([[btn(f"✦ 💰 {sc('wallet')} ✦", "act_bal"), btn(f"↻ {sc('refresh')}", "act_history")]])


async def build_leaderboard_view(page_num: int, caller_id: str | None) -> tuple[str, InlineKeyboardMarkup]:
    page = page_num if page_num in (1, 2, 3) else 1
    data = await rt().db.get_leaderboard(page, caller_id)
    prev_p = 3 if page == 1 else page - 1
    next_p = 1 if page == 3 else page + 1
    markup = kb([
        [btn(f"✦ ‹ {sc('prev')} ✦", f"lb_p_{prev_p}"), btn(f"↻ {sc('page')} {page}/3", f"lb_p_{page}"), btn(f"✦ {sc('next')} › ✦", f"lb_p_{next_p}")],
        [
            btn(f"• 💰 {sc('rich')}" if page == 1 else f"💰 {sc('rich')}", "lb_p_1"),
            btn(f"• 🛡️ {sc('guild')}" if page == 2 else f"🛡️ {sc('guild')}", "lb_p_2"),
            btn(f"• ⚡ {sc('level')}" if page == 3 else f"⚡ {sc('level')}", "lb_p_3"),
        ],
    ])
    ts = get_timestamp_ist()
    if page == 1:
        lines = [f"{rank_badge(i)} <b>{esc(trim_name(r['name'], 16))}</b> › <code>${fmt(r['balance'])}</code>" for i, r in enumerate(data["rows"])] or ["<i>Abhi koi player nahi hai.</i>"]
        text = (
            f"● 💰 <b>{sb('RICHEST LEADERBOARD')}</b>\n{TOP_DIV}\n"
            + "\n".join(lines) + f"\n{MID_DIV}\n"
            f"📍 <b>{sc('your rank')}</b> › #{data['my_pos'] or '—'} / {data['total_users']} · <code>${fmt(data['my_val'])}</code>\n"
            f"🏦 <b>{sc('global vault')}</b> › <code>${fmt(data['vault'])}</code>\n<i>{ts}</i>"
        )
    elif page == 2:
        lines = [
            f"{rank_badge(i)} {r['emoji']} <b>{esc(trim_name(r['name'], 14))}</b> <i>({find_guild_title(r['guild_title_id'])['emoji']} {find_guild_title(r['guild_title_id'])['name']})</i>\n"
            f"     👥 {r['member_count']}/{CONFIG['GUILD_MAX_MEMBERS']} · <code>${fmt(r['combined_balance'])}</code>"
            for i, r in enumerate(data["rows"])
        ] or ["<i>Abhi koi guild create nahi hui hai.</i>"]
        text = (
            f"● 🛡️ <b>{sb('GUILD LEADERBOARD')}</b>\n{TOP_DIV}\n"
            + "\n".join(lines) + f"\n{MID_DIV}\n"
            f"📍 <b>{sc('your guild')}</b> › {'#' + str(data['my_pos']) + ' / ' + str(data['total_guilds']) + ' · $' + fmt(data['my_val']) if data['my_pos'] else 'None'}\n<i>{ts}</i>"
        )
    else:
        lines = [f"{rank_badge(i)} <b>{esc(trim_name(r['name'], 14))}</b> › <b>Lv.{get_level_info(r['xp'])['level']}</b> <i>({fmt(r['xp'])} XP)</i>" for i, r in enumerate(data["rows"])] or ["<i>Abhi koi player nahi hai.</i>"]
        text = (
            f"● ⚡ <b>{sb('LEVEL LEADERBOARD')}</b>\n{TOP_DIV}\n"
            + "\n".join(lines) + f"\n{MID_DIV}\n"
            f"📍 <b>{sc('your rank')}</b> › #{data['my_pos'] or '—'} / {data['total_users']} · <code>{fmt(data['my_val'])} XP</code>\n<i>{ts}</i>"
        )
    return text, markup


def build_guide_view(page_num: int = 1) -> tuple[str, InlineKeyboardMarkup]:
    page = page_num if page_num in (1, 2, 3, 4) else 1
    prev_p = 4 if page == 1 else page - 1
    next_p = 1 if page == 4 else page + 1
    markup = kb([
        [btn(f"✦ ‹ {sc('prev')} ✦", f"gd_p_{prev_p}"), btn(f"{sc('page')} {page}/4", f"gd_p_{page}"), btn(f"✦ {sc('next')} › ✦", f"gd_p_{next_p}")],
        [btn(f"• 🏠 {sc('start')}" if page == 1 else f"🏠 {sc('start')}", "gd_p_1"), btn(f"• 🎲 {sc('games')}" if page == 2 else f"🎲 {sc('games')}", "gd_p_2")],
        [btn(f"• ⚔️ {sc('pvp & guild')}" if page == 3 else f"⚔️ {sc('pvp & guild')}", "gd_p_3"), btn(f"• ⚡ {sc('xp & rules')}" if page == 4 else f"⚡ {sc('xp & rules')}", "gd_p_4")],
    ])
    if page == 1:
        body = (
            f"● 📖 <b>{sb('GUIDE — QUICK START')}</b>\n{TOP_DIV}\n"
            "<blockquote>1. <b>/checkin</b> (ya /daily) — $1,000 + streak bonus (+$100/day)\n"
            "2. <b>/bal</b> — balance, streak &amp; daily quotas\n"
            "3. <b>/history</b> — verified SQLite transaction ledger\n"
            "4. <b>/store</b> &amp; <b>/guild</b> — titles, relics &amp; clans</blockquote>\n"
            f"{MID_DIV}\n<i>Page 1/4 · Powered by SQLite 3 WAL</i>"
        )
    elif page == 2:
        body = (
            f"● 🎲 <b>{sb('GUIDE — GAMES')}</b>\n{TOP_DIV}\n"
            f"🎲 <b>/dice 1000</b> · 1x–6x multiplier ({CONFIG['DICE_DAILY_LIMIT']}/day)\n"
            f"🎰 <b>/jackpot</b> · 3/3 = $50k · 2/3 = $20k ({CONFIG['JACKPOT_DAILY_LIMIT']}/day)\n"
            f"🧠 <b>/quiz [easy|medium|hard] [bet]</b> · 2x / 3x / 4x ({CONFIG['QUIZ_DAILY_LIMIT']}/day)\n"
            f"💣 <b>/bid [bet] [easy|medium|hard]</b> · 3×3 Mines ($1k–$100k)\n"
            f"{MID_DIV}\n<i>Page 2/4 · Atomic balance protection</i>"
        )
    elif page == 3:
        body = (
            f"● ⚔️ <b>{sb('GUIDE — PVP & GUILDS')}</b>\n{TOP_DIV}\n"
            f"⚔️ <b>/attack @user</b> · 5 rounds dice, tie → Overtime\n"
            "<blockquote>Winner steals <b>25%</b> · Reject = <b>-5%</b> (→ Vault)</blockquote>\n"
            f"💸 <b>/transfer @user [amount]</b> · {get_transfer_tax_pct_text()} tax → Vault\n"
            f"🛡️ <b>/guild create Name</b> · ${fmt(CONFIG['GUILD_CREATE_COST'])} · max {CONFIG['GUILD_MAX_MEMBERS']} members\n"
            f"{MID_DIV}\n<i>Page 3/4 · Acid transactions</i>"
        )
    else:
        body = (
            f"● ⚡ <b>{sb('GUIDE — XP & RULES')}</b>\n{TOP_DIV}\n"
            "<blockquote>Lv.1 → 100 XP · Lv.2 → 200 XP · Lv.3 → 400 XP (2x)\n"
            "Group msg: +10 XP (5s cd) · Check-in: +50 XP\n"
            "Game play: +20 XP · Game win: +40 XP</blockquote>\n"
            "⏳ Daily limits reset <b>12:00 AM IST</b> · Weekly: <b>Mon IST</b>\n"
            f"{MID_DIV}\n<i>Page 4/4 · CHECK (balance &gt;= 0) enforced</i>"
        )
    return body, markup


def build_store_main_view(u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        f"『 🛍️ <b>{sb('ANIVERSE STORE')}</b> 』\n{TOP_DIV}\n"
        f"▸ <b>{sc('balance')}</b> › <code>${fmt(u['balance'])}</code>\n"
        f"▸ <b>{sc('equipped')}</b> › <b>{esc(get_display_title(u['equipped_title']))}</b>\n"
        f"▸ <b>{sc('titles')}</b> › <code>{len(u.get('owned_titles', []))}/{len(STORE_TITLES)}</code> · "
        f"<b>{sc('items')}</b> › <code>{len(u.get('inventory', []))}</code>\n{MID_DIV}\n"
        "<i>Category chunein:</i>"
    )
    return text, kb([
        [btn(f"✦ 👑 {sc('titles')} (10) ✦", "st_cat_titles"), btn(f"✦ ⚡ {sc('artifacts')} ✦", "st_cat_artifacts")],
        [btn(f"✦ 🌀 {sc('auras')} ✦", "st_cat_auras"), btn(f"✦ 🎟️ {sc('passes')} ✦", "st_cat_passes")],
        [btn(f"✦ 👤 {sc('profile')} ✦", "act_rank"), btn(f"↻ {sc('refresh')}", "st_home")],
    ])


def build_store_cat_view(cat_key: str, u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    cat = STORE_CATEGORIES.get(cat_key, STORE_CATEGORIES["titles"])
    items = STORE_TITLES if cat_key == "titles" else STORE_ITEMS.get(cat_key, ())
    owned = set(u.get("owned_titles", []) if cat_key == "titles" else u.get("inventory", []))
    rows = []
    for it in items:
        tag = "EQUIPPED" if (cat_key == "titles" and u["equipped_title"] == it["id"]) else ("OWNED" if it["id"] in owned else f"${fmt(it['price'])}")
        rows.append([btn(f"✦ {it['emoji']} {it['name']} — {tag} ✦", f"st_itm_{cat_key}_{it['id']}")])
    rows.append([btn(f"‹ {sc('store')}", "st_home"), btn(f"↻ {sc('refresh')}", f"st_cat_{cat_key}")])
    return f"『 {cat['icon']} <b>{sb(cat['title'])}</b> 』\n{TOP_DIV}\n▸ <b>{sc('balance')}</b> › <code>${fmt(u['balance'])}</code>\n<i>{esc(cat['subtitle'])}</i>", kb(rows)


def build_store_item_view(cat_key: str, item_id: str, u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    cat = STORE_CATEGORIES.get(cat_key, STORE_CATEGORIES["titles"])
    item = find_store_item(cat_key, item_id)
    if not item:
        return build_store_main_view(u)
    is_title = cat_key == "titles"
    owned = item["id"] in (u.get("owned_titles", []) if is_title else u.get("inventory", []))
    equipped = is_title and u["equipped_title"] == item["id"]
    status = "✅ Equipped" if equipped else ("🎒 Owned" if owned else "🔒 Locked")
    text = (
        f"『 {item['emoji']} <b>{sb(item['name'].upper())}</b> 』\n{TOP_DIV}\n"
        f"▸ <b>{sc('tier')}</b> › <code>{esc(item['tier'])}</code> · <b>{sc('price')}</b> › <code>${fmt(item['price'])}</code>\n"
        f"▸ <b>{sc('status')}</b> › <b>{status}</b>\n{MID_DIV}\n<blockquote><i>{esc(item['desc'])}</i></blockquote>\n"
        f"▸ <b>{sc('balance')}</b> › <code>${fmt(u['balance'])}</code>"
    )
    rows: list[list[InlineKeyboardButton]] = []
    if is_title and owned and not equipped:
        rows.append([btn(f"✦ ⚡ {sc('equip title')} ✦", f"st_eq_{item['id']}")])
    elif not owned:
        rows.append([btn(f"✦ 💳 {sc('buy')} · ${fmt(item['price'])} ✦", f"st_buy_{cat_key}_{item['id']}")])
    rows.append([btn(f"‹ {sc(cat['title'])}", f"st_cat_{cat_key}")])
    return text, kb(rows)


def build_guild_panel_view(g: dict[str, Any], actor_id: str) -> tuple[str, InlineKeyboardMarkup]:
    members = g["members"]
    total_bal = sum(int(m["balance"]) for m in members)
    lv = get_level_info(sum(int(m["xp"]) for m in members))
    gt = find_guild_title(g["guild_title_id"])
    role_map = {"leader": "👑 Leader", "vice": "⚡ Vice-Leader", "member": "🛡️ Member"}
    actor_role = next((m["role"] for m in members if m["telegram_id"] == actor_id), "member")
    roster = [
        f"{i + 1}. {role_map[m['role']]} <b>{esc(trim_name(m['name'], 14))}</b> · <code>${fmt(m['balance'])}</code>"
        for i, m in enumerate(members)
    ] or ["<i>No members</i>"]
    gid = g["id"]
    text = (
        f"『 {g['emoji']} <b>{sb(g['name'].upper())}</b> 』\n{TOP_DIV}\n"
        f"▸ <b>{sc('title')}</b> › {gt['emoji']} <b>{gt['name']}</b> · Lv.{lv['level']}\n"
        f"{build_progress_bar(lv['currentXp'], lv['neededXp'])}\n"
        f"▸ <b>{sc('role')}</b> › {role_map[actor_role]} · <b>{sc('members')}</b> › <code>{len(members)}/{CONFIG['GUILD_MAX_MEMBERS']}</code>\n"
        f"▸ <b>{sc('combined $')}</b> › <b>${fmt(total_bal)}</b>\n{MID_DIV}\n"
        "<blockquote>" + "\n".join(roster) + f"</blockquote>\n{MID_DIV}\n<i>Invite:</i> <code>/guild invite @user</code>"
    )
    rows = [[btn(f"✦ 🏅 {sc('guild titles')} ✦", f"gld_titles_{gid}")]]
    if actor_role == "leader":
        rows.append([btn(f"✦ ⚙️ {sc('manage roles')} ✦", f"gld_roles_{gid}_0")])
        rows.append([btn(f"🗑️ {sc('disband guild')}", f"gld_disband_{gid}")])
    else:
        rows.append([btn(f"🚪 {sc('leave guild')}", f"gld_leave_{gid}")])
    rows.append([btn(f"↻ {sc('refresh')}", f"gld_panel_{gid}")])
    return text, kb(rows)


def build_guild_titles_view(g: dict[str, Any], actor_id: str) -> tuple[str, InlineKeyboardMarkup]:
    is_leader = g["leader_id"] == actor_id
    owned = set(g["owned_titles"])
    cur = g["guild_title_id"]
    lines = [f"{t['emoji']} <b>{t['name']}</b> · <code>${fmt(t['price'])}</code> · <b>{'✅ EQUIPPED' if cur == t['id'] else ('🎒 OWNED' if t['id'] in owned else '🔒 LOCKED')}</b>" for t in GUILD_TITLES]
    rows: list[list[InlineKeyboardButton]] = []
    if is_leader:
        for i in range(0, len(GUILD_TITLES), 2):
            pair = []
            for t in GUILD_TITLES[i : i + 2]:
                if cur == t["id"]:
                    pair.append(btn(f"• {t['emoji']} {t['name']}", f"gld_settitle_{g['id']}_{t['id']}"))
                elif t["id"] in owned:
                    pair.append(btn(f"Equip {t['emoji']} {t['name']}", f"gld_settitle_{g['id']}_{t['id']}"))
                else:
                    pair.append(btn(f"Buy {t['emoji']} {t['name']} (${fmt(t['price'])})", f"gld_buytitle_{g['id']}_{t['id']}"))
            rows.append(pair)
    rows.append([btn(f"‹ {sc('back')}", f"gld_panel_{g['id']}")])
    return f"『 🏅 <b>{sb('GUILD TITLES')}</b> 』\n{TOP_DIV}\n<blockquote>" + "\n".join(lines) + "</blockquote>", kb(rows)


def build_guild_roles_view(g: dict[str, Any], page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    members = g["members"]
    per_page = 4
    total_pages = max(1, (len(members) + per_page - 1) // per_page)
    p = max(0, min(page, total_pages - 1))
    rows: list[list[InlineKeyboardButton]] = []
    for m in members[p * per_page : (p + 1) * per_page]:
        short = trim_name(m["name"], 10)
        if m["role"] == "leader":
            rows.append([btn(f"👑 {short} (Leader)", "gld_noop")])
        else:
            rows.append([
                btn(f"⬇️ Demote {short}" if m["role"] == "vice" else f"⚡ Vice {short}", f"gld_vice_{g['id']}_{m['telegram_id']}_{p}"),
                btn(f"👑 Leader {short}", f"gld_lead_{g['id']}_{m['telegram_id']}"),
                btn("✕ Kick", f"gld_kick_{g['id']}_{m['telegram_id']}_{p}"),
            ])
    if total_pages > 1:
        rows.append([btn("‹ Prev", f"gld_roles_{g['id']}_{(p - 1) % total_pages}"), btn("Next ›", f"gld_roles_{g['id']}_{(p + 1) % total_pages}")])
    rows.append([btn(f"‹ {sc('back')}", f"gld_panel_{g['id']}")])
    return f"『 ⚙️ <b>{sb('MANAGE ROLES')}</b> 』\n{TOP_DIV}\n<i>{esc(g['name'])} · Page {p + 1}/{total_pages}</i>", kb(rows)


def build_mine_board(game: dict[str, Any], reveal: bool = False) -> tuple[str, InlineKeyboardMarkup]:
    mult, payout = calc_bid_multiplier(game), calc_bid_payout(game)
    text = (
        f"『 💣 <b>{sb('MINES · ' + game['modeLabel'])}</b> 』 {game['modeIcon']}\n{TOP_DIV}\n"
        f"<b>{esc(trim_name(game['name'], 14))}</b> · <code>{len(game['bombs'])}</code> bombs · "
        f"<code>{len(game['opened'])}/{game['safeTotal']}</code> gems\n"
        f"<blockquote>▸ <b>{sc('stake')}</b> › <code>${fmt(game['bet'])}</code> · <b>{sc('mult')}</b> › <b>{mult:.1f}×</b>\n"
        f"▸ <b>{sc('cashout')}</b> › <b>${fmt(payout)}</b></blockquote>"
    )
    rows: list[list[InlineKeyboardButton]] = []
    for r in range(3):
        rows.append([
            btn("💎" if (r * 3 + c) in game["opened"] else ("💥" if reveal and (r * 3 + c) in game["bombs"] else "⬜"), f"bid_c_{game['id']}_{r * 3 + c}")
            for c in range(3)
        ])
    if not reveal:
        rows.append([btn(f"✦ 💸 {sc('cashout')} · ${fmt(payout)} ✦", f"bid_out_{game['id']}")])
    return text, kb(rows)


def build_attack_board(duel: dict[str, Any]) -> str:
    is_ot = duel["round"] > 5
    p1_s, p2_s = esc(trim_name(duel["p1Name"], 11)), esc(trim_name(duel["p2Name"], 11))
    title = f"『 ⚡ <b>{sb('OVERTIME R' + str(duel['round']))}</b> 』" if is_ot else f"『 ⚔️ <b>{sb('ROUND ' + str(duel['round']) + '/5')}</b> 』"
    hist = list(duel["history"])
    if duel["turn"] == 2 and duel["p1Roll"] is not None:
        hist.append(f"<code>R{duel['round']}</code> · <b>{duel['p1Roll']}</b> ▸ …")
    log_txt = "\n".join(hist[-8:]) if hist else "<i>Waiting for first dice roll…</i>"
    turn_name = p1_s if duel["turn"] == 1 else p2_s
    return (
        f"{title}\n{TOP_DIV}\n<b>{p1_s}</b> <code>[{duel['p1Score']}]</code> ━━ <code>[{duel['p2Score']}]</code> <b>{p2_s}</b>\n"
        f"<blockquote>{log_txt}</blockquote>\n{MID_DIV}\n"
        f"▸ <b>{sc('pot')}</b> › <code>${fmt(duel['p1Stake'] + duel['p2Stake'])}</code> · <b>{sc('turn')}</b> › <b>{turn_name}</b>"
    )


# ============================================================================
# 8. COMMAND HANDLERS (21 COMMANDS + ALIASES + GROUP XP LISTENER)
# ============================================================================

async def send_rank_card(update: Update, context: ContextTypes.DEFAULT_TYPE, tid: str) -> None:
    text, markup = await build_rank_view(tid)
    msg = update.effective_message
    if msg is None:
        return
    reply_id = msg.message_id if update.callback_query is None else None
    try:
        photos = await context.bot.get_user_profile_photos(int(tid), offset=0, limit=1)
        if photos.total_count > 0 and photos.photos and photos.photos[0]:
            sent = await with_retry(
                lambda: context.bot.send_photo(
                    chat_id=msg.chat_id,
                    photo=photos.photos[0][-1].file_id,
                    caption=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                    reply_to_message_id=reply_id,
                )
            )
            rt().sessions.auto_delete.track(context.application, sent)
            return
    except Exception:
        pass
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    if context.args and context.args[0].lower() == "guild" and update.effective_chat.type == ChatType.PRIVATE:
        g = await rt().db.get_guild(u["guild_id"])
        if g:
            text, markup = build_guild_panel_view(g, u["telegram_id"])
            await safe_reply(update, context, text, markup, auto_delete=True)
            return
        await safe_reply(update, context, f"『 🛡️ <b>{sb('GUILD SYSTEM')}</b> 』\n{TOP_DIV}\n<i>Create:</i> <code>/guild create Name</code> (<code>${fmt(CONFIG['GUILD_CREATE_COST'])}</code>)", auto_delete=True)
        return
    text, markup = await build_start_view(u, context.bot.username)
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_rank(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message or not update.effective_user:
        return
    if not rt().sessions.command_limiter.allow(str(update.effective_user.id)):
        return
    reply = update.effective_message.reply_to_message
    arg = (context.args[0] if context.args else "").strip()
    target: dict[str, Any] | None = None
    if reply and reply.from_user and not reply.from_user.is_bot and str(reply.from_user.id) != ANON_GROUP_ID:
        target = await rt().db.get_user(reply.from_user)
    elif arg.startswith("@"):
        target = await rt().db.find_user_by_username(arg)
    elif arg.isdigit() and arg != ANON_GROUP_ID:
        target = await rt().db.find_user_by_id(arg)
    else:
        if is_anonymous_group_actor(update.effective_user):
            return
        target = await rt().db.get_user(update.effective_user)
    if not target:
        await safe_reply(update, context, "❌ Ye user bot me registered nahi hai.", auto_delete=True)
        return
    await send_rank_card(update, context, target["telegram_id"])


async def cmd_bal(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = await build_wallet_view(u["telegram_id"])
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = await build_history_view(u["telegram_id"], u["name"])
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_leaderboard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not rt().sessions.command_limiter.allow(str(update.effective_user.id)):
        return
    if not is_anonymous_group_actor(update.effective_user):
        await rt().db.get_user(update.effective_user)
    arg = (context.args[0] if context.args else "").lower()
    page = 2 if arg in ("2", "guild", "guilds") else (3 if arg in ("3", "level", "xp") else 1)
    text, markup = await build_leaderboard_view(page, str(update.effective_user.id))
    await safe_reply(update, context, text, markup, auto_delete=True)


async def _do_checkin(tg_user: TgUser) -> tuple[bool, str, InlineKeyboardMarkup, str]:
    ok, u, reward, streak_bonus = await rt().db.claim_checkin(tg_user)
    next_in = get_time_until_midnight_ist()
    lv = get_level_info(u["xp"])
    if not ok:
        text = (
            f"● ⏳ <b>{sb('ALREADY CLAIMED')}</b>\n{TOP_DIV}\n"
            f"➤ <b>{sc('streak')}</b> › 🔥 <code>{u['checkin_streak']}</code> day(s)\n"
            f"➤ <b>{sc('balance')}</b> › <code>${fmt(u['balance'])}</code>\n"
            f"⏳ <b>{sc('next claim')}</b> › <code>{next_in}</code> <i>(12:00 AM IST)</i>"
        )
        return False, text, kb([[btn(f"✦ 💰 {sc('wallet')} ✦", "act_bal"), btn(f"✦ 🏆 {sc('top')} ✦", "act_lb")]]), next_in
    text = (
        f"● 🎁 <b>{sb('DAILY CHECK-IN')}</b>\n{TOP_DIV}\n"
        f"➤ <b>{sc('base')}</b> › <code>+${fmt(CONFIG['CHECKIN_REWARD'])}</code> · "
        f"<b>{sc('streak')}</b> › 🔥 <code>{u['checkin_streak']}d</code> (<code>+${fmt(streak_bonus)}</code>)\n"
        f"➤ <b>{sc('total')}</b> › <b>+${fmt(reward)}</b> &amp; <code>+{CONFIG['XP']['CHECKIN']} XP</code>\n"
        f"➤ <b>{sc('balance')}</b> › <code>${fmt(u['balance'])}</code> · Lv.{lv['level']}\n"
        f"{build_progress_bar(lv['currentXp'], lv['neededXp'])}\n{MID_DIV}\n"
        f"⏳ <b>{sc('next claim')}</b> › <code>{next_in}</code>"
    )
    return True, text, kb([[btn(f"✦ 💰 {sc('wallet')} ✦", "act_bal"), btn(f"✦ 📜 {sc('history')} ✦", "act_history")]]), next_in


async def cmd_checkin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    _, text, markup, _ = await _do_checkin(update.effective_user)
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_guide(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not rt().sessions.command_limiter.allow(str(update.effective_user.id)):
        return
    arg = (context.args[0] if context.args else "").lower()
    page = 2 if arg in ("2", "games") else (3 if arg in ("3", "pvp", "guild") else (4 if arg in ("4", "xp", "rules") else 1))
    text, markup = build_guide_view(page)
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_dice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    tid = str(update.effective_user.id)
    lock_key = f"dice_{tid}"
    if lock_key in rt().sessions.active_locks:
        await safe_reply(update, context, f"⏳ <i>{sc('wait')} — pehla roll khatam hone dein.</i>")
        return
    amount = is_valid_int_amount(context.args[0]) if context.args else None
    if amount is None or amount < CONFIG["DICE_MIN_BET"]:
        await safe_reply(update, context, f"🎲 <b>{sb('DICE BET')}</b>\nUsage: <code>/dice 1000</code> · Min: <code>${fmt(CONFIG['DICE_MIN_BET'])}</code>")
        return
    await rt().db.get_user(update.effective_user)
    status, u = await rt().db.try_start_dice(tid, amount)
    if status == "limit":
        await safe_reply(update, context, f"🚫 Daily dice limit reached (0/{CONFIG['DICE_DAILY_LIMIT']}). Reset: <code>{get_time_until_midnight_ist()}</code>")
        return
    if status == "balance":
        await safe_reply(update, context, f"❌ Low balance! Current: <code>${fmt(u['balance'])}</code>")
        return

    rt().sessions.active_locks.add(lock_key)
    try:
        dice_msg = await context.bot.send_dice(chat_id=update.effective_chat.id, reply_to_message_id=update.effective_message.message_id)
        rolled = dice_msg.dice.value if dice_msg.dice else random.randint(1, 6)
        await asyncio.sleep(3.0)
        final = await rt().db.settle_dice(tid, amount, rolled)
        left = max(0, CONFIG["DICE_DAILY_LIMIT"] - final["daily_dice_used"])
        lv = get_level_info(final["xp"])
        await safe_reply(
            update, context,
            f"● 🎲 <b>{sb('DICE')} · {rolled}</b>\n{MID_DIV}\n"
            f"{'🔥 <b>' + str(rolled) + 'x WIN</b>' if rolled > 1 else '😐 <b>1x RETURN</b>'}\n"
            f"➤ Bet <code>${fmt(amount)}</code> → Payout <code>${fmt(amount * rolled)}</code>\n"
            f"➤ Bal <code>${fmt(final['balance'])}</code> · Lv.{lv['level']} · Left <code>{left}/{CONFIG['DICE_DAILY_LIMIT']}</code>",
        )
    except Exception as exc:
        await rt().db.refund_dice(tid, amount)
        rt().log.exception("Dice failed: %s", exc)
    finally:
        rt().sessions.active_locks.discard(lock_key)


async def run_jackpot_spin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tg_user = update.effective_user
    if not tg_user or is_anonymous_group_actor(tg_user):
        return
    tid = str(tg_user.id)
    lock_key = f"jp_{tid}"
    query = update.callback_query
    if lock_key in rt().sessions.active_locks:
        if query:
            await safe_answer(query, "⏳ Spin chal raha hai!", show_alert=True)
        return
    await rt().db.get_user(tg_user)
    ok, locked = await rt().db.try_start_jackpot(tid)
    if not ok:
        msg = f"🚫 Jackpot limit reached! Reset: {get_time_until_midnight_ist()}"
        if query:
            await safe_answer(query, msg, show_alert=True)
        await safe_reply(update, context, msg)
        return
    if query:
        await safe_answer(query, "🎰 Spinning...")

    rt().sessions.active_locks.add(lock_key)
    n = len(JACKPOT_ICONS)
    icon_at = lambda i: JACKPOT_ICONS[i % n]
    spin_no = locked["daily_jackpot_used"]

    def frame(reels: list[int], locks: list[bool], txt: str, pct: int) -> str:
        top = [icon_at(i - 1) for i in reels]
        mid = [f"【{icon_at(i)}】" if locks[p] else f" {icon_at(i)} " for p, i in enumerate(reels)]
        bot = [icon_at(i + 1) for i in reels]
        return (
            f"● 🎰 <b>{sb('ANIME JACKPOT')}</b>\n{TOP_DIV}\n"
            f"<i>{esc(trim_name(locked['name'], 16))} · Spin #{spin_no}/{CONFIG['JACKPOT_DAILY_LIMIT']}</i>\n{MID_DIV}\n"
            f"▫ {top[0]} · {top[1]} · {top[2]} ▫\n"
            f"▸ {mid[0]} ┃ {mid[1]} ┃ {mid[2]} ◂\n"
            f"▫ {bot[0]} · {bot[1]} · {bot[2]} ▫\n{MID_DIV}\n"
            f"<i>{txt}</i>\n{build_progress_bar(pct, 100, 10)}"
        )

    sent: Message | None = None
    try:
        r1, r2, r3 = random.randrange(n), random.randrange(n), random.randrange(n)
        sent = await safe_reply(update, context, frame([random.randrange(n) for _ in range(3)], [False, False, False], "starting reels...", 15))

        async def edit(text: str) -> None:
            if sent:
                try:
                    await with_retry(lambda: context.bot.edit_message_text(chat_id=sent.chat_id, message_id=sent.message_id, text=text, parse_mode=ParseMode.HTML), retries=1)
                except Exception:
                    pass

        await asyncio.sleep(0.7)
        await edit(frame([r1, random.randrange(n), random.randrange(n)], [True, False, False], f"reel 1 locked · {icon_at(r1)}", 50))
        await asyncio.sleep(0.8)
        await edit(frame([r1, r2, random.randrange(n)], [True, True, False], "2/3 matched — slowing reel 3!" if r1 == r2 else "reel 2 locked", 82))
        await asyncio.sleep(0.85)

        if r1 == r2 == r3:
            reward, head, lbl = CONFIG["JACKPOT_WIN_3"], f"🏆 <b>{sb('MEGA JACKPOT')}</b>", "Mega Jackpot 3/3"
        elif r1 == r2 or r2 == r3 or r1 == r3:
            reward, head, lbl = CONFIG["JACKPOT_WIN_2"], f"✨ <b>{sb('DOUBLE MATCH')}</b>", "Double Match 2/3"
        else:
            reward, head, lbl = 0, f"💀 <b>{sb('NO MATCH')}</b>", "No match"
        final = await rt().db.settle_jackpot(tid, reward, lbl)
        left = max(0, CONFIG["JACKPOT_DAILY_LIMIT"] - final["daily_jackpot_used"])
        res_text = (
            f"● {head}\n{TOP_DIV}\n"
            f"▸ 【{icon_at(r1)}】 ┃ 【{icon_at(r2)}】 ┃ 【{icon_at(r3)}】 ◂\n{MID_DIV}\n"
            f"➤ Prize: <code>+${fmt(reward)}</code> · Bal: <code>${fmt(final['balance'])}</code> · Left: <code>{left}/{CONFIG['JACKPOT_DAILY_LIMIT']}</code>"
        )
        rows = [[btn(f"✦ 🎰 {sc('spin again')} ({left}) ✦", f"jp_again_{tid}")]] if left > 0 else []
        rows.append([btn(f"✦ 💰 {sc('wallet')} ✦", "act_bal"), btn(f"✦ 🏆 {sc('top')} ✦", "act_lb")])
        if sent:
            try:
                await context.bot.edit_message_text(chat_id=sent.chat_id, message_id=sent.message_id, text=res_text, parse_mode=ParseMode.HTML, reply_markup=kb(rows))
                return
            except Exception:
                pass
        await safe_reply(update, context, res_text, kb(rows))
    except Exception as exc:
        if sent is None:
            await rt().db.refund_jackpot(tid)
        rt().log.exception("Jackpot error: %s", exc)
    finally:
        rt().sessions.active_locks.discard(lock_key)


async def cmd_jackpot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    await run_jackpot_spin(update, context)


async def cmd_quiz(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    tid = str(update.effective_user.id)
    u = await rt().db.get_user(update.effective_user)
    args = context.args or []
    if len(args) != 2 or args[0].lower() not in QUIZ_MODE_ICON:
        await safe_reply(update, context, f"🧠 <b>{sb('QUIZ BET')}</b>\nSyntax: <code>/quiz [easy|medium|hard] [amount]</code>\nEasy 2x · Med 3x · Hard 4x · Min <code>${fmt(CONFIG['QUIZ_MIN_BET'])}</code>")
        return
    mode, amount = args[0].lower(), is_valid_int_amount(args[1])
    if amount is None or amount < CONFIG["QUIZ_MIN_BET"]:
        await safe_reply(update, context, f"❌ Minimum bet <code>${fmt(CONFIG['QUIZ_MIN_BET'])}</code>.")
        return
    status, locked = await rt().db.try_start_quiz(tid, amount)
    if status == "limit":
        await safe_reply(update, context, f"🚫 Quiz limit reached (0/{CONFIG['QUIZ_DAILY_LIMIT']}).")
        return
    if status == "balance":
        await safe_reply(update, context, f"❌ Low balance: <code>${fmt(u['balance'])}</code>")
        return
    item = random.choice(QUIZ_BANK[mode])
    mult = CONFIG["QUIZ_MULTIPLIERS"][mode]
    qz_id = gen_short_id(byte_len=4)
    rt().sessions.active_quizzes[qz_id] = {
        "userId": tid, "mode": mode, "bet": amount, "mult": mult,
        "payout": amount * mult, "correctIndex": item["a"], "correctText": item["o"][item["a"]], "answered": False,
    }
    markup = kb([[btn(f"{('A', 'B', 'C', 'D')[i]}. {opt}", f"qz_ans_{qz_id}_{i}")] for i, opt in enumerate(item["o"])])
    sent = await safe_reply(
        update, context,
        f"● 🧠 <b>{sb('QUIZ · ' + mode.upper())}</b> {QUIZ_MODE_ICON[mode]}\n{TOP_DIV}\n"
        f"Bet: <code>${fmt(amount)}</code> → Payout: <code>${fmt(amount * mult)}</code> ({mult}x)\n{MID_DIV}\n❓ <b>{esc(item['q'])}</b>",
        markup,
    )
    if sent is None:
        rt().sessions.active_quizzes.pop(qz_id, None)
        await rt().db.refund_quiz(tid, amount)


async def cmd_bid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    tid = str(update.effective_user.id)
    u = await rt().db.get_user(update.effective_user)
    args = context.args or []
    amount = is_valid_int_amount(args[0]) if len(args) == 2 else None
    mode_key = args[1].lower() if len(args) == 2 else ""
    mode = CONFIG["BID_MODES"].get(mode_key)
    if amount is None or not mode:
        await safe_reply(update, context, f"💣 <b>{sb('MINES ARENA')}</b>\nSyntax: <code>/bid [amount] [easy|medium|hard]</code>\nRange: <code>${fmt(CONFIG['BID_MIN_BET'])}–${fmt(CONFIG['BID_MAX_BET'])}</code>")
        return
    if not (CONFIG["BID_MIN_BET"] <= amount <= CONFIG["BID_MAX_BET"]):
        await safe_reply(update, context, f"❌ Bet must be between <code>${fmt(CONFIG['BID_MIN_BET'])}</code> and <code>${fmt(CONFIG['BID_MAX_BET'])}</code>.")
        return
    ok, locked = await rt().db.try_start_bid(tid, amount)
    if not ok:
        await safe_reply(update, context, f"❌ Low balance: <code>${fmt(u['balance'])}</code>")
        return
    game_id = gen_short_id(byte_len=4)
    game = {
        "id": game_id, "userId": tid, "name": locked["name"], "modeKey": mode_key,
        "modeLabel": mode["label"], "modeIcon": mode["icon"], "bet": amount,
        "step_mult": mode["step_mult"], "bombs": random.sample(range(9), k=mode["bombs"]),
        "safeTotal": 9 - mode["bombs"], "opened": [], "active": True, "busy": False,
    }
    rt().sessions.active_mines[game_id] = game
    text, markup = build_mine_board(game)
    if await safe_reply(update, context, text, markup) is None:
        rt().sessions.active_mines.pop(game_id, None)
        await rt().db.refund_bid(tid, amount)


async def cmd_attack(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    await cleanup_expired_duels(context.application)
    p1 = await rt().db.get_user(update.effective_user)
    args = context.args or []
    reply = update.effective_message.reply_to_message
    target: dict[str, Any] | None = None
    raw_amt: str | None = None
    if reply and reply.from_user and not reply.from_user.is_bot and str(reply.from_user.id) != ANON_GROUP_ID:
        target = await rt().db.get_user(reply.from_user)
        raw_amt = args[0] if args else None
    elif args and args[0].startswith("@"):
        target = await rt().db.find_user_by_username(args[0])
        raw_amt = args[1] if len(args) > 1 else None
    if not target:
        await safe_reply(update, context, f"⚔️ <b>{sb('ARENA DUEL')}</b>\nSyntax: <code>/attack @user</code> (ya reply) · Min bal: <code>${fmt(CONFIG['ATTACK_MIN_BAL'])}</code>")
        return
    if target["telegram_id"] == p1["telegram_id"]:
        await safe_reply(update, context, "❌ Khud par attack nahi kar sakte.")
        return
    req_bal = CONFIG["ATTACK_MIN_BAL"]
    if raw_amt is not None:
        parsed = is_valid_int_amount(raw_amt)
        if parsed is None or parsed < CONFIG["ATTACK_MIN_BAL"]:
            await safe_reply(update, context, f"❌ Minimum duel bet <code>${fmt(CONFIG['ATTACK_MIN_BAL'])}</code>.")
            return
        req_bal = parsed
    if rt().sessions.find_active_duel(p1["telegram_id"]) or rt().sessions.find_active_duel(target["telegram_id"]):
        await safe_reply(update, context, "⏳ One of the players is already in an active duel.")
        return
    if p1["balance"] < req_bal or target["balance"] < req_bal:
        await safe_reply(update, context, f"❌ Dono ke paas minimum <code>${fmt(req_bal)}</code> hona chahiye.")
        return
    if p1["daily_attack_used"] >= CONFIG["ATTACK_DAILY_LIMIT"]:
        await safe_reply(update, context, f"🚫 Daily attack limit reached (0/{CONFIG['ATTACK_DAILY_LIMIT']}).")
        return
    duel_id = gen_short_id(byte_len=4)
    duel = {
        "id": duel_id, "status": "pending", "created_at": time.monotonic(), "last_action_at": time.monotonic(),
        "chatId": update.effective_chat.id, "msgId": None,
        "p1Id": p1["telegram_id"], "p1Name": p1["name"], "p2Id": target["telegram_id"], "p2Name": target["name"],
        "minBalRequired": req_bal, "p1Stake": 0, "p2Stake": 0,
        "round": 1, "turn": 1, "p1Score": 0, "p2Score": 0, "p1Roll": None, "history": [], "rolling": False,
    }
    text = (
        f"『 ⚔️ <b>{sb('DUEL SUMMONS')}</b> 』\n{TOP_DIV}\n"
        f"<b>{esc(trim_name(p1['name'], 14))}</b> vs <b>{esc(trim_name(target['name'], 14))}</b>\n"
        f"▸ 5-Round Dice · Winner steals <b>25%</b> · Reject = <b>-5%</b> (→ Vault)"
    )
    markup = kb([[btn(f"✦ ⚔️ {sc('accept')} ✦", f"atk_acc_{duel_id}"), btn(f"✦ 🏳️ {sc('reject')} · -5% ✦", f"atk_dec_{duel_id}")]])
    rt().sessions.active_attacks[duel_id] = duel
    sent = await safe_reply(update, context, text, markup)
    if sent:
        duel["msgId"] = sent.message_id
    else:
        rt().sessions.active_attacks.pop(duel_id, None)


async def cmd_transfer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    await cleanup_expired_transfers(context.application)
    sender = await rt().db.get_user(update.effective_user)
    args = context.args or []
    reply = update.effective_message.reply_to_message
    receiver: dict[str, Any] | None = None
    raw_amt = ""
    if reply and reply.from_user and not reply.from_user.is_bot and str(reply.from_user.id) != ANON_GROUP_ID and len(args) == 1:
        receiver = await rt().db.get_user(reply.from_user)
        raw_amt = args[0]
    elif len(args) == 2 and args[0].startswith("@"):
        receiver = await rt().db.find_user_by_username(args[0])
        raw_amt = args[1]
    if not receiver:
        await safe_reply(update, context, f"💸 <b>{sb('TRANSFER')}</b>\nSyntax: <code>/transfer @user [amount]</code> (ya reply) · Tax: {get_transfer_tax_pct_text()} → Vault", auto_delete=True)
        return
    if receiver["telegram_id"] == sender["telegram_id"]:
        await safe_reply(update, context, "❌ Khud ko transfer nahi kar sakte.", auto_delete=True)
        return
    amount = is_valid_int_amount(raw_amt)
    if amount is None or amount < CONFIG["TRANSFER_MIN_AMOUNT"]:
        await safe_reply(update, context, f"❌ Minimum transfer <code>${fmt(CONFIG['TRANSFER_MIN_AMOUNT'])}</code>.", auto_delete=True)
        return
    if rt().sessions.find_pending_transfer(sender["telegram_id"]):
        await safe_reply(update, context, "⏳ Aapka ek transfer pehle se pending hai.", auto_delete=True)
        return
    if sender["balance"] < amount:
        await safe_reply(update, context, f"❌ Low balance: <code>${fmt(sender['balance'])}</code>", auto_delete=True)
        return
    tax, fee_lbl = get_transfer_fee(amount)
    txn_id = gen_short_id("TX", byte_len=3)
    txn = {
        "id": txn_id, "status": "pending", "created_at": time.monotonic(), "chatId": update.effective_chat.id, "msgId": None,
        "senderId": sender["telegram_id"], "senderName": sender["name"],
        "receiverId": receiver["telegram_id"], "receiverName": receiver["name"], "amount": amount,
    }
    rt().sessions.active_transfers[txn_id] = txn
    text = (
        f"『 💸 <b>{sb('TRANSFER CONFIRM')}</b> 』\n{TOP_DIV}\n"
        f"📤 <b>{esc(trim_name(sender['name'], 14))}</b> → 📥 <b>{esc(trim_name(receiver['name'], 14))}</b>\n"
        f"▸ Amount: <code>${fmt(amount)}</code> · Tax: {fee_lbl} · Receives: <code>${fmt(amount - tax)}</code>\n<i>Expires in 2m</i>"
    )
    sent = await safe_reply(update, context, text, kb([[btn(f"✦ ✓ {sc('confirm send')} ✦", f"txn_ok_{txn_id}")], [btn(f"✕ {sc('cancel')}", f"txn_no_{txn_id}")]]), auto_delete=True)
    if sent:
        txn["msgId"] = sent.message_id
    else:
        rt().sessions.active_transfers.pop(txn_id, None)


async def cmd_store(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = build_store_main_view(u)
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_guild(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    rt().sessions.cleanup_invites()
    u = await rt().db.get_user(update.effective_user)
    args = context.args or []
    sub = args[0].lower() if args else ""
    if update.effective_chat.type != ChatType.PRIVATE and sub in ("", "panel", "create"):
        uname = context.bot.username
        markup = kb([[InlineKeyboardButton(f"✦ 🛡️ {sc('open guild dm')} ✦", url=f"https://t.me/{uname}?start=guild")]]) if uname else None
        await safe_reply(update, context, f"『 🛡️ <b>{sb('GUILD DM')}</b> 』\n<i>Guild manage karne ke liye bot DM open karein.</i>", markup, auto_delete=True)
        return
    if sub == "create":
        name = re.sub(r"\s+", " ", " ".join(args[1:])).strip()
        if not (2 <= len(name) <= 15):
            await safe_reply(update, context, "❌ Guild naam 2–15 characters ka hona chahiye.", auto_delete=True)
            return
        status, g = await rt().db.create_guild(u["telegram_id"], name)
        if status == "ok" and g:
            text, markup = build_guild_panel_view(g, u["telegram_id"])
            await safe_reply(update, context, text, markup, auto_delete=True)
        else:
            msgs = {"already_in_guild": "Aap pehle se guild me hain.", "name_taken": "Guild naam taken hai.", "balance": f"Need ${fmt(CONFIG['GUILD_CREATE_COST'])}."}
            await safe_reply(update, context, f"❌ {msgs.get(status, 'Failed')}", auto_delete=True)
        return
    if sub == "invite":
        g = await rt().db.get_guild(u["guild_id"])
        if not g:
            await safe_reply(update, context, "❌ Aap kisi guild me nahi hain.", auto_delete=True)
            return
        if u["guild_role"] not in ("leader", "vice"):
            await safe_reply(update, context, "❌ Sirf Leader ya Vice-Leader invite kar sakte hain.", auto_delete=True)
            return
        reply = update.effective_message.reply_to_message
        arg = args[1] if len(args) > 1 else ""
        target = await rt().db.get_user(reply.from_user) if (reply and reply.from_user and not reply.from_user.is_bot) else (await rt().db.find_user_by_username(arg) if arg.startswith("@") else (await rt().db.find_user_by_id(arg) if arg.isdigit() else None))
        if not target or target["guild_id"] is not None or target["telegram_id"] == u["telegram_id"]:
            await safe_reply(update, context, "❌ Invalid target ya user already guild me hai.", auto_delete=True)
            return
        inv_id = gen_short_id(byte_len=4)
        rt().sessions.active_guild_invites[inv_id] = {"id": inv_id, "guildId": g["id"], "targetId": target["telegram_id"], "created_at": time.monotonic()}
        try:
            await context.bot.send_message(
                chat_id=int(target["telegram_id"]),
                text=f"『 ✉️ <b>{sb('GUILD INVITE')}</b> 』\n▸ <b>{esc(g['name'])}</b> by {esc(u['name'])}",
                parse_mode=ParseMode.HTML,
                reply_markup=kb([[btn("✓ Accept", f"gld_inv_ok_{inv_id}"), btn("✕ Decline", f"gld_inv_no_{inv_id}")]]),
            )
            await safe_reply(update, context, f"✅ Invite sent to <b>{esc(target['name'])}</b>!", auto_delete=True)
        except Exception:
            await safe_reply(update, context, "⚠️ Target ko DM nahi ja saka.", auto_delete=True)
        return
    if sub == "leave":
        status, gname = await rt().db.leave_guild(u["telegram_id"])
        await safe_reply(update, context, f"🗑️ <b>{esc(gname)}</b> disbanded." if status == "disbanded" else (f"🚪 Left <b>{esc(gname)}</b>." if status == "left" else "❌ Not in a guild."), auto_delete=True)
        return
    if sub == "disband":
        status, gname = await rt().db.disband_guild(u["telegram_id"])
        await safe_reply(update, context, f"🗑️ <b>{esc(gname)}</b> disbanded." if status == "ok" else "❌ Sirf Leader disband kar sakta hai.", auto_delete=True)
        return
    g = await rt().db.get_guild(u["guild_id"])
    if not g:
        await safe_reply(update, context, f"『 🛡️ <b>{sb('GUILD')}</b> 』\nCreate: <code>/guild create Name</code> (<code>${fmt(CONFIG['GUILD_CREATE_COST'])}</code>)", auto_delete=True)
        return
    text, markup = build_guild_panel_view(g, u["telegram_id"])
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_coming_soon(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user and not is_anonymous_group_actor(update.effective_user):
        await rt().db.get_user(update.effective_user)
    await safe_reply(update, context, f"『 ⏳ <b>{sb('COMING SOON')}</b> 』\n{TOP_DIV}\n<i>Card Auction &amp; Trade Market jald open honge.</i>", kb([[btn(f"✦ 🛍️ {sc('store')} ✦", "act_store"), btn(f"✦ 👤 {sc('profile')} ✦", "act_rank")]]), auto_delete=True)


async def cmd_gift(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not rt().settings.is_owner(update.effective_user.id):
        return
    args = context.args or []
    reply = update.effective_message.reply_to_message
    target: dict[str, Any] | None = None
    raw_amt = ""
    if reply and reply.from_user and not reply.from_user.is_bot and str(reply.from_user.id) != ANON_GROUP_ID:
        target, raw_amt = await rt().db.get_user(reply.from_user), (args[0] if args else "")
    elif len(args) >= 2 and args[0].startswith("@"):
        target, raw_amt = await rt().db.find_user_by_username(args[0]), args[1]
    elif len(args) >= 2 and args[0].isdigit() and args[0] != ANON_GROUP_ID:
        target, raw_amt = await rt().db.find_user_by_id(args[0]), args[1]
    amount = is_valid_int_amount(raw_amt)
    if not target or amount is None or amount <= 0:
        await safe_reply(update, context, "Usage: <code>/gift @user|ID|reply amount</code>", auto_delete=True)
        return
    updated = await rt().db.grant_gift(target["telegram_id"], amount)
    if not updated:
        await safe_reply(update, context, "❌ User not found.", auto_delete=True)
        return
    try:
        await context.bot.send_message(chat_id=int(updated["telegram_id"]), text=f"🎀 <b>Gift Received:</b> <code>+${fmt(amount)}</code>\nNew balance: <code>${fmt(updated['balance'])}</code>", parse_mode=ParseMode.HTML)
    except Exception:
        pass
    await safe_reply(update, context, f"✅ Sent <code>+${fmt(amount)}</code> to <b>{esc(updated['name'])}</b> (Bal: <code>${fmt(updated['balance'])}</code>)", auto_delete=True)


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner-only live SQLite 3 database & economy diagnostics."""
    if not update.effective_user or not rt().settings.is_owner(update.effective_user.id):
        return
    st = await rt().db.get_admin_stats()
    kb_size = st["db_bytes"] / 1024.0
    sess = rt().sessions
    await safe_reply(
        update, context,
        f"『 📊 <b>{sb('SQLITE STATS')}</b> 』\n{TOP_DIV}\n"
        f"▸ Engine › <code>SQLite {sqlite3.sqlite_version} (WAL)</code>\n"
        f"▸ DB Size › <code>{kb_size:.1f} KB</code>\n"
        f"▸ Players › <code>{st['users']:,}</code> · Guilds › <code>{st['guilds']:,}</code>\n"
        f"▸ Ledger Rows › <code>{st['txns']:,}</code>\n"
        f"▸ Economy Supply › <code>${fmt(st['total_balance'])}</code>\n"
        f"▸ Global Vault › <code>${fmt(st['vault'])}</code>\n"
        f"▸ Active Sessions › Mines <code>{len(sess.active_mines)}</code> · Duels <code>{len(sess.active_attacks)}</code> · Quiz <code>{len(sess.active_quizzes)}</code>",
        auto_delete=True,
    )


async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner-only hot online SQLite backup sent directly to Telegram DM."""
    if not update.effective_user or not rt().settings.is_owner(update.effective_user.id):
        return
    with tempfile.NamedTemporaryFile(prefix="aniverse_backup_", suffix=".db", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        await rt().db.backup_to(tmp_path)
        with tmp_path.open("rb") as fh:
            await context.bot.send_document(
                chat_id=update.effective_user.id,
                document=fh,
                filename=f"aniverse_arena_{get_today_ist()}.db",
                caption=f"✅ Hot SQLite 3 backup ({get_timestamp_ist()})",
            )
        if update.effective_chat.type != ChatType.PRIVATE:
            await safe_reply(update, context, "✅ Hot SQLite backup DM me bhej diya gaya.", auto_delete=True)
    finally:
        tmp_path.unlink(missing_ok=True)


async def handle_group_text_xp(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg, u, chat = update.effective_message, update.effective_user, update.effective_chat
    if not msg or not u or not chat or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return
    if not msg.text or msg.text.startswith("/") or is_anonymous_group_actor(u):
        return
    if not rt().sessions.xp_limiter.allow(str(u.id)):
        return
    await rt().db.record_msg_xp(u)


# ============================================================================
# 9. CALLBACK QUERY HANDLER (ALL INLINE BUTTONS)
# ============================================================================

async def _resolve_duel_roll(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    duel: dict[str, Any],
    tid: str,
) -> None:
    """Process one player's dice roll inside an active 5-round PvP duel."""
    query = update.callback_query
    if duel["status"] != "playing":
        await safe_answer(query, "⚠️ Ye duel khatam ho chuka hai.", show_alert=True)
        return
    expected_id = duel["p1Id"] if duel["turn"] == 1 else duel["p2Id"]
    if tid != expected_id:
        expected_name = duel["p1Name"] if duel["turn"] == 1 else duel["p2Name"]
        await safe_answer(query, f"⏳ Abhi {trim_name(expected_name, 14)} ka turn hai!", show_alert=True)
        return
    if duel.get("rolling"):
        await safe_answer(query, "🎲 Dice roll ho raha hai...", show_alert=True)
        return

    duel["rolling"] = True
    duel["last_action_at"] = time.monotonic()
    await safe_answer(query, "🎲 Rolling...")

    roll_kb = kb([[btn(f"🎲 {sc('roll dice')}", f"atk_roll_{duel['id']}")]])
    try:
        dice_msg = await context.bot.send_dice(chat_id=duel["chatId"])
        val = dice_msg.dice.value if dice_msg.dice else random.randint(1, 6)
        await asyncio.sleep(2.6)

        if duel["status"] != "playing":
            return

        if duel["turn"] == 1:
            duel["p1Roll"] = val
            duel["turn"] = 2
            duel["last_action_at"] = time.monotonic()
            board_txt = build_attack_board(duel)
            await with_retry(
                lambda: context.bot.edit_message_text(
                    chat_id=duel["chatId"],
                    message_id=duel["msgId"],
                    text=board_txt,
                    parse_mode=ParseMode.HTML,
                    reply_markup=roll_kb,
                ),
                retries=1,
            )
            return

        p1_r = int(duel["p1Roll"] or 1)
        p2_r = int(val)
        cur_round = int(duel["round"])
        if p1_r > p2_r:
            duel["p1Score"] += 1
            duel["history"].append(f"<code>R{cur_round}</code> · <b>{p1_r}</b> vs {p2_r} → <b>{esc(trim_name(duel['p1Name'], 8))}</b>")
        elif p2_r > p1_r:
            duel["p2Score"] += 1
            duel["history"].append(f"<code>R{cur_round}</code> · {p1_r} vs <b>{p2_r}</b> → <b>{esc(trim_name(duel['p2Name'], 8))}</b>")
        else:
            duel["history"].append(f"<code>R{cur_round}</code> · {p1_r} vs {p2_r} → <i>Tie</i>")

        duel["p1Roll"] = None
        duel["last_action_at"] = time.monotonic()

        # Win condition: after Round 5, whoever leads wins; ties enter Overtime!
        if cur_round >= 5 and duel["p1Score"] != duel["p2Score"]:
            duel["status"] = "finished"
            rt().sessions.active_attacks.pop(duel["id"], None)
            p1_won = duel["p1Score"] > duel["p2Score"]
            w_id = duel["p1Id"] if p1_won else duel["p2Id"]
            l_id = duel["p2Id"] if p1_won else duel["p1Id"]
            w_name = duel["p1Name"] if p1_won else duel["p2Name"]
            l_name = duel["p2Name"] if p1_won else duel["p1Name"]
            w_refund = int(duel["p1Stake"] if p1_won else duel["p2Stake"])
            stolen = int(duel["p2Stake"] if p1_won else duel["p1Stake"])

            w_doc, l_doc = await rt().db.settle_attack_duel(w_id, l_id, w_refund, stolen)
            hist_txt = "\n".join(duel["history"][-8:])
            end_txt = (
                f"『 🏆 <b>{sb('DUEL VICTORY')}</b> 』\n{TOP_DIV}\n"
                f"<b>{esc(trim_name(duel['p1Name'], 11))}</b> <code>[{duel['p1Score']}]</code> ━━ <code>[{duel['p2Score']}]</code> <b>{esc(trim_name(duel['p2Name'], 11))}</b>\n"
                f"<blockquote>{hist_txt}</blockquote>\n{MID_DIV}\n"
                f"👑 Winner: <b>{esc(trim_name(w_name, 14))}</b> (<code>+${fmt(stolen)}</code> · Bal <code>${fmt(w_doc['balance'])}</code>)\n"
                f"💀 Defeated: <b>{esc(trim_name(l_name, 14))}</b> (<code>-${fmt(stolen)}</code> · Bal <code>${fmt(l_doc['balance'])}</code>)"
            )
            await with_retry(
                lambda: context.bot.edit_message_text(
                    chat_id=duel["chatId"],
                    message_id=duel["msgId"],
                    text=end_txt,
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb([[btn(f"✦ 💰 {sc('wallet')} ✦", "act_bal"), btn(f"✦ 🏆 {sc('top')} ✦", "act_lb")]]),
                ),
                retries=1,
            )
            return

        duel["round"] = cur_round + 1
        duel["turn"] = 1
        board_txt = build_attack_board(duel)
        await with_retry(
            lambda: context.bot.edit_message_text(
                chat_id=duel["chatId"],
                message_id=duel["msgId"],
                text=board_txt,
                parse_mode=ParseMode.HTML,
                reply_markup=roll_kb,
            ),
            retries=1,
        )
    except Exception as exc:
        rt().log.exception("Duel roll error: %s", exc)
    finally:
        duel["rolling"] = False


async def _handle_guild_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    data: str,
    tid: str,
) -> bool:
    """Handle all ``gld_*`` inline callbacks. Returns True if matched."""
    query = update.callback_query
    if data == "gld_noop":
        await safe_answer(query)
        return True

    m = re.fullmatch(r"gld_inv_(ok|no)_([A-Za-z0-9]+)", data)
    if m:
        action, inv_id = m.group(1), m.group(2)
        rt().sessions.cleanup_invites()
        inv = rt().sessions.active_guild_invites.get(inv_id)
        if not inv:
            await safe_edit(update, context, f"『 ⌛ <b>{sb('INVITE EXPIRED')}</b> 』\n<i>Ye guild invite expire ho chuka hai.</i>", toast="Expired")
            return True
        if inv["targetId"] != tid:
            await safe_answer(query, "⚠️ Ye invite aapke liye nahi hai.", show_alert=True)
            return True
        rt().sessions.active_guild_invites.pop(inv_id, None)
        if action == "no":
            await safe_edit(update, context, f"『 ✕ <b>{sb('INVITE DECLINED')}</b> 』\n<i>Aapne guild invite decline kar diya.</i>", toast="Declined")
            return True
        status, g = await rt().db.join_guild(int(inv["guildId"]), tid)
        if status == "ok" and g:
            text, markup = build_guild_panel_view(g, tid)
            await safe_edit(update, context, text, markup, toast="Joined guild!")
        else:
            msgs = {
                "missing": "Guild ab exist nahi karti.",
                "already_in_guild": "Aap pehle se ek guild me hain.",
                "full": f"Guild full hai ({CONFIG['GUILD_MAX_MEMBERS']}/{CONFIG['GUILD_MAX_MEMBERS']}).",
            }
            await safe_edit(update, context, f"❌ {msgs.get(status, 'Join failed.')}", toast="Failed")
        return True

    m = re.fullmatch(r"gld_panel_(\d+)", data)
    if m:
        g = await rt().db.get_guild(int(m.group(1)))
        if not g:
            await safe_edit(update, context, "❌ Guild not found.", toast="Not found")
            return True
        if not any(mem["telegram_id"] == tid for mem in g["members"]):
            await safe_answer(query, "⚠️ Aap is guild ke member nahi hain.", show_alert=True)
            return True
        text, markup = build_guild_panel_view(g, tid)
        await safe_edit(update, context, text, markup)
        return True

    m = re.fullmatch(r"gld_titles_(\d+)", data)
    if m:
        g = await rt().db.get_guild(int(m.group(1)))
        if not g:
            await safe_edit(update, context, "❌ Guild not found.", toast="Not found")
            return True
        if not any(mem["telegram_id"] == tid for mem in g["members"]):
            await safe_answer(query, "⚠️ Aap is guild ke member nahi hain.", show_alert=True)
            return True
        text, markup = build_guild_titles_view(g, tid)
        await safe_edit(update, context, text, markup)
        return True

    m = re.fullmatch(r"gld_(buytitle|settitle)_(\d+)_(GT[1-4])", data)
    if m:
        op, gid_s, title_id = m.group(1), m.group(2), m.group(3)
        gid = int(gid_s)
        title_obj = find_guild_title(title_id)
        if op == "buytitle":
            status, g = await rt().db.buy_guild_title(tid, gid, title_obj)
            if status == "ok" and g:
                text, markup = build_guild_titles_view(g, tid)
                await safe_edit(update, context, text, markup, toast=f"Unlocked {title_obj['name']}!")
            elif status == "owned" and g:
                text, markup = build_guild_titles_view(g, tid)
                await safe_edit(update, context, text, markup, toast="Already owned")
            elif status == "balance":
                await safe_answer(query, f"❌ Need ${fmt(title_obj['price'])}!", show_alert=True)
            else:
                await safe_answer(query, "⚠️ Sirf Guild Leader buy kar sakta hai.", show_alert=True)
        else:
            status, g = await rt().db.set_guild_title(tid, gid, title_id)
            if status == "ok" and g:
                text, markup = build_guild_titles_view(g, tid)
                await safe_edit(update, context, text, markup, toast=f"Equipped {title_obj['name']}!")
            elif status == "locked":
                await safe_answer(query, "🔒 Pehle is title ko unlock karein.", show_alert=True)
            else:
                await safe_answer(query, "⚠️ Sirf Guild Leader equip kar sakta hai.", show_alert=True)
        return True

    m = re.fullmatch(r"gld_roles_(\d+)_(\d+)", data)
    if m:
        gid, page = int(m.group(1)), int(m.group(2))
        g = await rt().db.get_guild(gid)
        if not g:
            await safe_edit(update, context, "❌ Guild not found.", toast="Not found")
            return True
        if g["leader_id"] != tid:
            await safe_answer(query, "⚠️ Sirf Guild Leader roles manage kar sakta hai.", show_alert=True)
            return True
        text, markup = build_guild_roles_view(g, page)
        await safe_edit(update, context, text, markup)
        return True

    m = re.fullmatch(r"gld_vice_(\d+)_(\d+)_(\d+)", data)
    if m:
        gid, target_id, page = int(m.group(1)), m.group(2), int(m.group(3))
        status, g = await rt().db.toggle_vice(tid, gid, target_id)
        if status in ("vice", "member") and g:
            text, markup = build_guild_roles_view(g, page)
            await safe_edit(update, context, text, markup, toast=f"Role → {status}")
        else:
            await safe_answer(query, "⚠️ Action allowed nahi hai.", show_alert=True)
        return True

    m = re.fullmatch(r"gld_lead_(\d+)_(\d+)", data)
    if m:
        gid, target_id = int(m.group(1)), m.group(2)
        status, g = await rt().db.transfer_leader(tid, gid, target_id)
        if status == "ok" and g:
            text, markup = build_guild_panel_view(g, tid)
            await safe_edit(update, context, text, markup, toast="Leadership transferred!")
        else:
            await safe_answer(query, "⚠️ Transfer failed.", show_alert=True)
        return True

    m = re.fullmatch(r"gld_kick_(\d+)_(\d+)_(\d+)", data)
    if m:
        gid, target_id, page = int(m.group(1)), m.group(2), int(m.group(3))
        status, g = await rt().db.kick_member(tid, gid, target_id)
        if status == "ok" and g:
            text, markup = build_guild_roles_view(g, page)
            await safe_edit(update, context, text, markup, toast="Member removed")
        else:
            await safe_answer(query, "⚠️ Kick failed.", show_alert=True)
        return True

    m = re.fullmatch(r"gld_leave_(\d+)", data)
    if m:
        gid = int(m.group(1))
        g = await rt().db.get_guild(gid)
        if not g or not any(mem["telegram_id"] == tid for mem in g["members"]):
            await safe_answer(query, "⚠️ Aap is guild me nahi hain.", show_alert=True)
            return True
        status, gname = await rt().db.leave_guild(tid)
        if status == "disbanded":
            await safe_edit(update, context, f"🗑️ <b>{esc(gname)}</b> disbanded.", toast="Disbanded")
        elif status == "left":
            await safe_edit(update, context, f"🚪 Aapne <b>{esc(gname)}</b> leave kar diya.", toast="Left guild")
        else:
            await safe_answer(query, "❌ Leave failed.", show_alert=True)
        return True

    m = re.fullmatch(r"gld_disband_(\d+)", data)
    if m:
        gid = int(m.group(1))
        status, gname = await rt().db.disband_guild(tid, gid)
        if status == "ok":
            await safe_edit(update, context, f"🗑️ <b>{esc(gname)}</b> disbanded successfully.", toast="Disbanded")
        elif status == "forbidden":
            await safe_answer(query, "⚠️ Sirf Guild Leader disband kar sakta hai.", show_alert=True)
        else:
            await safe_edit(update, context, "❌ Guild not found.", toast="Not found")
        return True

    return False


async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Unified inline callback router covering dashboards, games, store, transfers, and guilds."""
    query = update.callback_query
    user = update.effective_user
    if query is None or user is None or not query.data:
        return
    data = query.data
    tid = str(user.id)

    if is_anonymous_group_actor(user):
        await safe_answer(query, "⚠️ Anonymous admin mode me buttons allowed nahi hain.", show_alert=True)
        return

    # Ensure player exists in SQLite before running stateful callbacks
    u = await rt().db.get_user(user)

    # --- Dashboard & Navigation ---
    m = re.fullmatch(r"ref_start_(\d+)", data)
    if m:
        text, markup = await build_start_view(u, context.bot.username)
        await safe_edit(update, context, text, markup)
        return

    if data == "act_rank":
        text, markup = await build_rank_view(tid)
        await safe_edit(update, context, text, markup)
        return

    m = re.fullmatch(r"ref_rank_(\d+)", data)
    if m:
        target_id = m.group(1)
        text, markup = await build_rank_view(target_id)
        await safe_edit(update, context, text, markup)
        return

    m = re.fullmatch(r"rank_cards_(\d+)", data)
    if m:
        target_id = m.group(1)
        snap = await rt().db.get_rank_snapshot(target_id)
        card_ids = snap.get("cards", [])
        if not card_ids:
            body = "<i>Abhi koi anime card owned nahi hai.</i>"
        else:
            lines = []
            for cid in card_ids:
                c = find_card(cid)
                if c:
                    lines.append(f"{c['emoji']} <b>{esc(c['name'])}</b> <i>({esc(c['anime'])})</i> · <code>{c['rarity']}</code>")
            body = "\n".join(lines) or "<i>Abhi koi anime card owned nahi hai.</i>"
        text = (
            f"『 🃏 <b>{sb('ANIME CARDS')}</b> 』\n{TOP_DIV}\n"
            f"<i>{esc(trim_name(snap['name'], 16))} · {len(card_ids)} owned</i>\n{MID_DIV}\n{body}"
        )
        await safe_edit(update, context, text, kb([[btn(f"‹ {sc('back to profile')}", f"ref_rank_{target_id}")]]))
        return

    if data == "act_bal":
        text, markup = await build_wallet_view(tid)
        await safe_edit(update, context, text, markup)
        return

    if data == "act_history":
        text, markup = await build_history_view(tid, u["name"])
        await safe_edit(update, context, text, markup)
        return

    if data == "act_lb":
        text, markup = await build_leaderboard_view(1, tid)
        await safe_edit(update, context, text, markup)
        return

    m = re.fullmatch(r"lb_p_([123])", data)
    if m:
        text, markup = await build_leaderboard_view(int(m.group(1)), tid)
        await safe_edit(update, context, text, markup)
        return

    if data == "act_checkin":
        ok, text, markup, next_in = await _do_checkin(user)
        await safe_edit(update, context, text, markup, toast="🎁 Check-in claimed!" if ok else f"Next in {next_in}")
        return

    if data == "act_guide":
        text, markup = build_guide_view(1)
        await safe_edit(update, context, text, markup)
        return

    m = re.fullmatch(r"gd_p_([1234])", data)
    if m:
        text, markup = build_guide_view(int(m.group(1)))
        await safe_edit(update, context, text, markup)
        return

    # --- Quick Game Open Hints ---
    if data == "act_open_bid":
        await safe_answer(query, "💣 Chat me type karein: /bid 1000 easy", show_alert=True)
        return

    if data == "act_open_quiz":
        await safe_answer(query, "🧠 Chat me type karein: /quiz easy 1000", show_alert=True)
        return

    # --- Store ---
    if data in ("act_store", "st_home"):
        text, markup = build_store_main_view(u)
        await safe_edit(update, context, text, markup)
        return

    m = re.fullmatch(r"st_cat_(titles|artifacts|auras|passes)", data)
    if m:
        text, markup = build_store_cat_view(m.group(1), u)
        await safe_edit(update, context, text, markup)
        return

    m = re.fullmatch(r"st_itm_(titles|artifacts|auras|passes)_([A-Z]\d+)", data)
    if m:
        text, markup = build_store_item_view(m.group(1), m.group(2), u)
        await safe_edit(update, context, text, markup)
        return

    m = re.fullmatch(r"st_eq_(T\d+)", data)
    if m:
        updated = await rt().db.equip_title(tid, m.group(1))
        if updated:
            text, markup = build_store_item_view("titles", m.group(1), updated)
            await safe_edit(update, context, text, markup, toast="⚡ Title equipped!")
        else:
            await safe_answer(query, "🔒 Ye title abhi owned nahi hai.", show_alert=True)
        return

    m = re.fullmatch(r"st_buy_(titles|artifacts|auras|passes)_([A-Z]\d+)", data)
    if m:
        cat_key, item_id = m.group(1), m.group(2)
        item = find_store_item(cat_key, item_id)
        if not item:
            await safe_answer(query, "❌ Item not found.", show_alert=True)
            return
        status, updated = await rt().db.buy_store_item(tid, cat_key, item)
        if status == "ok" and updated:
            text, markup = build_store_item_view(cat_key, item_id, updated)
            await safe_edit(update, context, text, markup, toast=f"Bought {item['name']}!")
        elif status == "owned" and updated:
            text, markup = build_store_item_view(cat_key, item_id, updated)
            await safe_edit(update, context, text, markup, toast="Already owned")
        elif status == "balance":
            await safe_answer(query, f"❌ Low balance! Need ${fmt(item['price'])}.", show_alert=True)
        else:
            await safe_answer(query, "❌ Purchase failed.", show_alert=True)
        return

    # --- Jackpot Replay ---
    m = re.fullmatch(r"jp_again_(\d+)", data)
    if m:
        if m.group(1) != tid:
            await safe_answer(query, "⚠️ Ye button aapka nahi hai — /jackpot try karein!", show_alert=True)
            return
        await run_jackpot_spin(update, context)
        return

    # --- Quiz Answer ---
    m = re.fullmatch(r"qz_ans_([A-Za-z0-9]+)_(\d)", data)
    if m:
        qz_id, chosen = m.group(1), int(m.group(2))
        qz = rt().sessions.active_quizzes.get(qz_id)
        if not qz:
            await safe_answer(query, "⌛ Ye quiz expire ho chuka hai.", show_alert=True)
            return
        if qz["userId"] != tid:
            await safe_answer(query, "⚠️ Ye aapka quiz nahi hai!", show_alert=True)
            return
        if qz["answered"]:
            await safe_answer(query, "✅ Already answered!", show_alert=True)
            return
        qz["answered"] = True
        rt().sessions.active_quizzes.pop(qz_id, None)
        is_right = chosen == qz["correctIndex"]
        final = await rt().db.settle_quiz(tid, qz["bet"], qz["payout"], is_right, qz["mode"])
        if is_right:
            text = (
                f"● ✅ <b>{sb('CORRECT ANSWER')}</b>\n{TOP_DIV}\n"
                f"Answer: <b>{esc(qz['correctText'])}</b>\n"
                f"➤ Payout: <code>+${fmt(qz['payout'])}</code> ({qz['mult']}x)\n"
                f"➤ Balance: <code>${fmt(final['balance'])}</code> · <code>+{CONFIG['XP']['GAME_WIN']} XP</code>"
            )
            toast = f"Won ${fmt(qz['payout'])}!"
        else:
            text = (
                f"● ❌ <b>{sb('WRONG ANSWER')}</b>\n{TOP_DIV}\n"
                f"Right answer: <b>{esc(qz['correctText'])}</b>\n"
                f"➤ Lost: <code>-${fmt(qz['bet'])}</code> (→ Vault)\n"
                f"➤ Balance: <code>${fmt(final['balance'])}</code> · <code>+{CONFIG['XP']['GAME_PLAY']} XP</code>"
            )
            toast = "Wrong answer!"
        await safe_edit(
            update, context, text,
            kb([[btn(f"✦ 💰 {sc('wallet')} ✦", "act_bal"), btn(f"✦ 📜 {sc('history')} ✦", "act_history")]]),
            toast=toast,
            touch_auto_delete=False,
        )
        return

    # --- Mines (/bid) ---
    m = re.fullmatch(r"bid_c_([A-Za-z0-9]+)_(\d)", data)
    if m:
        game_id, cell = m.group(1), int(m.group(2))
        game = rt().sessions.active_mines.get(game_id)
        if not game or not game["active"]:
            await safe_answer(query, "⌛ Ye game khatam ho chuka hai.", show_alert=True)
            return
        if game["userId"] != tid:
            await safe_answer(query, "⚠️ Ye aapka Mines board nahi hai!", show_alert=True)
            return
        if game.get("busy") or cell in game["opened"]:
            await safe_answer(query)
            return
        game["busy"] = True
        try:
            if cell in game["bombs"]:
                game["active"] = False
                rt().sessions.active_mines.pop(game_id, None)
                final = await rt().db.settle_bid(tid, game["bet"], 0, False, calc_bid_multiplier(game), game["modeKey"])
                board_txt, markup = build_mine_board(game, reveal=True)
                end_txt = f"{board_txt}\n{MID_DIV}\n💥 <b>BOOM!</b> Lost <code>-${fmt(game['bet'])}</code> · Bal <code>${fmt(final['balance'])}</code>"
                await safe_edit(update, context, end_txt, markup, toast="💥 Bomb hit!", touch_auto_delete=False)
                return

            game["opened"].append(cell)
            if len(game["opened"]) >= game["safeTotal"]:
                game["active"] = False
                rt().sessions.active_mines.pop(game_id, None)
                mult, payout = calc_bid_multiplier(game), calc_bid_payout(game)
                final = await rt().db.settle_bid(tid, game["bet"], payout, True, mult, game["modeKey"])
                board_txt, markup = build_mine_board(game, reveal=True)
                end_txt = f"{board_txt}\n{MID_DIV}\n🏆 <b>BOARD CLEARED!</b> Won <code>+${fmt(payout)}</code> ({mult:.1f}x) · Bal <code>${fmt(final['balance'])}</code>"
                await safe_edit(update, context, end_txt, markup, toast=f"Cleared! +${fmt(payout)}", touch_auto_delete=False)
                return

            board_txt, markup = build_mine_board(game, reveal=False)
            await safe_edit(update, context, board_txt, markup, toast=f"💎 Gem! {calc_bid_multiplier(game):.1f}×", touch_auto_delete=False)
        finally:
            game["busy"] = False
        return

    m = re.fullmatch(r"bid_out_([A-Za-z0-9]+)", data)
    if m:
        game_id = m.group(1)
        game = rt().sessions.active_mines.get(game_id)
        if not game or not game["active"]:
            await safe_answer(query, "⌛ Ye game khatam ho chuka hai.", show_alert=True)
            return
        if game["userId"] != tid:
            await safe_answer(query, "⚠️ Ye aapka Mines board nahi hai!", show_alert=True)
            return
        if not game["opened"]:
            await safe_answer(query, "💎 Cashout se pehle kam se kam 1 gem open karein!", show_alert=True)
            return
        game["active"] = False
        rt().sessions.active_mines.pop(game_id, None)
        mult, payout = calc_bid_multiplier(game), calc_bid_payout(game)
        final = await rt().db.settle_bid(tid, game["bet"], payout, True, mult, game["modeKey"])
        board_txt, markup = build_mine_board(game, reveal=True)
        end_txt = f"{board_txt}\n{MID_DIV}\n💸 <b>CASHED OUT!</b> Won <code>+${fmt(payout)}</code> ({mult:.1f}x) · Bal <code>${fmt(final['balance'])}</code>"
        await safe_edit(update, context, end_txt, markup, toast=f"Cashed out ${fmt(payout)}!", touch_auto_delete=False)
        return

    # --- PvP Attack Duels ---
    m = re.fullmatch(r"atk_dec_([A-Za-z0-9]+)", data)
    if m:
        duel_id = m.group(1)
        duel = rt().sessions.active_attacks.get(duel_id)
        if not duel or duel["status"] != "pending":
            await safe_answer(query, "⌛ Ye duel active nahi hai.", show_alert=True)
            return
        if tid != duel["p2Id"]:
            await safe_answer(query, "⚠️ Sirf defender reject kar sakta hai.", show_alert=True)
            return
        duel["status"] = "declined"
        rt().sessions.active_attacks.pop(duel_id, None)
        penalty, new_bal = await rt().db.apply_attack_reject_penalty(duel["p2Id"])
        await safe_edit(
            update, context,
            f"『 🏳️ <b>{sb('DUEL REJECTED')}</b> 』\n{TOP_DIV}\n"
            f"<b>{esc(trim_name(duel['p2Name'], 14))}</b> ne duel reject kiya.\n"
            f"▸ Penalty: <code>-${fmt(penalty)}</code> (5% → Vault) · Bal: <code>${fmt(new_bal)}</code>",
            toast="Rejected (-5% penalty)",
            touch_auto_delete=False,
        )
        return

    m = re.fullmatch(r"atk_acc_([A-Za-z0-9]+)", data)
    if m:
        duel_id = m.group(1)
        duel = rt().sessions.active_attacks.get(duel_id)
        if not duel or duel["status"] != "pending":
            await safe_answer(query, "⌛ Ye duel active nahi hai.", show_alert=True)
            return
        if tid != duel["p2Id"]:
            await safe_answer(query, "⚠️ Sirf defender accept kar sakta hai.", show_alert=True)
            return
        duel["status"] = "locking"
        status, info = await rt().db.lock_attack_duel(duel["p1Id"], duel["p2Id"], duel["minBalRequired"])
        if status != "ok":
            rt().sessions.active_attacks.pop(duel_id, None)
            msgs = {"balance": "Balance requirement fail ho gayi.", "limit": "Attacker ki daily limit khatam ho gayi.", "missing": "Player missing."}
            await safe_edit(update, context, f"❌ {msgs.get(status, 'Duel cancel ho gaya.')}", toast="Cancelled", touch_auto_delete=False)
            return
        duel["status"] = "playing"
        duel["p1Stake"] = info["p1_stake"]
        duel["p2Stake"] = info["p2_stake"]
        duel["last_action_at"] = time.monotonic()
        await safe_edit(
            update, context,
            build_attack_board(duel),
            kb([[btn(f"🎲 {sc('roll dice')}", f"atk_roll_{duel['id']}")]]),
            toast="⚔️ Duel started!",
            touch_auto_delete=False,
        )
        return

    m = re.fullmatch(r"atk_roll_([A-Za-z0-9]+)", data)
    if m:
        duel = rt().sessions.active_attacks.get(m.group(1))
        if not duel:
            await safe_answer(query, "⌛ Ye duel khatam ho chuka hai.", show_alert=True)
            return
        await _resolve_duel_roll(update, context, duel, tid)
        return

    # --- Transfer Confirmation Ticket ---
    m = re.fullmatch(r"txn_no_(TX[A-Z0-9]+)", data)
    if m:
        txn = rt().sessions.active_transfers.get(m.group(1))
        if not txn or txn["status"] != "pending":
            await safe_answer(query, "⌛ Ticket expired ya already processed.", show_alert=True)
            return
        if tid != txn["senderId"]:
            await safe_answer(query, "⚠️ Sirf sender cancel kar sakta hai.", show_alert=True)
            return
        txn["status"] = "cancelled"
        rt().sessions.active_transfers.pop(txn["id"], None)
        await safe_edit(update, context, f"『 ✕ <b>{sb('TRANSFER CANCELLED')}</b> 』\n<i><code>#{txn['id']}</code> · Koi amount nahi kata.</i>", toast="Cancelled")
        return

    m = re.fullmatch(r"txn_ok_(TX[A-Z0-9]+)", data)
    if m:
        txn = rt().sessions.active_transfers.get(m.group(1))
        if not txn or txn["status"] != "pending":
            await safe_answer(query, "⌛ Ticket expired ya already processed.", show_alert=True)
            return
        if tid != txn["senderId"]:
            await safe_answer(query, "⚠️ Sirf sender confirm kar sakta hai.", show_alert=True)
            return
        txn["status"] = "processing"
        tax, fee_lbl = get_transfer_fee(txn["amount"])
        status, s_new, r_new = await rt().db.execute_transfer(
            txn["senderId"], txn["receiverId"], txn["amount"], tax, f"#{txn['id']}"
        )
        rt().sessions.active_transfers.pop(txn["id"], None)
        if status != "ok" or not s_new or not r_new:
            await safe_edit(update, context, "❌ Transfer failed — balance insufficient ya user missing.", toast="Failed")
            return
        received = txn["amount"] - tax
        try:
            await context.bot.send_message(
                chat_id=int(r_new["telegram_id"]),
                text=(
                    f"💸 <b>Transfer Received</b> <code>#{txn['id']}</code>\n"
                    f"From: <b>{esc(s_new['name'])}</b>\n"
                    f"Received: <code>+${fmt(received)}</code> (Tax {fee_lbl})\n"
                    f"New Balance: <code>${fmt(r_new['balance'])}</code>"
                ),
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        await safe_edit(
            update, context,
            f"『 ✅ <b>{sb('TRANSFER COMPLETE')}</b> 』\n{TOP_DIV}\n"
            f"<code>#{txn['id']}</code> · <b>{esc(trim_name(s_new['name'], 12))}</b> → <b>{esc(trim_name(r_new['name'], 12))}</b>\n"
            f"▸ Sent: <code>${fmt(txn['amount'])}</code> · Tax: {fee_lbl} → Vault\n"
            f"▸ Received: <code>+${fmt(received)}</code>\n"
            f"▸ Your Balance: <code>${fmt(s_new['balance'])}</code>",
            kb([[btn(f"✦ 📜 {sc('history')} ✦", "act_history"), btn(f"✦ 💰 {sc('wallet')} ✦", "act_bal")]]),
            toast="Transfer sent!",
        )
        return

    # --- Guild Callbacks ---
    if data.startswith("gld_"):
        await _handle_guild_callback(update, context, data, tid)
        return

    await safe_answer(query)


# ============================================================================
# 10. LIFECYCLE, ERROR HANDLER, APPLICATION BUILDER & ENTRYPOINT
# ============================================================================

async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Centralized resilience handler preventing silent crashes."""
    err = context.error
    if isinstance(err, (NetworkError, TimedOut, RetryAfter)):
        rt().log.warning("Transient Telegram error: %s", err)
        return
    rt().log.exception("Unhandled exception while processing update %r", update, exc_info=err)


async def periodic_cleanup_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Expire stale duels, transfer tickets, and guild invites every 30s."""
    try:
        await cleanup_expired_duels(context.application)
        await cleanup_expired_transfers(context.application)
        rt().sessions.cleanup_invites()
    except Exception as exc:
        rt().log.warning("Periodic cleanup error: %s", exc)


async def post_init(app: Application) -> None:
    """Initialize SQLite 3 WAL schema, register Telegram menu commands, and start cleanup job."""
    await rt().db.init()
    commands = [
        BotCommand("start", "Open Aniverse Arena dashboard"),
        BotCommand("rank", "View profile card & stats"),
        BotCommand("bal", "Wallet, streak & daily quotas"),
        BotCommand("history", "View SQLite transaction ledger"),
        BotCommand("checkin", "Daily $1,000 + streak bonus"),
        BotCommand("dice", "Play dice multiplier (1x-6x)"),
        BotCommand("jackpot", "Spin 3-reel anime jackpot"),
        BotCommand("quiz", "Play Hinglish anime trivia"),
        BotCommand("bid", "Play 3x3 Mines arena"),
        BotCommand("attack", "Challenge a player to PvP duel"),
        BotCommand("transfer", "Send money with confirmation"),
        BotCommand("store", "Buy titles, artifacts & auras"),
        BotCommand("guild", "Manage your guild in DM"),
        BotCommand("leaderboard", "Rich, guild & level rankings"),
        BotCommand("guide", "Interactive 4-page bot guide"),
        BotCommand("auction", "Card auction hub (Coming Soon)"),
        BotCommand("betcard", "Card bidding (Coming Soon)"),
        BotCommand("trade", "Card trade market (Coming Soon)"),
    ]
    try:
        await app.bot.set_my_commands(commands)
    except Exception as exc:
        rt().log.warning("Could not set bot commands: %s", exc)
    if app.job_queue is not None:
        app.job_queue.run_repeating(periodic_cleanup_job, interval=30.0, first=30.0, name="arena_cleanup")
    rt().log.info("Aniverse Arena started (SQLite %s at %s)", sqlite3.sqlite_version, rt().settings.db_path)


async def post_shutdown(app: Application) -> None:
    """Cancel auto-delete tasks and close SQLite cleanly."""
    await rt().sessions.auto_delete.shutdown()
    await rt().db.close()
    rt().log.info("Aniverse Arena shut down cleanly.")


def build_application(settings: Settings | None = None) -> Application:
    """Build and configure the async python-telegram-bot Application."""
    global RT
    cfg = settings or Settings.from_env()
    log = configure_logging(cfg.log_level)
    RT = BotRuntime(
        settings=cfg,
        db=SQLiteDatabase(cfg.db_path),
        sessions=SessionStore(cooldown_sec=cfg.command_cooldown_sec),
        log=log,
    )

    app = (
        ApplicationBuilder()
        .token(cfg.bot_token)
        .concurrent_updates(True)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    # Core & Economy commands + convenient aliases
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("rank", cmd_rank))
    app.add_handler(CommandHandler(["bal", "wallet"], cmd_bal))
    app.add_handler(CommandHandler("history", cmd_history))
    app.add_handler(CommandHandler(["leaderboard", "lb", "top"], cmd_leaderboard))
    app.add_handler(CommandHandler(["checkin", "daily"], cmd_checkin))
    app.add_handler(CommandHandler("guide", cmd_guide))

    # Games & PvP
    app.add_handler(CommandHandler("dice", cmd_dice))
    app.add_handler(CommandHandler("jackpot", cmd_jackpot))
    app.add_handler(CommandHandler("quiz", cmd_quiz))
    app.add_handler(CommandHandler("bid", cmd_bid))
    app.add_handler(CommandHandler("attack", cmd_attack))

    # Social, Store & Transfers
    app.add_handler(CommandHandler("transfer", cmd_transfer))
    app.add_handler(CommandHandler(["store", "shop"], cmd_store))
    app.add_handler(CommandHandler("guild", cmd_guild))

    # Coming soon hubs
    app.add_handler(CommandHandler(["auction", "betcard", "trade"], cmd_coming_soon))

    # Owner commands
    app.add_handler(CommandHandler("gift", cmd_gift))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("backup", cmd_backup))

    # Callbacks, group XP listener & error handler
    app.add_handler(CallbackQueryHandler(handle_callback_query))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_group_text_xp))
    app.add_error_handler(global_error_handler)
    return app


def main() -> None:
    """Entrypoint launching Aniverse Arena via Telegram long polling."""
    app = build_application()
    app.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
