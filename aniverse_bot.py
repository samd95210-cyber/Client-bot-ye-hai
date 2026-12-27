#!/usr/bin/env python3
"""Aniverse Arena — Single-File Async Telegram Bot (Python 3.11+ · SQLite 3).

Built with ``python-telegram-bot`` v21+ and local stdlib ``sqlite3`` using
WAL journaling, foreign keys, and ACID ``BEGIN IMMEDIATE`` transactions.

Highlights:
  • Original clean English UI with distinct Prism/Obelisk dividers & icons
  • Persistent inline keyboard menus with universal "‹ Back" & "✕ Cancel"
  • 6 store sections: Titles, Avatar Frames, Auras, Artifacts, Passes & Crates
  • Stackable card collection (/cards, /mycards, /cardinfo <ID>) w/ artwork
  • 4-step Auction Upload Wizard with preview, AUCTION_CHAT_ID auto-post & live bids
  • Atomic escrow bidding, outbid refunds, winner card award & opt-in alerts (/notify)
  • 4-page Leaderboard: Rich, Guilds, Level, and Top 3 By Title
  • Owner-only /admin panel with granular perms (auction, gift, notify, stats)
  • Guilds, daily check-in streaks, transfers, games, /stats & hot /backup
"""

from __future__ import annotations

import asyncio
import html
import json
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
# 1. CONFIGURATION, SETTINGS & LOGGING
# ============================================================================

load_dotenv()

IST = ZoneInfo("Asia/Kolkata")
ANON_GROUP_ID = "1087968824"

# Original Prism / Obelisk visual dividers (clean width for mobile Telegram)
TOP_BAR = "◈ ──────────────────── ◈"
MID_BAR = "┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄"

ADMIN_PERMS: tuple[str, ...] = ("auction", "gift", "notify", "stats")
RARITY_ORDER: tuple[str, ...] = ("Common", "Rare", "Epic", "Legendary", "Mythic")
AUCTION_RARITIES: tuple[str, ...] = ("Rare", "Epic", "Legendary", "Mythic")
FEATURED_TITLE_IDS: tuple[str, ...] = ("T10", "T09", "T01")

# Optional animated/custom Telegram emoji IDs (override via CUSTOM_EMOJI_JSON env var).
# Always falls back safely to sleek Unicode/geometric glyphs for universal rendering.
DEFAULT_CUSTOM_EMOJI_IDS: dict[str, str] = {}
try:
    _RAW_EMOJI_MAP = json.loads(os.getenv("CUSTOM_EMOJI_JSON", "{}") or "{}")
    CUSTOM_EMOJI_IDS: dict[str, str] = {
        str(k): str(v) for k, v in _RAW_EMOJI_MAP.items() if str(v).isdigit()
    } if isinstance(_RAW_EMOJI_MAP, dict) else dict(DEFAULT_CUSTOM_EMOJI_IDS)
except ValueError:
    CUSTOM_EMOJI_IDS = dict(DEFAULT_CUSTOM_EMOJI_IDS)


def tg_emoji(key: str, fallback: str) -> str:
    """Render a Telegram animated/custom emoji with a safe Unicode fallback."""
    eid = CUSTOM_EMOJI_IDS.get(key)
    if eid:
        return f'<tg-emoji emoji-id="{html.escape(eid, quote=True)}">{html.escape(fallback)}</tg-emoji>'
    return fallback


RARITY_BADGE: dict[str, str] = {
    "Common": "◇ Common",
    "Rare": "◆ Rare",
    "Epic": "◈ Epic",
    "Legendary": "✦ Legendary",
    "Mythic": "♛ Mythic",
}
RARITY_SHORT: dict[str, str] = {
    "Common": "◇",
    "Rare": "◆",
    "Epic": "◈",
    "Legendary": "✦",
    "Mythic": "♛",
}

FACTIONS: dict[str, dict[str, Any]] = {
    "pirate": {
        "key": "pirate",
        "name": "Pirate",
        "icon": "☠",
        "motto": "Chase freedom, glory, and the highest bounty.",
        "ranks": ("Rookie", "Swab", "Corsair", "Supernova", "Warlord", "Emperor", "Pirate King"),
    },
    "hunter": {
        "key": "hunter",
        "name": "Hunter",
        "icon": "⟡",
        "motto": "Track rare targets, claim bounties, master every guild contract.",
        "ranks": ("Rookie", "Tracker", "Stalker", "Vanguard", "Ace", "Grand Hunter", "Monarch"),
    },
    "marine": {
        "key": "marine",
        "name": "Marine",
        "icon": "⛨",
        "motto": "Uphold order across the seas and crush rogue bosses.",
        "ranks": ("Rookie", "Ensign", "Lieutenant", "Captain", "Commodore", "Admiral", "Fleet Admiral"),
    },
}
FACTION_ORDER: tuple[str, ...] = ("pirate", "hunter", "marine")

DURATION_PRESETS: dict[str, tuple[str, int]] = {
    "1h": ("1 Hour", 3600),
    "6h": ("6 Hours", 21600),
    "24h": ("24 Hours", 86400),
    "0": ("Manual Close", 0),
}


@dataclass(frozen=True)
class Settings:
    """Environment-backed runtime settings (zero secrets hardcoded)."""

    bot_token: str
    db_path: Path
    owner_ids: frozenset[str]
    auction_chat_id: str | None = None
    log_level: str = "INFO"
    command_cooldown_sec: float = 1.0

    @classmethod
    def from_env(cls) -> Settings:
        bot_token = os.getenv("BOT_TOKEN", "").strip()
        if not bot_token:
            raise SystemExit("ERROR: BOT_TOKEN is missing from your .env file.")
        raw_db = os.getenv("DB_PATH", "data/aniverse_arena.db").strip() or "data/aniverse_arena.db"
        raw_owners = os.getenv("OWNER_ID", "")
        owner_ids = frozenset(p.strip() for p in raw_owners.split(",") if p.strip())
        raw_auc_chat = os.getenv("AUCTION_CHAT_ID", "").strip() or None
        try:
            cooldown = max(0.0, float(os.getenv("COMMAND_COOLDOWN_SEC", "1.0")))
        except ValueError:
            cooldown = 1.0
        return cls(
            bot_token=bot_token,
            db_path=Path(raw_db),
            owner_ids=owner_ids,
            auction_chat_id=raw_auc_chat,
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
            command_cooldown_sec=cooldown,
        )

    def is_owner(self, user_id: int | str | None) -> bool:
        return user_id is not None and str(user_id) in self.owner_ids


def configure_logging(level_name: str = "INFO") -> logging.Logger:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    return logging.getLogger("aniverse_arena")


# ============================================================================
# 2. GAME CONFIG, STORE CATALOG, CARDS & QUIZ BANK
# ============================================================================

CONFIG: dict[str, Any] = {
    "STARTING_BALANCE": 10_000,
    "FACTION_SWITCH_PENALTY": 0.10,
    "FACTION_SWITCH_COOLDOWN_SEC": 86_400,
    "CHECKIN_REWARD": 1_000,
    "CHECKIN_STREAK_STEP": 100,
    "CHECKIN_STREAK_CAP": 1_000,
    "DICE_DAILY_LIMIT": 20,
    "DICE_MIN_BET": 1_000,
    "JACKPOT_DAILY_LIMIT": 10,
    "JACKPOT_WIN_3": 50_000,
    "JACKPOT_WIN_2": 20_000,
    "SLOTS_DAILY_LIMIT": 15,
    "SLOTS_MIN_BET": 1_000,
    "ROULETTE_DAILY_LIMIT": 15,
    "ROULETTE_MIN_BET": 1_000,
    "QUIZ_DAILY_LIMIT": 10,
    "QUIZ_MIN_BET": 1_000,
    "QUIZ_MULTIPLIERS": {"easy": 2, "medium": 3, "hard": 4},
    "BID_MIN_BET": 1_000,
    "BID_MAX_BET": 100_000,
    "BID_MODES": {
        "easy": {"label": "SAFE", "icon": "◇", "bombs": 1, "step_mult": 0.3},
        "medium": {"label": "RISK", "icon": "◆", "bombs": 2, "step_mult": 0.6},
        "hard": {"label": "BLAZE", "icon": "◈", "bombs": 3, "step_mult": 1.0},
    },
    "HUNT_COOLDOWN_SEC": 300,
    "LOST_COOLDOWN_SEC": 600,
    "PONEGLYPH_COOLDOWN_SEC": 900,
    "BOSS_COOLDOWN_SEC": 600,
    "ATTACK_DAILY_LIMIT": 10,
    "ATTACK_MIN_BAL": 5_000,
    "ATTACK_STEAL_PERCENT": 0.25,
    "ATTACK_REJECT_PENALTY": 0.05,
    "ATTACK_PENDING_EXPIRE_SEC": 120,
    "ATTACK_PLAY_TIMEOUT_SEC": 300,
    "TRANSFER_MIN_AMOUNT": 1,
    "TRANSFER_TAX_RATE": 0.05,
    "TRANSFER_CONFIRM_EXPIRE_SEC": 120,
    "GUILD_CREATE_COST": 50_000,
    "GUILD_MAX_MEMBERS": 10,
    "GUILD_INVITE_EXPIRE_SEC": 180,
    "AUCTION_MIN_START_BID": 500,
    "AUCTION_MIN_INCREMENT_PCT": 0.05,
    "AUCTION_MIN_INCREMENT_ABS": 500,
    "MSG_COOLDOWN_SEC": 5.0,
    "XP": {"MSG": 10, "CHECKIN": 50, "GAME_PLAY": 20, "GAME_WIN": 40, "HUNT": 35, "LOST": 30, "BOSS": 45, "PONEGLYPH": 60},
}

WORDGRID_BANK: tuple[tuple[str, str], ...] = (
    ("LUFFY", "Captain of the Straw Hat Pirates"),
    ("ZORO", "Three-sword style master"),
    ("SHANKS", "Red-haired Emperor of the sea"),
    ("KONOHA", "Hidden Leaf Village"),
    ("BANKAI", "Final release of a Zanpakuto"),
    ("HUNTER", "Licensed beast & bounty seeker"),
    ("MARINE", "Sea-faring force of order"),
    ("BOUNTY", "Price posted on a Wanted poster"),
    ("SUKUNA", "Infamous King of Curses"),
    ("SWORD", "Forged steel blade of a ronin"),
)

PONEGLYPH_CIPHERS: tuple[dict[str, Any], ...] = (
    {"glyph": "ᛟ ◈ ⟡ ✦", "prompt": "Which ancient seal matches the Sun Route?", "options": ("Dawn Crest", "Iron Anchor", "Frost Fang", "Void Bell"), "a": 0},
    {"glyph": "⬡ ⛨ ⊹ ⌁", "prompt": "Which compass bearing points to the Grand Vault?", "options": ("West Reef", "True North Star", "Deep Trench", "Ash Isle"), "a": 1},
    {"glyph": "✦ ♛ ◈ ⬡", "prompt": "Decode the Sovereign's final warning:", "options": ("Yield the Helm", "Drop Anchor", "Break the Chain", "Seal the Gate"), "a": 2},
    {"glyph": "⟡ ⚔ ◇ ᛟ", "prompt": "Which blade oath unlocks the Hidden Chamber?", "options": ("Silent Tide", "Empty Scabbard", "Broken Crown", "Azure Oath"), "a": 3},
)

BOSS_TEMPLATES: tuple[dict[str, Any], ...] = (
    {"name": "Kaiju of the Abyss", "hp": 25_000, "icon": "ᛟ"},
    {"name": "Obsidian Sea Emperor", "hp": 40_000, "icon": "♛"},
    {"name": "Astral Leviathan", "hp": 55_000, "icon": "✦"},
    {"name": "Crimson Dreadnought", "hp": 70_000, "icon": "⚔"},
)

SLOTS_REELS: tuple[str, ...] = ("✦", "◈", "⬡", "♛", "⚔", "⟡")

DEFAULT_CARDS: tuple[dict[str, str], ...] = (
    {"card_id": "C01", "name": "Rookie Blade", "anime": "Arena Origins", "rarity": "Common", "desc": "Balanced starter blade forged for first battles."},
    {"card_id": "C02", "name": "Lantern Scout", "anime": "Night Ward", "rarity": "Common", "desc": "Marks hidden paths across moonlit rooftops."},
    {"card_id": "C03", "name": "Drift Striker", "anime": "Pulse Circuit", "rarity": "Common", "desc": "Fast reflexes with zero hesitation."},
    {"card_id": "C04", "name": "Iron Vanguard", "anime": "Bastion Arc", "rarity": "Common", "desc": "Steadfast shield bearer of the outer gate."},
    {"card_id": "R01", "name": "Tidal Ronin", "anime": "Mist Chronicles", "rarity": "Rare", "desc": "Cuts through stormwaves with calm precision."},
    {"card_id": "R02", "name": "Ember Alchemist", "anime": "Ash & Seal", "rarity": "Rare", "desc": "Turns battle dust into blazing sigils."},
    {"card_id": "R03", "name": "Gale Archer", "anime": "Skyline Order", "rarity": "Rare", "desc": "Arrows riding high-altitude currents."},
    {"card_id": "R04", "name": "Cipher Fox", "anime": "Neon District", "rarity": "Rare", "desc": "Phantom trickster of the digital market."},
    {"card_id": "E01", "name": "Crimson Ronin", "anime": "Blade Saga", "rarity": "Epic", "desc": "Scarlet steel tempered under an eclipse."},
    {"card_id": "E02", "name": "Void Conductor", "anime": "Astral Line", "rarity": "Epic", "desc": "Bends gravity along twin steel rails."},
    {"card_id": "E03", "name": "Frost Valkyrie", "anime": "North Spire", "rarity": "Epic", "desc": "Spear of glacial silence and sharp honor."},
    {"card_id": "L01", "name": "Solar Sovereign", "anime": "Crown of Dawn", "rarity": "Legendary", "desc": "Commands blazing noonfire across the arena."},
    {"card_id": "L02", "name": "Storm Leviathan", "anime": "Deep Horizon", "rarity": "Legendary", "desc": "Ancient thunder awakened beneath the tide."},
    {"card_id": "M01", "name": "Eclipse Monarch", "anime": "Zero Dynasty", "rarity": "Mythic", "desc": "Rules the veil between shadow and starlight."},
    {"card_id": "M02", "name": "Astral Architect", "anime": "Infinite Loom", "rarity": "Mythic", "desc": "Weaves timelines into gleaming prism shards."},
)

JACKPOT_REELS: tuple[str, ...] = ("✦", "◈", "⚔", "♛", "⚡", "⟡", "⬡", "◆")
QUIZ_MODE_ICON: dict[str, str] = {"easy": "◇", "medium": "◆", "hard": "◈"}

QUIZ_BANK: dict[str, tuple[dict[str, Any], ...]] = {
    "easy": (
        {"q": "Which ramen shop is Naruto's all-time favorite in Konoha?", "o": ("Ichiraku Ramen", "Ninja Noodle", "Leaf Bowl", "Sage Broth"), "a": 0},
        {"q": "What is the name of the Straw Hat Pirates' second ship?", "o": ("Going Merry", "Thousand Sunny", "Oro Jackson", "Polar Tang"), "a": 1},
        {"q": "In Dragon Ball, how many Dragon Balls summon Shenron?", "o": ("5", "6", "7", "9"), "a": 2},
        {"q": "Which breathing style does Tanjiro first train in?", "o": ("Flame", "Water", "Thunder", "Wind"), "a": 1},
        {"q": "Who writes the fake rules inside the Death Note notebook?", "o": ("L", "Light", "Ryuk", "Misa"), "a": 1},
        {"q": "What is the elite scouting branch in Attack on Titan?", "o": ("Garrison", "Survey Corps", "Military Police", "Watchers"), "a": 1},
        {"q": "What quirk did All Might pass down to Izuku Midoriya?", "o": ("All For One", "Half-Cold", "One For All", "Explosion"), "a": 2},
        {"q": "Which swordsman joins Luffy as his first crew member?", "o": ("Sanji", "Zoro", "Usopp", "Brook"), "a": 1},
        {"q": "What city is home to Saitama in One-Punch Man?", "o": ("Z-City", "X-City", "K-City", "A-City"), "a": 0},
        {"q": "Which water test reveals Nen aptitude in Hunter x Hunter?", "o": ("Fire", "Water Divination", "Wind Bell", "Stone Test"), "a": 1},
    ),
    "medium": (
        {"q": "What is Ryomen Sukuna's Domain Expansion called?", "o": ("Unlimited Void", "Malevolent Shrine", "Horizon of Captivation", "Shadow Garden"), "a": 1},
        {"q": "In Bleach, what is the name of Ichigo's Bankai?", "o": ("Senbonzakura", "Tensa Zangetsu", "Ryujin Jakka", "Hyorinmaru"), "a": 1},
        {"q": "Which guild rank in Fairy Tail accepts S-Class missions?", "o": ("Bronze", "B-Class", "S-Class", "Iron"), "a": 2},
        {"q": "What ore is used to forge Nichirin blades in Demon Slayer?", "o": ("Scarlet Crimson Iron Sand", "Lunar Silver", "Obsidian Alloy", "Star Ore"), "a": 0},
        {"q": "Who is Edward Elric's younger brother in Fullmetal Alchemist?", "o": ("Roy Mustang", "Alphonse Elric", "Winry Rockbell", "Scar"), "a": 1},
        {"q": "Which captain leads Squad 11 of the Gotei 13?", "o": ("Byakuya Kuchiki", "Kenpachi Zaraki", "Toshiro Hitsugaya", "Shunsui Kyoraku"), "a": 1},
        {"q": "What is the title of Jinwoo's ultimate class in Solo Leveling?", "o": ("Blood Knight", "Shadow Monarch", "Void Mage", "Storm Lord"), "a": 1},
        {"q": "Which Devil Fruit does Trafalgar Law possess?", "o": ("Gura Gura", "Ope Ope", "Mera Mera", "Hana Hana"), "a": 1},
        {"q": "What nickname do Hinata and Kageyama's quick attack earn?", "o": ("Minus Tempo", "Sky Drop", "Ghost Spike", "Zero Step"), "a": 0},
        {"q": "What is the name of Killua's family estate mountain?", "o": ("Kukuroo Mountain", "Whale Peak", "Zaban Cliff", "Yorknew Ridge"), "a": 0},
    ),
    "hard": (
        {"q": "What is the exact name of Trafalgar Law's yellow submarine?", "o": ("Oro Jackson", "Polar Tang", "Red Force", "Moby Dick"), "a": 1},
        {"q": "In JoJo Part 5, what stand arrow upgrade awakens?", "o": ("Act 4", "Over Heaven", "Requiem", "Prime"), "a": 2},
        {"q": "Who originally forged the Enma katana carried by Zoro?", "o": ("Shimotsuki Kozaburo", "Tenguyama Hitetsu", "Kurozumi Orochi", "Kawamatsu"), "a": 0},
        {"q": "What is the Divergence value of the Steins Gate worldline?", "o": ("0.571024%", "1.048596%", "1.130426%", "0.337187%"), "a": 1},
        {"q": "Which organization is led by Chrollo Lucilfer?", "o": ("Akatsuki", "Phantom Troupe", "Espada", "Homunculi"), "a": 1},
        {"q": "In Code Geass, what is Lelouch's masked alias?", "o": ("Null", "Zero", "Vector", "Rook"), "a": 1},
        {"q": "Which alchemy law forbids creating something from nothing?", "o": ("Equivalent Exchange", "Inverse Alchemy", "Soul Resonance", "Gate Binding"), "a": 0},
        {"q": "In Mob Psycho 100, what triggers Shigeo's ???% state?", "o": ("100% calm", "Beyond 100% unconscious", "50% rage", "0% drain"), "a": 1},
        {"q": "Who built the Evangelion Magi supercomputer system?", "o": ("Gendo Ikari", "Naoko Akagi", "Ryoji Kaji", "Kozo Fuyutsuki"), "a": 1},
        {"q": "What is Thorfinn's father Thors famously known as?", "o": ("Troll of Jom", "Blade of Iceland", "Iron Wolf", "Red Oar"), "a": 0},
    ),
}

GUILD_TITLES: tuple[dict[str, Any], ...] = (
    {"id": "GT1", "name": "Vanguard", "emoji": "🛡️", "price": 0},
    {"id": "GT2", "name": "Syndicate", "emoji": "⚡", "price": 250_000},
    {"id": "GT3", "name": "Sovereigns", "emoji": "👑", "price": 1_000_000},
    {"id": "GT4", "name": "Celestial", "emoji": "🌟", "price": 5_000_000},
)

# PRISM STORE — 4 Focused PRD Categories (Titles, Frames, Auras, XP Boosters)
STORE_CATEGORIES: dict[str, dict[str, str]] = {
    "titles": {"icon": "♛", "title": "Titles", "subtitle": "Prestige titles displayed on your profile & Wanted Poster."},
    "frames": {"icon": "▣", "title": "Frames", "subtitle": "Decorative borders rendered around your profile name."},
    "auras": {"icon": "⟡", "title": "Auras", "subtitle": "Stylized aura energy badges worn under your rank."},
    "boosters": {"icon": "⚡", "title": "Boosters", "subtitle": "Instant XP surges with confirmation before purchase."},
}

STORE_ITEMS: dict[str, tuple[dict[str, Any], ...]] = {
    "titles": (
        {"id": "T01", "name": "Pirate King", "emoji": "☠", "tier": "Elite", "price": 1_000_000, "desc": "Ruler of uncharted seas and fearless attackers."},
        {"id": "T02", "name": "Dragon Lord", "emoji": "✦", "tier": "Elite", "price": 1_500_000, "desc": "Commands ancient skies and endless flame."},
        {"id": "T03", "name": "Blade Hashira", "emoji": "⚔", "tier": "Rare", "price": 2_500_000, "desc": "Master of swift strikes and flawless discipline."},
        {"id": "T04", "name": "Soul Reaper", "emoji": "⟡", "tier": "Rare", "price": 4_000_000, "desc": "Balances spirit and steel with zero tremor."},
        {"id": "T05", "name": "Ascended Saiyan", "emoji": "◈", "tier": "Epic", "price": 6_500_000, "desc": "Breaks every ceiling when stakes spike."},
        {"id": "T06", "name": "Storm Sovereign", "emoji": "⚡", "tier": "Epic", "price": 10_000_000, "desc": "Turns every clash into an electric spectacle."},
        {"id": "T07", "name": "Grand Hokage", "emoji": "⛨", "tier": "Legend", "price": 16_000_000, "desc": "Trusted emblem of leadership across the arena."},
        {"id": "T08", "name": "Astral Deity", "emoji": "✧", "tier": "Legend", "price": 25_000_000, "desc": "Shines above mortal ladders and vault records."},
        {"id": "T09", "name": "Shadow Monarch", "emoji": "◆", "tier": "Mythic", "price": 35_000_000, "desc": "Arises undefeated from every high-stakes clash."},
        {"id": "T10", "name": "King of Curses", "emoji": "♛", "tier": "Mythic", "price": 50_000_000, "desc": "The apex emblem of Aniverse Arena."},
    ),
    "frames": (
        {"id": "F01", "name": "Prism Edge", "emoji": "◇", "tier": "Rare", "price": 25_000, "wrap": ("◇", "◇"), "desc": "Clean crystalline brackets for your rank card."},
        {"id": "F02", "name": "Obsidian Gate", "emoji": "▣", "tier": "Epic", "price": 75_000, "wrap": ("⟦", "⟧"), "desc": "Heavy double-walled frame of forged obsidian."},
        {"id": "F03", "name": "Starlight Halo", "emoji": "✦", "tier": "Legend", "price": 200_000, "wrap": ("✦〔", "〕✦"), "desc": "Radiant twin-star crest around your name."},
        {"id": "F04", "name": "Dragon Crest", "emoji": "◆", "tier": "Mythic", "price": 500_000, "wrap": ("◆《", "》◆"), "desc": "Mythic scaled border for feared challengers."},
        {"id": "F05", "name": "Crown Sanctum", "emoji": "♛", "tier": "Mythic", "price": 1_200_000, "wrap": ("♛〖", "〗♛"), "desc": "Royal sovereign border for top collectors."},
    ),
    "auras": (
        {"id": "R01", "name": "Crimson Mist", "emoji": "◈", "tier": "Rare", "price": 40_000, "desc": "Swirling scarlet haze around your profile stats."},
        {"id": "R02", "name": "Azure Surge", "emoji": "⟡", "tier": "Rare", "price": 60_000, "desc": "Crisp electric-blue arc humming with focus."},
        {"id": "R03", "name": "Violet Eclipse", "emoji": "✦", "tier": "Epic", "price": 150_000, "desc": "Deep nebula halo worn by seasoned collectors."},
        {"id": "R04", "name": "Solar Flare", "emoji": "✧", "tier": "Legend", "price": 400_000, "desc": "Golden coronal blaze radiating peak prestige."},
        {"id": "R05", "name": "Zero Void", "emoji": "⬡", "tier": "Mythic", "price": 1_000_000, "desc": "Silent event-horizon pulse of pure mastery."},
    ),
    "boosters": (
        {"id": "B01", "name": "100 XP Surge", "emoji": "⚡", "tier": "Tier I", "price": 2_000_000, "price_label": "20L", "xp_grant": 100, "desc": "Instant +100 XP boost applied straight to your level."},
        {"id": "B02", "name": "300 XP Surge", "emoji": "✦", "tier": "Tier II", "price": 5_000_000, "price_label": "50L", "xp_grant": 300, "desc": "Instant +300 XP surge to leap ahead in rankings."},
        {"id": "B03", "name": "500 XP Surge", "emoji": "♛", "tier": "Tier III", "price": 10_000_000, "price_label": "1Cr", "xp_grant": 500, "desc": "Maximum +500 XP overdrive for elite progression."},
    ),
    # Legacy catalog lookups for already-owned items displayed in /inv
    "artifacts": (
        {"id": "A01", "name": "Chrono Compass", "emoji": "⟡", "tier": "Rare", "price": 50_000, "desc": "Points straight toward high-value auctions."},
        {"id": "A02", "name": "Phoenix Feather", "emoji": "✦", "tier": "Epic", "price": 180_000, "desc": "Warm ember relic treasured by veteran players."},
        {"id": "A03", "name": "Aegis Sigil", "emoji": "⛨", "tier": "Epic", "price": 300_000, "desc": "Engraved crest of an ancient arena champion."},
        {"id": "A04", "name": "Infinity Dice", "emoji": "◈", "tier": "Legend", "price": 850_000, "desc": "Collector die carved from polished meteor glass."},
        {"id": "A05", "name": "Prism Core", "emoji": "◆", "tier": "Mythic", "price": 2_500_000, "desc": "Flawless heart crystal powering the vault."},
    ),
    "passes": (
        {"id": "P01", "name": "Collector Pass", "emoji": "▣", "tier": "Rare", "price": 100_000, "desc": "Marks you as a verified card vault collector."},
        {"id": "P02", "name": "Arena Seal", "emoji": "⚔", "tier": "Epic", "price": 250_000, "desc": "Official arena license for veteran challengers."},
        {"id": "P03", "name": "Auction VIP", "emoji": "♛", "tier": "Legend", "price": 750_000, "desc": "Front-row bidder badge in live auction halls."},
        {"id": "P04", "name": "Founder Key", "emoji": "ᛟ", "tier": "Mythic", "price": 3_000_000, "desc": "Timeless golden pass reserved for legends."},
    ),
    "crates": (
        {"id": "K01", "name": "Bronze Crate", "emoji": "▣", "tier": "Crate", "price": 2_500, "desc": "Contains bounty or a Common/Rare card."},
        {"id": "K02", "name": "Prism Crate", "emoji": "◈", "tier": "Crate", "price": 15_000, "desc": "Contains bounty or a Rare/Epic card."},
        {"id": "K03", "name": "Mythic Crate", "emoji": "♛", "tier": "Crate", "price": 75_000, "desc": "High odds of Epic/Legendary/Mythic cards."},
    ),
}

LEDGER_ICONS: dict[str, str] = {
    "checkin": "✦", "dice": "◈", "jackpot": "♛", "quiz": "⟡", "bid": "◆",
    "attack": "⚔", "transfer_in": "▸", "transfer_out": "◂", "store": "▣",
    "booster": "⚡", "crate": "◇", "guild": "⛨", "gift": "✧", "auction": "ᛟ",
    "hunt": "☠", "lost": "⌁", "boss": "⚔", "slots": "✦", "roulette": "◈",
    "poneglyph": "ᛟ", "wordgrid": "⟡", "ttt": "▣", "faction": "⛨",
}


# ============================================================================
# 3. PURE HELPERS & FORMATTERS
# ============================================================================

def esc(text: Any) -> str:
    """Strict HTML escaping to prevent parse failures and markup injection."""
    return html.escape("" if text is None else str(text), quote=True)


def fmt(num: int | float) -> str:
    return f"{int(num):,}"


def trim_name(text: str | None, max_len: int = 16) -> str:
    s = (text or "Player").strip() or "Player"
    return s if len(s) <= max_len else s[: max_len - 1].rstrip() + "…"


def format_lb_name(username: str | None, name: str | None, max_len: int = 16) -> str:
    """Format leaderboard player label as @username when set, else trim_name(name, max_len)."""
    uname = (username or "").strip().lstrip("@")
    if uname:
        return f"@{uname}"
    return trim_name(name, max_len)


def header(icon: str, title: str) -> str:
    return f"◈ {icon} <b>{esc(title.upper())}</b> ◈"


def now_ist() -> datetime:
    return datetime.now(IST)


def get_today_ist() -> str:
    return now_ist().strftime("%Y-%m-%d")


def get_yesterday_ist() -> str:
    return (now_ist() - timedelta(days=1)).strftime("%Y-%m-%d")


def get_week_key_ist() -> str:
    iso = now_ist().isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def get_timestamp_ist() -> str:
    return now_ist().strftime("%d %b · %I:%M %p IST")


def get_time_until_midnight_ist() -> str:
    n = now_ist()
    nxt = (n + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    sec = max(0, int((nxt - n).total_seconds()))
    return f"{sec // 3600}h {(sec % 3600) // 60}m"


def format_duration_left(ends_at_ts: float | None) -> str:
    if not ends_at_ts or ends_at_ts <= 0:
        return "Manual close"
    rem = int(ends_at_ts - time.time())
    if rem <= 0:
        return "Closing soon"
    h, r = divmod(rem, 3600)
    m, s = divmod(r, 60)
    if h > 0:
        return f"{h}h {m}m"
    if m > 0:
        return f"{m}m {s}s"
    return f"{s}s"


def gen_short_id(prefix: str = "", byte_len: int = 3) -> str:
    return f"{prefix}{secrets.token_hex(byte_len).upper()}"


def is_valid_int_amount(raw: str | None) -> int | None:
    if raw is None:
        return None
    cleaned = raw.strip().replace(",", "").replace("$", "").lstrip("+")
    if not cleaned.isdigit():
        return None
    val = int(cleaned)
    return val if 0 < val <= 10**12 else None


def normalize_card_id(raw: str | None) -> str | None:
    if not raw:
        return None
    cid = raw.strip().upper().lstrip("#")
    return cid if re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,11}", cid) else None


def is_anonymous_group_actor(user: TgUser | None) -> bool:
    return user is None or user.is_bot or str(user.id) == ANON_GROUP_ID


def get_store_items_for_category(cat_key: str) -> tuple[dict[str, Any], ...]:
    built_in = STORE_ITEMS.get(cat_key, ())
    custom = []
    try:
        if RT and RT.db:
            custom_rows = RT.db._sync_get_custom_store_items()
            for r in custom_rows:
                if r["category"] == cat_key:
                    custom.append({
                        "id": r["id"],
                        "name": r["name"],
                        "emoji": r["emoji"],
                        "tier": r["tier"],
                        "price": r["price"],
                        "desc": r["description"],
                    })
    except Exception:
        pass
    return built_in + tuple(custom)


def find_store_item(cat_key: str, item_id: str) -> dict[str, Any] | None:
    all_items = get_store_items_for_category(cat_key)
    return next((it for it in all_items if it["id"] == item_id), None)


def find_guild_title(title_id: str | None) -> dict[str, Any]:
    return next((t for t in GUILD_TITLES if t["id"] == title_id), GUILD_TITLES[0])


def get_display_title(title_id: str | None) -> str:
    if not title_id:
        return "Challenger"
    t = find_store_item("titles", title_id)
    return f"{t['emoji']} {t['name']}" if t else "Challenger"


def get_display_aura(aura_id: str | None) -> str:
    if not aura_id:
        return "None"
    a = find_store_item("auras", aura_id)
    return f"{a['emoji']} {a['name']}" if a else "None"


def wrap_frame(name: str, frame_id: str | None) -> str:
    f = find_store_item("frames", frame_id or "") if frame_id else None
    safe_n = esc(name.upper())
    if f and "wrap" in f:
        left, right = f["wrap"]
        return f"{left} <b>{safe_n}</b> {right}"
    return f"⬡ <b>{safe_n}</b>"


def get_level_info(total_xp: int) -> dict[str, int]:
    level, needed, rem = 1, 100, max(0, int(total_xp))
    while rem >= needed:
        rem -= needed
        level += 1
        needed *= 2
    return {"level": level, "currentXp": rem, "neededXp": needed}


def build_progress_bar(current: int, needed: int, width: int = 10) -> str:
    ratio = max(0.0, min(1.0, (current / needed) if needed > 0 else 0.0))
    filled = round(ratio * width)
    return f"[{'▰' * filled}{'▱' * (width - filled)}] {int(ratio * 100)}%"


def format_win_rate(wins: int, losses: int) -> str:
    total = wins + losses
    if total == 0:
        return "0W / 0L (—)"
    return f"{wins}W / {losses}L ({round((wins / total) * 100)}%)"


def rank_badge(index: int) -> str:
    return ("🥇", "🥈", "🥉")[index] if index < 3 else f"<code>#{index + 1:02d}</code>"


def get_transfer_fee(amount: int) -> tuple[int, str]:
    tax = int(amount * CONFIG["TRANSFER_TAX_RATE"])
    pct = f"{CONFIG['TRANSFER_TAX_RATE'] * 100:.0f}%"
    return tax, f"<code>${fmt(tax)}</code> ({pct})"


def calc_bid_multiplier(game: dict[str, Any]) -> float:
    step = game.get("step_mult") if game.get("step_mult") is not None else game.get("stepMult", 0.3)
    return round(1.0 + len(game["opened"]) * float(step), 2)


def calc_bid_payout(game: dict[str, Any]) -> int:
    return int(round(game["bet"] * calc_bid_multiplier(game)))


def calc_next_min_bid(current_bid: int, starting_bid: int, bid_count: int) -> int:
    if bid_count == 0:
        return starting_bid
    inc = max(CONFIG["AUCTION_MIN_INCREMENT_ABS"], int(current_bid * CONFIG["AUCTION_MIN_INCREMENT_PCT"]))
    return current_bid + inc


def format_card_rarity(rarity: str) -> str:
    return RARITY_BADGE.get(rarity, rarity)


def get_faction_info(faction_key: str | None) -> dict[str, Any]:
    return FACTIONS.get(str(faction_key or "pirate").lower(), FACTIONS["pirate"])


def get_faction_rank(faction_key: str | None, level: int) -> str:
    ranks = get_faction_info(faction_key)["ranks"]
    idx = min(len(ranks) - 1, max(0, (int(level) - 1) // 2))
    return str(ranks[idx])


def format_bounty(amount: int | float) -> str:
    return f"฿{fmt(amount)}"


def format_cooldown(seconds: float) -> str:
    rem = max(0, int(round(seconds)))
    if rem >= 3600:
        return f"{rem // 3600}h {(rem % 3600) // 60}m"
    if rem >= 60:
        return f"{rem // 60}m {rem % 60}s"
    return f"{rem}s"


def find_any_item(item_id: str) -> tuple[str | None, dict[str, Any] | None]:
    for cat_key, items in STORE_ITEMS.items():
        for it in items:
            if it["id"] == item_id:
                return cat_key, it
    return None, None


# ============================================================================
# 4. ASYNC SQLITE 3 ACID REPOSITORY LAYER (WAL + FK + CHECK CONSTRAINTS)
# ============================================================================

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    telegram_id         TEXT PRIMARY KEY,
    name                TEXT NOT NULL DEFAULT 'Player',
    username            TEXT,
    balance             INTEGER NOT NULL DEFAULT 10000 CHECK (balance >= 0),
    xp                  INTEGER NOT NULL DEFAULT 0 CHECK (xp >= 0),
    faction             TEXT NOT NULL DEFAULT 'pirate',
    faction_switched_at REAL NOT NULL DEFAULT 0,
    wins                INTEGER NOT NULL DEFAULT 0,
    losses              INTEGER NOT NULL DEFAULT 0,
    bid_wins            INTEGER NOT NULL DEFAULT 0,
    bid_losses          INTEGER NOT NULL DEFAULT 0,
    attack_wins         INTEGER NOT NULL DEFAULT 0,
    attack_losses       INTEGER NOT NULL DEFAULT 0,
    boss_damage_total   INTEGER NOT NULL DEFAULT 0,
    equipped_title      TEXT,
    equipped_frame      TEXT,
    equipped_aura       TEXT,
    notify_opt_in       INTEGER NOT NULL DEFAULT 1,
    checkin_streak      INTEGER NOT NULL DEFAULT 0,
    last_checkin_date   TEXT,
    last_hunt_at        REAL NOT NULL DEFAULT 0,
    last_lost_at        REAL NOT NULL DEFAULT 0,
    last_poneglyph_at   REAL NOT NULL DEFAULT 0,
    last_boss_at        REAL NOT NULL DEFAULT 0,
    daily_date          TEXT NOT NULL DEFAULT '',
    daily_checked_in    INTEGER NOT NULL DEFAULT 0,
    daily_dice_used     INTEGER NOT NULL DEFAULT 0,
    daily_jackpot_used  INTEGER NOT NULL DEFAULT 0,
    daily_quiz_used     INTEGER NOT NULL DEFAULT 0,
    daily_attack_used   INTEGER NOT NULL DEFAULT 0,
    daily_slots_used    INTEGER NOT NULL DEFAULT 0,
    daily_roulette_used INTEGER NOT NULL DEFAULT 0,
    daily_msgs          INTEGER NOT NULL DEFAULT 0,
    weekly_key          TEXT NOT NULL DEFAULT '',
    weekly_msgs         INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_users_username ON users(LOWER(username));
CREATE INDEX IF NOT EXISTS idx_users_balance ON users(balance DESC);
CREATE INDEX IF NOT EXISTS idx_users_xp ON users(xp DESC);

CREATE TABLE IF NOT EXISTS guilds (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL UNIQUE COLLATE NOCASE,
    emoji           TEXT NOT NULL DEFAULT '🛡️',
    leader_id       TEXT NOT NULL,
    guild_title_id  TEXT NOT NULL DEFAULT 'GT1',
    level           INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS guild_members (
    guild_id        INTEGER NOT NULL,
    telegram_id     TEXT NOT NULL UNIQUE,
    role            TEXT NOT NULL CHECK (role IN ('leader', 'vice', 'member')),
    joined_at       TEXT NOT NULL,
    PRIMARY KEY (guild_id, telegram_id),
    FOREIGN KEY (guild_id) REFERENCES guilds(id) ON DELETE CASCADE,
    FOREIGN KEY (telegram_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS guild_titles (
    guild_id        INTEGER NOT NULL,
    title_id        TEXT NOT NULL,
    unlocked_at     TEXT NOT NULL,
    PRIMARY KEY (guild_id, title_id),
    FOREIGN KEY (guild_id) REFERENCES guilds(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS card_catalog (
    card_id         TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    anime           TEXT NOT NULL DEFAULT 'Original',
    rarity          TEXT NOT NULL DEFAULT 'Common',
    photo_file_id   TEXT,
    description     TEXT NOT NULL DEFAULT '',
    created_by      TEXT,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_cards (
    telegram_id     TEXT NOT NULL,
    card_id         TEXT NOT NULL,
    quantity        INTEGER NOT NULL DEFAULT 1 CHECK (quantity > 0),
    acquired_at     TEXT NOT NULL,
    PRIMARY KEY (telegram_id, card_id),
    FOREIGN KEY (telegram_id) REFERENCES users(telegram_id) ON DELETE CASCADE,
    FOREIGN KEY (card_id) REFERENCES card_catalog(card_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_titles (
    telegram_id     TEXT NOT NULL,
    title_id        TEXT NOT NULL,
    unlocked_at     TEXT NOT NULL,
    PRIMARY KEY (telegram_id, title_id),
    FOREIGN KEY (telegram_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_inventory (
    telegram_id     TEXT NOT NULL,
    item_id         TEXT NOT NULL,
    quantity        INTEGER NOT NULL DEFAULT 1 CHECK (quantity >= 0),
    unlocked_at     TEXT NOT NULL,
    PRIMARY KEY (telegram_id, item_id),
    FOREIGN KEY (telegram_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS global_state (
    key             TEXT PRIMARY KEY,
    int_value       INTEGER NOT NULL DEFAULT 0,
    text_value      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS transactions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_ref         TEXT NOT NULL,
    kind            TEXT NOT NULL,
    actor_id        TEXT NOT NULL,
    target_id       TEXT,
    amount          INTEGER NOT NULL,
    tax             INTEGER NOT NULL DEFAULT 0,
    note            TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_txns_actor ON transactions(actor_id, id DESC);

CREATE TABLE IF NOT EXISTS bot_admins (
    telegram_id     TEXT PRIMARY KEY,
    perm_auction    INTEGER NOT NULL DEFAULT 0,
    perm_gift       INTEGER NOT NULL DEFAULT 0,
    perm_notify     INTEGER NOT NULL DEFAULT 0,
    perm_stats      INTEGER NOT NULL DEFAULT 0,
    added_by        TEXT,
    added_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS auctions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id             TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'cancelled')),
    starting_bid        INTEGER NOT NULL CHECK (starting_bid > 0),
    current_bid         INTEGER NOT NULL DEFAULT 0 CHECK (current_bid >= 0),
    highest_bidder_id   TEXT,
    bid_count           INTEGER NOT NULL DEFAULT 0,
    channel_chat_id     TEXT,
    channel_msg_id      INTEGER,
    ends_at_ts          REAL NOT NULL DEFAULT 0,
    created_by          TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    closed_at           TEXT,
    FOREIGN KEY (card_id) REFERENCES card_catalog(card_id)
);
CREATE INDEX IF NOT EXISTS idx_auctions_status ON auctions(status, id DESC);

CREATE TABLE IF NOT EXISTS auction_bids (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    auction_id      INTEGER NOT NULL,
    bidder_id       TEXT NOT NULL,
    amount          INTEGER NOT NULL CHECK (amount > 0),
    created_at      TEXT NOT NULL,
    FOREIGN KEY (auction_id) REFERENCES auctions(id) ON DELETE CASCADE,
    FOREIGN KEY (bidder_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS trades (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    sender_id       TEXT NOT NULL,
    receiver_id     TEXT NOT NULL,
    offer_card_id   TEXT,
    status          TEXT NOT NULL DEFAULT 'coming_soon',
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS boss_raids (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    icon            TEXT NOT NULL DEFAULT '♛',
    max_hp          INTEGER NOT NULL CHECK (max_hp > 0),
    current_hp      INTEGER NOT NULL CHECK (current_hp >= 0),
    status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'defeated')),
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS boss_hits (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    boss_id         INTEGER NOT NULL,
    telegram_id     TEXT NOT NULL,
    damage          INTEGER NOT NULL CHECK (damage > 0),
    created_at      TEXT NOT NULL,
    FOREIGN KEY (boss_id) REFERENCES boss_raids(id) ON DELETE CASCADE,
    FOREIGN KEY (telegram_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS custom_store_items (
    id              TEXT PRIMARY KEY,
    category        TEXT NOT NULL,
    name            TEXT NOT NULL,
    emoji           TEXT NOT NULL DEFAULT '✦',
    tier            TEXT NOT NULL DEFAULT 'Rare',
    price           INTEGER NOT NULL CHECK (price > 0),
    description     TEXT NOT NULL DEFAULT '',
    created_by      TEXT,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS active_chats (
    chat_id         TEXT PRIMARY KEY,
    chat_title      TEXT,
    updated_at      TEXT NOT NULL
);
"""


class SQLiteDatabase:
    """Thread-safe async SQLite 3 repository with WAL mode and ACID transactions."""

    def __init__(self, db_path: Path, default_auction_chat_id: str | None = None) -> None:
        self.db_path = db_path
        self.default_auction_chat_id = default_auction_chat_id
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("SQLite database is not initialized.")
        return self._conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """Execute an atomic ``BEGIN IMMEDIATE`` write transaction."""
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
    def _ts() -> str:
        return now_ist().strftime("%Y-%m-%d %H:%M:%S")

    def _sync_init(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 10000;")
        conn.executescript(SCHEMA_SQL)
        # Safe forward migrations for existing SQLite databases
        existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        migrations = (
            ("faction", "TEXT NOT NULL DEFAULT 'pirate'"),
            ("faction_switched_at", "REAL NOT NULL DEFAULT 0"),
            ("boss_damage_total", "INTEGER NOT NULL DEFAULT 0"),
            ("last_hunt_at", "REAL NOT NULL DEFAULT 0"),
            ("last_lost_at", "REAL NOT NULL DEFAULT 0"),
            ("last_poneglyph_at", "REAL NOT NULL DEFAULT 0"),
            ("last_boss_at", "REAL NOT NULL DEFAULT 0"),
            ("daily_slots_used", "INTEGER NOT NULL DEFAULT 0"),
            ("daily_roulette_used", "INTEGER NOT NULL DEFAULT 0"),
        )
        for col, ddl in migrations:
            if col not in existing_cols:
                conn.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
        conn.execute("INSERT OR IGNORE INTO global_state (key, int_value, text_value) VALUES ('vault', 0, '')")
        conn.execute(
            "INSERT OR IGNORE INTO global_state (key, int_value, text_value) VALUES ('auction_chat_id', 0, ?)",
            (self.default_auction_chat_id or "",),
        )
        conn.execute("INSERT OR IGNORE INTO global_state (key, int_value, text_value) VALUES ('notify_enabled', 1, '')")
        conn.execute("DELETE FROM users WHERE telegram_id = ?", (ANON_GROUP_ID,))
        ts = self._ts()
        for c in DEFAULT_CARDS:
            conn.execute(
                """
                INSERT OR IGNORE INTO card_catalog (card_id, name, anime, rarity, photo_file_id, description, created_by, created_at)
                VALUES (?, ?, ?, ?, NULL, ?, 'system', ?)
                """,
                (c["card_id"], c["name"], c["anime"], c["rarity"], c["desc"], ts),
            )
        if not conn.execute("SELECT 1 FROM boss_raids WHERE status = 'active' LIMIT 1").fetchone():
            tpl = BOSS_TEMPLATES[0]
            conn.execute(
                "INSERT INTO boss_raids (name, icon, max_hp, current_hp, status, created_at) VALUES (?, ?, ?, ?, 'active', ?)",
                (tpl["name"], tpl["icon"], tpl["hp"], tpl["hp"], ts),
            )
        self._conn = conn

    async def init(self) -> None:
        await asyncio.to_thread(self._sync_init)

    async def close(self) -> None:
        def _do_close() -> None:
            with self._lock:
                if self._conn is not None:
                    try:
                        self._conn.execute("PRAGMA optimize;")
                    except sqlite3.Error:
                        pass
                    self._conn.close()
                    self._conn = None

        await asyncio.to_thread(_do_close)

    # --- Internal helpers ---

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
            """
            INSERT INTO transactions (txn_ref, kind, actor_id, target_id, amount, tax, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ref, kind, str(actor_id), str(target_id) if target_id else None, int(amount), int(tax), note[:120], self._ts()),
        )
        return ref

    def _add_vault(self, conn: sqlite3.Connection, delta: int) -> None:
        if delta > 0:
            conn.execute("UPDATE global_state SET int_value = int_value + ? WHERE key = 'vault'", (int(delta),))

    def _hydrate_rollover(self, conn: sqlite3.Connection, tid: str, today: str, this_week: str) -> sqlite3.Row | None:
        row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
        if row is None:
            return None
        updates: list[str] = []
        params: list[Any] = []
        if row["daily_date"] != today:
            updates.extend([
                "daily_date = ?", "daily_checked_in = 0", "daily_dice_used = 0",
                "daily_jackpot_used = 0", "daily_quiz_used = 0", "daily_attack_used = 0",
                "daily_slots_used = 0", "daily_roulette_used = 0", "daily_msgs = 0",
            ])
            params.append(today)
        if row["weekly_key"] != this_week:
            updates.extend(["weekly_key = ?", "weekly_msgs = 0"])
            params.append(this_week)
        if updates:
            params.append(tid)
            conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE telegram_id = ?", params)
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
        return row

    def _attach_relations(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        tid = d["telegram_id"]
        d["owned_titles"] = [r[0] for r in conn.execute("SELECT title_id FROM user_titles WHERE telegram_id = ? ORDER BY title_id", (tid,)).fetchall()]
        d["inventory"] = {r[0]: int(r[1]) for r in conn.execute("SELECT item_id, quantity FROM user_inventory WHERE telegram_id = ? AND quantity > 0", (tid,)).fetchall()}
        d["card_total"] = int(conn.execute("SELECT COALESCE(SUM(quantity), 0) FROM user_cards WHERE telegram_id = ?", (tid,)).fetchone()[0])
        d["card_unique"] = int(conn.execute("SELECT COUNT(*) FROM user_cards WHERE telegram_id = ?", (tid,)).fetchone()[0])
        gm = conn.execute(
            "SELECT gm.guild_id, gm.role, g.name AS guild_name, g.emoji AS guild_emoji "
            "FROM guild_members gm JOIN guilds g ON g.id = gm.guild_id WHERE gm.telegram_id = ?",
            (tid,),
        ).fetchone()
        d["guild_id"] = int(gm["guild_id"]) if gm else None
        d["guild_role"] = gm["role"] if gm else None
        d["guild_name"] = gm["guild_name"] if gm else None
        d["guild_emoji"] = gm["guild_emoji"] if gm else None
        return d

    def _award_card_tx(self, conn: sqlite3.Connection, tid: str, card_id: str, qty: int = 1) -> None:
        conn.execute(
            """
            INSERT INTO user_cards (telegram_id, card_id, quantity, acquired_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(telegram_id, card_id) DO UPDATE SET quantity = quantity + excluded.quantity
            """,
            (tid, card_id, qty, self._ts()),
        )

    # --- Global State ---

    async def get_auction_chat_id(self) -> str | None:
        def _run() -> str:
            with self._lock:
                row = self._require_conn().execute("SELECT text_value FROM global_state WHERE key = 'auction_chat_id'").fetchone()
                return str(row[0]).strip() if row else ""

        val = await asyncio.to_thread(_run)
        return val or self.default_auction_chat_id

    async def set_auction_chat_id(self, chat_id: str) -> None:
        def _run() -> None:
            with self._tx() as conn:
                conn.execute(
                    "INSERT INTO global_state (key, int_value, text_value) VALUES ('auction_chat_id', 0, ?) "
                    "ON CONFLICT(key) DO UPDATE SET text_value = excluded.text_value",
                    (chat_id.strip(),),
                )

        await asyncio.to_thread(_run)

    async def get_vault(self) -> int:
        def _run() -> int:
            with self._lock:
                return int(self._require_conn().execute("SELECT int_value FROM global_state WHERE key = 'vault'").fetchone()[0])

        return await asyncio.to_thread(_run)

    async def get_notify_enabled(self) -> bool:
        def _run() -> bool:
            with self._lock:
                row = self._require_conn().execute("SELECT int_value FROM global_state WHERE key = 'notify_enabled'").fetchone()
                return bool(row[0]) if row else True

        return await asyncio.to_thread(_run)

    async def toggle_notify_enabled(self) -> bool:
        def _run() -> bool:
            with self._tx() as conn:
                row = conn.execute("SELECT int_value FROM global_state WHERE key = 'notify_enabled'").fetchone()
                nxt = 0 if (row and row[0]) else 1
                conn.execute("UPDATE global_state SET int_value = ? WHERE key = 'notify_enabled'", (nxt,))
                return bool(nxt)

        return await asyncio.to_thread(_run)

    # --- Users & Rank Snapshot ---

    def _sync_get_user(self, tid: str, name: str, username: str | None) -> dict[str, Any]:
        today, this_week, ts = get_today_ist(), get_week_key_ist(), self._ts()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO users (telegram_id, name, username, daily_date, weekly_key, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (tid, name, username, today, this_week, ts, ts),
                )
            else:
                conn.execute("UPDATE users SET name = ?, username = ?, updated_at = ? WHERE telegram_id = ?", (name, username, ts, tid))
            row = self._hydrate_rollover(conn, tid, today, this_week)
            return self._attach_relations(conn, row)

    async def get_user(self, tg_user: TgUser) -> dict[str, Any]:
        name = " ".join(p for p in (tg_user.first_name or "", tg_user.last_name or "") if p).strip() or "Player"
        return await asyncio.to_thread(self._sync_get_user, str(tg_user.id), name, tg_user.username)

    async def find_user_by_id(self, tid: str) -> dict[str, Any] | None:
        def _run() -> dict[str, Any] | None:
            with self._lock:
                conn = self._require_conn()
                row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (str(tid),)).fetchone()
                return self._attach_relations(conn, row) if row else None

        return await asyncio.to_thread(_run)

    async def find_user_by_username(self, raw_username: str) -> dict[str, Any] | None:
        clean = raw_username.strip().lstrip("@").lower()
        if not clean:
            return None

        def _run() -> dict[str, Any] | None:
            with self._lock:
                conn = self._require_conn()
                row = conn.execute("SELECT * FROM users WHERE LOWER(username) = ?", (clean,)).fetchone()
                return self._attach_relations(conn, row) if row else None

        return await asyncio.to_thread(_run)

    async def toggle_user_notify(self, tid: str) -> bool:
        def _run() -> bool:
            with self._tx() as conn:
                row = conn.execute("SELECT notify_opt_in FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                nxt = 0 if (row and row[0]) else 1
                conn.execute("UPDATE users SET notify_opt_in = ?, updated_at = ? WHERE telegram_id = ?", (nxt, self._ts(), tid))
                return bool(nxt)

        return await asyncio.to_thread(_run)

    async def record_active_chat(self, chat_id: str, title: str) -> None:
        def _run() -> None:
            with self._tx() as conn:
                conn.execute(
                    "INSERT INTO active_chats (chat_id, chat_title, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(chat_id) DO UPDATE SET chat_title = excluded.chat_title, updated_at = excluded.updated_at",
                    (str(chat_id), str(title)[:64], self._ts()),
                )
        await asyncio.to_thread(_run)

    async def get_all_active_chats(self) -> list[str]:
        def _run() -> list[str]:
            with self._lock:
                rows = self._require_conn().execute("SELECT chat_id FROM active_chats").fetchall()
                return [str(r[0]) for r in rows]
        return await asyncio.to_thread(_run)

    async def get_opt_in_user_ids(self, exclude_id: str | None = None, limit: int = 500) -> list[int]:
        def _run() -> list[int]:
            with self._lock:
                rows = self._require_conn().execute(
                    "SELECT telegram_id FROM users WHERE notify_opt_in = 1 AND telegram_id != ? ORDER BY updated_at DESC LIMIT ?",
                    (exclude_id or ANON_GROUP_ID, limit),
                ).fetchall()
                out = []
                for r in rows:
                    try:
                        out.append(int(r[0]))
                    except ValueError:
                        continue
                return out

        return await asyncio.to_thread(_run)

    def _sync_rank_snapshot(self, tid: str) -> dict[str, Any]:
        today, this_week = get_today_ist(), get_week_key_ist()
        with self._tx() as conn:
            row = self._hydrate_rollover(conn, tid, today, this_week)
            if row is None:
                raise ValueError("User not found")
            d = self._attach_relations(conn, row)
            d["total_users"] = int(conn.execute("SELECT COUNT(*) FROM users WHERE telegram_id != ?", (ANON_GROUP_ID,)).fetchone()[0])
            d["global_pos"] = 1 + int(conn.execute("SELECT COUNT(*) FROM users WHERE balance > ? AND telegram_id != ?", (d["balance"], ANON_GROUP_ID)).fetchone()[0])
            d["today_msgs"] = int(d["daily_msgs"])
            d["weekly_msgs_cur"] = int(d["weekly_msgs"])
            d["today_rank"] = (
                1 + int(conn.execute("SELECT COUNT(*) FROM users WHERE daily_date = ? AND daily_msgs > ? AND telegram_id != ?", (today, d["daily_msgs"], ANON_GROUP_ID)).fetchone()[0])
                if d["daily_msgs"] > 0 else None
            )
            d["weekly_rank"] = (
                1 + int(conn.execute("SELECT COUNT(*) FROM users WHERE weekly_key = ? AND weekly_msgs > ? AND telegram_id != ?", (this_week, d["weekly_msgs"], ANON_GROUP_ID)).fetchone()[0])
                if d["weekly_msgs"] > 0 else None
            )
            return d

    async def get_rank_snapshot(self, tid: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync_rank_snapshot, str(tid))

    # --- 4-Page Leaderboard (Rich, Guilds, Level, Top 3 By Title) ---

    def _sync_leaderboard(self, page: int, caller_id: str | None) -> dict[str, Any]:
        with self._lock:
            conn = self._require_conn()
            vault = int(conn.execute("SELECT int_value FROM global_state WHERE key = 'vault'").fetchone()[0])
            total_users = int(conn.execute("SELECT COUNT(*) FROM users WHERE telegram_id != ?", (ANON_GROUP_ID,)).fetchone()[0])
            if page == 1:
                rows = [dict(r) for r in conn.execute("SELECT telegram_id, name, username, balance FROM users WHERE telegram_id != ? ORDER BY balance DESC LIMIT 10", (ANON_GROUP_ID,)).fetchall()]
                caller = conn.execute("SELECT balance FROM users WHERE telegram_id = ?", (caller_id,)).fetchone() if caller_id else None
                my_pos = (1 + int(conn.execute("SELECT COUNT(*) FROM users WHERE balance > ? AND telegram_id != ?", (caller[0], ANON_GROUP_ID)).fetchone()[0])) if caller else None
                return {"rows": rows, "total_users": total_users, "my_pos": my_pos, "my_val": int(caller[0]) if caller else 0, "vault": vault}
            if page == 2:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT g.id, g.name, g.emoji, g.guild_title_id,
                               COUNT(gm.telegram_id) AS member_count,
                               COALESCE(SUM(u.balance), 0) AS combined_balance
                        FROM guilds g
                        LEFT JOIN guild_members gm ON gm.guild_id = g.id
                        LEFT JOIN users u ON u.telegram_id = gm.telegram_id
                        GROUP BY g.id
                        ORDER BY combined_balance DESC
                        LIMIT 10
                        """
                    ).fetchall()
                ]
                total_g = int(conn.execute("SELECT COUNT(*) FROM guilds").fetchone()[0])
                my_g = conn.execute("SELECT guild_id FROM guild_members WHERE telegram_id = ?", (caller_id,)).fetchone() if caller_id else None
                my_pos, my_val = None, 0
                if my_g:
                    all_g = conn.execute(
                        "SELECT g.id, COALESCE(SUM(u.balance), 0) AS cb FROM guilds g "
                        "LEFT JOIN guild_members gm ON gm.guild_id = g.id "
                        "LEFT JOIN users u ON u.telegram_id = gm.telegram_id "
                        "GROUP BY g.id ORDER BY cb DESC"
                    ).fetchall()
                    for idx, gr in enumerate(all_g):
                        if gr[0] == my_g[0]:
                            my_pos, my_val = idx + 1, int(gr[1])
                            break
                return {"rows": rows, "total_guilds": total_g, "my_pos": my_pos, "my_val": my_val, "vault": vault}
            if page == 3:
                rows = [dict(r) for r in conn.execute("SELECT telegram_id, name, username, xp FROM users WHERE telegram_id != ? ORDER BY xp DESC LIMIT 10", (ANON_GROUP_ID,)).fetchall()]
                caller = conn.execute("SELECT xp FROM users WHERE telegram_id = ?", (caller_id,)).fetchone() if caller_id else None
                my_pos = (1 + int(conn.execute("SELECT COUNT(*) FROM users WHERE xp > ? AND telegram_id != ?", (caller[0], ANON_GROUP_ID)).fetchone()[0])) if caller else None
                return {"rows": rows, "total_users": total_users, "my_pos": my_pos, "my_val": int(caller[0]) if caller else 0, "vault": vault}

            if page == 4:
                # Page 4: Top 3 players for each of the 3 main titles
                sections: list[dict[str, Any]] = []
                for tid_code in FEATURED_TITLE_IDS:
                    t_meta = find_store_item("titles", tid_code) or {"id": tid_code, "name": tid_code, "emoji": "♛"}
                    top_holders = [
                        dict(r)
                        for r in conn.execute(
                            """
                            SELECT u.telegram_id, u.name, u.username, u.balance
                            FROM users u
                            WHERE u.telegram_id != ?
                              AND (u.equipped_title = ? OR EXISTS (
                                  SELECT 1 FROM user_titles ut WHERE ut.telegram_id = u.telegram_id AND ut.title_id = ?
                              ))
                            ORDER BY u.balance DESC
                            LIMIT 3
                            """,
                            (ANON_GROUP_ID, tid_code, tid_code),
                        ).fetchall()
                    ]
                    sections.append({"title": t_meta, "holders": top_holders})
                return {"sections": sections, "total_users": total_users, "vault": vault}

            # Page 5: Boss Raid Damage Rankings
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT telegram_id, name, username, faction, boss_damage_total FROM users "
                    "WHERE telegram_id != ? AND boss_damage_total > 0 "
                    "ORDER BY boss_damage_total DESC LIMIT 10",
                    (ANON_GROUP_ID,),
                ).fetchall()
            ]
            caller = conn.execute("SELECT boss_damage_total FROM users WHERE telegram_id = ?", (caller_id,)).fetchone() if caller_id else None
            my_dmg = int(caller[0]) if caller else 0
            my_pos = (
                1 + int(conn.execute("SELECT COUNT(*) FROM users WHERE boss_damage_total > ? AND telegram_id != ?", (my_dmg, ANON_GROUP_ID)).fetchone()[0])
                if my_dmg > 0 else None
            )
            boss = conn.execute("SELECT * FROM boss_raids WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
            return {"rows": rows, "total_users": total_users, "my_pos": my_pos, "my_val": my_dmg, "boss": dict(boss) if boss else None, "vault": vault}

    async def get_leaderboard(self, page: int, caller_id: str | None) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync_leaderboard, page, caller_id)

    # --- Daily Check-in & Streak Bonus ---

    def _sync_claim_checkin(self, tid: str) -> tuple[bool, dict[str, Any], int, int]:
        today, yesterday = get_today_ist(), get_yesterday_ist()
        with self._tx() as conn:
            row = self._hydrate_rollover(conn, tid, today, get_week_key_ist())
            if row is None:
                raise ValueError("User not found")
            if row["daily_checked_in"]:
                return False, self._attach_relations(conn, row), 0, 0
            streak = (int(row["checkin_streak"]) + 1) if row["last_checkin_date"] == yesterday else 1
            streak_bonus = min(CONFIG["CHECKIN_STREAK_CAP"], max(0, (streak - 1) * CONFIG["CHECKIN_STREAK_STEP"]))
            total_reward = CONFIG["CHECKIN_REWARD"] + streak_bonus
            conn.execute(
                """
                UPDATE users SET daily_checked_in = 1, checkin_streak = ?, last_checkin_date = ?,
                       balance = balance + ?, xp = xp + ?, updated_at = ?
                WHERE telegram_id = ?
                """,
                (streak, today, total_reward, CONFIG["XP"]["CHECKIN"], self._ts(), tid),
            )
            self._log_txn(conn, "checkin", tid, total_reward, note=f"Day {streak} streak (+${fmt(streak_bonus)})")
            updated = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            return True, self._attach_relations(conn, updated), total_reward, streak_bonus

    async def claim_checkin(self, tg_user: TgUser) -> tuple[bool, dict[str, Any], int, int]:
        await self.get_user(tg_user)
        return await asyncio.to_thread(self._sync_claim_checkin, str(tg_user.id))

    # --- Games: Dice, Jackpot, Quiz, Mines (/bid) ---

    async def try_start_dice(self, tid: str, amount: int) -> tuple[str, dict[str, Any]]:
        def _run() -> tuple[str, dict[str, Any]]:
            with self._tx() as conn:
                row = self._hydrate_rollover(conn, tid, get_today_ist(), get_week_key_ist())
                if row["daily_dice_used"] >= CONFIG["DICE_DAILY_LIMIT"]:
                    return "limit", dict(row)
                if row["balance"] < amount:
                    return "balance", dict(row)
                conn.execute("UPDATE users SET balance = balance - ?, daily_dice_used = daily_dice_used + 1, updated_at = ? WHERE telegram_id = ?", (amount, self._ts(), tid))
                return "ok", dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

        return await asyncio.to_thread(_run)

    async def settle_dice(self, tid: str, bet: int, rolled: int) -> dict[str, Any]:
        payout = bet * rolled
        profit = payout - bet
        xp_gain = CONFIG["XP"]["GAME_WIN"] if rolled > 1 else CONFIG["XP"]["GAME_PLAY"]

        def _run() -> dict[str, Any]:
            with self._tx() as conn:
                conn.execute(
                    "UPDATE users SET balance = balance + ?, wins = wins + ?, losses = losses + ?, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                    (payout, 1 if rolled > 1 else 0, 0 if rolled > 1 else 1, xp_gain, self._ts(), tid),
                )
                if profit > 0:
                    self._log_txn(conn, "dice", tid, profit, note=f"Dice {rolled}x win")
                return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

        return await asyncio.to_thread(_run)

    async def refund_dice(self, tid: str, amount: int) -> None:
        def _run() -> None:
            with self._tx() as conn:
                conn.execute("UPDATE users SET balance = balance + ?, daily_dice_used = MAX(0, daily_dice_used - 1) WHERE telegram_id = ?", (amount, tid))

        await asyncio.to_thread(_run)

    async def try_start_jackpot(self, tid: str) -> tuple[bool, dict[str, Any]]:
        def _run() -> tuple[bool, dict[str, Any]]:
            with self._tx() as conn:
                row = self._hydrate_rollover(conn, tid, get_today_ist(), get_week_key_ist())
                if row["daily_jackpot_used"] >= CONFIG["JACKPOT_DAILY_LIMIT"]:
                    return False, dict(row)
                conn.execute("UPDATE users SET daily_jackpot_used = daily_jackpot_used + 1, updated_at = ? WHERE telegram_id = ?", (self._ts(), tid))
                return True, dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

        return await asyncio.to_thread(_run)

    async def settle_jackpot(self, tid: str, reward: int, match_label: str) -> dict[str, Any]:
        xp_gain = CONFIG["XP"]["GAME_WIN"] if reward > 0 else CONFIG["XP"]["GAME_PLAY"]

        def _run() -> dict[str, Any]:
            with self._tx() as conn:
                conn.execute(
                    "UPDATE users SET balance = balance + ?, wins = wins + ?, losses = losses + ?, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                    (reward, 1 if reward > 0 else 0, 1 if reward == 0 else 0, xp_gain, self._ts(), tid),
                )
                if reward > 0:
                    self._log_txn(conn, "jackpot", tid, reward, note=match_label)
                return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

        return await asyncio.to_thread(_run)

    async def refund_jackpot(self, tid: str) -> None:
        def _run() -> None:
            with self._tx() as conn:
                conn.execute("UPDATE users SET daily_jackpot_used = MAX(0, daily_jackpot_used - 1) WHERE telegram_id = ?", (tid,))

        await asyncio.to_thread(_run)

    async def try_start_quiz(self, tid: str, amount: int) -> tuple[str, dict[str, Any]]:
        def _run() -> tuple[str, dict[str, Any]]:
            with self._tx() as conn:
                row = self._hydrate_rollover(conn, tid, get_today_ist(), get_week_key_ist())
                if row["daily_quiz_used"] >= CONFIG["QUIZ_DAILY_LIMIT"]:
                    return "limit", dict(row)
                if row["balance"] < amount:
                    return "balance", dict(row)
                conn.execute("UPDATE users SET balance = balance - ?, daily_quiz_used = daily_quiz_used + 1, updated_at = ? WHERE telegram_id = ?", (amount, self._ts(), tid))
                return "ok", dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

        return await asyncio.to_thread(_run)

    async def settle_quiz(self, tid: str, bet: int, payout: int, is_right: bool, mode: str) -> dict[str, Any]:
        xp_gain = CONFIG["XP"]["GAME_WIN"] if is_right else CONFIG["XP"]["GAME_PLAY"]

        def _run() -> dict[str, Any]:
            with self._tx() as conn:
                if is_right:
                    conn.execute("UPDATE users SET balance = balance + ?, wins = wins + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?", (payout, xp_gain, self._ts(), tid))
                    self._log_txn(conn, "quiz", tid, payout - bet, note=f"Won {mode} quiz")
                else:
                    conn.execute("UPDATE users SET losses = losses + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?", (xp_gain, self._ts(), tid))
                    self._add_vault(conn, bet)
                    self._log_txn(conn, "quiz", tid, -bet, note=f"Lost {mode} quiz")
                return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

        return await asyncio.to_thread(_run)

    async def refund_quiz(self, tid: str, amount: int) -> None:
        def _run() -> None:
            with self._tx() as conn:
                conn.execute("UPDATE users SET balance = balance + ?, daily_quiz_used = MAX(0, daily_quiz_used - 1) WHERE telegram_id = ?", (amount, tid))

        await asyncio.to_thread(_run)

    async def try_start_bid(self, tid: str, amount: int) -> tuple[bool, dict[str, Any]]:
        def _run() -> tuple[bool, dict[str, Any]]:
            with self._tx() as conn:
                row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                if row["balance"] < amount:
                    return False, dict(row)
                conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (amount, self._ts(), tid))
                return True, dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

        return await asyncio.to_thread(_run)

    async def settle_bid(self, tid: str, bet: int, payout: int, won: bool, mult: float, mode: str) -> dict[str, Any]:
        xp_gain = CONFIG["XP"]["GAME_WIN"] if won else CONFIG["XP"]["GAME_PLAY"]

        def _run() -> dict[str, Any]:
            with self._tx() as conn:
                if won:
                    conn.execute(
                        "UPDATE users SET balance = balance + ?, wins = wins + 1, bid_wins = bid_wins + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                        (payout, xp_gain, self._ts(), tid),
                    )
                    self._log_txn(conn, "bid", tid, payout - bet, note=f"Mines {mode} cashout {mult:.1f}x")
                else:
                    conn.execute(
                        "UPDATE users SET losses = losses + 1, bid_losses = bid_losses + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                        (xp_gain, self._ts(), tid),
                    )
                    self._add_vault(conn, bet)
                    self._log_txn(conn, "bid", tid, -bet, note=f"Mines {mode} bomb hit")
                return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

        return await asyncio.to_thread(_run)

    async def refund_bid(self, tid: str, amount: int) -> None:
        def _run() -> None:
            with self._tx() as conn:
                conn.execute("UPDATE users SET balance = balance + ? WHERE telegram_id = ?", (amount, tid))

        await asyncio.to_thread(_run)

    # --- Attack (PvP) & Transfers ---

    async def apply_attack_reject_penalty(self, defender_id: str) -> tuple[int, int]:
        def _run() -> tuple[int, int]:
            with self._tx() as conn:
                row = conn.execute("SELECT balance FROM users WHERE telegram_id = ?", (defender_id,)).fetchone()
                if not row:
                    return 0, 0
                penalty = int(max(0, row[0]) * CONFIG["ATTACK_REJECT_PENALTY"])
                if penalty > 0:
                    conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (penalty, self._ts(), defender_id))
                    self._add_vault(conn, penalty)
                    self._log_txn(conn, "attack", defender_id, -penalty, note="Attack declined penalty (5% to vault)")
                return penalty, int(conn.execute("SELECT balance FROM users WHERE telegram_id = ?", (defender_id,)).fetchone()[0])

        return await asyncio.to_thread(_run)

    async def lock_attack_duel(self, p1_id: str, p2_id: str, min_bal: int) -> tuple[str, dict[str, Any]]:
        def _run() -> tuple[str, dict[str, Any]]:
            today, wk = get_today_ist(), get_week_key_ist()
            with self._tx() as conn:
                p1 = self._hydrate_rollover(conn, p1_id, today, wk)
                p2 = self._hydrate_rollover(conn, p2_id, today, wk)
                if not p1 or not p2:
                    return "missing", {}
                if p1["balance"] < min_bal or p2["balance"] < min_bal:
                    return "balance", {}
                if p1["daily_attack_used"] >= CONFIG["ATTACK_DAILY_LIMIT"]:
                    return "limit", {}
                p1_s = int(p1["balance"] * CONFIG["ATTACK_STEAL_PERCENT"])
                p2_s = int(p2["balance"] * CONFIG["ATTACK_STEAL_PERCENT"])
                ts = self._ts()
                conn.execute("UPDATE users SET balance = balance - ?, daily_attack_used = daily_attack_used + 1, updated_at = ? WHERE telegram_id = ?", (p1_s, ts, p1_id))
                conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (p2_s, ts, p2_id))
                return "ok", {"p1_stake": p1_s, "p2_stake": p2_s}

        return await asyncio.to_thread(_run)

    async def settle_attack_duel(self, w_id: str, l_id: str, refund: int, stolen: int) -> tuple[dict[str, Any], dict[str, Any]]:
        def _run() -> tuple[dict[str, Any], dict[str, Any]]:
            with self._tx() as conn:
                ts = self._ts()
                conn.execute(
                    "UPDATE users SET balance = balance + ?, wins = wins + 1, attack_wins = attack_wins + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                    (refund + stolen, CONFIG["XP"]["GAME_WIN"], ts, w_id),
                )
                conn.execute(
                    "UPDATE users SET losses = losses + 1, attack_losses = attack_losses + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                    (CONFIG["XP"]["GAME_PLAY"], ts, l_id),
                )
                self._log_txn(conn, "attack", w_id, stolen, target_id=l_id, note="Attack win (25% spoils)")
                self._log_txn(conn, "attack", l_id, -stolen, target_id=w_id, note="Attack defeat (-25%)")
                return (
                    dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (w_id,)).fetchone()),
                    dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (l_id,)).fetchone()),
                )

        return await asyncio.to_thread(_run)

    async def refund_attack_duel(self, p1_id: str, p1_stake: int, p2_id: str, p2_stake: int) -> None:
        def _run() -> None:
            with self._tx() as conn:
                if p1_stake > 0:
                    conn.execute("UPDATE users SET balance = balance + ? WHERE telegram_id = ?", (p1_stake, p1_id))
                if p2_stake > 0:
                    conn.execute("UPDATE users SET balance = balance + ? WHERE telegram_id = ?", (p2_stake, p2_id))

        await asyncio.to_thread(_run)

    async def execute_transfer(self, sender_id: str, receiver_id: str, amount: int, tax: int, txn_ref: str) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
        def _run() -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
            received = amount - tax
            with self._tx() as conn:
                s = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (sender_id,)).fetchone()
                r = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (receiver_id,)).fetchone()
                if not s or not r:
                    return "missing", None, None
                if s["balance"] < amount:
                    return "low_balance", dict(s), None
                ts = self._ts()
                conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (amount, ts, sender_id))
                conn.execute("UPDATE users SET balance = balance + ?, updated_at = ? WHERE telegram_id = ?", (received, ts, receiver_id))
                self._add_vault(conn, tax)
                self._log_txn(conn, "transfer_out", sender_id, -amount, target_id=receiver_id, tax=tax, note=f"Sent to {trim_name(r['name'], 12)}", txn_ref=txn_ref)
                self._log_txn(conn, "transfer_in", receiver_id, received, target_id=sender_id, tax=tax, note=f"From {trim_name(s['name'], 12)}", txn_ref=txn_ref)
                return (
                    "ok",
                    dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (sender_id,)).fetchone()),
                    dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (receiver_id,)).fetchone()),
                )

        return await asyncio.to_thread(_run)

    # --- Store (6 Sections: Titles, Frames, Auras, Artifacts, Passes, Crates) ---

    def _sync_buy_store_item(self, tid: str, cat_key: str, item: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        is_title = cat_key == "titles"
        is_frame = cat_key == "frames"
        is_aura = cat_key == "auras"
        is_crate = cat_key == "crates"
        with self._tx() as conn:
            u = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            if not u:
                return "missing", None
            if not is_crate:
                if is_title:
                    if conn.execute("SELECT 1 FROM user_titles WHERE telegram_id = ? AND title_id = ?", (tid, item["id"])).fetchone():
                        return "owned", self._attach_relations(conn, u)
                elif conn.execute("SELECT 1 FROM user_inventory WHERE telegram_id = ? AND item_id = ? AND quantity > 0", (tid, item["id"])).fetchone():
                    return "owned", self._attach_relations(conn, u)
            if u["balance"] < item["price"]:
                return "balance", self._attach_relations(conn, u)

            ts = self._ts()
            conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (item["price"], ts, tid))
            if is_title:
                conn.execute("INSERT INTO user_titles (telegram_id, title_id, unlocked_at) VALUES (?, ?, ?)", (tid, item["id"], ts))
                conn.execute("UPDATE users SET equipped_title = ? WHERE telegram_id = ?", (item["id"], tid))
            else:
                conn.execute(
                    """
                    INSERT INTO user_inventory (telegram_id, item_id, quantity, unlocked_at)
                    VALUES (?, ?, 1, ?)
                    ON CONFLICT(telegram_id, item_id) DO UPDATE SET quantity = quantity + 1
                    """,
                    (tid, item["id"], ts),
                )
                if is_frame:
                    conn.execute("UPDATE users SET equipped_frame = ? WHERE telegram_id = ?", (item["id"], tid))
                elif is_aura:
                    conn.execute("UPDATE users SET equipped_aura = ? WHERE telegram_id = ?", (item["id"], tid))

            self._add_vault(conn, item["price"])
            self._log_txn(conn, "store", tid, -item["price"], note=f"Purchased {item['name']}")
            updated = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            return "ok", self._attach_relations(conn, updated)

    async def buy_store_item(self, tid: str, cat_key: str, item: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        return await asyncio.to_thread(self._sync_buy_store_item, tid, cat_key, item)

    async def equip_cosmetic(self, tid: str, cat_key: str, item_id: str) -> dict[str, Any] | None:
        col_map = {"titles": "equipped_title", "frames": "equipped_frame", "auras": "equipped_aura"}
        col = col_map.get(cat_key)
        if not col:
            return None

        def _run() -> dict[str, Any] | None:
            with self._tx() as conn:
                if cat_key == "titles":
                    owned = conn.execute("SELECT 1 FROM user_titles WHERE telegram_id = ? AND title_id = ?", (tid, item_id)).fetchone()
                else:
                    owned = conn.execute("SELECT 1 FROM user_inventory WHERE telegram_id = ? AND item_id = ? AND quantity > 0", (tid, item_id)).fetchone()
                if not owned:
                    return None
                conn.execute(f"UPDATE users SET {col} = ?, updated_at = ? WHERE telegram_id = ?", (item_id, self._ts(), tid))
                return self._attach_relations(conn, conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

        return await asyncio.to_thread(_run)

    def _sync_open_crate(self, tid: str, crate_id: str) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
        with self._tx() as conn:
            inv = conn.execute("SELECT quantity FROM user_inventory WHERE telegram_id = ? AND item_id = ?", (tid, crate_id)).fetchone()
            if not inv or int(inv[0]) <= 0:
                u = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                return "empty", {}, self._attach_relations(conn, u) if u else None
            conn.execute("UPDATE user_inventory SET quantity = quantity - 1 WHERE telegram_id = ? AND item_id = ?", (tid, crate_id))

            roll = random.random()
            if crate_id == "K01":
                if roll < 0.55:
                    coins = random.randint(1_000, 8_000)
                    conn.execute("UPDATE users SET balance = balance + ? WHERE telegram_id = ?", (coins, tid))
                    self._log_txn(conn, "crate", tid, coins, note="Bronze Crate coins")
                    result: dict[str, Any] = {"kind": "coins", "amount": coins, "label": f"${fmt(coins)} coins"}
                else:
                    rarity = "Rare" if roll > 0.85 else "Common"
                    cards = conn.execute("SELECT * FROM card_catalog WHERE rarity = ?", (rarity,)).fetchall() or conn.execute("SELECT * FROM card_catalog").fetchall()
                    pick = dict(random.choice(cards))
                    self._award_card_tx(conn, tid, pick["card_id"], 1)
                    self._log_txn(conn, "crate", tid, 0, note=f"Bronze Crate card [{pick['card_id']}]")
                    result = {"kind": "card", "card": pick, "label": f"[{pick['card_id']}] {pick['name']} ({pick['rarity']})"}
            elif crate_id == "K02":
                if roll < 0.50:
                    coins = random.randint(8_000, 45_000)
                    conn.execute("UPDATE users SET balance = balance + ? WHERE telegram_id = ?", (coins, tid))
                    self._log_txn(conn, "crate", tid, coins, note="Prism Crate coins")
                    result = {"kind": "coins", "amount": coins, "label": f"${fmt(coins)} coins"}
                else:
                    rarity = "Epic" if roll > 0.80 else "Rare"
                    cards = conn.execute("SELECT * FROM card_catalog WHERE rarity = ?", (rarity,)).fetchall() or conn.execute("SELECT * FROM card_catalog").fetchall()
                    pick = dict(random.choice(cards))
                    self._award_card_tx(conn, tid, pick["card_id"], 1)
                    self._log_txn(conn, "crate", tid, 0, note=f"Prism Crate card [{pick['card_id']}]")
                    result = {"kind": "card", "card": pick, "label": f"[{pick['card_id']}] {pick['name']} ({pick['rarity']})"}
            else:
                if roll < 0.40:
                    coins = random.randint(35_000, 180_000)
                    conn.execute("UPDATE users SET balance = balance + ? WHERE telegram_id = ?", (coins, tid))
                    self._log_txn(conn, "crate", tid, coins, note="Mythic Crate jackpot")
                    result = {"kind": "coins", "amount": coins, "label": f"${fmt(coins)} coins"}
                else:
                    rarity = "Mythic" if roll > 0.90 else ("Legendary" if roll > 0.68 else "Epic")
                    cards = conn.execute("SELECT * FROM card_catalog WHERE rarity = ?", (rarity,)).fetchall() or conn.execute("SELECT * FROM card_catalog").fetchall()
                    pick = dict(random.choice(cards))
                    self._award_card_tx(conn, tid, pick["card_id"], 1)
                    self._log_txn(conn, "crate", tid, 0, note=f"Mythic Crate card [{pick['card_id']}]")
                    result = {"kind": "card", "card": pick, "label": f"[{pick['card_id']}] {pick['name']} ({pick['rarity']})"}

            updated = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            return "ok", result, self._attach_relations(conn, updated)

    async def open_crate(self, tid: str, crate_id: str) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
        return await asyncio.to_thread(self._sync_open_crate, tid, crate_id)

    # --- Cards Collection & Catalog ---

    async def get_user_cards(self, tid: str, rarity: str = "ALL", page: int = 0, per_page: int = 6) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            with self._lock:
                conn = self._require_conn()
                where = "uc.telegram_id = ?"
                params: list[Any] = [tid]
                if rarity != "ALL":
                    where += " AND LOWER(cc.rarity) = LOWER(?)"
                    params.append(rarity)
                total_unique = int(conn.execute(f"SELECT COUNT(*) FROM user_cards uc JOIN card_catalog cc ON cc.card_id = uc.card_id WHERE {where}", params).fetchone()[0])
                total_qty = int(conn.execute(f"SELECT COALESCE(SUM(uc.quantity), 0) FROM user_cards uc JOIN card_catalog cc ON cc.card_id = uc.card_id WHERE {where}", params).fetchone()[0])
                total_pages = max(1, (total_unique + per_page - 1) // per_page)
                p = max(0, min(page, total_pages - 1))
                rows = [
                    dict(r)
                    for r in conn.execute(
                        f"""
                        SELECT cc.card_id, cc.name, cc.anime, cc.rarity, cc.photo_file_id, cc.description, uc.quantity
                        FROM user_cards uc
                        JOIN card_catalog cc ON cc.card_id = uc.card_id
                        WHERE {where}
                        ORDER BY CASE cc.rarity
                            WHEN 'Mythic' THEN 0 WHEN 'Legendary' THEN 1
                            WHEN 'Epic' THEN 2 WHEN 'Rare' THEN 3 ELSE 4 END,
                            cc.card_id ASC
                        LIMIT ? OFFSET ?
                        """,
                        (*params, per_page, p * per_page),
                    ).fetchall()
                ]
                return {"rows": rows, "page": p, "total_pages": total_pages, "total_unique": total_unique, "total_qty": total_qty}

        return await asyncio.to_thread(_run)

    async def get_card_info(self, raw_card_id: str) -> dict[str, Any] | None:
        cid = normalize_card_id(raw_card_id)
        if not cid:
            return None

        def _run() -> dict[str, Any] | None:
            with self._lock:
                conn = self._require_conn()
                card = conn.execute("SELECT * FROM card_catalog WHERE UPPER(card_id) = ?", (cid,)).fetchone()
                if not card:
                    return None
                d = dict(card)
                stats = conn.execute("SELECT COUNT(*), COALESCE(SUM(quantity), 0) FROM user_cards WHERE card_id = ?", (d["card_id"],)).fetchone()
                d["owner_count"], d["total_supply"] = int(stats[0]), int(stats[1])
                auc = conn.execute("SELECT * FROM auctions WHERE card_id = ? AND status = 'open' ORDER BY id DESC LIMIT 1", (d["card_id"],)).fetchone()
                d["active_auction"] = dict(auc) if auc else None
                return d

        return await asyncio.to_thread(_run)

    # --- Auctions (Wizard Publish, Live Escrow Bidding, Close & Award) ---

    def _load_auction_joined(self, conn: sqlite3.Connection, auction_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT a.*, cc.name AS card_name, cc.anime AS card_anime, cc.rarity AS card_rarity,
                   cc.photo_file_id AS card_photo, u.name AS bidder_name, u.username AS bidder_username
            FROM auctions a
            JOIN card_catalog cc ON cc.card_id = a.card_id
            LEFT JOIN users u ON u.telegram_id = a.highest_bidder_id
            WHERE a.id = ?
            """,
            (int(auction_id),),
        ).fetchone()
        return dict(row) if row else None

    async def create_auction(
        self,
        *,
        card_id: str,
        name: str,
        anime: str,
        rarity: str,
        photo_file_id: str,
        starting_bid: int,
        ends_at_ts: float,
        created_by: str,
    ) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            cid = normalize_card_id(card_id) or card_id.upper()
            ts = self._ts()
            with self._tx() as conn:
                conn.execute(
                    """
                    INSERT INTO card_catalog (card_id, name, anime, rarity, photo_file_id, description, created_by, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(card_id) DO UPDATE SET
                        name = excluded.name, anime = excluded.anime,
                        rarity = excluded.rarity, photo_file_id = excluded.photo_file_id
                    """,
                    (cid, name.strip()[:48], anime.strip()[:36] or "Exclusive Drop", rarity, photo_file_id, f"Auction Edition #{cid}", created_by, ts),
                )
                cur = conn.execute(
                    """
                    INSERT INTO auctions (card_id, status, starting_bid, current_bid, highest_bidder_id, bid_count, ends_at_ts, created_by, created_at)
                    VALUES (?, 'open', ?, 0, NULL, 0, ?, ?, ?)
                    """,
                    (cid, starting_bid, ends_at_ts, created_by, ts),
                )
                return self._load_auction_joined(conn, int(cur.lastrowid))

        return await asyncio.to_thread(_run)

    async def get_auction(self, auction_id: int) -> dict[str, Any] | None:
        def _run() -> dict[str, Any] | None:
            with self._lock:
                return self._load_auction_joined(self._require_conn(), auction_id)

        return await asyncio.to_thread(_run)

    async def get_open_auctions(self, limit: int = 10) -> list[dict[str, Any]]:
        def _run() -> list[dict[str, Any]]:
            with self._lock:
                rows = self._require_conn().execute(
                    """
                    SELECT a.*, cc.name AS card_name, cc.anime AS card_anime, cc.rarity AS card_rarity,
                           cc.photo_file_id AS card_photo, u.name AS bidder_name, u.username AS bidder_username
                    FROM auctions a
                    JOIN card_catalog cc ON cc.card_id = a.card_id
                    LEFT JOIN users u ON u.telegram_id = a.highest_bidder_id
                    WHERE a.status = 'open'
                    ORDER BY a.id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                return [dict(r) for r in rows]

        return await asyncio.to_thread(_run)

    async def get_expired_open_auction_ids(self) -> list[int]:
        def _run() -> list[int]:
            with self._lock:
                rows = self._require_conn().execute(
                    "SELECT id FROM auctions WHERE status = 'open' AND ends_at_ts > 0 AND ends_at_ts <= ?",
                    (time.time(),),
                ).fetchall()
                return [int(r[0]) for r in rows]

        return await asyncio.to_thread(_run)

    async def set_auction_channel_post(self, auction_id: int, chat_id: str, msg_id: int) -> None:
        def _run() -> None:
            with self._tx() as conn:
                conn.execute(
                    "UPDATE auctions SET channel_chat_id = ?, channel_msg_id = ? WHERE id = ?",
                    (str(chat_id), int(msg_id), int(auction_id)),
                )

        await asyncio.to_thread(_run)

    async def place_bid(self, auction_id: int, bidder_id: str, amount: int) -> tuple[str, dict[str, Any] | None, dict[str, Any]]:
        def _run() -> tuple[str, dict[str, Any] | None, dict[str, Any]]:
            with self._tx() as conn:
                auc = conn.execute("SELECT * FROM auctions WHERE id = ?", (int(auction_id),)).fetchone()
                if not auc or auc["status"] != "open":
                    return "closed", None, {}
                if auc["ends_at_ts"] > 0 and time.time() >= float(auc["ends_at_ts"]):
                    return "expired", None, {}
                min_bid = calc_next_min_bid(int(auc["current_bid"]), int(auc["starting_bid"]), int(auc["bid_count"]))
                if amount < min_bid:
                    return "too_low", self._load_auction_joined(conn, auction_id), {"min_bid": min_bid}
                if auc["highest_bidder_id"] == bidder_id:
                    return "already_top", self._load_auction_joined(conn, auction_id), {}
                bidder = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (bidder_id,)).fetchone()
                if not bidder or bidder["balance"] < amount:
                    return "low_balance", self._load_auction_joined(conn, auction_id), {"balance": int(bidder["balance"]) if bidder else 0}

                prev_bidder_id, prev_bid = auc["highest_bidder_id"], int(auc["current_bid"])
                ts = self._ts()
                if prev_bidder_id and prev_bid > 0:
                    conn.execute("UPDATE users SET balance = balance + ?, updated_at = ? WHERE telegram_id = ?", (prev_bid, ts, prev_bidder_id))
                    self._log_txn(conn, "auction", prev_bidder_id, prev_bid, note=f"Outbid refund (Lot #{auction_id})")
                conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (amount, ts, bidder_id))
                self._log_txn(conn, "auction", bidder_id, -amount, note=f"Bid escrow Lot #{auction_id} [{auc['card_id']}]")
                conn.execute("UPDATE auctions SET current_bid = ?, highest_bidder_id = ?, bid_count = bid_count + 1 WHERE id = ?", (amount, bidder_id, int(auction_id)))
                conn.execute("INSERT INTO auction_bids (auction_id, bidder_id, amount, created_at) VALUES (?, ?, ?, ?)", (int(auction_id), bidder_id, amount, ts))
                return "ok", self._load_auction_joined(conn, auction_id), {"prev_bidder_id": prev_bidder_id, "prev_bid": prev_bid}

        return await asyncio.to_thread(_run)

    async def close_auction(self, auction_id: int, cancel: bool = False) -> tuple[str, dict[str, Any] | None]:
        def _run() -> tuple[str, dict[str, Any] | None]:
            with self._tx() as conn:
                auc = conn.execute("SELECT * FROM auctions WHERE id = ?", (int(auction_id),)).fetchone()
                if not auc or auc["status"] != "open":
                    return "not_open", self._load_auction_joined(conn, auction_id)
                ts, winner_id, top_bid = self._ts(), auc["highest_bidder_id"], int(auc["current_bid"])
                if cancel:
                    if winner_id and top_bid > 0:
                        conn.execute("UPDATE users SET balance = balance + ?, updated_at = ? WHERE telegram_id = ?", (top_bid, ts, winner_id))
                        self._log_txn(conn, "auction", winner_id, top_bid, note=f"Cancelled Lot #{auction_id} refund")
                    conn.execute("UPDATE auctions SET status = 'cancelled', closed_at = ? WHERE id = ?", (ts, int(auction_id)))
                    return "cancelled", self._load_auction_joined(conn, auction_id)
                conn.execute("UPDATE auctions SET status = 'closed', closed_at = ? WHERE id = ?", (ts, int(auction_id)))
                if winner_id and top_bid > 0:
                    self._award_card_tx(conn, winner_id, auc["card_id"], 1)
                    self._add_vault(conn, top_bid)
                    self._log_txn(conn, "auction", winner_id, 0, note=f"Won Lot #{auction_id} [{auc['card_id']}]")
                    return "sold", self._load_auction_joined(conn, auction_id)
                return "unsold", self._load_auction_joined(conn, auction_id)

        return await asyncio.to_thread(_run)

    def _sync_get_custom_store_items(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._require_conn().execute("SELECT * FROM custom_store_items ORDER BY price ASC").fetchall()
            return [dict(r) for r in rows]

    async def get_custom_store_items(self) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._sync_get_custom_store_items)

    async def add_custom_store_item(self, category: str, item_id: str, name: str, emoji: str, tier: str, price: int, desc: str, created_by: str) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            ts = self._ts()
            with self._tx() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO custom_store_items (id, category, name, emoji, tier, price, description, created_by, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (str(item_id), str(category), str(name), str(emoji), str(tier), int(price), str(desc), str(created_by), ts),
                )
            return {"id": item_id, "category": category, "name": name, "emoji": emoji, "tier": tier, "price": price, "desc": desc}

        return await asyncio.to_thread(_run)

    # --- Bot Admins & Granular Permissions ---

    async def get_admin_record(self, tid: str) -> dict[str, Any] | None:
        def _run() -> dict[str, Any] | None:
            with self._lock:
                row = self._require_conn().execute(
                    "SELECT a.*, COALESCE(u.name, 'User ' || a.telegram_id) AS name, u.username "
                    "FROM bot_admins a LEFT JOIN users u ON u.telegram_id = a.telegram_id WHERE a.telegram_id = ?",
                    (str(tid),),
                ).fetchone()
                return dict(row) if row else None

        return await asyncio.to_thread(_run)

    async def list_admins(self) -> list[dict[str, Any]]:
        def _run() -> list[dict[str, Any]]:
            with self._lock:
                rows = self._require_conn().execute(
                    "SELECT a.*, COALESCE(u.name, 'User ' || a.telegram_id) AS name, u.username "
                    "FROM bot_admins a LEFT JOIN users u ON u.telegram_id = a.telegram_id ORDER BY a.added_at ASC"
                ).fetchall()
                return [dict(r) for r in rows]

        return await asyncio.to_thread(_run)

    async def add_admin(self, target_id: str, added_by: str) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            with self._tx() as conn:
                conn.execute(
                    "INSERT INTO bot_admins (telegram_id, perm_auction, perm_gift, perm_notify, perm_stats, added_by, added_at) "
                    "VALUES (?, 1, 0, 0, 1, ?, ?) ON CONFLICT(telegram_id) DO NOTHING",
                    (str(target_id), str(added_by), self._ts()),
                )
                row = conn.execute(
                    "SELECT a.*, COALESCE(u.name, 'User ' || a.telegram_id) AS name, u.username "
                    "FROM bot_admins a LEFT JOIN users u ON u.telegram_id = a.telegram_id WHERE a.telegram_id = ?",
                    (str(target_id),),
                ).fetchone()
                return dict(row)

        return await asyncio.to_thread(_run)

    async def remove_admin(self, target_id: str) -> bool:
        def _run() -> bool:
            with self._tx() as conn:
                return conn.execute("DELETE FROM bot_admins WHERE telegram_id = ?", (str(target_id),)).rowcount > 0

        return await asyncio.to_thread(_run)

    async def toggle_admin_perm(self, target_id: str, perm: str) -> dict[str, Any] | None:
        if perm not in ADMIN_PERMS:
            return None
        col = f"perm_{perm}"

        def _run() -> dict[str, Any] | None:
            with self._tx() as conn:
                row = conn.execute(f"SELECT {col} FROM bot_admins WHERE telegram_id = ?", (str(target_id),)).fetchone()
                if not row:
                    return None
                conn.execute(f"UPDATE bot_admins SET {col} = ? WHERE telegram_id = ?", (0 if row[0] else 1, str(target_id)))
                out = conn.execute(
                    "SELECT a.*, COALESCE(u.name, 'User ' || a.telegram_id) AS name, u.username "
                    "FROM bot_admins a LEFT JOIN users u ON u.telegram_id = a.telegram_id WHERE a.telegram_id = ?",
                    (str(target_id),),
                ).fetchone()
                return dict(out) if out else None

        return await asyncio.to_thread(_run)

    # --- Guilds ---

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
                "SELECT u.telegram_id, u.name, u.username, u.balance, u.xp, gm.role "
                "FROM guild_members gm JOIN users u ON u.telegram_id = gm.telegram_id "
                "WHERE gm.guild_id = ? AND u.telegram_id != ? ORDER BY u.balance DESC",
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

        def _run() -> dict[str, Any] | None:
            with self._lock:
                return self._load_guild_dict(self._require_conn(), gid)

        return await asyncio.to_thread(_run)

    async def create_guild(self, leader_id: str, name: str) -> tuple[str, dict[str, Any] | None]:
        def _run() -> tuple[str, dict[str, Any] | None]:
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
                ts = self._ts()
                conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (cost, ts, leader_id))
                cur = conn.execute("INSERT INTO guilds (name, emoji, leader_id, guild_title_id, level, created_at) VALUES (?, '🛡️', ?, 'GT1', 1, ?)", (name, leader_id, ts))
                gid = int(cur.lastrowid)
                conn.execute("INSERT INTO guild_members (guild_id, telegram_id, role, joined_at) VALUES (?, ?, 'leader', ?)", (gid, leader_id, ts))
                conn.execute("INSERT INTO guild_titles (guild_id, title_id, unlocked_at) VALUES (?, 'GT1', ?)", (gid, ts))
                self._add_vault(conn, cost)
                self._log_txn(conn, "guild", leader_id, -cost, note=f"Founded guild {name}")
                return "ok", self._load_guild_dict(conn, gid)

        return await asyncio.to_thread(_run)

    async def join_guild(self, guild_id: int, tid: str) -> tuple[str, dict[str, Any] | None]:
        def _run() -> tuple[str, dict[str, Any] | None]:
            with self._tx() as conn:
                if not conn.execute("SELECT 1 FROM guilds WHERE id = ?", (guild_id,)).fetchone():
                    return "missing", None
                if conn.execute("SELECT 1 FROM guild_members WHERE telegram_id = ?", (tid,)).fetchone():
                    return "already_in_guild", None
                if conn.execute("SELECT COUNT(*) FROM guild_members WHERE guild_id = ?", (guild_id,)).fetchone()[0] >= CONFIG["GUILD_MAX_MEMBERS"]:
                    return "full", None
                conn.execute("INSERT INTO guild_members (guild_id, telegram_id, role, joined_at) VALUES (?, ?, 'member', ?)", (guild_id, tid, self._ts()))
                return "ok", self._load_guild_dict(conn, guild_id)

        return await asyncio.to_thread(_run)

    async def leave_guild(self, tid: str) -> tuple[str, str]:
        def _run() -> tuple[str, str]:
            with self._tx() as conn:
                gm = conn.execute("SELECT guild_id, role FROM guild_members WHERE telegram_id = ?", (tid,)).fetchone()
                if not gm:
                    return "none", ""
                gid = int(gm["guild_id"])
                gname = conn.execute("SELECT name FROM guilds WHERE id = ?", (gid,)).fetchone()[0]
                if gm["role"] == "leader":
                    nxt = conn.execute(
                        "SELECT telegram_id FROM guild_members WHERE guild_id = ? AND telegram_id != ? "
                        "ORDER BY CASE role WHEN 'vice' THEN 0 ELSE 1 END, joined_at ASC LIMIT 1",
                        (gid, tid),
                    ).fetchone()
                    if nxt is None:
                        conn.execute("DELETE FROM guilds WHERE id = ?", (gid,))
                        return "disbanded", gname
                    conn.execute("UPDATE guild_members SET role = 'leader' WHERE guild_id = ? AND telegram_id = ?", (gid, nxt[0]))
                    conn.execute("UPDATE guilds SET leader_id = ? WHERE id = ?", (nxt[0], gid))
                conn.execute("DELETE FROM guild_members WHERE telegram_id = ?", (tid,))
                return "left", gname

        return await asyncio.to_thread(_run)

    async def disband_guild(self, actor_id: str, guild_id: int | None = None) -> tuple[str, str]:
        def _run() -> tuple[str, str]:
            with self._tx() as conn:
                gid = guild_id
                if gid is None:
                    gm = conn.execute("SELECT guild_id FROM guild_members WHERE telegram_id = ?", (actor_id,)).fetchone()
                    if not gm:
                        return "none", ""
                    gid = int(gm[0])
                g = conn.execute("SELECT id, name, leader_id FROM guilds WHERE id = ?", (gid,)).fetchone()
                if not g:
                    return "none", ""
                if g["leader_id"] != actor_id:
                    return "forbidden", g["name"]
                conn.execute("DELETE FROM guilds WHERE id = ?", (gid,))
                return "ok", g["name"]

        return await asyncio.to_thread(_run)

    async def toggle_vice(self, actor_id: str, guild_id: int, target_id: str) -> tuple[str, dict[str, Any] | None]:
        def _run() -> tuple[str, dict[str, Any] | None]:
            with self._tx() as conn:
                g = conn.execute("SELECT leader_id FROM guilds WHERE id = ?", (guild_id,)).fetchone()
                if not g or g["leader_id"] != actor_id:
                    return "forbidden", None
                gm = conn.execute("SELECT role FROM guild_members WHERE guild_id = ? AND telegram_id = ?", (guild_id, target_id)).fetchone()
                if not gm or gm["role"] == "leader":
                    return "invalid", None
                nxt = "member" if gm["role"] == "vice" else "vice"
                conn.execute("UPDATE guild_members SET role = ? WHERE guild_id = ? AND telegram_id = ?", (nxt, guild_id, target_id))
                return nxt, self._load_guild_dict(conn, guild_id)

        return await asyncio.to_thread(_run)

    async def transfer_leader(self, actor_id: str, guild_id: int, target_id: str) -> tuple[str, dict[str, Any] | None]:
        def _run() -> tuple[str, dict[str, Any] | None]:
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

        return await asyncio.to_thread(_run)

    async def kick_member(self, actor_id: str, guild_id: int, target_id: str) -> tuple[str, dict[str, Any] | None]:
        def _run() -> tuple[str, dict[str, Any] | None]:
            with self._tx() as conn:
                g = conn.execute("SELECT leader_id FROM guilds WHERE id = ?", (guild_id,)).fetchone()
                if not g or g["leader_id"] != actor_id:
                    return "forbidden", None
                if target_id == actor_id:
                    return "invalid", None
                conn.execute("DELETE FROM guild_members WHERE guild_id = ? AND telegram_id = ?", (guild_id, target_id))
                return "ok", self._load_guild_dict(conn, guild_id)

        return await asyncio.to_thread(_run)

    async def buy_guild_title(self, actor_id: str, guild_id: int, title_obj: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        def _run() -> tuple[str, dict[str, Any] | None]:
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
                    conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (title_obj["price"], self._ts(), actor_id))
                    self._add_vault(conn, title_obj["price"])
                    self._log_txn(conn, "guild", actor_id, -title_obj["price"], note=f"Guild title {title_obj['name']}")
                conn.execute("INSERT INTO guild_titles (guild_id, title_id, unlocked_at) VALUES (?, ?, ?)", (guild_id, title_obj["id"], self._ts()))
                conn.execute("UPDATE guilds SET guild_title_id = ? WHERE id = ?", (title_obj["id"], guild_id))
                return "ok", self._load_guild_dict(conn, guild_id)

        return await asyncio.to_thread(_run)

    async def set_guild_title(self, actor_id: str, guild_id: int, title_id: str) -> tuple[str, dict[str, Any] | None]:
        def _run() -> tuple[str, dict[str, Any] | None]:
            with self._tx() as conn:
                g = conn.execute("SELECT leader_id FROM guilds WHERE id = ?", (guild_id,)).fetchone()
                if not g or g["leader_id"] != actor_id:
                    return "forbidden", None
                if title_id != "GT1" and not conn.execute("SELECT 1 FROM guild_titles WHERE guild_id = ? AND title_id = ?", (guild_id, title_id)).fetchone():
                    return "locked", None
                conn.execute("UPDATE guilds SET guild_title_id = ? WHERE id = ?", (title_id, guild_id))
                return "ok", self._load_guild_dict(conn, guild_id)

        return await asyncio.to_thread(_run)

    # --- Staff Gift, Ledger, Stats, Hot Backup & Group XP ---

    async def grant_gift(self, target_id: str, amount: int) -> dict[str, Any] | None:
        def _run() -> dict[str, Any] | None:
            with self._tx() as conn:
                if not conn.execute("SELECT 1 FROM users WHERE telegram_id = ?", (target_id,)).fetchone():
                    return None
                conn.execute("UPDATE users SET balance = balance + ?, updated_at = ? WHERE telegram_id = ?", (amount, self._ts(), target_id))
                self._log_txn(conn, "gift", target_id, amount, note="Staff gift (0% tax)")
                return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (target_id,)).fetchone())

        return await asyncio.to_thread(_run)

    async def admin_add_balance(
        self,
        target_id: str,
        amount: int,
        actor_id: str,
        *,
        name: str | None = None,
        username: str | None = None,
    ) -> dict[str, Any]:
        """Owner-only atomic balance grant by Telegram ID (auto-creates row if user hasn't started yet)."""
        tid = str(target_id).strip()
        today, this_week, ts = get_today_ist(), get_week_key_ist(), self._ts()

        def _run() -> dict[str, Any]:
            with self._tx() as conn:
                row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                if row is None:
                    safe_name = (name or f"User {tid}").strip()[:48] or f"User {tid}"
                    conn.execute(
                        "INSERT INTO users (telegram_id, name, username, balance, daily_date, weekly_key, created_at, updated_at) "
                        "VALUES (?, ?, ?, 0, ?, ?, ?, ?)",
                        (tid, safe_name, username, today, this_week, ts, ts),
                    )
                elif name or username:
                    conn.execute(
                        "UPDATE users SET name = COALESCE(?, name), username = COALESCE(?, username), updated_at = ? WHERE telegram_id = ?",
                        (name, username, ts, tid),
                    )
                conn.execute(
                    "UPDATE users SET balance = balance + ?, updated_at = ? WHERE telegram_id = ?",
                    (int(amount), ts, tid),
                )
                self._log_txn(conn, "gift", tid, int(amount), note=f"Owner balance add (+{fmt(amount)}) by {actor_id}")
                return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

        return await asyncio.to_thread(_run)

    async def get_user_transactions(self, tid: str, limit: int = 8) -> list[dict[str, Any]]:
        def _run() -> list[dict[str, Any]]:
            with self._lock:
                rows = self._require_conn().execute(
                    "SELECT txn_ref, kind, amount, tax, note, created_at FROM transactions WHERE actor_id = ? ORDER BY id DESC LIMIT ?",
                    (str(tid), limit),
                ).fetchall()
                return [dict(r) for r in rows]

        return await asyncio.to_thread(_run)

    async def get_admin_stats(self) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            with self._lock:
                conn = self._require_conn()
                users_cnt, total_bal = conn.execute("SELECT COUNT(*), COALESCE(SUM(balance), 0) FROM users WHERE telegram_id != ?", (ANON_GROUP_ID,)).fetchone()
                guilds_cnt = int(conn.execute("SELECT COUNT(*) FROM guilds").fetchone()[0])
                txns_cnt = int(conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
                cards_cnt = int(conn.execute("SELECT COUNT(*) FROM card_catalog").fetchone()[0])
                copies_cnt = int(conn.execute("SELECT COALESCE(SUM(quantity), 0) FROM user_cards").fetchone()[0])
                open_auc = int(conn.execute("SELECT COUNT(*) FROM auctions WHERE status = 'open'").fetchone()[0])
                total_bids = int(conn.execute("SELECT COUNT(*) FROM auction_bids").fetchone()[0])
                admins_cnt = int(conn.execute("SELECT COUNT(*) FROM bot_admins").fetchone()[0])
                vault = int(conn.execute("SELECT int_value FROM global_state WHERE key = 'vault'").fetchone()[0])
                db_bytes = self.db_path.stat().st_size if self.db_path.exists() else 0
                wal_path = self.db_path.with_name(self.db_path.name + "-wal")
                if wal_path.exists():
                    db_bytes += wal_path.stat().st_size
                return {
                    "users": int(users_cnt), "total_balance": int(total_bal), "economy_total": int(total_bal),
                    "guilds": guilds_cnt, "txns": txns_cnt, "transactions": txns_cnt,
                    "catalog_cards": cards_cnt, "owned_copies": copies_cnt, "owned_cards": copies_cnt,
                    "open_auctions": open_auc, "total_bids": total_bids, "admins": admins_cnt,
                    "vault": vault, "db_bytes": db_bytes,
                }

        return await asyncio.to_thread(_run)

    # --- PRD Extensions: Factions, Boosters, Unequip, Owner Auction Delete, New Games & Boss Raids ---

    async def switch_faction(self, tid: str, target_faction: str) -> tuple[str, dict[str, Any] | None, dict[str, Any]]:
        if target_faction not in FACTIONS:
            return "invalid", None, {}

        def _run() -> tuple[str, dict[str, Any] | None, dict[str, Any]]:
            with self._tx() as conn:
                row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                if not row:
                    return "missing", None, {}
                if row["faction"] == target_faction:
                    return "same", self._attach_relations(conn, row), {}
                now = time.time()
                rem = CONFIG["FACTION_SWITCH_COOLDOWN_SEC"] - (now - float(row["faction_switched_at"] or 0))
                if rem > 0 and float(row["faction_switched_at"] or 0) > 0:
                    return "cooldown", self._attach_relations(conn, row), {"remaining": rem}
                penalty = int(row["balance"] * CONFIG["FACTION_SWITCH_PENALTY"])
                ts = self._ts()
                conn.execute(
                    "UPDATE users SET faction = ?, balance = balance - ?, faction_switched_at = ?, updated_at = ? WHERE telegram_id = ?",
                    (target_faction, penalty, now, ts, tid),
                )
                if penalty > 0:
                    self._add_vault(conn, penalty)
                    self._log_txn(conn, "faction", tid, -penalty, note=f"Switched faction to {FACTIONS[target_faction]['name']} (-10%)")
                updated = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                return "ok", self._attach_relations(conn, updated), {"penalty": penalty}

        return await asyncio.to_thread(_run)

    async def unequip_cosmetic(self, tid: str, cat_key: str) -> dict[str, Any] | None:
        col_map = {"titles": "equipped_title", "frames": "equipped_frame", "auras": "equipped_aura"}
        col = col_map.get(cat_key)
        if not col:
            return None

        def _run() -> dict[str, Any] | None:
            with self._tx() as conn:
                conn.execute(f"UPDATE users SET {col} = NULL, updated_at = ? WHERE telegram_id = ?", (self._ts(), tid))
                row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                return self._attach_relations(conn, row) if row else None

        return await asyncio.to_thread(_run)

    async def buy_booster(self, tid: str, item: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        def _run() -> tuple[str, dict[str, Any] | None]:
            with self._tx() as conn:
                row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                if not row:
                    return "missing", None
                price = int(item["price"])
                if row["balance"] < price:
                    return "balance", self._attach_relations(conn, row)
                xp_gain = int(item.get("xp_grant", 100))
                conn.execute(
                    "UPDATE users SET balance = balance - ?, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                    (price, xp_gain, self._ts(), tid),
                )
                self._add_vault(conn, price)
                self._log_txn(conn, "booster", tid, -price, note=f"{item['name']} (+{xp_gain} XP)")
                updated = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                return "ok", self._attach_relations(conn, updated)

        return await asyncio.to_thread(_run)

    async def delete_auction(self, auction_id: int) -> tuple[bool, dict[str, Any] | None]:
        """Owner-only permanent auction deletion with atomic escrow refund."""
        def _run() -> tuple[bool, dict[str, Any] | None]:
            with self._tx() as conn:
                auc = self._load_auction_joined(conn, auction_id)
                if not auc:
                    return False, None
                if auc["status"] == "open" and auc.get("highest_bidder_id") and int(auc["current_bid"]) > 0:
                    refund = int(auc["current_bid"])
                    conn.execute(
                        "UPDATE users SET balance = balance + ?, updated_at = ? WHERE telegram_id = ?",
                        (refund, self._ts(), auc["highest_bidder_id"]),
                    )
                    self._log_txn(conn, "auction", auc["highest_bidder_id"], refund, note=f"Deleted Lot #{auction_id} refund")
                conn.execute("DELETE FROM auction_bids WHERE auction_id = ?", (int(auction_id),))
                conn.execute("DELETE FROM auctions WHERE id = ?", (int(auction_id),))
                return True, auc

        return await asyncio.to_thread(_run)

    async def run_hunt(self, tid: str) -> tuple[str, dict[str, Any]]:
        def _run() -> tuple[str, dict[str, Any]]:
            with self._tx() as conn:
                row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                if not row:
                    return "missing", {}
                now = time.time()
                rem = CONFIG["HUNT_COOLDOWN_SEC"] - (now - float(row["last_hunt_at"] or 0))
                if rem > 0 and float(row["last_hunt_at"] or 0) > 0:
                    return "cooldown", {"remaining": rem}
                reward = random.randint(1_500, 7_500)
                xp_gain = CONFIG["XP"]["HUNT"]
                dropped_card: dict[str, Any] | None = None
                if random.random() < 0.22:
                    cards = conn.execute("SELECT * FROM card_catalog WHERE rarity IN ('Common', 'Rare', 'Epic')").fetchall()
                    if cards:
                        dropped_card = dict(random.choice(cards))
                        self._award_card_tx(conn, tid, dropped_card["card_id"], 1)
                conn.execute(
                    "UPDATE users SET balance = balance + ?, xp = xp + ?, last_hunt_at = ?, updated_at = ? WHERE telegram_id = ?",
                    (reward, xp_gain, now, self._ts(), tid),
                )
                self._log_txn(conn, "hunt", tid, reward, note="Bounty hunt reward")
                updated = dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())
                return "ok", {"reward": reward, "xp": xp_gain, "card": dropped_card, "balance": updated["balance"], "faction": updated["faction"]}

        return await asyncio.to_thread(_run)

    async def run_lost_expedition(self, tid: str) -> tuple[str, dict[str, Any]]:
        def _run() -> tuple[str, dict[str, Any]]:
            with self._tx() as conn:
                row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                if not row:
                    return "missing", {}
                now = time.time()
                rem = CONFIG["LOST_COOLDOWN_SEC"] - (now - float(row["last_lost_at"] or 0))
                if rem > 0 and float(row["last_lost_at"] or 0) > 0:
                    return "cooldown", {"remaining": rem}
                roll = random.random()
                xp_gain = CONFIG["XP"]["LOST"]
                card: dict[str, Any] | None = None
                if roll < 0.20:
                    loss = min(int(row["balance"]), random.randint(500, 2_500))
                    delta = -loss
                    event = "Sea storm battered your ship"
                    if loss > 0:
                        self._add_vault(conn, loss)
                elif roll < 0.80:
                    delta = random.randint(3_000, 14_000)
                    event = "Uncovered a sunken bounty cache"
                else:
                    delta = random.randint(6_000, 18_000)
                    event = "Discovered a hidden island relic"
                    cards = conn.execute("SELECT * FROM card_catalog WHERE rarity IN ('Rare', 'Epic', 'Legendary')").fetchall()
                    if cards:
                        card = dict(random.choice(cards))
                        self._award_card_tx(conn, tid, card["card_id"], 1)
                conn.execute(
                    "UPDATE users SET balance = balance + ?, xp = xp + ?, last_lost_at = ?, updated_at = ? WHERE telegram_id = ?",
                    (delta, xp_gain, now, self._ts(), tid),
                )
                self._log_txn(conn, "lost", tid, delta, note=event)
                updated = dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())
                return "ok", {"event": event, "delta": delta, "xp": xp_gain, "card": card, "balance": updated["balance"]}

        return await asyncio.to_thread(_run)

    async def check_poneglyph_ready(self, tid: str) -> float:
        def _run() -> float:
            with self._lock:
                row = self._require_conn().execute("SELECT last_poneglyph_at FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                if not row or not row[0]:
                    return 0.0
                return max(0.0, CONFIG["PONEGLYPH_COOLDOWN_SEC"] - (time.time() - float(row[0])))

        return await asyncio.to_thread(_run)

    async def settle_poneglyph(self, tid: str, is_right: bool) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            now = time.time()
            reward = random.randint(6_000, 16_000) if is_right else 0
            xp_gain = CONFIG["XP"]["PONEGLYPH"] if is_right else CONFIG["XP"]["GAME_PLAY"]
            with self._tx() as conn:
                conn.execute(
                    "UPDATE users SET balance = balance + ?, xp = xp + ?, last_poneglyph_at = ?, updated_at = ? WHERE telegram_id = ?",
                    (reward, xp_gain, now, self._ts(), tid),
                )
                if reward > 0:
                    self._log_txn(conn, "poneglyph", tid, reward, note="Decoded Poneglyph seal")
                u = dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())
                return {"reward": reward, "xp": xp_gain, "balance": u["balance"]}

        return await asyncio.to_thread(_run)

    async def try_start_daily_wager(self, tid: str, col: str, limit: int, amount: int) -> tuple[str, dict[str, Any]]:
        if col not in ("daily_slots_used", "daily_roulette_used"):
            raise ValueError("Invalid wager column")

        def _run() -> tuple[str, dict[str, Any]]:
            with self._tx() as conn:
                row = self._hydrate_rollover(conn, tid, get_today_ist(), get_week_key_ist())
                if row[col] >= limit:
                    return "limit", dict(row)
                if row["balance"] < amount:
                    return "balance", dict(row)
                conn.execute(f"UPDATE users SET balance = balance - ?, {col} = {col} + 1, updated_at = ? WHERE telegram_id = ?", (amount, self._ts(), tid))
                return "ok", dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

        return await asyncio.to_thread(_run)

    async def settle_simple_wager(self, tid: str, kind: str, bet: int, payout: int, note: str) -> dict[str, Any]:
        won = payout > bet
        xp_gain = CONFIG["XP"]["GAME_WIN"] if won else CONFIG["XP"]["GAME_PLAY"]

        def _run() -> dict[str, Any]:
            with self._tx() as conn:
                if payout > 0:
                    conn.execute(
                        "UPDATE users SET balance = balance + ?, wins = wins + ?, losses = losses + ?, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                        (payout, 1 if won else 0, 0 if won else 1, xp_gain, self._ts(), tid),
                    )
                    if payout != bet:
                        self._log_txn(conn, kind, tid, payout - bet, note=note)
                else:
                    conn.execute(
                        "UPDATE users SET losses = losses + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                        (xp_gain, self._ts(), tid),
                    )
                    self._add_vault(conn, bet)
                    self._log_txn(conn, kind, tid, -bet, note=note)
                return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

        return await asyncio.to_thread(_run)

    async def grant_minigame_reward(self, tid: str, kind: str, reward: int, xp_gain: int, note: str) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            with self._tx() as conn:
                conn.execute(
                    "UPDATE users SET balance = balance + ?, xp = xp + ?, wins = wins + 1, updated_at = ? WHERE telegram_id = ?",
                    (reward, xp_gain, self._ts(), tid),
                )
                if reward > 0:
                    self._log_txn(conn, kind, tid, reward, note=note)
                return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

        return await asyncio.to_thread(_run)

    async def get_active_boss(self) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            with self._tx() as conn:
                row = conn.execute("SELECT * FROM boss_raids WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
                if not row:
                    tpl = random.choice(BOSS_TEMPLATES)
                    cur = conn.execute(
                        "INSERT INTO boss_raids (name, icon, max_hp, current_hp, status, created_at) VALUES (?, ?, ?, ?, 'active', ?)",
                        (tpl["name"], tpl["icon"], tpl["hp"], tpl["hp"], self._ts()),
                    )
                    row = conn.execute("SELECT * FROM boss_raids WHERE id = ?", (cur.lastrowid,)).fetchone()
                return dict(row)

        return await asyncio.to_thread(_run)

    async def strike_boss(self, tid: str) -> tuple[str, dict[str, Any]]:
        def _run() -> tuple[str, dict[str, Any]]:
            with self._tx() as conn:
                u = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                if not u:
                    return "missing", {}
                now = time.time()
                rem = CONFIG["BOSS_COOLDOWN_SEC"] - (now - float(u["last_boss_at"] or 0))
                if rem > 0 and float(u["last_boss_at"] or 0) > 0:
                    return "cooldown", {"remaining": rem}
                boss = conn.execute("SELECT * FROM boss_raids WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
                if not boss:
                    tpl = random.choice(BOSS_TEMPLATES)
                    cur = conn.execute(
                        "INSERT INTO boss_raids (name, icon, max_hp, current_hp, status, created_at) VALUES (?, ?, ?, ?, 'active', ?)",
                        (tpl["name"], tpl["icon"], tpl["hp"], tpl["hp"], self._ts()),
                    )
                    boss = conn.execute("SELECT * FROM boss_raids WHERE id = ?", (cur.lastrowid,)).fetchone()
                lv = get_level_info(u["xp"])["level"]
                dmg = random.randint(450, 1_400) + lv * 120
                new_hp = max(0, int(boss["current_hp"]) - dmg)
                defeated = new_hp == 0
                reward = (15_000 if defeated else 0) + max(1_000, dmg // 2)
                xp_gain = CONFIG["XP"]["BOSS"] + (80 if defeated else 0)
                conn.execute("INSERT INTO boss_hits (boss_id, telegram_id, damage, created_at) VALUES (?, ?, ?, ?)", (boss["id"], tid, dmg, self._ts()))
                conn.execute(
                    "UPDATE users SET balance = balance + ?, xp = xp + ?, boss_damage_total = boss_damage_total + ?, last_boss_at = ?, updated_at = ? WHERE telegram_id = ?",
                    (reward, xp_gain, dmg, now, self._ts(), tid),
                )
                self._log_txn(conn, "boss", tid, reward, note=f"Boss strike ({dmg} DMG)" + (" · KO!" if defeated else ""))
                next_boss = None
                if defeated:
                    conn.execute("UPDATE boss_raids SET current_hp = 0, status = 'defeated' WHERE id = ?", (boss["id"],))
                    tpl = random.choice(BOSS_TEMPLATES)
                    cur = conn.execute(
                        "INSERT INTO boss_raids (name, icon, max_hp, current_hp, status, created_at) VALUES (?, ?, ?, ?, 'active', ?)",
                        (tpl["name"], tpl["icon"], tpl["hp"], tpl["hp"], self._ts()),
                    )
                    next_boss = dict(conn.execute("SELECT * FROM boss_raids WHERE id = ?", (cur.lastrowid,)).fetchone())
                else:
                    conn.execute("UPDATE boss_raids SET current_hp = ? WHERE id = ?", (new_hp, boss["id"]))
                updated_u = dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())
                return "ok", {
                    "boss_name": boss["name"], "dmg": dmg, "reward": reward, "xp": xp_gain,
                    "defeated": defeated, "new_hp": new_hp, "max_hp": boss["max_hp"],
                    "next_boss": next_boss, "balance": updated_u["balance"], "total_dmg": updated_u["boss_damage_total"],
                }

        return await asyncio.to_thread(_run)

    async def backup_to(self, dest_path: Path) -> Path:
        def _run() -> Path:
            with self._lock:
                dest = sqlite3.connect(str(dest_path))
                try:
                    self._require_conn().backup(dest)
                finally:
                    dest.close()
                return dest_path

        return await asyncio.to_thread(_run)

    async def record_msg_xp(self, tg_user: TgUser) -> None:
        await self.get_user(tg_user)
        tid = str(tg_user.id)

        def _run() -> None:
            with self._tx() as conn:
                self._hydrate_rollover(conn, tid, get_today_ist(), get_week_key_ist())
                conn.execute(
                    "UPDATE users SET daily_msgs = daily_msgs + 1, weekly_msgs = weekly_msgs + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                    (CONFIG["XP"]["MSG"], self._ts(), tid),
                )

        await asyncio.to_thread(_run)


# ============================================================================
# 5. RATE LIMITER, SESSION STORE & PERMISSIONS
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


@dataclass
class SessionStore:
    """In-memory active games, attacks, transfers, wizards, and input prompts."""

    cooldown_sec: float = 1.0
    active_mines: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_attacks: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_quizzes: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_ttt: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_wordgrids: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_poneglyphs: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_transfers: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_guild_invites: dict[str, dict[str, Any]] = field(default_factory=dict)
    auction_wizards: dict[str, dict[str, Any]] = field(default_factory=dict)
    input_prompts: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_locks: set[str] = field(default_factory=set)
    user_locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    command_limiter: RateLimiter = field(init=False)
    xp_limiter: RateLimiter = field(init=False)

    def __post_init__(self) -> None:
        self.command_limiter = RateLimiter(self.cooldown_sec)
        self.xp_limiter = RateLimiter(CONFIG["MSG_COOLDOWN_SEC"])

    def get_user_lock(self, tid: str) -> asyncio.Lock:
        lock = self.user_locks.get(tid)
        if lock is None:
            lock = asyncio.Lock()
            self.user_locks[tid] = lock
        return lock

    def find_active_duel(self, tid: str) -> dict[str, Any] | None:
        return next(
            (d for d in self.active_attacks.values() if tid in (d["p1Id"], d["p2Id"]) and d["status"] in ("pending", "locking", "playing")),
            None,
        )

    def find_pending_transfer(self, tid: str) -> dict[str, Any] | None:
        return next((t for t in self.active_transfers.values() if t["senderId"] == tid and t["status"] == "pending"), None)

    def find_active_mine(self, tid: str, max_age_sec: float = 900.0) -> dict[str, Any] | None:
        """Clean up finished or stale/orphaned Mines boards for tid and return any active one."""
        now = time.monotonic()
        active: dict[str, Any] | None = None
        for gid, g in list(self.active_mines.items()):
            if g.get("uid") != tid:
                continue
            created = g.get("created_at")
            is_stale = created is None or (now - float(created)) >= max_age_sec
            if g.get("finished") or is_stale:
                self.active_mines.pop(gid, None)
            elif active is None:
                active = g
        return active

    def cleanup_stale(self) -> None:
        now = time.monotonic()
        for k in [
            k
            for k, v in self.active_mines.items()
            if v.get("finished") or v.get("created_at") is None or now - float(v["created_at"]) >= 900.0
        ]:
            self.active_mines.pop(k, None)
        for k in [k for k, v in self.active_guild_invites.items() if now - v["created_at"] >= CONFIG["GUILD_INVITE_EXPIRE_SEC"]]:
            self.active_guild_invites.pop(k, None)
        for k in [k for k, v in self.auction_wizards.items() if now - v["updated_at"] >= 1800]:
            self.auction_wizards.pop(k, None)
        for k in [k for k, v in self.input_prompts.items() if now - v["created_at"] >= 300]:
            self.input_prompts.pop(k, None)


@dataclass
class BotRuntime:
    """Live runtime container (uninitialized at import time for clean testing)."""

    settings: Settings
    db: SQLiteDatabase
    sessions: SessionStore
    log: logging.Logger


RT: BotRuntime | None = None


def rt() -> BotRuntime:
    if RT is None:
        raise RuntimeError("BotRuntime is not initialized.")
    return RT


async def has_perm(user_id: int | str | None, perm: str) -> bool:
    """Return True if user is an OWNER_ID or an admin holding ``perm``."""
    if user_id is None:
        return False
    if rt().settings.is_owner(user_id):
        return True
    if perm not in ADMIN_PERMS:
        return False
    rec = await rt().db.get_admin_record(str(user_id))
    return bool(rec and rec.get(f"perm_{perm}"))


# ============================================================================
# 6. TELEGRAM HELPERS, AUCTION CHANNEL SYNC & NOTIFICATIONS
# ============================================================================

def kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(rows)


def btn(label: str, data: str) -> InlineKeyboardButton:
    """Create a vibrant inline callback button compatible across all Telegram clients."""
    return InlineKeyboardButton(label, callback_data=data)


def back_row(target: str = "act_home", label: str = "‹ Back") -> list[InlineKeyboardButton]:
    return [btn(label, target)]


async def with_retry(coro_factory: Callable[[], Awaitable[Any]], retries: int = 2) -> Any:
    for attempt in range(retries + 1):
        try:
            return await coro_factory()
        except RetryAfter as exc:
            if attempt >= retries:
                raise
            wait_s = min(float(exc.retry_after) + 0.3, 10.0)
            rt().log.warning("Telegram RetryAfter %.1fs (attempt %d)", wait_s, attempt + 1)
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
    reply_to_msg: bool = True,
) -> Message | None:
    """Send a persistent HTML message (no auto-delete timers)."""
    msg = update.effective_message
    if msg is None:
        return None
    reply_id = msg.message_id if (reply_to_msg and update.callback_query is None) else None
    try:
        return await with_retry(
            lambda: context.bot.send_message(
                chat_id=msg.chat_id,
                text=text,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
                reply_to_message_id=reply_id,
            )
        )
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
    toast: str = "Updated",
) -> None:
    query = update.callback_query
    if query is None:
        return
    msg = query.message
    try:
        if isinstance(msg, Message) and msg.photo:
            await with_retry(lambda: query.edit_message_caption(caption=text, parse_mode=ParseMode.HTML, reply_markup=markup))
        else:
            await with_retry(lambda: query.edit_message_text(text=text, parse_mode=ParseMode.HTML, reply_markup=markup))
        await safe_answer(query, toast)
    except BadRequest as exc:
        low = str(exc).lower()
        if "message is not modified" in low:
            await safe_answer(query, "Already up to date.")
        elif isinstance(msg, Message) and msg.photo and ("no caption" in low or "message to edit" in low):
            await safe_reply(update, context, text, markup, reply_to_msg=False)
            await safe_answer(query, toast)
        else:
            await safe_answer(query)


def allow_cmd(update: Update) -> bool:
    u = update.effective_user
    if is_anonymous_group_actor(u):
        return False
    return rt().sessions.command_limiter.allow(str(u.id))


async def safe_dm(bot: Any, user_id: int | str, text: str, markup: InlineKeyboardMarkup | None = None) -> bool:
    try:
        await with_retry(
            lambda: bot.send_message(chat_id=int(user_id), text=text, parse_mode=ParseMode.HTML, reply_markup=markup),
            retries=1,
        )
        return True
    except Exception:
        return False


def format_auction_caption(auc: dict[str, Any], *, closed_reason: str | None = None) -> str:
    """Original Prism-styled auction card caption."""
    status = str(auc["status"]).upper()
    if closed_reason == "sold" or (status == "CLOSED" and auc.get("highest_bidder_id")):
        badge, title = "SOLD", header("🏆", "Auction Closed · Sold")
    elif closed_reason == "cancelled" or status == "CANCELLED":
        badge, title = "CANCELLED", header("✕", "Auction Cancelled")
    elif closed_reason == "unsold" or status == "CLOSED":
        badge, title = "UNSOLD", header("⌛", "Auction Closed · Unsold")
    else:
        badge, title = "LIVE", header("🔨", "Live Card Auction")

    bidder_line = "No bids yet"
    if auc.get("highest_bidder_id"):
        if auc.get("bidder_username"):
            bidder_line = f"@{esc(auc['bidder_username'])}"
        else:
            bidder_line = esc(trim_name(auc.get("bidder_name") or "Player", 16))

    shown_bid = int(auc["current_bid"]) if int(auc["bid_count"]) > 0 else int(auc["starting_bid"])
    next_min = calc_next_min_bid(int(auc["current_bid"]), int(auc["starting_bid"]), int(auc["bid_count"]))
    lines = [
        title,
        MID_BAR,
        f"⬡ <b>{esc(auc['card_name'])}</b>  <code>[{esc(auc['card_id'])}]</code>",
        f"├─ Rarity  · {format_card_rarity(auc['card_rarity'])}",
        f"├─ Series  · {esc(auc['card_anime'])}",
        f"├─ Lot #   · <code>#{auc['id']}</code>",
        f"└─ Status  · <b>{badge}</b>",
        MID_BAR,
    ]
    if badge == "LIVE":
        lines.extend([
            f"▸ {'Current Bid' if auc['bid_count'] else 'Starting Bid'} · <code>${fmt(shown_bid)}</code>",
            f"▸ Top Bidder  · {bidder_line}",
            f"▸ Next Min    · <code>${fmt(next_min)}</code>",
            f"▸ Bids Placed · <code>{auc['bid_count']}</code>",
            f"▸ Time Left   · <code>{format_duration_left(auc.get('ends_at_ts'))}</code>",
        ])
    elif badge == "SOLD":
        lines.extend([
            f"▸ Final Price · <code>${fmt(auc['current_bid'])}</code>",
            f"▸ Winner      · <b>{bidder_line}</b>",
            f"▸ Total Bids  · <code>{auc['bid_count']}</code>",
        ])
    else:
        lines.append("▸ <i>No winning bid recorded.</i>")
    return "\n".join(lines)


def build_auction_markup(
    auc: dict[str, Any],
    *,
    show_back: bool = True,
    is_manager: bool = False,
    is_owner: bool = False,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if auc["status"] == "open":
        next_min = calc_next_min_bid(int(auc["current_bid"]), int(auc["starting_bid"]), int(auc["bid_count"]))
        step_10 = max(next_min + 500, int(round(next_min * 1.10 / 100) * 100))
        step_25 = max(step_10 + 500, int(round(next_min * 1.25 / 100) * 100))
        rows.append([
            btn(f"▸ Bid ฿{fmt(next_min)}", f"auc_bid_{auc['id']}_{next_min}"),
            btn(f"◆ Bid ฿{fmt(step_10)}", f"auc_bid_{auc['id']}_{step_10}"),
        ])
        rows.append([
            btn(f"◈ Jump ฿{fmt(step_25)}", f"auc_bid_{auc['id']}_{step_25}"),
            btn("⟡ Custom Bid", f"auc_cust_{auc['id']}"),
        ])
        rows.append([btn("↻ Refresh Lot", f"auc_view_{auc['id']}")])
        if is_manager:
            rows.append([
                btn("✦ Close & Award", f"auc_close_{auc['id']}"),
                btn("✕ Cancel Lot", f"auc_cancel_{auc['id']}"),
            ])
    # Strictly Owner-Only Auction Delete button — admins must NEVER see or invoke this
    if is_owner:
        rows.append([btn("☠ Delete Lot (Owner)", f"auc_del_{auc['id']}")])
    if show_back:
        rows.append([btn("‹ Auctions", "act_auction"), btn("< Menu", "act_home")])
    return kb(rows)


async def publish_auction_to_channel(bot: Any, auc: dict[str, Any]) -> tuple[bool, str]:
    """Auto-post published card auction with photo & live bid buttons to AUCTION_CHAT_ID and broadcast to active groups."""
    target_chat = await rt().db.get_auction_chat_id()
    caption = format_auction_caption(auc)
    markup = build_auction_markup(auc, show_back=False, is_manager=False)
    
    posted_main = False
    main_chat_res = "No AUCTION_CHAT_ID configured"
    
    if target_chat:
        try:
            chat_ref: int | str = int(target_chat) if re.fullmatch(r"-?\d+", target_chat) else target_chat
            if auc.get("card_photo"):
                sent = await with_retry(
                    lambda: bot.send_photo(chat_id=chat_ref, photo=auc["card_photo"], caption=caption, parse_mode=ParseMode.HTML, reply_markup=markup),
                    retries=1,
                )
            else:
                sent = await with_retry(
                    lambda: bot.send_message(chat_id=chat_ref, text=caption, parse_mode=ParseMode.HTML, reply_markup=markup),
                    retries=1,
                )
            await rt().db.set_auction_channel_post(int(auc["id"]), str(sent.chat_id), sent.message_id)
            posted_main = True
            main_chat_res = str(sent.chat_id)
        except Exception as exc:
            rt().log.warning("AUCTION_CHAT_ID post failed (%s): %s", target_chat, exc)
            main_chat_res = str(exc)

    active_chats = await rt().db.get_all_active_chats()
    for cid_str in active_chats:
        if target_chat and str(cid_str) == str(target_chat):
            continue
        try:
            chat_id_ref = int(cid_str) if re.fullmatch(r"-?\d+", cid_str) else cid_str
            if auc.get("card_photo"):
                await with_retry(
                    lambda: bot.send_photo(chat_id=chat_id_ref, photo=auc["card_photo"], caption=caption, parse_mode=ParseMode.HTML, reply_markup=markup),
                    retries=1,
                )
            else:
                await with_retry(
                    lambda: bot.send_message(chat_id=chat_id_ref, text=caption, parse_mode=ParseMode.HTML, reply_markup=markup),
                    retries=1,
                )
            await asyncio.sleep(0.04)
        except Exception:
            pass

    return posted_main, main_chat_res


async def sync_auction_channel_message(bot: Any, auc: dict[str, Any], *, closed_reason: str | None = None) -> None:
    """Edit the saved AUCTION_CHAT_ID message live on every bid, close, or cancel."""
    if not auc.get("channel_chat_id") or not auc.get("channel_msg_id"):
        return
    caption = format_auction_caption(auc, closed_reason=closed_reason)
    markup = build_auction_markup(auc, show_back=False, is_manager=False)
    cid = int(auc["channel_chat_id"]) if re.fullmatch(r"-?\d+", str(auc["channel_chat_id"])) else str(auc["channel_chat_id"])
    mid = int(auc["channel_msg_id"])
    try:
        if auc.get("card_photo"):
            await bot.edit_message_caption(chat_id=cid, message_id=mid, caption=caption, parse_mode=ParseMode.HTML, reply_markup=markup)
        else:
            await bot.edit_message_text(chat_id=cid, message_id=mid, text=caption, parse_mode=ParseMode.HTML, reply_markup=markup)
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            rt().log.debug("Channel auction sync skipped: %s", exc)
    except Exception as exc:
        rt().log.debug("Channel auction sync failed: %s", exc)


async def notify_opt_in_users(bot: Any, text: str, markup: InlineKeyboardMarkup | None = None, *, exclude_id: str | None = None) -> int:
    if not await rt().db.get_notify_enabled():
        return 0
    ids = await rt().db.get_opt_in_user_ids(exclude_id=exclude_id, limit=250)
    sent = 0
    for uid in ids:
        if await safe_dm(bot, uid, text, markup):
            sent += 1
        await asyncio.sleep(0.04)
    return sent


async def finalize_auction(bot: Any, auction_id: int, *, cancel: bool = False) -> tuple[str, dict[str, Any] | None]:
    status, auc = await rt().db.close_auction(auction_id, cancel=cancel)
    if not auc or status == "not_open":
        return status, auc
    await sync_auction_channel_message(bot, auc, closed_reason=status)
    if status == "sold" and auc.get("highest_bidder_id"):
        await safe_dm(
            bot,
            auc["highest_bidder_id"],
            f"{header('🏆', 'Auction Won!')}\n{MID_BAR}\n"
            f"You won <b>{esc(auc['card_name'])}</b> <code>[{esc(auc['card_id'])}]</code>!\n"
            f"├─ Rarity · {format_card_rarity(auc['card_rarity'])}\n"
            f"└─ Price  · <code>${fmt(auc['current_bid'])}</code>\n"
            f"<i>Saved directly into your /cards collection.</i>",
            kb([[btn("🃏 View My Cards", "act_cards_ALL_0")]]),
        )
    elif status == "cancelled" and auc.get("highest_bidder_id"):
        await safe_dm(
            bot,
            auc["highest_bidder_id"],
            f"{header('✕', 'Auction Cancelled')}\n{MID_BAR}\n"
            f"Lot <code>#{auc['id']}</code> (<b>{esc(auc['card_name'])}</b>) was cancelled.\n"
            f"Your escrowed bid of <code>${fmt(auc['current_bid'])}</code> has been refunded.",
        )
    return status, auc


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
                    text=f"{header('⌛', 'Attack Expired')}\n{MID_BAR}\n<i>{esc(trim_name(duel['p2Name'], 16))} did not respond in time. Balances are safe.</i>",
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
                    text=f"{header('⌛', 'Attack Timed Out')}\n{MID_BAR}\n<i>Both 25% stakes were refunded due to inactivity.</i>",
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
                try:
                    await app.bot.edit_message_text(
                        chat_id=txn["chatId"],
                        message_id=txn["msgId"],
                        text=f"{header('⌛', 'Transfer Expired')}\n{MID_BAR}\n<i>Ticket <code>#{txn['id']}</code> expired after 2 minutes. Nothing was charged.</i>",
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass


# ============================================================================
# 7. UI VIEW BUILDERS (ORIGINAL PRISM IDENTITY · CLEAN ENGLISH · ‹ BACK)
# ============================================================================

async def build_home_view(user: dict[str, Any], bot_username: str | None) -> tuple[str, InlineKeyboardMarkup]:
    """Main /start & /menu dashboard — exact 9-button inline menu."""
    snap = await rt().db.get_rank_snapshot(user["telegram_id"])
    lv = get_level_info(snap["xp"])
    fac = get_faction_info(snap.get("faction"))
    f_rank = get_faction_rank(snap.get("faction"), lv["level"])
    guild_lbl = f"{snap['guild_emoji']} {snap['guild_name']}" if snap.get("guild_name") else "None"
    emblem = tg_emoji("brand", "⬡")
    text = (
        f"{header(emblem, 'Aniverse Arena')}\n{TOP_BAR}\n"
        f"Welcome aboard, <b>{esc(snap['name'])}</b>.\n"
        f"├─ Faction · {fac['icon']} <b>{fac['name']}</b> · <i>{f_rank}</i>\n"
        f"├─ Level   · Lv.{lv['level']} <i>({fmt(lv['currentXp'])}/{fmt(lv['neededXp'])} XP)</i>\n"
        f"├─ Bounty  · <code>{format_bounty(snap['balance'])}</code>  ·  Rank #{snap['global_pos']}\n"
        f"├─ Guild   · {esc(guild_lbl)}\n"
        f"├─ Cards   · <code>{snap['card_unique']}</code> unique ({snap['card_total']} total)\n"
        f"└─ Record  · {snap['wins']}W / {snap['losses']}L  ·  Streak <code>{snap['checkin_streak']}d</code>\n"
        f"{MID_BAR}\n"
        "<i>Use the buttons below to navigate.</i>"
    )
    # Exact 9 buttons required by PRD §2 (with clean emojis)
    rows: list[list[InlineKeyboardButton]] = [
        [btn("👤 Profile", "act_rank"), btn("🛡️ Guild", "act_guild"), btn("🔨 Auction", "act_auction")],
        [btn("🎮 Games", "act_games"), btn("🎁 Check In", "act_checkin"), btn("💰 Wallet", "act_bal")],
        [btn("🏆 Ranking", "act_lb"), btn("📖 Guide", "act_guide"), btn("🛍️ Store", "act_store")],
    ]
    return text, kb(rows)


async def build_rank_view(tid: str) -> tuple[str, InlineKeyboardMarkup]:
    """Profile card displaying numeric Telegram User ID, top-section fields, and full stats."""
    u = await rt().db.get_rank_snapshot(tid)
    lv = get_level_info(u["xp"])
    uname = f"@{esc(u['username'])}" if u.get("username") else "Not set"
    t_rank = f"Rank #{u['today_rank']}" if u["today_rank"] else "Unranked"
    w_rank = f"Rank #{u['weekly_rank']}" if u["weekly_rank"] else "Unranked"
    guild_val = f"{u['guild_emoji']} {esc(u['guild_name'])} ({u['guild_role'].title()})" if u.get("guild_name") else "None"

    text = (
        f"{wrap_frame(u['name'], u.get('equipped_frame'))}\n{TOP_BAR}\n"
        f"├─ User ID    · <code>{esc(u['telegram_id'])}</code>\n"
        f"├─ Username   · {uname}\n"
        f"├─ Title      · {esc(get_display_title(u.get('equipped_title')))}\n"
        f"├─ World Rank · #{u['global_pos']} / {u['total_users']}\n"
        f"└─ Guild      · {guild_val}\n{MID_BAR}\n"
        f"├─ Balance    · <code>{format_bounty(u['balance'])}</code>\n"
        f"├─ Cards      · <code>{u['card_unique']}</code> unique · <code>{u['card_total']}</code> total\n"
        f"├─ Streak     · ✦ <code>{u['checkin_streak']}</code> day(s)\n"
        f"├─ Mines      · {format_win_rate(u['bid_wins'], u['bid_losses'])}\n"
        f"└─ Attack     · {format_win_rate(u['attack_wins'], u['attack_losses'])}\n{MID_BAR}\n"
        f"▸ Level <b>Lv.{lv['level']}</b> <i>({fmt(lv['currentXp'])}/{fmt(lv['neededXp'])} XP)</i>\n"
        f"  {build_progress_bar(lv['currentXp'], lv['neededXp'])}\n"
        f"▸ Today · <code>{u['today_msgs']}</code> msgs ({t_rank})\n"
        f"▸ Week  · <code>{u['weekly_msgs_cur']}</code> msgs ({w_rank})\n{MID_BAR}\n"
        f"<i>Aniverse Arena · Tap User ID to copy</i>"
    )
    markup = kb([
        [btn(f"🃏 My Cards ({u['card_total']})", f"rcards_{tid}_ALL_0"), btn("🏴‍☠️ Wanted Poster", "act_wanted")],
        [btn("🎒 Inventory", "act_inv"), btn("✨ Equip", "act_equip")],
        [btn("🔄 Faction", "act_switch"), btn("↻ Refresh", f"ref_rank_{tid}")],
        back_row("act_home", "‹ Menu"),
    ])
    return text, markup


async def build_wanted_poster_view(tid: str) -> tuple[str, InlineKeyboardMarkup]:
    """One Piece–inspired Wanted Poster displaying Bounty, Faction & Rank."""
    u = await rt().db.get_rank_snapshot(tid)
    lv = get_level_info(u["xp"])
    fac = get_faction_info(u.get("faction"))
    f_rank = get_faction_rank(u.get("faction"), lv["level"])
    guild_val = f"{u['guild_emoji']} {u['guild_name']}" if u.get("guild_name") else "Solo Rogue"
    text = (
        "╔══════════════════════╗\n"
        "║   ✦  <b>W A N T E D</b>  ✦   ║\n"
        "║     <i>DEAD OR ALIVE</i>    ║\n"
        "╠══════════════════════╣\n"
        f"  {wrap_frame(u['name'], u.get('equipped_frame'))}\n"
        f"  {fac['icon']} <b>{fac['name'].upper()}</b> · {esc(f_rank)}\n"
        f"  Title · {esc(get_display_title(u.get('equipped_title')))}\n"
        f"  Guild · {esc(guild_val)}\n"
        "╠══════════════════════╣\n"
        f"  <b>BOUNTY</b>  <code>{format_bounty(u['balance'])}</code>\n"
        f"  Lv.{lv['level']} · #{u['global_pos']} Global · {u['wins']}W/{u['losses']}L\n"
        f"  Boss DMG · <code>{fmt(u.get('boss_damage_total', 0))}</code>\n"
        "╚══════════════════════╝"
    )
    return text, kb([
        [btn("👤 Profile", "act_rank"), btn(f"🃏 My Cards ({u['card_total']})", "act_cards_ALL_0")],
        [btn("🔄 Switch Faction", "act_switch"), btn("‹ Menu", "act_home")],
    ])


def build_faction_switch_view(u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    cur = get_faction_info(u.get("faction"))
    now = time.time()
    last_sw = float(u.get("faction_switched_at") or 0)
    rem = max(0.0, CONFIG["FACTION_SWITCH_COOLDOWN_SEC"] - (now - last_sw)) if last_sw > 0 else 0.0
    cd_txt = f"<code>{format_cooldown(rem)}</code> left" if rem > 0 else "<b>Ready</b>"
    penalty = int(u["balance"] * CONFIG["FACTION_SWITCH_PENALTY"])
    blocks = [
        f"{FACTIONS[k]['icon']} <b>{FACTIONS[k]['name']}</b>{' (CURRENT)' if k == cur['key'] else ''}\n   <i>{FACTIONS[k]['motto']}</i>"
        for k in FACTION_ORDER
    ]
    text = (
        f"{header('🔄', 'Faction Allegiance')}\n{TOP_BAR}\n"
        f"├─ Current  · {cur['icon']} <b>{cur['name']}</b>\n"
        f"├─ Bounty   · <code>{format_bounty(u['balance'])}</code>\n"
        f"├─ Penalty  · <b>-10%</b> (<code>-{format_bounty(penalty)}</code>)\n"
        f"└─ Cooldown · {cd_txt} (24h)\n{MID_BAR}\n" + "\n\n".join(blocks)
    )
    rows = [[btn(f"{FACTIONS[k]['icon']} Choose {FACTIONS[k]['name']}", f"sw_sel_{k}")] for k in FACTION_ORDER if k != cur["key"]]
    rows.append(back_row("act_home", "‹ Back"))
    return text, kb(rows)


def build_faction_confirm_view(u: dict[str, Any], target_key: str) -> tuple[str, InlineKeyboardMarkup]:
    cur = get_faction_info(u.get("faction"))
    nxt = get_faction_info(target_key)
    penalty = int(u["balance"] * CONFIG["FACTION_SWITCH_PENALTY"])
    after_bal = max(0, int(u["balance"]) - penalty)
    text = (
        f"{header('⚠️', 'Confirm Faction Switch')}\n{TOP_BAR}\n"
        f"Switching: {cur['icon']} <b>{cur['name']}</b>  →  {nxt['icon']} <b>{nxt['name']}</b>\n{MID_BAR}\n"
        f"├─ Penalty (10%) · <code>-{format_bounty(penalty)}</code>\n"
        f"├─ After Switch  · <code>{format_bounty(after_bal)}</code>\n"
        f"└─ Cooldown      · <b>24 hours</b>\n{MID_BAR}\n"
        "<i>Are you certain you want to abandon your current banner?</i>"
    )
    return text, kb([
        [btn(f"✅ Confirm {nxt['name']}", f"sw_cfm_{target_key}")],
        [btn("✕ Cancel", "act_switch"), btn("‹ Menu", "act_home")],
    ])


async def build_wallet_view(tid: str) -> tuple[str, InlineKeyboardMarkup]:
    u = await rt().db.get_rank_snapshot(tid)
    vault = await rt().db.get_vault()
    text = (
        f"{header('💰', 'Wallet')}\n{TOP_BAR}\n"
        f"├─ User ID · <code>{esc(u['telegram_id'])}</code>\n"
        f"├─ Balance · <code>{format_bounty(u['balance'])}</code>\n"
        f"├─ Streak  · 🔥 <code>{u['checkin_streak']}</code>d ({'Claimed' if u['daily_checked_in'] else 'Ready'})\n"
        f"├─ Alerts  · {'ON' if u['notify_opt_in'] else 'OFF'}\n"
        f"└─ Vault   · <code>{format_bounty(vault)}</code>\n{MID_BAR}\n"
        f"▸ <b>Daily Attempts Left</b> <i>(resets in {get_time_until_midnight_ist()})</i>\n"
        f"├─ Dice    · <code>{max(0, CONFIG['DICE_DAILY_LIMIT'] - u['daily_dice_used'])}/{CONFIG['DICE_DAILY_LIMIT']}</code>\n"
        f"├─ Jackpot · <code>{max(0, CONFIG['JACKPOT_DAILY_LIMIT'] - u['daily_jackpot_used'])}/{CONFIG['JACKPOT_DAILY_LIMIT']}</code>\n"
        f"├─ Quiz    · <code>{max(0, CONFIG['QUIZ_DAILY_LIMIT'] - u['daily_quiz_used'])}/{CONFIG['QUIZ_DAILY_LIMIT']}</code>\n"
        f"└─ Attack  · <code>{max(0, CONFIG['ATTACK_DAILY_LIMIT'] - u['daily_attack_used'])}/{CONFIG['ATTACK_DAILY_LIMIT']}</code>"
    )
    return text, kb([
        [btn("🎁 Check In", "act_checkin"), btn("📜 History", "act_history")],
        [btn("🛡️ Guild", "act_guild"), btn(f"🔔 Alerts: {'ON' if u['notify_opt_in'] else 'OFF'}", "act_toggle_notify")],
        [btn("↻ Refresh", "act_bal"), btn("‹ Menu", "act_home")],
    ])


async def build_history_view(tid: str, name: str) -> tuple[str, InlineKeyboardMarkup]:
    rows = await rt().db.get_user_transactions(tid, limit=8)
    body = "<i>No transactions recorded yet.</i>" if not rows else "\n".join(
        f"{LEDGER_ICONS.get(r['kind'], '•')} <code>{('+$' + fmt(r['amount'])) if r['amount'] >= 0 else ('-$' + fmt(abs(r['amount'])))}</code> · {esc(r['note'])}\n   <i>{r['txn_ref']} · {r['created_at']}</i>"
        for r in rows
    )
    text = f"{header('📜', 'Transaction Ledger')}\n{TOP_BAR}\n<i>{esc(trim_name(name, 16))} · Last 8 SQLite entries</i>\n{MID_BAR}\n{body}"
    return text, kb([[btn("💰 Wallet", "act_bal"), btn("↻ Refresh", "act_history")], back_row("act_home")])


async def build_cards_view(target_id: str, owner_name: str, rarity: str = "ALL", page: int = 0, *, back_to: str = "act_home", cb_prefix: str = "act_cards") -> tuple[str, InlineKeyboardMarkup]:
    data = await rt().db.get_user_cards(target_id, rarity=rarity, page=page, per_page=6)
    if not data["rows"]:
        body = "<i>No cards match this filter yet. Win auctions via /auction or open crates in /store!</i>"
    else:
        body = "\n".join(
            f"{RARITY_SHORT.get(r['rarity'], '•')} <code>[{esc(r['card_id'])}]</code> <b>{esc(r['name'])}</b> ×<code>{r['quantity']}</code>\n"
            f"   <i>{esc(r['anime'])} · {esc(r['rarity'])}</i>"
            for r in data["rows"]
        )
    text = (
        f"{header('🃏', 'Card Collection')}\n{TOP_BAR}\n"
        f"Collector · <b>{esc(trim_name(owner_name, 16))}</b>\n"
        f"Filter · <b>{esc(rarity)}</b>  ·  Unique <code>{data['total_unique']}</code>  ·  Total <code>{data['total_qty']}</code>\n"
        f"{MID_BAR}\n{body}\n{MID_BAR}\n"
        f"<i>Page {data['page'] + 1}/{data['total_pages']} · Tap View buttons or /cardinfo &lt;ID&gt;</i>"
    )
    rows: list[list[InlineKeyboardButton]] = [
        [btn(f"{'• ' if rarity == 'ALL' else ''}All", f"{cb_prefix}_ALL_0"),
         btn(f"{'• ' if rarity == 'Rare' else ''}🔵 Rare", f"{cb_prefix}_Rare_0"),
         btn(f"{'• ' if rarity == 'Epic' else ''}🟣 Epic", f"{cb_prefix}_Epic_0")],
        [btn(f"{'• ' if rarity == 'Legendary' else ''}🟠 Legend", f"{cb_prefix}_Legendary_0"),
         btn(f"{'• ' if rarity == 'Mythic' else ''}♛ Mythic", f"{cb_prefix}_Mythic_0"),
         btn(f"{'• ' if rarity == 'Common' else ''}⚪ Common", f"{cb_prefix}_Common_0")],
    ]
    if data["rows"]:
        rows.append([btn(f"🔎 {r['card_id']}", f"cinfo_{r['card_id']}") for r in data["rows"][:3]])
        if len(data["rows"]) > 3:
            rows.append([btn(f"🔎 {r['card_id']}", f"cinfo_{r['card_id']}") for r in data["rows"][3:6]])
    if data["total_pages"] > 1:
        rows.append([
            btn("‹ Prev", f"{cb_prefix}_{rarity}_{(data['page'] - 1) % data['total_pages']}"),
            btn(f"{data['page'] + 1}/{data['total_pages']}", f"{cb_prefix}_{rarity}_{data['page']}"),
            btn("Next ›", f"{cb_prefix}_{rarity}_{(data['page'] + 1) % data['total_pages']}"),
        ])
    rows.append(back_row(back_to))
    return text, kb(rows)


def build_card_info_view(card: dict[str, Any], *, back_to: str = "act_cards_ALL_0") -> tuple[str, InlineKeyboardMarkup]:
    auc = card.get("active_auction")
    auc_txt = f"Live Lot <code>#{auc['id']}</code>" if auc else "No active auction"
    text = (
        f"{header('🃏', card['name'])}\n{TOP_BAR}\n"
        f"├─ Card ID · <code>{esc(card['card_id'])}</code>\n"
        f"├─ Rarity  · {format_card_rarity(card['rarity'])}\n"
        f"├─ Series  · {esc(card['anime'])}\n"
        f"├─ Supply  · <code>{card['total_supply']}</code> copies ({card['owner_count']} owners)\n"
        f"└─ Market  · {auc_txt}\n{MID_BAR}\n"
        f"<i>{esc(card.get('description') or 'Official Aniverse Arena collectible.')}</i>"
    )
    rows: list[list[InlineKeyboardButton]] = []
    if auc:
        rows.append([btn(f"🟠 Bid on Lot #{auc['id']}", f"auc_view_{auc['id']}")])
    rows.append([btn("‹ Back to Cards", back_to), btn("⌂ Menu", "act_home")])
    return text, kb(rows)


async def build_auction_hub_view(user_id: str) -> tuple[str, InlineKeyboardMarkup]:
    lots = await rt().db.get_open_auctions(limit=10)
    can_manage = await has_perm(user_id, "auction")
    if not lots:
        body = "<i>No live card auctions right now. Keep /notify ON for instant drop alerts!</i>"
    else:
        body = "\n\n".join(
            f"▸ Lot <code>#{l['id']}</code> · <b>{esc(l['card_name'])}</b> <code>[{esc(l['card_id'])}]</code>\n"
            f"   {format_card_rarity(l['card_rarity'])} · Bid <code>${fmt(l['current_bid'] or l['starting_bid'])}</code> · "
            f"<i>{format_duration_left(l['ends_at_ts'])}</i>"
            for l in lots
        )
    rows: list[list[InlineKeyboardButton]] = [
        [btn(f"🔨 #{l['id']} [{l['card_id']}] {trim_name(l['card_name'], 13)} · {format_bounty(l['current_bid'] or l['starting_bid'])}", f"auc_view_{l['id']}")]
        for l in lots[:6]
    ]
    if can_manage:
        rows.append([btn("📤 Upload New Auction (4-Step)", "wiz_start")])
    rows.append([btn("🃏 My Cards", "act_cards_ALL_0"), btn("↻ Refresh", "act_auction")])
    rows.append(back_row("act_home", "‹ Menu"))
    return f"{header('🔨', 'Live Auction Hall')}\n{TOP_BAR}\n{body}", kb(rows)


def build_store_home_view(u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    """STORE — 4 focused PRD categories: Titles, Frames, Auras, Boosters."""
    lv = get_level_info(u.get("xp", 0))
    text = (
        f"{header('🛍️', 'Store')}\n{TOP_BAR}\n"
        f"├─ Bounty · <code>{format_bounty(u['balance'])}</code>\n"
        f"├─ Level  · Lv.{lv['level']} <i>({fmt(lv['currentXp'])}/{fmt(lv['neededXp'])} XP)</i>\n"
        f"├─ Title  · {esc(get_display_title(u.get('equipped_title')))}\n"
        f"└─ Aura   · {esc(get_display_aura(u.get('equipped_aura')))}\n{MID_BAR}\n"
        "<i>Select one of the 4 core store categories:</i>"
    )
    kb_rows = [
        [btn("👑 Titles", "st_cat_titles"), btn("🖼️ Frames", "st_cat_frames")],
        [btn("✨ Auras", "st_cat_auras"), btn("⚡ Boosters", "st_cat_boosters")],
    ]
    try:
        if RT and RT.settings.is_owner(u["telegram_id"]):
            kb_rows.append([btn("➕ Add Store Item", "store_add_prompt")])
    except Exception:
        pass
    kb_rows.append([btn("🎒 Inventory", "act_inv"), btn("✨ Equip", "act_equip")])
    kb_rows.append([btn("‹ Menu", "act_home")])
    return text, kb(kb_rows)


def build_store_cat_view(cat_key: str, u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    cat = STORE_CATEGORIES.get(cat_key, STORE_CATEGORIES["titles"])
    items = get_store_items_for_category(cat_key)
    owned_titles = set(u.get("owned_titles", []))
    inv = u.get("inventory", {})
    rows: list[list[InlineKeyboardButton]] = []
    for it in items:
        iid = it["id"]
        if cat_key == "titles":
            tag = "ACTIVE" if u.get("equipped_title") == iid else ("OWNED" if iid in owned_titles else format_bounty(it["price"]))
        elif cat_key == "frames":
            tag = "ACTIVE" if u.get("equipped_frame") == iid else ("OWNED" if inv.get(iid, 0) > 0 else format_bounty(it["price"]))
        elif cat_key == "auras":
            tag = "ACTIVE" if u.get("equipped_aura") == iid else ("OWNED" if inv.get(iid, 0) > 0 else format_bounty(it["price"]))
        elif cat_key == "boosters":
            tag = f"+{it['xp_grant']} XP · {it.get('price_label', format_bounty(it['price']))}"
        else:
            tag = "OWNED" if inv.get(iid, 0) > 0 else format_bounty(it["price"])
        rows.append([btn(f"{it['emoji']} {it['name']} — {tag}", f"st_itm_{cat_key}_{iid}")])
    rows.append([btn("< Back", "st_home"), btn("↻ Refresh", f"st_cat_{cat_key}")])
    return f"{header(cat['icon'], cat['title'])}\n{TOP_BAR}\nBounty · <code>{format_bounty(u['balance'])}</code>\n<i>{esc(cat['subtitle'])}</i>", kb(rows)


def build_store_item_view(cat_key: str, item_id: str, u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    cat = STORE_CATEGORIES.get(cat_key, STORE_CATEGORIES["titles"])
    item = find_store_item(cat_key, item_id)
    if not item:
        return build_store_home_view(u)
    inv = u.get("inventory", {})
    qty = inv.get(item_id, 0)
    is_equippable = cat_key in ("titles", "frames", "auras")
    owned = (item_id in u.get("owned_titles", [])) if cat_key == "titles" else (qty > 0)
    equipped = (
        (cat_key == "titles" and u.get("equipped_title") == item_id)
        or (cat_key == "frames" and u.get("equipped_frame") == item_id)
        or (cat_key == "auras" and u.get("equipped_aura") == item_id)
    )
    price_txt = f"{format_bounty(item['price'])} ({item['price_label']})" if item.get("price_label") else format_bounty(item["price"])
    status = "Consumable XP Surge" if cat_key == "boosters" else ("Equipped" if equipped else ("Owned" if owned else "Locked"))
    text = (
        f"{header(item['emoji'], item['name'])}\n{TOP_BAR}\n"
        f"├─ Tier   · <code>{esc(item['tier'])}</code>\n"
        f"├─ Price  · <code>{price_txt}</code>\n"
        f"├─ Status · <b>{status}</b>\n"
        f"└─ Bounty · <code>{format_bounty(u['balance'])}</code>\n{MID_BAR}\n"
        f"<i>{esc(item['desc'])}</i>"
    )
    rows: list[list[InlineKeyboardButton]] = []
    if cat_key == "boosters":
        rows.append([btn(f"⚡ Buy +{item['xp_grant']} XP ({item.get('price_label', format_bounty(item['price']))})", f"st_cfm_boosters_{item_id}")])
    elif is_equippable and owned and equipped:
        rows.append([btn("✕ Unequip", f"inv_uneq_{cat_key}")])
    elif is_equippable and owned and not equipped:
        rows.append([btn("⟡ Equip Now", f"st_eq_{cat_key}_{item_id}")])
    elif not owned:
        rows.append([btn(f"✦ Purchase · {format_bounty(item['price'])}", f"st_cfm_{cat_key}_{item_id}")])
    rows.append([btn(f"‹ {cat['title']}", f"st_cat_{cat_key}"), btn("< Menu", "act_home")])
    return text, kb(rows)


def build_inventory_view(u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    """Inventory (/inv) with equip/unequip controls and direct Store button when empty."""
    owned_titles = u.get("owned_titles", [])
    inv = u.get("inventory", {})
    lines: list[str] = []
    rows: list[list[InlineKeyboardButton]] = []

    if owned_titles:
        lines.append("♛ <b>Titles</b>")
        for tid_code in owned_titles[:8]:
            it = find_store_item("titles", tid_code)
            if it:
                mark = " (ACTIVE)" if u.get("equipped_title") == tid_code else ""
                lines.append(f"  {it['emoji']} {esc(it['name'])}{mark}")

    owned_frames = [iid for iid, q in inv.items() if q > 0 and any(x["id"] == iid for x in STORE_ITEMS["frames"])]
    if owned_frames:
        lines.append("▣ <b>Frames</b>")
        for iid in owned_frames:
            it = find_store_item("frames", iid)
            if it:
                mark = " (ACTIVE)" if u.get("equipped_frame") == iid else ""
                lines.append(f"  {it['emoji']} {esc(it['name'])}{mark}")

    owned_auras = [iid for iid, q in inv.items() if q > 0 and any(x["id"] == iid for x in STORE_ITEMS["auras"])]
    if owned_auras:
        lines.append("⟡ <b>Auras</b>")
        for iid in owned_auras:
            it = find_store_item("auras", iid)
            if it:
                mark = " (ACTIVE)" if u.get("equipped_aura") == iid else ""
                lines.append(f"  {it['emoji']} {esc(it['name'])}{mark}")

    other_items = [(iid, q) for iid, q in inv.items() if q > 0 and iid not in owned_frames and iid not in owned_auras]
    if other_items:
        lines.append("◇ <b>Relics & Crates</b>")
        for iid, q in other_items[:8]:
            _, it = find_any_item(iid)
            if it:
                lines.append(f"  {it['emoji']} {esc(it['name'])} ×<code>{q}</code>")

    if not lines:
        text = (
            f"{header('🎒', 'Inventory')}\n{TOP_BAR}\n"
            "<i>Your inventory is empty right now.</i>\n\n"
            "Visit the <b>Store</b> to unlock Titles, Frames, Auras, and XP Boosters!"
        )
        return text, kb([[btn("🛍️ Open Store", "act_store")], back_row("act_home", "‹ Menu")])

    text = f"{header('🎒', 'Inventory')}\n{TOP_BAR}\n" + "\n".join(lines) + f"\n{MID_BAR}\n<i>Bounty · {format_bounty(u['balance'])}</i>"
    rows.append([btn("✨ Equip / Unequip", "act_equip"), btn("🛍️ Store", "act_store")])
    rows.append([btn("🃏 My Cards", "act_cards_ALL_0"), btn("‹ Menu", "act_home")])
    return text, kb(rows)


def build_equip_view(u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    owned_titles = u.get("owned_titles", [])
    inv = u.get("inventory", {})
    rows: list[list[InlineKeyboardButton]] = []
    for cat_key, col, label in (("titles", "equipped_title", "Title"), ("frames", "equipped_frame", "Frame"), ("auras", "equipped_aura", "Aura")):
        cur = u.get(col)
        if cur:
            it = find_store_item(cat_key, cur)
            rows.append([btn(f"✕ Unequip {label}: {it['name'] if it else cur}", f"inv_uneq_{cat_key}")])
        pool = owned_titles if cat_key == "titles" else [it["id"] for it in STORE_ITEMS[cat_key] if inv.get(it["id"], 0) > 0]
        for iid in pool[:4]:
            if iid == cur:
                continue
            it = find_store_item(cat_key, iid)
            if it:
                rows.append([btn(f"✨ Equip {label}: {it['name']}", f"inv_eq_{cat_key}_{iid}")])

    if not rows:
        return (
            f"{header('✨', 'Equip')}\n{TOP_BAR}\n<i>You do not own any equippable Titles, Frames, or Auras yet.</i>",
            kb([[btn("🛍️ Open Store", "act_store")], back_row("act_home", "‹ Menu")]),
        )
    text = (
        f"{header('✨', 'Equip')}\n{TOP_BAR}\n"
        f"├─ Title · {esc(get_display_title(u.get('equipped_title')))}\n"
        f"├─ Frame · {esc(u.get('equipped_frame') or 'Default')}\n"
        f"└─ Aura  · {esc(get_display_aura(u.get('equipped_aura')))}"
    )
    rows.append([btn("🎒 Inventory", "act_inv"), btn("‹ Menu", "act_home")])
    return text, kb(rows)


async def build_games_hub_view(u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    boss = await rt().db.get_active_boss()
    hp_bar = build_progress_bar(boss["current_hp"], boss["max_hp"], width=8)
    text = (
        f"{header('⚔', 'Games & World Boss')}\n{TOP_BAR}\n"
        f"Bounty · <code>{format_bounty(u['balance'])}</code>\n"
        f"Boss · {boss['icon']} <b>{esc(boss['name'])}</b>\n"
        f"  {hp_bar} <code>{fmt(boss['current_hp'])}/{fmt(boss['max_hp'])}</code>\n{MID_BAR}\n"
        "<i>Pick a mode below — every game supports button controls:</i>"
    )
    return text, kb([
        [btn("💣 Mine / Bid", "gm_mine"), btn("🎯 Quiz", "gm_quiz")],
        [btn("🏹 Hunt", "gm_hunt"), btn("🏝️ Lost Island", "gm_lost")],
        [btn("🎲 Dice", "gm_dice"), btn("🎰 Slots", "gm_slots")],
        [btn("🎡 Roulette", "gm_roulette"), btn("🗿 Poneglyph", "gm_poneglyph")],
        [btn("🔤 WordGrid", "gm_wordgrid"), btn("👹 Strike Boss", "boss_view")],
        [btn("🏆 Boss Ranks", "lb_p_5"), btn("‹ Menu", "act_home")],
    ])


def build_mine_picker_view(u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        f"{header('💣', 'Mines / Bid · Setup')}\n{TOP_BAR}\n"
        f"Bounty · <code>{format_bounty(u['balance'])}</code>\n"
        "Choose difficulty & stake:\n"
        "├─ 🟢 SAFE  (1 bomb · +0.3×/gem)\n"
        "├─ 🟡 RISK  (2 bombs · +0.6×/gem)\n"
        "└─ 🔥 BLAZE (3 bombs · +1.0×/gem)"
    )
    return text, kb([
        [btn("🟢 SAFE 1k", "mp_easy_1000"), btn("🟢 SAFE 5k", "mp_easy_5000"), btn("🟢 SAFE 10k", "mp_easy_10000")],
        [btn("🟡 RISK 5k", "mp_medium_5000"), btn("🟡 RISK 10k", "mp_medium_10000"), btn("🟡 RISK 25k", "mp_medium_25000")],
        [btn("🔥 BLAZE 5k", "mp_hard_5000"), btn("🔥 BLAZE 25k", "mp_hard_25000"), btn("🔥 BLAZE 50k", "mp_hard_50000")],
        [btn("‹ Back", "act_games"), btn("‹ Menu", "act_home")],
    ])


def build_quiz_picker_view(u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    left = max(0, CONFIG["QUIZ_DAILY_LIMIT"] - int(u.get("daily_quiz_used", 0)))
    text = (
        f"{header('🎯', 'Anime Quiz · Setup')}\n{TOP_BAR}\n"
        f"Bounty · <code>{format_bounty(u['balance'])}</code>  ·  Left <code>{left}/{CONFIG['QUIZ_DAILY_LIMIT']}</code>\n"
        "Pick difficulty & stake:\n"
        "├─ 🟢 EASY (2×) · 🟡 MEDIUM (3×) · 🔴 HARD (4×)\n"
        "└─ <i>Rule: Only the player who starts a quiz can answer it.</i>"
    )
    return text, kb([
        [btn("🟢 EASY 1k", "qp_easy_1000"), btn("🟢 EASY 5k", "qp_easy_5000"), btn("🟢 EASY 10k", "qp_easy_10000")],
        [btn("🟡 MED 5k", "qp_medium_5000"), btn("🟡 MED 10k", "qp_medium_10000"), btn("🟡 MED 25k", "qp_medium_25000")],
        [btn("🔴 HARD 5k", "qp_hard_5000"), btn("🔴 HARD 10k", "qp_hard_10000"), btn("🔴 HARD 25k", "qp_hard_25000")],
        [btn("‹ Back", "act_games"), btn("‹ Menu", "act_home")],
    ])


def build_dice_picker_view(u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    left = max(0, CONFIG["DICE_DAILY_LIMIT"] - int(u.get("daily_dice_used", 0)))
    text = (
        f"{header('🎲', 'Dice Wager · Setup')}\n{TOP_BAR}\n"
        f"Bounty · <code>{format_bounty(u['balance'])}</code>  ·  Left <code>{left}/{CONFIG['DICE_DAILY_LIMIT']}</code>\n"
        "<i>Pick a stake to roll 1×–6× multiplier:</i>"
    )
    return text, kb([
        [btn("🎲 1k", "dp_1000"), btn("🎲 5k", "dp_5000"), btn("🎲 10k", "dp_10000")],
        [btn("🎲 25k", "dp_25000"), btn("🎲 50k", "dp_50000"), btn("🎲 100k", "dp_100000")],
        [btn("‹ Back", "act_games"), btn("‹ Menu", "act_home")],
    ])


def build_slots_picker_view(u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    left = max(0, CONFIG["SLOTS_DAILY_LIMIT"] - int(u.get("daily_slots_used", 0)))
    text = (
        f"{header('🎰', 'Grand Line Slots')}\n{TOP_BAR}\n"
        f"Bounty · <code>{format_bounty(u['balance'])}</code>  ·  Left <code>{left}/{CONFIG['SLOTS_DAILY_LIMIT']}</code>\n"
        "3/3 match = <b>5×</b>  ·  2/3 match = <b>2×</b>"
    )
    return text, kb([
        [btn("🎰 Spin 1k", "sl_1000"), btn("🎰 Spin 5k", "sl_5000"), btn("🎰 Spin 10k", "sl_10000")],
        [btn("🎰 Spin 25k", "sl_25000"), btn("🎰 Spin 50k", "sl_50000")],
        [btn("‹ Back", "act_games"), btn("‹ Menu", "act_home")],
    ])


def build_roulette_picker_view(u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    left = max(0, CONFIG["ROULETTE_DAILY_LIMIT"] - int(u.get("daily_roulette_used", 0)))
    text = (
        f"{header('🎡', 'Crimson Roulette')}\n{TOP_BAR}\n"
        f"Bounty · <code>{format_bounty(u['balance'])}</code>  ·  Left <code>{left}/{CONFIG['ROULETTE_DAILY_LIMIT']}</code>\n"
        "Crimson (2×) · Obsidian (2×) · Gold Zero (10×)"
    )
    return text, kb([
        [btn("🔴 Crimson 5k", "rl_red_5000"), btn("⚫ Obsidian 5k", "rl_black_5000"), btn("🟡 Gold 5k", "rl_gold_5000")],
        [btn("🔴 Crimson 25k", "rl_red_25000"), btn("⚫ Obsidian 25k", "rl_black_25000"), btn("🟡 Gold 10k", "rl_gold_10000")],
        [btn("‹ Back", "act_games"), btn("‹ Menu", "act_home")],
    ])


def build_boss_view(boss: dict[str, Any], u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    now = time.time()
    last = float(u.get("last_boss_at") or 0)
    rem = max(0.0, CONFIG["BOSS_COOLDOWN_SEC"] - (now - last)) if last > 0 else 0.0
    cd_txt = f"<code>{format_cooldown(rem)}</code>" if rem > 0 else "<b>READY</b>"
    text = (
        f"{header(boss['icon'], boss['name'])}\n{TOP_BAR}\n"
        f"HP · {build_progress_bar(boss['current_hp'], boss['max_hp'], width=10)}\n"
        f"     <code>{fmt(boss['current_hp'])} / {fmt(boss['max_hp'])}</code>\n{MID_BAR}\n"
        f"├─ Your Total DMG · <code>{fmt(u.get('boss_damage_total', 0))}</code>\n"
        f"├─ Attack Status  · {cd_txt} (10m cd)\n"
        f"└─ KO Bonus       · <code>+฿15,000</code> + <code>+80 XP</code>"
    )
    return text, kb([
        [btn("⚔️ Strike Boss!", "boss_hit")],
        [btn("🏆 Boss Rankings", "lb_p_5"), btn("↻ Refresh", "boss_view")],
        [btn("‹ Back", "act_games"), btn("‹ Menu", "act_home")],
    ])


def build_ttt_board_view(game: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    sym = {0: "·", 1: "✕", 2: "◯"}
    turn_name = game["p1Name"] if game["turn"] == 1 else game["p2Name"]
    status = f"Winner · <b>{esc(game['winner'])}</b>" if game.get("winner") else (
        "<b>Draw!</b>" if game.get("draw") else f"Turn · <b>{esc(trim_name(turn_name, 14))}</b> ({sym[game['turn']]})"
    )
    text = (
        f"{header('▣', 'Tic-Tac-Toe Attack')}\n{TOP_BAR}\n"
        f"✕ {esc(trim_name(game['p1Name'], 12))}  vs  ◯ {esc(trim_name(game['p2Name'], 12))}\n"
        f"{status}"
    )
    rows = [
        [btn(sym[game["board"][r * 3 + c]], f"ttt_m_{game['id']}_{r * 3 + c}") for c in range(3)]
        for r in range(3)
    ]
    return text, kb(rows)


async def build_leaderboard_view(page_num: int, caller_id: str | None) -> tuple[str, InlineKeyboardMarkup]:
    """5-page Leaderboard: Rich, Guilds, Level, Top 3 By Title, and Boss Rankings."""
    page = page_num if page_num in (1, 2, 3, 4, 5) else 1
    data = await rt().db.get_leaderboard(page, caller_id)
    prev_p = 5 if page == 1 else page - 1
    next_p = 1 if page == 5 else page + 1
    markup = kb([
        [
            btn(f"{'• ' if page == 1 else ''}💰 Rich", "lb_p_1"),
            btn(f"{'• ' if page == 2 else ''}🛡️ Guild", "lb_p_2"),
            btn(f"{'• ' if page == 3 else ''}⚡ Lv", "lb_p_3"),
            btn(f"{'• ' if page == 4 else ''}👑 Titles", "lb_p_4"),
            btn(f"{'• ' if page == 5 else ''}👹 Boss", "lb_p_5"),
        ],
        [btn("‹ Prev", f"lb_p_{prev_p}"), btn(f"Page {page}/5", f"lb_p_{page}"), btn("Next ›", f"lb_p_{next_p}")],
        back_row("act_home", "‹ Menu"),
    ])
    ts = get_timestamp_ist()
    if page == 1:
        lines = [f"{rank_badge(i)} <b>{esc(format_lb_name(r.get('username'), r.get('name'), 16))}</b> · <code>{format_bounty(r['balance'])}</code>" for i, r in enumerate(data["rows"])] or ["<i>No players yet.</i>"]
        text = f"{header('◈', 'Highest Bounty · 1/5')}\n{TOP_BAR}\n" + "\n".join(lines) + f"\n{MID_BAR}\nYour Rank · #{data['my_pos'] or '—'} / {data['total_users']} (<code>{format_bounty(data['my_val'])}</code>)\nVault · <code>{format_bounty(data['vault'])}</code>\n<i>{ts}</i>"
    elif page == 2:
        lines = [
            f"{rank_badge(i)} {r['emoji']} <b>{esc(trim_name(r['name'], 14))}</b> <i>({find_guild_title(r['guild_title_id'])['name']})</i>\n   {r['member_count']}/{CONFIG['GUILD_MAX_MEMBERS']} members · <code>{format_bounty(r['combined_balance'])}</code>"
            for i, r in enumerate(data["rows"])
        ] or ["<i>No guilds founded yet.</i>"]
        text = f"{header('⛨', 'Top Guilds · 2/5')}\n{TOP_BAR}\n" + "\n".join(lines) + f"\n{MID_BAR}\nYour Guild · {'#' + str(data['my_pos']) + ' / ' + str(data['total_guilds']) if data['my_pos'] else 'None'}\n<i>{ts}</i>"
    elif page == 3:
        lines = [f"{rank_badge(i)} <b>{esc(format_lb_name(r.get('username'), r.get('name'), 16))}</b> · <b>Lv.{get_level_info(r['xp'])['level']}</b> <i>({fmt(r['xp'])} XP)</i>" for i, r in enumerate(data["rows"])] or ["<i>No players yet.</i>"]
        text = f"{header('⚡', 'Level Leaders · 3/5')}\n{TOP_BAR}\n" + "\n".join(lines) + f"\n{MID_BAR}\nYour Rank · #{data['my_pos'] or '—'} / {data['total_users']} (<code>{fmt(data['my_val'])} XP</code>)\n<i>{ts}</i>"
    elif page == 4:
        blocks: list[str] = []
        for sec in data["sections"]:
            t = sec["title"]
            holders = sec["holders"]
            if not holders:
                h_lines = ["  <i>No title holders yet.</i>"]
            else:
                h_lines = [f"  {rank_badge(i)} <b>{esc(format_lb_name(h.get('username'), h.get('name'), 16))}</b> · <code>{format_bounty(h['balance'])}</code>" for i, h in enumerate(holders)]
            blocks.append(f"⬡ {t['emoji']} <b>{esc(t['name'])}</b>\n" + "\n".join(h_lines))
        text = f"{header('♛', 'Top 3 By Title · 4/5')}\n{TOP_BAR}\n" + f"\n{MID_BAR}\n".join(blocks) + f"\n{MID_BAR}\n<i>Vault · {format_bounty(data['vault'])}  ·  {ts}</i>"
    else:
        boss = data.get("boss")
        boss_hdr = f"Active Boss · {boss['icon']} <b>{esc(boss['name'])}</b> ({fmt(boss['current_hp'])} HP)\n{MID_BAR}\n" if boss else ""
        lines = [
            f"{rank_badge(i)} {get_faction_info(r.get('faction'))['icon']} <b>{esc(format_lb_name(r.get('username'), r.get('name'), 16))}</b> · <code>{fmt(r['boss_damage_total'])} DMG</code>"
            for i, r in enumerate(data["rows"])
        ] or ["<i>No boss strikes logged yet. Use /boss!</i>"]
        text = f"{header('⚔', 'Boss Raid Rankings · 5/5')}\n{TOP_BAR}\n{boss_hdr}" + "\n".join(lines) + f"\n{MID_BAR}\nYour DMG · #{data['my_pos'] or '—'} (<code>{fmt(data['my_val'])} DMG</code>)\n<i>{ts}</i>"
    return text, markup


def build_guide_view(page_num: int = 1) -> tuple[str, InlineKeyboardMarkup]:
    page = page_num if page_num in (1, 2, 3, 4) else 1
    markup = kb([
        [btn(f"{'• ' if page == 1 else ''}Start", "gd_p_1"), btn(f"{'• ' if page == 2 else ''}Games", "gd_p_2"),
         btn(f"{'• ' if page == 3 else ''}Cards", "gd_p_3"), btn(f"{'• ' if page == 4 else ''}Guilds", "gd_p_4")],
        [btn("‹ Prev", f"gd_p_{4 if page == 1 else page - 1}"), btn("Next ›", f"gd_p_{1 if page == 4 else page + 1}")],
        back_row("act_home"),
    ])
    pages = {
        1: (
            f"{header('📖', 'Guide · Quick Start')}\n{TOP_BAR}\n"
            "▸ <code>/checkin</code> (<code>/daily</code>) — $1,000 + streak bonus (+$100/day)\n"
            "▸ <code>/bal</code> — balance, streak & daily quotas\n"
            "▸ <code>/history</code> — inspect your verified SQLite ledger\n"
            "▸ <code>/notify</code> — toggle live auction DM alerts"
        ),
        2: (
            f"{header('🎲', 'Guide · Arena Games')}\n{TOP_BAR}\n"
            f"▸ <code>/dice 1000</code> — 1x–6x multiplier ({CONFIG['DICE_DAILY_LIMIT']}/day)\n"
            f"▸ <code>/jackpot</code> — 3/3 = $50k · 2/3 = $20k ({CONFIG['JACKPOT_DAILY_LIMIT']}/day)\n"
            f"▸ <code>/quiz [easy|medium|hard] [bet]</code> — 2x / 3x / 4x\n"
            f"▸ <code>/bid [bet] [easy|medium|hard]</code> — 3×3 Mines ($1k–$100k)\n"
            "▸ <code>/attack @user</code> — 5-round attack, winner steals 25%"
        ),
        3: (
            f"{header('🃏', 'Guide · Cards & Auctions')}\n{TOP_BAR}\n"
            "▸ <code>/cards</code> (<code>/mycards</code>) — filter & browse your collection\n"
            "▸ <code>/cardinfo A1</code> — card specs, supply & artwork\n"
            "▸ <code>/auction</code> — browse & bid on active lots with escrow\n"
            "▸ <code>/bidcard &lt;lot&gt; &lt;amount&gt;</code> — quick manual bid\n"
            "▸ <code>/store</code> — open Mystery Crates for exclusive drops\n"
            "▸ <code>/trade</code> — player card trading (Coming Soon)"
        ),
        4: (
            f"{header('🛡️', 'Guide · Guilds & Rules')}\n{TOP_BAR}\n"
            f"▸ <code>/transfer @user [amount]</code> — 5% tax to global vault\n"
            f"▸ <code>/guild create Name</code> — ${fmt(CONFIG['GUILD_CREATE_COST'])}, max {CONFIG['GUILD_MAX_MEMBERS']} members\n"
            "▸ Manage roles, invites & guild titles inside bot DM\n"
            "▸ Daily limits reset <b>12:00 AM IST</b> · Weekly: <b>Mon IST</b>"
        ),
    }
    return pages[page], markup


def build_guild_panel_view(g: dict[str, Any], actor_id: str) -> tuple[str, InlineKeyboardMarkup]:
    members = g["members"]
    total_bal = sum(int(m["balance"]) for m in members)
    lv = get_level_info(sum(int(m["xp"]) for m in members))
    gt = find_guild_title(g["guild_title_id"])
    role_map = {"leader": "👑 Leader", "vice": "⚡ Vice", "member": "🛡️ Member"}
    actor_role = next((m["role"] for m in members if m["telegram_id"] == actor_id), "member")
    roster = "\n".join(
        f"{i + 1}. {role_map[m['role']]} <b>{esc(trim_name(m['name'], 14))}</b> · <code>${fmt(m['balance'])}</code>"
        for i, m in enumerate(members)
    ) or "<i>No members</i>"
    gid = g["id"]
    text = (
        f"{header(g['emoji'], g['name'])}\n{TOP_BAR}\n"
        f"├─ Title   · {gt['emoji']} <b>{gt['name']}</b> · Lv.{lv['level']}\n"
        f"├─ Role    · {role_map[actor_role]}\n"
        f"├─ Roster  · <code>{len(members)}/{CONFIG['GUILD_MAX_MEMBERS']}</code>\n"
        f"└─ Wealth  · <code>${fmt(total_bal)}</code>\n{MID_BAR}\n{roster}\n{MID_BAR}\n"
        "<i>Invite players with</i> <code>/guild invite @user</code>"
    )
    rows = [[btn("🏅 Guild Titles", f"gld_titles_{gid}")]]
    if actor_role == "leader":
        rows.append([btn("⚙ Manage Roles", f"gld_roles_{gid}_0"), btn("✕ Disband", f"gld_disband_{gid}")])
    else:
        rows.append([btn("✕ Leave Guild", f"gld_leave_{gid}")])
    rows.append([btn("↻ Refresh", f"gld_panel_{gid}"), btn("‹ Menu", "act_home")])
    return text, kb(rows)


def build_guild_titles_view(g: dict[str, Any], actor_id: str) -> tuple[str, InlineKeyboardMarkup]:
    is_leader = g["leader_id"] == actor_id
    owned, cur = set(g["owned_titles"]), g["guild_title_id"]
    lines = [
        f"{t['emoji']} <b>{t['name']}</b> · <code>${fmt(t['price'])}</code> · <b>{'EQUIPPED' if cur == t['id'] else ('OWNED' if t['id'] in owned else 'LOCKED')}</b>"
        for t in GUILD_TITLES
    ]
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
                    pair.append(btn(f"✦ Buy {t['emoji']} {format_bounty(t['price'])}", f"gld_buytitle_{g['id']}_{t['id']}"))
            rows.append(pair)
    rows.append(back_row(f"gld_panel_{g['id']}", "‹ Back to Guild"))
    return f"{header('🏅', 'Guild Titles')}\n{TOP_BAR}\n" + "\n".join(lines), kb(rows)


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
                btn("↓ Demote" if m["role"] == "vice" else "⚡ Vice", f"gld_vice_{g['id']}_{m['telegram_id']}_{p}"),
                btn(f"👑 {short}", f"gld_lead_{g['id']}_{m['telegram_id']}"),
                btn("✕ Kick", f"gld_kick_{g['id']}_{m['telegram_id']}_{p}"),
            ])
    if total_pages > 1:
        rows.append([btn("‹ Prev", f"gld_roles_{g['id']}_{(p - 1) % total_pages}"), btn("Next ›", f"gld_roles_{g['id']}_{(p + 1) % total_pages}")])
    rows.append(back_row(f"gld_panel_{g['id']}", "‹ Back to Guild"))
    return f"{header('⚙️', 'Manage Roles')}\n{TOP_BAR}\n<i>{esc(g['name'])} · Page {p + 1}/{total_pages}</i>", kb(rows)


def build_mine_board(game: dict[str, Any], reveal: bool = False) -> tuple[str, InlineKeyboardMarkup]:
    mult, payout = calc_bid_multiplier(game), calc_bid_payout(game)
    text = (
        f"{header('💣', 'Mines · ' + game['modeLabel'])}\n{TOP_BAR}\n"
        f"Player · <b>{esc(trim_name(game['name'], 14))}</b> · <code>{len(game['bombs'])}</code> bombs\n"
        f"Cleared · <code>{len(game['opened'])}/{game['safeTotal']}</code> gems\n"
        f"Stake · <code>${fmt(game['bet'])}</code>  ·  Mult · <b>{mult:.1f}×</b>  ·  Cashout · <b>${fmt(payout)}</b>"
    )
    rows: list[list[InlineKeyboardButton]] = [
        [btn("💎" if (r * 3 + c) in game["opened"] else ("💥" if reveal and (r * 3 + c) in game["bombs"] else "⬜"), f"bid_c_{game['id']}_{r * 3 + c}") for c in range(3)]
        for r in range(3)
    ]
    if not reveal:
        rows.append([btn(f"✦ Cash Out · {format_bounty(payout)}", f"bid_out_{game['id']}")])
    return text, kb(rows)


def build_attack_board(duel: dict[str, Any]) -> str:
    is_ot = duel["round"] > 5
    p1_s, p2_s = esc(trim_name(duel["p1Name"], 11)), esc(trim_name(duel["p2Name"], 11))
    title = header("⚡", f"Overtime R{duel['round']}") if is_ot else header("⚔️", f"Attack Round {duel['round']}/5")
    hist = list(duel["history"])
    if duel["turn"] == 2 and duel["p1Roll"] is not None:
        hist.append(f"<code>R{duel['round']}</code> · <b>{duel['p1Roll']}</b> vs …")
    log_txt = "\n".join(hist[-8:]) if hist else "<i>Waiting for first roll…</i>"
    turn_name = p1_s if duel["turn"] == 1 else p2_s
    return (
        f"{title}\n{TOP_BAR}\n"
        f"<b>{p1_s}</b> <code>[{duel['p1Score']}]</code>  vs  <code>[{duel['p2Score']}]</code> <b>{p2_s}</b>\n"
        f"{MID_BAR}\n{log_txt}\n{MID_BAR}\n"
        f"Pot · <code>${fmt(duel['p1Stake'] + duel['p2Stake'])}</code>  ·  Turn · <b>{turn_name}</b>"
    )


async def build_admin_home_view(user_id: str) -> tuple[str, InlineKeyboardMarkup]:
    is_owner = rt().settings.is_owner(user_id)
    chat_id = await rt().db.get_auction_chat_id() or "Not configured"
    notify_on = await rt().db.get_notify_enabled()
    stats = await rt().db.get_admin_stats()
    text = (
        f"{header('⚙️', 'Admin Control Panel')}\n{TOP_BAR}\n"
        f"├─ Role        · {'OWNER (Full Access)' if is_owner else 'Authorized Staff'}\n"
        f"├─ Players     · <code>{stats['users']:,}</code>  ·  Live Lots · <code>{stats['open_auctions']}</code>\n"
        f"├─ Admins      · <code>{stats['admins']}</code>\n"
        f"├─ Auction Chat· <code>{esc(chat_id)}</code>\n"
        f"└─ Auto-Alerts · <b>{'ON' if notify_on else 'OFF'}</b>"
    )
    rows: list[list[InlineKeyboardButton]] = []
    if is_owner or await has_perm(user_id, "auction"):
        rows.append([btn("📤 Upload Auction Card", "wiz_start"), btn("🔨 Manage Lots", "adm_lots")])
    if is_owner:
        rows.append([btn("💰 Add Balance (Owner)", "adm_addbal"), btn("👮 Manage Admins", "adm_admins")])
        rows.append([btn("📢 Set Auction Chat", "adm_setchat"), btn(f"🔔 Alerts: {'ON' if notify_on else 'OFF'}", "adm_tognotify")])
    if is_owner or await has_perm(user_id, "notify"):
        rows.append([btn("📨 Broadcast Alert", "adm_broadcast")])
    if is_owner or await has_perm(user_id, "stats"):
        rows.append([btn("📊 SQLite Stats", "adm_stats")])
    rows.append(back_row("act_home", "‹ Back to Menu"))
    return text, kb(rows)


async def build_admin_list_view() -> tuple[str, InlineKeyboardMarkup]:
    admins = await rt().db.list_admins()
    if not admins:
        body = "<i>No extra bot admins configured. Owners listed in OWNER_ID always have full control.</i>"
    else:
        body = "\n".join(
            f"▸ <b>{esc(trim_name(a['name'], 14))}</b> <code>{a['telegram_id']}</code>\n"
            f"   " + " · ".join(f"{'◆' if a[f'perm_{p}'] else '◇'}{p}" for p in ADMIN_PERMS)
            for a in admins
        )
    rows = [[btn(f"Configure {trim_name(a['name'], 14)}", f"adm_edit_{a['telegram_id']}")] for a in admins[:10]]
    rows.append([btn("✦ Add Admin (ID / @user)", "adm_addprompt")])
    rows.append(back_row("adm_home", "‹ Back to Admin"))
    return f"{header('⛨', 'Bot Admins & Permissions')}\n{TOP_BAR}\n{body}", kb(rows)


def build_admin_detail_view(admin: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    tid = admin["telegram_id"]
    uname = f"@{esc(admin['username'])}" if admin.get("username") else "No username"
    text = (
        f"{header('⛨', admin['name'])}\n{TOP_BAR}\n"
        f"├─ ID   · <code>{tid}</code>\n"
        f"└─ User · {uname}\n{MID_BAR}\n"
        "<i>Tap a permission below to toggle access live:</i>"
    )
    rows = [
        [btn(f"{'◆' if admin['perm_auction'] else '◇'} auction", f"adm_perm_{tid}_auction"),
         btn(f"{'◆' if admin['perm_gift'] else '◇'} gift", f"adm_perm_{tid}_gift")],
        [btn(f"{'◆' if admin['perm_notify'] else '◇'} notify", f"adm_perm_{tid}_notify"),
         btn(f"{'◆' if admin['perm_stats'] else '◇'} stats", f"adm_perm_{tid}_stats")],
        [btn("✕ Remove Admin", f"adm_del_{tid}")],
        back_row("adm_admins", "‹ Back to Admins"),
    ]
    return text, kb(rows)


def build_wizard_step_view(wiz: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    step = wiz["step"]
    if step == 1:
        text = (
            f"{header('📤', 'Auction Wizard · Step 1/4')}\n{TOP_BAR}\n"
            "Send the <b>card artwork photo</b> directly in this chat.\n\n"
            "<i>Tip: Use a crisp portrait or square image for best display in the auction channel.</i>"
        )
        return text, kb([[btn("✕ Cancel Upload", "wiz_cancel")]])
    if step == 2:
        text = (
            f"{header('📝', 'Auction Wizard · Step 2/4')}\n{TOP_BAR}\n"
            "Photo saved ✅\n\n"
            "Now send the <b>card name</b> (optional anime/series after <code>|</code>):\n"
            "Example: <code>Crimson Ronin | Blade Saga</code>"
        )
        return text, kb([[btn("‹ Back", "wiz_back_1"), btn("✕ Cancel", "wiz_cancel")]])
    if step == 3:
        text = (
            f"{header('🔖', 'Auction Wizard · Step 3/4')}\n{TOP_BAR}\n"
            f"Name · <b>{esc(wiz['name'])}</b> ({esc(wiz['anime'])})\n\n"
            "Now send the unique <b>Card ID</b> (letters/numbers, 1–12 chars):\n"
            "Example: <code>A1</code> or <code>EV09</code>"
        )
        return text, kb([[btn("‹ Back", "wiz_back_2"), btn("✕ Cancel", "wiz_cancel")]])
    if step == 4:
        rarity = wiz.get("rarity") or "Epic"
        dur_key = wiz.get("duration_key") or "6h"
        start_bid = int(wiz.get("starting_bid") or 10_000)
        text = (
            f"{header('💎', 'Auction Wizard · Step 4/4')}\n{TOP_BAR}\n"
            f"├─ Card     · <b>{esc(wiz['name'])}</b> <code>[{esc(wiz['card_id'])}]</code>\n"
            f"├─ Rarity   · {format_card_rarity(rarity)}\n"
            f"├─ Start Bid· <code>${fmt(start_bid)}</code>\n"
            f"└─ Duration · <b>{DURATION_PRESETS[dur_key][0]}</b>\n{MID_BAR}\n"
            "Select a rarity & duration below, or type a custom starting bid (e.g. <code>25000</code>), then tap <b>Preview</b>."
        )
        rows = [
            [btn(f"{'• ' if rarity == r else ''}{RARITY_SHORT[r]} {r}", f"wiz_rar_{r}") for r in AUCTION_RARITIES[:2]],
            [btn(f"{'• ' if rarity == r else ''}{RARITY_SHORT[r]} {r}", f"wiz_rar_{r}") for r in AUCTION_RARITIES[2:]],
            [btn(f"{'• ' if dur_key == k else ''}{DURATION_PRESETS[k][0]}", f"wiz_dur_{k}") for k in ("1h", "6h", "24h", "0")],
            [btn("🔵 Preview Lot", "wiz_preview")],
            [btn("‹ Back", "wiz_back_3"), btn("✕ Cancel", "wiz_cancel")],
        ]
        return text, kb(rows)

    dur_label = DURATION_PRESETS[wiz.get("duration_key", "6h")][0]
    text = (
        f"{header('👁️', 'Auction Preview')}\n{MID_BAR}\n"
        f"⬡ <b>{esc(wiz['name'])}</b>  <code>[{esc(wiz['card_id'])}]</code>\n"
        f"├─ Rarity    · {format_card_rarity(wiz['rarity'])}\n"
        f"├─ Series    · {esc(wiz['anime'])}\n"
        f"├─ Start Bid · <code>${fmt(wiz['starting_bid'])}</code>\n"
        f"└─ Duration  · <b>{dur_label}</b>\n{MID_BAR}\n"
        "<i>Publishing stores the card in SQLite, auto-posts it to AUCTION_CHAT_ID, and notifies opted-in players.</i>"
    )
    return text, kb([
        [btn("✦ Publish Auction", "wiz_publish")],
        [btn("‹ Back to Edit", "wiz_back_4"), btn("✕ Cancel", "wiz_cancel")],
    ])


# ============================================================================
# 8. COMMAND HANDLERS & MESSAGE ROUTER
# ============================================================================

async def send_rank_card(update: Update, context: ContextTypes.DEFAULT_TYPE, target_tg: TgUser) -> None:
    """Send profile card (uses photo if available, falls back cleanly to text)."""
    await rt().db.get_user(target_tg)
    text, markup = await build_rank_view(str(target_tg.id))
    chat = update.effective_chat
    if chat is None:
        return
    try:
        photos = await context.bot.get_user_profile_photos(target_tg.id, limit=1)
        if photos.total_count > 0 and photos.photos:
            file_id = photos.photos[0][-1].file_id
            msg = update.effective_message
            reply_id = msg.message_id if (msg and chat.type != ChatType.PRIVATE) else None
            await with_retry(
                lambda: context.bot.send_photo(
                    chat_id=chat.id,
                    photo=file_id,
                    caption=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                    reply_to_message_id=reply_id,
                )
            )
            return
    except Exception:
        pass
    await safe_reply(update, context, text, markup)


async def send_card_info_msg(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    raw_card_id: str,
    *,
    back_to: str = "act_cards_ALL_0",
) -> None:
    """Send card details with artwork photo when stored in SQLite."""
    cid = normalize_card_id(raw_card_id)
    if not cid:
        await safe_reply(update, context, "⚠️ Invalid Card ID. Example: <code>/cardinfo A1</code>", kb([back_row(back_to)]))
        return
    card = await rt().db.get_card_info(cid)
    if not card:
        await safe_reply(update, context, f"⚠️ Card <code>{esc(cid)}</code> was not found in the catalog.", kb([back_row(back_to)]))
        return
    text, markup = build_card_info_view(card, back_to=back_to)
    chat = update.effective_chat
    if card.get("photo_file_id") and chat is not None:
        try:
            await with_retry(
                lambda: context.bot.send_photo(
                    chat_id=chat.id,
                    photo=card["photo_file_id"],
                    caption=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                )
            )
            return
        except Exception:
            pass
    await safe_reply(update, context, text, markup)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Main /start dashboard — persistent text message (no forced photo, no quests)."""
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = await build_home_view(u, context.bot.username)
    await safe_reply(update, context, text, markup, reply_to_msg=False)


async def cmd_rank(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    msg = update.effective_message
    target = msg.reply_to_message.from_user if (msg and msg.reply_to_message and msg.reply_to_message.from_user and not msg.reply_to_message.from_user.is_bot) else update.effective_user
    await send_rank_card(update, context, target)


async def cmd_bal(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = await build_wallet_view(u["telegram_id"])
    await safe_reply(update, context, text, markup)


async def cmd_history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = await build_history_view(u["telegram_id"], u["name"])
    await safe_reply(update, context, text, markup)


async def cmd_cards(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/cards & /mycards — view owned collectible cards with filter & pagination."""
    if not allow_cmd(update):
        return
    msg = update.effective_message
    target_tg = (
        msg.reply_to_message.from_user
        if (msg and msg.reply_to_message and msg.reply_to_message.from_user and not msg.reply_to_message.from_user.is_bot)
        else update.effective_user
    )
    target = await rt().db.get_user(target_tg)
    rarity = "ALL"
    if context.args:
        cand = context.args[0].strip().capitalize()
        if cand in RARITY_ORDER:
            rarity = cand
    text, markup = await build_cards_view(
        target["telegram_id"],
        target["name"],
        rarity,
        0,
        back_to="act_home",
        cb_prefix="act_cards" if target_tg.id == update.effective_user.id else f"rcards_{target['telegram_id']}",
    )
    await safe_reply(update, context, text, markup)


async def cmd_cardinfo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    await rt().db.get_user(update.effective_user)
    if not context.args:
        await safe_reply(update, context, "ℹ️ Usage: <code>/cardinfo &lt;CARD_ID&gt;</code>\nExample: <code>/cardinfo A1</code>")
        return
    await send_card_info_msg(update, context, context.args[0])


async def cmd_notify(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Toggle auction DM drop alerts for this player."""
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    new_state = await rt().db.toggle_user_notify(u["telegram_id"])
    label = "ON" if new_state else "OFF"
    await safe_reply(
        update,
        context,
        f"{header('🔔', 'Auction Alerts Updated')}\n{MID_BAR}\n"
        f"Live auction DM notifications are now <b>{label}</b>.\n"
        "<i>Make sure you have started this bot in DM to receive instant drop alerts.</i>",
        kb([[btn("🔨 Open Auctions", "act_auction"), btn("‹ Menu", "act_home")]]),
    )


async def cmd_auction(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/auction — browse live auctions; /auction upload launches the 4-step wizard."""
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    if context.args and context.args[0].lower() in ("upload", "new", "add", "create"):
        if not await has_perm(u["telegram_id"], "auction"):
            await safe_reply(update, context, "🔒 You need the <code>auction</code> permission to publish card lots.")
            return
        wiz: dict[str, Any] = {
            "step": 1,
            "photo_file_id": None,
            "name": "",
            "anime": "Exclusive Drop",
            "card_id": "",
            "rarity": "Epic",
            "starting_bid": 10_000,
            "duration_key": "6h",
            "updated_at": time.monotonic(),
        }
        rt().sessions.auction_wizards[u["telegram_id"]] = wiz
        text, markup = build_wizard_step_view(wiz)
        await safe_reply(update, context, text, markup)
        return
    text, markup = await build_auction_hub_view(u["telegram_id"])
    await safe_reply(update, context, text, markup)


async def _execute_auction_bid_flow(
    bot: Any,
    bidder_id: str,
    auction_id: int,
    amount: int,
) -> tuple[str, str, dict[str, Any] | None]:
    """Run atomic SQLite bid escrow, outbid DM refund notice & channel live sync."""
    status, auc, meta = await rt().db.place_bid(auction_id, bidder_id, amount)
    if status == "closed":
        return "closed", "This auction lot is no longer open.", None
    if status == "expired":
        await finalize_auction(bot, auction_id, cancel=False)
        return "expired", "This auction just ended and has been finalized.", None
    if status == "too_low":
        return "too_low", f"Minimum valid bid is ${fmt(meta.get('min_bid', amount))}.", auc
    if status == "already_top":
        return "already_top", "You are already the highest bidder on this lot.", auc
    if status == "low_balance":
        return "low_balance", f"Insufficient balance (${fmt(meta.get('balance', 0))} available).", auc

    if auc is None:
        return "error", "Could not refresh auction data.", None

    prev_id = meta.get("prev_bidder_id")
    prev_bid = int(meta.get("prev_bid") or 0)
    if prev_id and prev_bid > 0 and prev_id != bidder_id:
        await safe_dm(
            bot,
            prev_id,
            f"{header('⚠️', 'Outbid Alert')}\n{MID_BAR}\n"
            f"Someone outbid you on Lot <code>#{auc['id']}</code> (<b>{esc(auc['card_name'])}</b>)!\n"
            f"├─ New Top Bid · <code>${fmt(amount)}</code>\n"
            f"└─ Refunded    · <code>${fmt(prev_bid)}</code> returned to your wallet.",
            kb([[btn(f"🟠 Bid Again · Lot #{auc['id']}", f"auc_view_{auc['id']}")]]),
        )
    await sync_auction_channel_message(bot, auc)
    return "ok", f"Bid placed! You lead Lot #{auc['id']} with ${fmt(amount)}.", auc


async def cmd_bidcard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/bidcard <lot_id> <amount> — fast command-line auction bidding."""
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    if len(context.args) < 2:
        await safe_reply(update, context, "ℹ️ Usage: <code>/bidcard &lt;lot_id&gt; &lt;amount&gt;</code>\nExample: <code>/bidcard 1 15000</code>")
        return
    lot_id = is_valid_int_amount(context.args[0])
    amount = is_valid_int_amount(context.args[1])
    if lot_id is None or amount is None:
        await safe_reply(update, context, "⚠️ Both Lot ID and bid amount must be positive whole numbers.")
        return
    status, msg_txt, auc = await _execute_auction_bid_flow(context.bot, u["telegram_id"], lot_id, amount)
    if status == "ok" and auc:
        await safe_reply(
            update,
            context,
            format_auction_caption(auc),
            build_auction_markup(
                auc,
                show_back=True,
                is_manager=await has_perm(u["telegram_id"], "auction"),
                is_owner=rt().settings.is_owner(u["telegram_id"]),
            ),
        )
    else:
        await safe_reply(update, context, f"⚠️ {esc(msg_txt)}")


async def cmd_leaderboard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/leaderboard, /lb, /top — 4-page rankings incl. Top 3 By Title."""
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    page = 1
    if context.args:
        arg = context.args[0].lower()
        mapping = {"1": 1, "rich": 1, "bal": 1, "2": 2, "guild": 2, "guilds": 2, "3": 3, "level": 3, "xp": 3, "4": 4, "title": 4, "titles": 4}
        page = mapping.get(arg, 1)
    text, markup = await build_leaderboard_view(page, u["telegram_id"])
    await safe_reply(update, context, text, markup)


async def _do_checkin(update: Update, context: ContextTypes.DEFAULT_TYPE, *, edit: bool = False) -> None:
    ok, u, total_reward, streak_bonus = await rt().db.claim_checkin(update.effective_user)
    if not ok:
        text = (
            f"{header('⏳', 'Already Checked In')}\n{TOP_BAR}\n"
            f"├─ Streak  · 🔥 <code>{u['checkin_streak']}</code> day(s)\n"
            f"├─ Balance · <code>${fmt(u['balance'])}</code>\n"
            f"└─ Reset   · <b>{get_time_until_midnight_ist()}</b> (12:00 AM IST)"
        )
        markup = kb([[btn("💰 Wallet", "act_bal"), btn("🟣 My Cards", "act_cards_ALL_0")], back_row("act_home")])
        if edit:
            await safe_edit(update, context, text, markup, "Already claimed today!")
        else:
            await safe_reply(update, context, text, markup)
        return

    text = (
        f"{header('🎁', 'Daily Check-in Claimed!')}\n{TOP_BAR}\n"
        f"├─ Base Reward  · <code>+$1,000</code>\n"
        f"├─ Streak Bonus · <code>+${fmt(streak_bonus)}</code>\n"
        f"├─ Total Earned · <b>+${fmt(total_reward)}</b>\n"
        f"├─ XP Gained    · <code>+{CONFIG['XP']['CHECKIN']} XP</code>\n"
        f"├─ Active Streak· 🔥 <code>{u['checkin_streak']}</code> day(s)\n"
        f"└─ New Balance  · <code>${fmt(u['balance'])}</code>"
    )
    markup = kb([[btn("🔨 Auctions", "act_auction"), btn("🛍️ Store", "act_store")], back_row("act_home")])
    if edit:
        await safe_edit(update, context, text, markup, f"+${fmt(total_reward)} claimed!")
    else:
        await safe_reply(update, context, text, markup)


async def cmd_checkin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    await _do_checkin(update, context, edit=False)


async def cmd_guide(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    await rt().db.get_user(update.effective_user)
    text, markup = build_guide_view(1)
    await safe_reply(update, context, text, markup)


async def cmd_dice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    tid = u["telegram_id"]
    if tid in rt().sessions.active_locks:
        await safe_reply(update, context, "⏳ Wait for your current action to finish.")
        return
    amount = is_valid_int_amount(context.args[0]) if context.args else None
    if not context.args:
        text, markup = build_dice_picker_view(u)
        await safe_reply(update, context, text, markup)
        return
    if amount is None or amount < CONFIG["DICE_MIN_BET"]:
        await safe_reply(update, context, f"◇ Usage: <code>/dice &lt;amount&gt;</code> (min <code>{format_bounty(CONFIG['DICE_MIN_BET'])}</code>)")
        return
    status, cur = await rt().db.try_start_dice(tid, amount)
    if status == "limit":
        await safe_reply(update, context, f"⏳ Daily dice limit reached ({CONFIG['DICE_DAILY_LIMIT']}/{CONFIG['DICE_DAILY_LIMIT']}). Resets in {get_time_until_midnight_ist()}.")
        return
    if status == "balance":
        await safe_reply(update, context, f"⚠️ Insufficient balance (<code>${fmt(cur['balance'])}</code> available).")
        return

    rt().sessions.active_locks.add(tid)
    try:
        dice_msg = await with_retry(lambda: context.bot.send_dice(chat_id=update.effective_chat.id, emoji="🎲"))
        rolled = int(dice_msg.dice.value) if dice_msg and dice_msg.dice else random.randint(1, 6)
        await asyncio.sleep(3.2)
        updated = await rt().db.settle_dice(tid, amount, rolled)
        payout = amount * rolled
        profit = payout - amount
        outcome = f"<b>WIN +{fmt(profit)}</b>" if profit > 0 else "<b>BREAK EVEN</b>"
        text = (
            f"{header('🎲', f'Dice Result · {rolled}×')}\n{TOP_BAR}\n"
            f"├─ Rolled  · <b>{rolled}</b>  →  {outcome}\n"
            f"├─ Stake   · <code>${fmt(amount)}</code>\n"
            f"├─ Payout  · <code>${fmt(payout)}</code>\n"
            f"├─ Left    · <code>{max(0, CONFIG['DICE_DAILY_LIMIT'] - updated['daily_dice_used'])}/{CONFIG['DICE_DAILY_LIMIT']}</code> today\n"
            f"└─ Balance · <code>${fmt(updated['balance'])}</code>"
        )
        await safe_reply(update, context, text, kb([[btn("💰 Wallet", "act_bal"), btn("‹ Menu", "act_home")]]))
    except Exception:
        await rt().db.refund_dice(tid, amount)
        raise
    finally:
        rt().sessions.active_locks.discard(tid)


async def run_jackpot_spin(update: Update, context: ContextTypes.DEFAULT_TYPE, *, edit: bool = False) -> None:
    u = await rt().db.get_user(update.effective_user)
    tid = u["telegram_id"]
    if tid in rt().sessions.active_locks:
        if edit and update.callback_query:
            await safe_answer(update.callback_query, "Spin already in progress!")
        return
    ok, cur = await rt().db.try_start_jackpot(tid)
    if not ok:
        msg_txt = f"⏳ Jackpot limit reached ({CONFIG['JACKPOT_DAILY_LIMIT']}/{CONFIG['JACKPOT_DAILY_LIMIT']}). Resets in {get_time_until_midnight_ist()}."
        if edit:
            await safe_edit(update, context, msg_txt, kb([back_row("act_home")]), "Daily limit reached")
        else:
            await safe_reply(update, context, msg_txt)
        return

    rt().sessions.active_locks.add(tid)
    try:
        r1, r2, r3 = (random.choice(JACKPOT_REELS) for _ in range(3))
        if r1 == r2 == r3:
            reward, label = CONFIG["JACKPOT_WIN_3"], "JACKPOT 3/3!"
        elif r1 == r2 or r2 == r3 or r1 == r3:
            reward, label = CONFIG["JACKPOT_WIN_2"], "MATCH 2/3!"
        else:
            reward, label = 0, "No Match"
        updated = await rt().db.settle_jackpot(tid, reward, f"Jackpot {label}")
        left = max(0, CONFIG["JACKPOT_DAILY_LIMIT"] - updated["daily_jackpot_used"])
        text = (
            f"{header('🎰', 'Jackpot Reels')}\n{TOP_BAR}\n"
            f"     ╔════════════╗\n"
            f"     ║  {r1}  {r2}  {r3}  ║\n"
            f"     ╚════════════╝\n"
            f"├─ Result  · <b>{label}</b>\n"
            f"├─ Reward  · <code>+${fmt(reward)}</code>\n"
            f"├─ Spins   · <code>{left}/{CONFIG['JACKPOT_DAILY_LIMIT']}</code> left\n"
            f"└─ Balance · <code>${fmt(updated['balance'])}</code>"
        )
        rows = []
        if left > 0:
            rows.append([btn(f"✦ Spin Again ({left} left)", f"jp_again_{tid}")])
        rows.append(back_row("act_home"))
        if edit:
            await safe_edit(update, context, text, kb(rows), label)
        else:
            await safe_reply(update, context, text, kb(rows))
    except Exception:
        await rt().db.refund_jackpot(tid)
        raise
    finally:
        rt().sessions.active_locks.discard(tid)


async def cmd_jackpot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    await run_jackpot_spin(update, context, edit=False)


async def cmd_quiz(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    tid = u["telegram_id"]
    if any(q["uid"] == tid for q in rt().sessions.active_quizzes.values()):
        await safe_reply(update, context, "⚠️ You already have an active quiz question open!")
        return
    if not context.args:
        text, markup = build_quiz_picker_view(u)
        await safe_reply(update, context, text, markup)
        return
    mode = "easy"
    bet = CONFIG["QUIZ_MIN_BET"]
    for raw in context.args or []:
        low = raw.lower()
        if low in CONFIG["QUIZ_MULTIPLIERS"]:
            mode = low
        else:
            val = is_valid_int_amount(raw)
            if val is not None:
                bet = val
    if bet < CONFIG["QUIZ_MIN_BET"]:
        await safe_reply(update, context, f"ℹ️ Minimum quiz stake is <code>${fmt(CONFIG['QUIZ_MIN_BET'])}</code>.\nExample: <code>/quiz medium 5000</code>")
        return

    status, cur = await rt().db.try_start_quiz(tid, bet)
    if status == "limit":
        await safe_reply(update, context, f"⏳ Daily quiz limit reached ({CONFIG['QUIZ_DAILY_LIMIT']}/{CONFIG['QUIZ_DAILY_LIMIT']}).")
        return
    if status == "balance":
        await safe_reply(update, context, f"⚠️ Insufficient balance (<code>${fmt(cur['balance'])}</code> available).")
        return

    item = random.choice(QUIZ_BANK[mode])
    qid = gen_short_id("q")
    mult = CONFIG["QUIZ_MULTIPLIERS"][mode]
    rt().sessions.active_quizzes[qid] = {
        "id": qid,
        "uid": tid,
        "bet": bet,
        "mode": mode,
        "mult": mult,
        "ans": int(item["a"]),
        "options": item["o"],
        "q": item["q"],
        "created_at": time.monotonic(),
    }
    text = (
        f"{header(QUIZ_MODE_ICON[mode], f'Anime Quiz · {mode.upper()} ({mult}×)')}\n{TOP_BAR}\n"
        f"<b>{esc(item['q'])}</b>\n{MID_BAR}\n"
        f"Stake · <code>${fmt(bet)}</code>  ·  Potential Win · <b>${fmt(bet * mult)}</b>"
    )
    rows = [[btn(f"{idx + 1}. {opt}", f"qz_ans_{qid}_{idx}")] for idx, opt in enumerate(item["o"])]
    await safe_reply(update, context, text, kb(rows))


async def cmd_bid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/bid [bet] [easy|medium|hard] — 3×3 Mines arena game."""
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    tid = u["telegram_id"]
    active_mine = rt().sessions.find_active_mine(tid)
    if active_mine:
        gid = active_mine["id"]
        markup = kb([
            [btn("▶️ Resume Board", f"bid_resume_{gid}"), btn("✕ Cancel / Forfeit", f"bid_forfeit_{gid}")],
        ])
        await safe_reply(
            update,
            context,
            f"⚠️ You already have an unfinished <b>{esc(active_mine['modeLabel'])}</b> Mines board "
            f"(Stake: <code>${fmt(active_mine['bet'])}</code>, Cleared: <code>{len(active_mine['opened'])}/{active_mine['safeTotal']}</code>).\n"
            "Resume it or cancel/forfeit below to start a new game.",
            markup,
        )
        return
    if not context.args:
        text, markup = build_mine_picker_view(u)
        await safe_reply(update, context, text, markup)
        return
    mode = "easy"
    bet = CONFIG["BID_MIN_BET"]
    for raw in context.args or []:
        low = raw.lower()
        if low in CONFIG["BID_MODES"]:
            mode = low
        else:
            val = is_valid_int_amount(raw)
            if val is not None:
                bet = val
    if not (CONFIG["BID_MIN_BET"] <= bet <= CONFIG["BID_MAX_BET"]):
        await safe_reply(
            update,
            context,
            f"ℹ️ Usage: <code>/bid &lt;amount&gt; [easy|medium|hard]</code>\nRange: <code>${fmt(CONFIG['BID_MIN_BET'])}</code> – <code>${fmt(CONFIG['BID_MAX_BET'])}</code>",
        )
        return

    ok, cur = await rt().db.try_start_bid(tid, bet)
    if not ok:
        await safe_reply(update, context, f"⚠️ Insufficient balance (<code>${fmt(cur['balance'])}</code> available).")
        return

    cfg = CONFIG["BID_MODES"][mode]
    bombs = set(random.sample(range(9), cfg["bombs"]))
    gid = gen_short_id("m")
    game = {
        "id": gid,
        "uid": tid,
        "name": u["name"],
        "bet": bet,
        "mode": mode,
        "modeLabel": cfg["label"],
        "stepMult": cfg["step_mult"],
        "bombs": bombs,
        "opened": set(),
        "safeTotal": 9 - len(bombs),
        "finished": False,
        "created_at": time.monotonic(),
    }
    rt().sessions.active_mines[gid] = game
    text, markup = build_mine_board(game, reveal=False)
    await safe_reply(update, context, text, markup)


# --- Additional PRD Commands: Wanted, Switch, Inv, Equip, Games & Boss ---

async def cmd_wanted(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    msg = update.effective_message
    target = msg.reply_to_message.from_user if (msg and msg.reply_to_message and msg.reply_to_message.from_user and not msg.reply_to_message.from_user.is_bot) else update.effective_user
    await rt().db.get_user(target)
    text, markup = await build_wanted_poster_view(str(target.id))
    await safe_reply(update, context, text, markup)


async def cmd_switch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = build_faction_switch_view(u)
    await safe_reply(update, context, text, markup)


async def cmd_inv(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = build_inventory_view(u)
    await safe_reply(update, context, text, markup)


async def cmd_equip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = build_equip_view(u)
    await safe_reply(update, context, text, markup)


async def cmd_games(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = await build_games_hub_view(u)
    await safe_reply(update, context, text, markup)


async def _do_hunt(update: Update, context: ContextTypes.DEFAULT_TYPE, *, edit: bool = False) -> None:
    u = await rt().db.get_user(update.effective_user)
    status, res = await rt().db.run_hunt(u["telegram_id"])
    if status == "cooldown":
        txt = f"⏳ Bounty Hunt recharging. Ready in <code>{format_cooldown(res['remaining'])}</code>."
        markup = kb([[btn("< Back", "act_games"), btn("< Menu", "act_home")]])
    else:
        fac = get_faction_info(res.get("faction"))
        card_line = f"\n├─ Loot Card · <b>[{esc(res['card']['card_id'])}] {esc(res['card']['name'])}</b> ({res['card']['rarity']})" if res.get("card") else ""
        hunt_title = f"{fac['name']} Bounty Hunt"
        txt = (
            f"{header(fac['icon'], hunt_title)}\n{TOP_BAR}\n"
            f"├─ Reward · <b>+{format_bounty(res['reward'])}</b>\n"
            f"├─ XP     · <code>+{res['xp']} XP</code>{card_line}\n"
            f"└─ Bounty · <code>{format_bounty(res['balance'])}</code>\n"
            f"<i>Next hunt available in 5m.</i>"
        )
        markup = kb([[btn("⚔ Strike Boss", "boss_view"), btn("< Back", "act_games")], back_row("act_home", "< Menu")])
    if edit:
        await safe_edit(update, context, txt, markup, "Hunt complete!" if status == "ok" else "On cooldown")
    else:
        await safe_reply(update, context, txt, markup)


async def cmd_hunt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    await _do_hunt(update, context, edit=False)


async def _do_lost(update: Update, context: ContextTypes.DEFAULT_TYPE, *, edit: bool = False) -> None:
    u = await rt().db.get_user(update.effective_user)
    status, res = await rt().db.run_lost_expedition(u["telegram_id"])
    if status == "cooldown":
        txt = f"⏳ Expedition ship is resting. Ready in <code>{format_cooldown(res['remaining'])}</code>."
        markup = kb([[btn("< Back", "act_games"), btn("< Menu", "act_home")]])
    else:
        d = int(res["delta"])
        sign = f"+{format_bounty(d)}" if d >= 0 else f"-{format_bounty(abs(d))}"
        card_line = f"\n├─ Relic Card · <b>[{esc(res['card']['card_id'])}] {esc(res['card']['name'])}</b>" if res.get("card") else ""
        txt = (
            f"{header('⌁', 'Lost Island')}\n{TOP_BAR}\n"
            f"<i>{esc(res['event'])}.</i>\n"
            f"├─ Outcome · <b>{sign}</b>\n"
            f"├─ XP      · <code>+{res['xp']} XP</code>{card_line}\n"
            f"└─ Bounty  · <code>{format_bounty(res['balance'])}</code>"
        )
        markup = kb([[btn("☠ Bounty Hunt", "gm_hunt"), btn("< Back", "act_games")], back_row("act_home", "< Menu")])
    if edit:
        await safe_edit(update, context, txt, markup, "Expedition logged" if status == "ok" else "On cooldown")
    else:
        await safe_reply(update, context, txt, markup)


async def cmd_lost(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    await _do_lost(update, context, edit=False)


async def cmd_slots(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    if not context.args:
        text, markup = build_slots_picker_view(u)
        await safe_reply(update, context, text, markup)
        return
    bet = is_valid_int_amount(context.args[0])
    if bet is None or bet < CONFIG["SLOTS_MIN_BET"]:
        await safe_reply(update, context, f"◇ Min stake is <code>{format_bounty(CONFIG['SLOTS_MIN_BET'])}</code>.")
        return
    await _run_slots_spin(update, context, u["telegram_id"], bet, edit=False)


async def _run_slots_spin(update: Update, context: ContextTypes.DEFAULT_TYPE, tid: str, bet: int, *, edit: bool = True) -> None:
    status, cur = await rt().db.try_start_daily_wager(tid, "daily_slots_used", CONFIG["SLOTS_DAILY_LIMIT"], bet)
    if status != "ok":
        msg = "Daily Slots limit reached!" if status == "limit" else f"Need {format_bounty(bet)}."
        if edit and update.callback_query:
            await safe_answer(update.callback_query, msg, show_alert=True)
        else:
            await safe_reply(update, context, f"⚠ {msg}")
        return
    r1, r2, r3 = (random.choice(SLOTS_REELS) for _ in range(3))
    if r1 == r2 == r3:
        payout, label = bet * 5, "TRIPLE MATCH · 5×"
    elif r1 == r2 or r2 == r3 or r1 == r3:
        payout, label = bet * 2, "PAIR MATCH · 2×"
    else:
        payout, label = 0, "No Match"
    updated = await rt().db.settle_simple_wager(tid, "slots", bet, payout, f"Slots {label}")
    left = max(0, CONFIG["SLOTS_DAILY_LIMIT"] - int(updated.get("daily_slots_used", 0)))
    text = (
        f"{header('✦', 'Grand Line Slots')}\n{TOP_BAR}\n"
        f"     ╔═══════════╗\n     ║  {r1}  {r2}  {r3}  ║\n     ╚═══════════╝\n"
        f"├─ Result · <b>{label}</b>\n"
        f"├─ Stake  · <code>{format_bounty(bet)}</code>\n"
        f"├─ Payout · <code>{format_bounty(payout)}</code>\n"
        f"└─ Bounty · <code>{format_bounty(updated['balance'])}</code>"
    )
    rows = []
    if left > 0:
        rows.append([btn(f"✦ Spin {fmt(bet)} Again ({left})", f"sl_{bet}")])
    rows.append([btn("< Back", "gm_slots"), btn("< Menu", "act_home")])
    if edit:
        await safe_edit(update, context, text, kb(rows), label)
    else:
        await safe_reply(update, context, text, kb(rows))


async def cmd_roulette(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = build_roulette_picker_view(u)
    await safe_reply(update, context, text, markup)


async def _run_roulette_spin(update: Update, context: ContextTypes.DEFAULT_TYPE, tid: str, pick: str, bet: int) -> None:
    status, _ = await rt().db.try_start_daily_wager(tid, "daily_roulette_used", CONFIG["ROULETTE_DAILY_LIMIT"], bet)
    if status != "ok":
        msg = "Daily Roulette limit reached!" if status == "limit" else f"Need {format_bounty(bet)}."
        await safe_answer(update.callback_query, msg, show_alert=True)
        return
    pocket = random.randint(0, 18)
    color = "gold" if pocket == 0 else ("red" if pocket % 2 == 1 else "black")
    color_label = {"gold": "♛ Gold 0", "red": "◈ Crimson", "black": "◆ Obsidian"}[color]
    payout = (bet * 10 if pick == "gold" else bet * 2) if pick == color else 0
    note = f"Roulette hit {color_label}"
    updated = await rt().db.settle_simple_wager(tid, "roulette", bet, payout, note)
    text = (
        f"{header('◇', 'Crimson Roulette')}\n{TOP_BAR}\n"
        f"├─ Pick   · <b>{pick.upper()}</b>\n"
        f"├─ Landed · <b>{color_label} (#{pocket})</b>\n"
        f"├─ Payout · <b>{format_bounty(payout)}</b>\n"
        f"└─ Bounty · <code>{format_bounty(updated['balance'])}</code>"
    )
    await safe_edit(update, context, text, kb([[btn("↻ Spin Again", "gm_roulette"), btn("< Menu", "act_home")]]), color_label)


async def _start_poneglyph(update: Update, context: ContextTypes.DEFAULT_TYPE, tid: str, *, edit: bool = False) -> None:
    rem = await rt().db.check_poneglyph_ready(tid)
    if rem > 0:
        txt = f"⏳ Poneglyph cipher seals recharge in <code>{format_cooldown(rem)}</code>."
        markup = kb([[btn("< Back", "act_games"), btn("< Menu", "act_home")]])
        if edit:
            await safe_edit(update, context, txt, markup, "On cooldown")
        else:
            await safe_reply(update, context, txt, markup)
        return
    cipher = random.choice(PONEGLYPH_CIPHERS)
    pid = gen_short_id("pg")
    rt().sessions.active_poneglyphs[pid] = {"uid": tid, "ans": cipher["a"], "prompt": cipher["prompt"], "options": cipher["options"]}
    text = (
        f"{header('ᛟ', 'Ancient Poneglyph')}\n{TOP_BAR}\n"
        f"<b>{cipher['glyph']}</b>\n{MID_BAR}\n{esc(cipher['prompt'])}\n"
        "<i>Decode correctly to claim bounty & +60 XP!</i>"
    )
    rows = [[btn(opt, f"pg_a_{pid}_{i}")] for i, opt in enumerate(cipher["options"])]
    rows.append([btn("✕ Cancel", "act_games")])
    if edit:
        await safe_edit(update, context, text, kb(rows), "Cipher loaded")
    else:
        await safe_reply(update, context, text, kb(rows))


async def cmd_poneglyph(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    await _start_poneglyph(update, context, u["telegram_id"], edit=False)


async def _start_wordgrid(update: Update, context: ContextTypes.DEFAULT_TYPE, tid: str, *, edit: bool = False) -> None:
    word, hint = random.choice(WORDGRID_BANK)
    letters = list(word)
    random.shuffle(letters)
    scrambled = " ".join(letters)
    if "".join(letters) == word:
        letters.reverse()
        scrambled = " ".join(letters)
    rt().sessions.active_wordgrids[tid] = {"word": word, "hint": hint, "created_at": time.monotonic()}
    text = (
        f"{header('▣', 'WordGrid Scramble')}\n{TOP_BAR}\n"
        f"Letters · <code>{scrambled}</code>\n"
        f"Hint    · <i>{esc(hint)}</i>\n{MID_BAR}\n"
        "<i>Reply with the unscrambled word in chat for +฿4,000 & +30 XP!</i>"
    )
    markup = kb([[btn("✕ Cancel", "wg_cancel"), btn("< Back", "act_games")]])
    if edit:
        await safe_edit(update, context, text, markup, "WordGrid started")
    else:
        await safe_reply(update, context, text, markup)


async def cmd_wordgrid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    await _start_wordgrid(update, context, u["telegram_id"], edit=False)


async def cmd_ttt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Reply-based Tic-Tac-Toe duel (/ttt)."""
    if not allow_cmd(update):
        return
    msg = update.effective_message
    if not msg or not msg.reply_to_message or not msg.reply_to_message.from_user:
        await safe_reply(update, context, "◇ Reply to a player's message with <code>/ttt</code> to start Tic-Tac-Toe!")
        return
    opp = msg.reply_to_message.from_user
    if opp.is_bot or opp.id == update.effective_user.id:
        await safe_reply(update, context, "⚠ Choose another player for Tic-Tac-Toe.")
        return
    p1 = await rt().db.get_user(update.effective_user)
    p2 = await rt().db.get_user(opp)
    gid = gen_short_id("tt")
    game = {
        "id": gid, "p1Id": p1["telegram_id"], "p1Name": p1["name"],
        "p2Id": p2["telegram_id"], "p2Name": p2["name"],
        "board": [0] * 9, "turn": 1, "winner": None, "draw": False,
    }
    rt().sessions.active_ttt[gid] = game
    text, markup = build_ttt_board_view(game)
    await safe_reply(update, context, text, markup)


async def cmd_boss(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    boss = await rt().db.get_active_boss()
    text, markup = build_boss_view(boss, u)
    await safe_reply(update, context, text, markup)


async def cmd_bosslb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = await build_leaderboard_view(5, u["telegram_id"])
    await safe_reply(update, context, text, markup)


async def cmd_attack(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/attack (reply to opponent) — 5-round PvP attack, winner steals 25%."""
    if not allow_cmd(update):
        return
    msg = update.effective_message
    if not msg or not msg.reply_to_message or not msg.reply_to_message.from_user:
        await safe_reply(update, context, "ℹ️ Reply to a player's message with <code>/attack</code> to challenge them!")
        return
    opp = msg.reply_to_message.from_user
    if opp.is_bot or opp.id == update.effective_user.id:
        await safe_reply(update, context, "⚠️ You cannot attack bots or yourself.")
        return

    p1 = await rt().db.get_user(update.effective_user)
    p2 = await rt().db.get_user(opp)
    min_bal = CONFIG["ATTACK_MIN_BAL"]
    if p1["balance"] < min_bal or p2["balance"] < min_bal:
        await safe_reply(update, context, f"⚠️ Both players need at least <code>${fmt(min_bal)}</code> to start an attack.")
        return
    if rt().sessions.find_active_duel(p1["telegram_id"]) or rt().sessions.find_active_duel(p2["telegram_id"]):
        await safe_reply(update, context, "⚠️ One of the players is already in an active attack.")
        return

    duel_id = gen_short_id("a")
    duel: dict[str, Any] = {
        "id": duel_id,
        "chatId": update.effective_chat.id,
        "msgId": None,
        "p1Id": p1["telegram_id"],
        "p1Name": p1["name"],
        "p2Id": p2["telegram_id"],
        "p2Name": p2["name"],
        "p1Score": 0,
        "p2Score": 0,
        "p1Stake": 0,
        "p2Stake": 0,
        "round": 1,
        "turn": 1,
        "p1Roll": None,
        "history": [],
        "status": "pending",
        "rolling": False,
        "created_at": time.monotonic(),
        "last_action_at": time.monotonic(),
    }
    rt().sessions.active_attacks[duel_id] = duel
    text = (
        f"{header('⚔️', 'Attack Challenge')}\n{TOP_BAR}\n"
        f"<b>{esc(trim_name(p1['name'], 16))}</b> challenged <b>{esc(trim_name(p2['name'], 16))}</b>!\n"
        f"├─ Format  · 5 rounds (Overtime tiebreak)\n"
        f"├─ Stakes  · 25% of balance locked in escrow\n"
        f"└─ Decline · 5% penalty goes to global vault\n"
        f"<i>Expires in 2 minutes.</i>"
    )
    sent = await safe_reply(
        update,
        context,
        text,
        kb([[btn("✦ Accept Attack", f"atk_acc_{duel_id}"), btn("✕ Decline (-5%)", f"atk_dec_{duel_id}")]]),
    )
    if sent:
        duel["msgId"] = sent.message_id


async def _resolve_target_user(update: Update, args: list[str]) -> tuple[dict[str, Any] | None, list[str]]:
    """Resolve target user from reply, @username, or numeric ID."""
    msg = update.effective_message
    if msg and msg.reply_to_message and msg.reply_to_message.from_user and not msg.reply_to_message.from_user.is_bot:
        u = await rt().db.get_user(msg.reply_to_message.from_user)
        return u, args
    if not args:
        return None, args
    first = args[0].strip()
    if first.startswith("@"):
        return await rt().db.find_user_by_username(first), args[1:]
    if re.fullmatch(r"\d{5,16}", first):
        return await rt().db.find_user_by_id(first), args[1:]
    return None, args


async def cmd_transfer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    sender = await rt().db.get_user(update.effective_user)
    if rt().sessions.find_pending_transfer(sender["telegram_id"]):
        await safe_reply(update, context, "⚠️ You already have a pending transfer confirmation.")
        return
    target, rest = await _resolve_target_user(update, list(context.args or []))
    if not target or not rest:
        await safe_reply(update, context, "ℹ️ Usage: <code>/transfer @user &lt;amount&gt;</code> (or reply to a user).")
        return
    if target["telegram_id"] == sender["telegram_id"]:
        await safe_reply(update, context, "⚠️ You cannot transfer coins to yourself.")
        return
    amount = is_valid_int_amount(rest[0])
    if amount is None or amount < CONFIG["TRANSFER_MIN_AMOUNT"]:
        await safe_reply(update, context, "⚠️ Enter a valid positive whole amount.")
        return
    if sender["balance"] < amount:
        await safe_reply(update, context, f"⚠️ Insufficient balance (<code>${fmt(sender['balance'])}</code> available).")
        return

    tax, tax_label = get_transfer_fee(amount)
    txn_id = gen_short_id("tx")
    txn = {
        "id": txn_id,
        "senderId": sender["telegram_id"],
        "senderName": sender["name"],
        "receiverId": target["telegram_id"],
        "receiverName": target["name"],
        "amount": amount,
        "tax": tax,
        "received": amount - tax,
        "status": "pending",
        "chatId": update.effective_chat.id,
        "msgId": None,
        "created_at": time.monotonic(),
    }
    rt().sessions.active_transfers[txn_id] = txn
    text = (
        f"{header('💸', 'Confirm Transfer')}\n{TOP_BAR}\n"
        f"├─ Ticket   · <code>#{txn_id}</code>\n"
        f"├─ To       · <b>{esc(trim_name(target['name'], 16))}</b>\n"
        f"├─ Amount   · <code>${fmt(amount)}</code>\n"
        f"├─ Fee      · <code>${fmt(tax)}</code> ({esc(tax_label)})\n"
        f"└─ Receives · <b>${fmt(amount - tax)}</b>\n"
        f"<i>Confirm within 2 minutes.</i>"
    )
    sent = await safe_reply(
        update,
        context,
        text,
        kb([[btn("✦ Confirm Send", f"txn_ok_{txn_id}"), btn("✕ Cancel", f"txn_no_{txn_id}")]]),
    )
    if sent:
        txn["msgId"] = sent.message_id


async def cmd_store(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = build_store_home_view(u)
    await safe_reply(update, context, text, markup)


async def cmd_guild(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    tid = u["telegram_id"]
    args = list(context.args or [])
    sub = args[0].lower() if args else ""

    if sub == "create":
        name = " ".join(args[1:]).strip()[:24]
        if len(name) < 2:
            await safe_reply(update, context, f"ℹ️ Usage: <code>/guild create &lt;Name&gt;</code> (Cost: <code>${fmt(CONFIG['GUILD_CREATE_COST'])}</code>)")
            return
        status, g = await rt().db.create_guild(tid, name)
        if status == "already_in_guild":
            await safe_reply(update, context, "⚠️ You are already a member of a guild.")
        elif status == "name_taken":
            await safe_reply(update, context, "⚠️ That guild name is already taken.")
        elif status == "balance":
            await safe_reply(update, context, f"⚠️ Founding a guild costs <code>${fmt(CONFIG['GUILD_CREATE_COST'])}</code>.")
        elif status == "ok" and g:
            text, markup = build_guild_panel_view(g, tid)
            await safe_reply(update, context, text, markup)
        return

    if sub == "invite":
        g = await rt().db.get_guild(u["guild_id"])
        if not g:
            await safe_reply(update, context, "⚠️ Create or join a guild first.")
            return
        role = next((m["role"] for m in g["members"] if m["telegram_id"] == tid), "member")
        if role not in ("leader", "vice"):
            await safe_reply(update, context, "🔒 Only the Leader or Vice Leader can invite members.")
            return
        target, _ = await _resolve_target_user(update, args[1:])
        if not target:
            await safe_reply(update, context, "ℹ️ Usage: <code>/guild invite @user</code> (or reply to their message).")
            return
        inv_id = gen_short_id("gi")
        rt().sessions.active_guild_invites[inv_id] = {
            "id": inv_id,
            "guild_id": g["id"],
            "guild_name": g["name"],
            "target_id": target["telegram_id"],
            "created_at": time.monotonic(),
        }
        await safe_reply(
            update,
            context,
            f"{header('🛡️', 'Guild Invitation')}\n{MID_BAR}\n"
            f"<b>{esc(trim_name(target['name'], 16))}</b>, you've been invited to join <b>{esc(g['name'])}</b>!",
            kb([[btn("✦ Accept Invite", f"gld_join_{inv_id}"), btn("✕ Decline", f"gld_decline_{inv_id}")]]),
        )
        return

    if sub == "leave":
        status, gname = await rt().db.leave_guild(tid)
        if status == "none":
            await safe_reply(update, context, "ℹ️ You are not currently in a guild.")
        elif status == "disbanded":
            await safe_reply(update, context, f"🛡️ Last member left — guild <b>{esc(gname)}</b> has been disbanded.")
        else:
            await safe_reply(update, context, f"🛡️ You left guild <b>{esc(gname)}</b>.")
        return

    g = await rt().db.get_guild(u["guild_id"])
    if g:
        text, markup = build_guild_panel_view(g, tid)
        await safe_reply(update, context, text, markup)
        return

    await safe_reply(
        update,
        context,
        f"{header('🛡️', 'Guild Hall')}\n{TOP_BAR}\n"
        "You are not in a guild yet.\n\n"
        f"▸ Found one: <code>/guild create MyGuild</code>\n"
        f"▸ Creation cost: <code>${fmt(CONFIG['GUILD_CREATE_COST'])}</code>\n"
        f"▸ Max roster: <code>{CONFIG['GUILD_MAX_MEMBERS']}</code> players",
        kb([[btn("🏆 Guild Rankings", "lb_p_2")], back_row("act_home")]),
    )


async def cmd_trade_coming_soon(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    await rt().db.get_user(update.effective_user)
    await safe_reply(
        update,
        context,
        f"{header('🔄', 'Card Trading · Coming Soon')}\n{TOP_BAR}\n"
        "Direct peer-to-peer card trading is currently in development and will launch in an upcoming update.\n\n"
        "<i>In the meantime, collect cards in /auction and open Mystery Crates in /store!</i>",
        kb([[btn("🔨 Live Auctions", "act_auction"), btn("🟣 My Cards", "act_cards_ALL_0")], back_row("act_home")]),
    )


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    tid = u["telegram_id"]
    is_owner = rt().settings.is_owner(tid)
    if not is_owner and not await has_perm(tid, "auction") and not await has_perm(tid, "notify") and not await has_perm(tid, "stats"):
        await safe_reply(update, context, "🔒 Restricted to bot owner and authorized staff.")
        return

    args = list(context.args or [])
    if args and args[0].lower() in ("add", "remove", "del"):
        if not is_owner:
            await safe_reply(update, context, "🔒 Only the bot owner can manage admin accounts.")
            return
        sub = args[0].lower()
        target, _ = await _resolve_target_user(update, args[1:])
        if not target:
            await safe_reply(update, context, f"ℹ️ Usage: <code>/admin {sub} @user</code> (or user ID / reply).")
            return
        if sub == "add":
            rec = await rt().db.add_admin(target["telegram_id"], tid)
            text, markup = build_admin_detail_view(rec)
            await safe_reply(update, context, text, markup)
        else:
            ok = await rt().db.remove_admin(target["telegram_id"])
            await safe_reply(update, context, "✅ Admin removed." if ok else "ℹ️ That user was not an admin.")
        return

    text, markup = await build_admin_home_view(tid)
    await safe_reply(update, context, text, markup)


async def cmd_gift(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    actor = await rt().db.get_user(update.effective_user)
    if not await has_perm(actor["telegram_id"], "gift"):
        await safe_reply(update, context, "🔒 You need the <code>gift</code> permission to grant coins.")
        return
    target, rest = await _resolve_target_user(update, list(context.args or []))
    if not target or not rest:
        await safe_reply(update, context, "ℹ️ Usage: <code>/gift @user &lt;amount&gt;</code> (or reply).")
        return
    amount = is_valid_int_amount(rest[0])
    if amount is None:
        await safe_reply(update, context, "⚠️ Enter a valid positive whole amount.")
        return
    updated = await rt().db.grant_gift(target["telegram_id"], amount)
    if not updated:
        await safe_reply(update, context, "⚠️ Target player not found.")
        return
    await safe_reply(
        update,
        context,
        f"{header('🎁', 'Staff Gift Issued')}\n{MID_BAR}\n"
        f"├─ To      · <b>{esc(trim_name(updated['name'], 16))}</b>\n"
        f"├─ User ID · <code>{esc(updated['telegram_id'])}</code>\n"
        f"├─ Granted · <code>+{format_bounty(amount)}</code>\n"
        f"└─ Balance · <code>{format_bounty(updated['balance'])}</code>",
    )


async def cmd_addbal(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner-only balance add by numeric User ID, @username, or replying to a user's message."""
    if not allow_cmd(update):
        return
    actor = await rt().db.get_user(update.effective_user)
    if not rt().settings.is_owner(actor["telegram_id"]):
        await safe_reply(update, context, "🔒 Owner-only command.")
        return

    msg = update.effective_message
    args = list(context.args or [])
    target_id: str | None = None
    target_name: str | None = None
    target_username: str | None = None
    amount_raw: str | None = None

    replied = msg.reply_to_message.from_user if (msg and msg.reply_to_message and msg.reply_to_message.from_user and not msg.reply_to_message.from_user.is_bot) else None

    if len(args) >= 2:
        first = args[0].strip()
        amount_raw = args[1].strip()
        if first.startswith("@"):
            found = await rt().db.find_user_by_username(first)
            if not found:
                await safe_reply(update, context, f"⚠️ User <code>{esc(first)}</code> not found in database. Use their numeric Telegram ID or reply to them.")
                return
            target_id = found["telegram_id"]
            target_name = found["name"]
            target_username = found.get("username")
        elif re.fullmatch(r"\d{5,20}", first):
            target_id = first
            existing = await rt().db.find_user_by_id(first)
            if existing:
                target_name = existing["name"]
                target_username = existing.get("username")
        else:
            await safe_reply(
                update,
                context,
                "ℹ️ Usage:\n"
                "▸ Reply to a user: <code>/addbal 50000</code>\n"
                "▸ By User ID: <code>/addbal 123456789 50000</code>\n"
                "▸ By Username: <code>/addbal @user 50000</code>",
            )
            return
    elif len(args) == 1 and replied is not None:
        amount_raw = args[0].strip()
        u_rep = await rt().db.get_user(replied)
        target_id = u_rep["telegram_id"]
        target_name = u_rep["name"]
        target_username = u_rep.get("username")
    else:
        await safe_reply(
            update,
            context,
            f"{header('💰', 'Owner Balance Add')}\n{MID_BAR}\n"
            "Add balance directly to any player:\n"
            "▸ Reply to user: <code>/addbal 50000</code>\n"
            "▸ By User ID: <code>/addbal 123456789 50000</code>\n"
            "▸ By Username: <code>/addbal @user 50000</code>",
        )
        return

    amount = is_valid_int_amount(amount_raw)
    if amount is None:
        await safe_reply(update, context, "⚠️ Enter a valid positive whole amount (e.g. <code>50000</code>).")
        return

    updated = await rt().db.admin_add_balance(
        target_id,
        amount,
        actor["telegram_id"],
        name=target_name,
        username=target_username,
    )
    await safe_reply(
        update,
        context,
        f"{header('💰', 'Owner Balance Added')}\n{TOP_BAR}\n"
        f"├─ To      · <b>{esc(trim_name(updated['name'], 18))}</b>\n"
        f"├─ User ID · <code>{esc(updated['telegram_id'])}</code>\n"
        f"├─ Added   · <b>+{format_bounty(amount)}</b>\n"
        f"└─ Balance · <code>{format_bounty(updated['balance'])}</code>",
        kb([[btn("💰 Admin Panel", "adm_home"), btn("‹ Menu", "act_home")]]),
    )
    await safe_dm(
        context.bot,
        updated["telegram_id"],
        f"{header('💰', 'Balance Received')}\n{MID_BAR}\n"
        f"The bot owner added <b>+{format_bounty(amount)}</b> to your account!\n"
        f"New Balance · <code>{format_bounty(updated['balance'])}</code>",
        kb([[btn("💰 Open Wallet", "act_bal"), btn("‹ Menu", "act_home")]]),
    )


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    actor = await rt().db.get_user(update.effective_user)
    if not await has_perm(actor["telegram_id"], "stats"):
        await safe_reply(update, context, "🔒 You need the <code>stats</code> permission.")
        return
    s = await rt().db.get_admin_stats()
    text = (
        f"{header('📊', 'SQLite 3 System Stats')}\n{TOP_BAR}\n"
        f"├─ Players      · <code>{s['users']:,}</code>\n"
        f"├─ Guilds       · <code>{s['guilds']:,}</code>\n"
        f"├─ Catalog Cards· <code>{s['catalog_cards']:,}</code>\n"
        f"├─ Cards Owned  · <code>{s['owned_cards']:,}</code>\n"
        f"├─ Live Auctions· <code>{s['open_auctions']:,}</code>\n"
        f"├─ Total Bids   · <code>{s['total_bids']:,}</code>\n"
        f"├─ Ledger Rows  · <code>{s['transactions']:,}</code>\n"
        f"├─ Bot Admins   · <code>{s['admins']:,}</code>\n"
        f"├─ Economy Sum  · <code>${fmt(s['economy_total'])}</code>\n"
        f"├─ Global Vault · <code>${fmt(s['vault'])}</code>\n"
        f"└─ DB File Size · <code>{s['db_bytes'] / 1024:.1f} KB</code>"
    )
    await safe_reply(update, context, text, kb([back_row("adm_home", "‹ Admin")]))


async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    actor = await rt().db.get_user(update.effective_user)
    if not rt().settings.is_owner(actor["telegram_id"]):
        await safe_reply(update, context, "🔒 Owner-only command.")
        return
    stamp = now_ist().strftime("%Y%m%d_%H%M%S")
    with tempfile.TemporaryDirectory() as tmpdir:
        dest = Path(tmpdir) / f"aniverse_backup_{stamp}.sqlite3"
        await rt().db.backup_to(dest)
        try:
            with dest.open("rb") as fh:
                await context.bot.send_document(
                    chat_id=update.effective_chat.id,
                    document=fh,
                    filename=dest.name,
                    caption=f"💾 <b>SQLite 3 Hot Backup</b> · <code>{stamp} IST</code>",
                    parse_mode=ParseMode.HTML,
                )
        except Exception as exc:
            await safe_reply(update, context, f"⚠️ Backup upload failed: {esc(str(exc))}")


async def handle_incoming_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Routes active 4-step auction wizard inputs, interactive prompts, and group XP."""
    msg = update.effective_message
    user = update.effective_user
    if not msg or not user or user.is_bot or is_anonymous_group_actor(user):
        return

    tid = str(user.id)

    # 0) Active WordGrid answer attempt
    wg = rt().sessions.active_wordgrids.get(tid)
    if wg and msg.text and not msg.text.startswith("/"):
        guess = msg.text.strip().upper()
        if guess == "CANCEL":
            rt().sessions.active_wordgrids.pop(tid, None)
            await safe_reply(update, context, "✕ WordGrid cancelled.", kb([back_row("act_games")]))
            return
        if guess == wg["word"]:
            rt().sessions.active_wordgrids.pop(tid, None)
            updated = await rt().db.grant_minigame_reward(tid, "wordgrid", 4_000, 30, f"Solved WordGrid ({wg['word']})")
            await safe_reply(
                update,
                context,
                f"{header('✦', 'WordGrid Solved!')}\n{MID_BAR}\nWord · <b>{wg['word']}</b>\nReward · <b>+฿4,000</b> + <code>+30 XP</code>\nBounty · <code>{format_bounty(updated['balance'])}</code>",
                kb([[btn("▣ Play Again", "gm_wordgrid"), btn("< Menu", "act_home")]]),
            )
            return

    # 1) Active interactive text prompt (custom bid, add admin, set auction chat, broadcast)
    prompt = rt().sessions.input_prompts.get(tid)
    if prompt and msg.text and not msg.text.startswith("/"):
        raw = msg.text.strip()
        if raw.lower() == "cancel":
            rt().sessions.input_prompts.pop(tid, None)
            await safe_reply(update, context, "✕ Action cancelled.", kb([back_row("act_home")]))
            return

        kind = prompt["kind"]
        rt().sessions.input_prompts.pop(tid, None)

        if kind == "custom_bid":
            lot_id = int(prompt["auction_id"])
            amt = is_valid_int_amount(raw)
            if amt is None:
                await safe_reply(update, context, "⚠️ Enter a valid whole number bid.", kb([[btn("‹ Back to Lot", f"auc_view_{lot_id}")]]))
                return
            status, note, auc = await _execute_auction_bid_flow(context.bot, tid, lot_id, amt)
            if status == "ok" and auc:
                await safe_reply(
                    update,
                    context,
                    format_auction_caption(auc),
                    build_auction_markup(
                        auc,
                        show_back=True,
                        is_manager=await has_perm(tid, "auction"),
                        is_owner=rt().settings.is_owner(tid),
                    ),
                )
            else:
                await safe_reply(update, context, f"⚠️ {esc(note)}", kb([[btn("‹ Back to Lot", f"auc_view_{lot_id}")]]))
            return

        if kind == "add_admin":
            if not rt().settings.is_owner(tid):
                return
            target = await rt().db.find_user_by_username(raw) if raw.startswith("@") else (await rt().db.find_user_by_id(raw) if re.fullmatch(r"\d{5,16}", raw) else None)
            if not target:
                await safe_reply(update, context, "⚠️ Player not found in SQLite. Have them send /start first!", kb([back_row("adm_admins", "‹ Back to Admins")]))
                return
            rec = await rt().db.add_admin(target["telegram_id"], tid)
            text, markup = build_admin_detail_view(rec)
            await safe_reply(update, context, text, markup)
            return

        if kind == "set_auction_chat":
            if not rt().settings.is_owner(tid):
                return
            if not re.fullmatch(r"-?\d{5,20}|@[A-Za-z0-9_]{4,32}", raw):
                await safe_reply(update, context, "⚠️ Invalid chat ID. Use numeric ID like <code>-1001234567890</code> or <code>@channelname</code>.", kb([back_row("adm_home", "‹ Admin")]))
                return
            await rt().db.set_auction_chat_id(raw)
            await safe_reply(update, context, f"✅ <b>AUCTION_CHAT_ID</b> updated to <code>{esc(raw)}</code>.", kb([back_row("adm_home", "‹ Back to Admin")]))
            return

        if kind == "broadcast":
            if not await has_perm(tid, "notify"):
                return
            sent = await notify_opt_in_users(
                context.bot,
                f"{header('📢', 'Arena Announcement')}\n{MID_BAR}\n{esc(raw)}",
                kb([[btn("🔨 Auctions", "act_auction"), btn("⌂ Menu", "act_home")]]),
            )
            await safe_reply(update, context, f"✅ Broadcast delivered to <code>{sent}</code> opted-in player(s).", kb([back_row("adm_home", "‹ Back to Admin")]))
            return

        if kind == "add_store_item":
            if not rt().settings.is_owner(tid):
                return
            parts = [p.strip() for p in raw.split("|")]
            if len(parts) < 6:
                await safe_reply(update, context, "⚠️ Invalid format. Use:\n<code>category | id | name | emoji | tier | price | description</code>\nExample:\n<code>titles | T11 | Golden Emperor | ♛ | Mythic | 75000000 | Supreme emperor emblem</code>", kb([back_row("st_home", "‹ Store")]))
                return
            cat, item_id, name, emoji, tier, price_str = parts[0].lower(), parts[1], parts[2], parts[3], parts[4], parts[5]
            desc = parts[6] if len(parts) > 6 else ""
            if cat not in STORE_ITEMS:
                await safe_reply(update, context, f"⚠️ Invalid category. Choose from: <code>{', '.join(STORE_ITEMS.keys())}</code>", kb([back_row("st_home", "‹ Store")]))
                return
            price = is_valid_int_amount(price_str)
            if price is None:
                await safe_reply(update, context, "⚠️ Invalid price amount.", kb([back_row("st_home", "‹ Store")]))
                return
            await rt().db.add_custom_store_item(cat, item_id, name, emoji, tier, price, desc, tid)
            await safe_reply(update, context, f"✅ Store item <b>{esc(name)}</b> ({esc(emoji)}) added successfully to category <code>{esc(cat)}</code>!", kb([back_row("st_home", "‹ Store")]))
            return

        if kind == "owner_add_bal":
            if not rt().settings.is_owner(tid):
                return
            parts = raw.split()
            if len(parts) < 2:
                await safe_reply(
                    update,
                    context,
                    "⚠️ Format: <code>&lt;user_id or @username&gt; &lt;amount&gt;</code>\nExample: <code>123456789 50000</code>",
                    kb([back_row("adm_home", "‹ Admin")]),
                )
                return
            who, amt_raw = parts[0].strip(), parts[1].strip()
            amt = is_valid_int_amount(amt_raw)
            if amt is None:
                await safe_reply(update, context, "⚠️ Invalid amount. Enter a positive whole number.", kb([back_row("adm_home", "‹ Admin")]))
                return
            t_name: str | None = None
            t_uname: str | None = None
            if who.startswith("@"):
                found = await rt().db.find_user_by_username(who)
                if not found:
                    await safe_reply(update, context, f"⚠️ User <code>{esc(who)}</code> not found. Use numeric User ID instead.", kb([back_row("adm_home", "‹ Admin")]))
                    return
                t_id, t_name, t_uname = found["telegram_id"], found["name"], found.get("username")
            elif re.fullmatch(r"\d{5,20}", who):
                t_id = who
                found = await rt().db.find_user_by_id(who)
                if found:
                    t_name, t_uname = found["name"], found.get("username")
            else:
                await safe_reply(update, context, "⚠️ Provide a numeric Telegram ID or <code>@username</code>.", kb([back_row("adm_home", "‹ Admin")]))
                return
            updated = await rt().db.admin_add_balance(t_id, amt, tid, name=t_name, username=t_uname)
            await safe_reply(
                update,
                context,
                f"{header('💰', 'Owner Balance Added')}\n{TOP_BAR}\n"
                f"├─ To      · <b>{esc(trim_name(updated['name'], 18))}</b>\n"
                f"├─ User ID · <code>{esc(updated['telegram_id'])}</code>\n"
                f"├─ Added   · <b>+{format_bounty(amt)}</b>\n"
                f"└─ Balance · <code>{format_bounty(updated['balance'])}</code>",
                kb([back_row("adm_home", "‹ Back to Admin")]),
            )
            await safe_dm(
                context.bot,
                updated["telegram_id"],
                f"{header('💰', 'Balance Received')}\n{MID_BAR}\n"
                f"The bot owner added <b>+{format_bounty(amt)}</b> to your account!\n"
                f"New Balance · <code>{format_bounty(updated['balance'])}</code>",
                kb([[btn("💰 Open Wallet", "act_bal"), btn("‹ Menu", "act_home")]]),
            )
            return

    # 2) Active 4-step Auction Upload Wizard
    wiz = rt().sessions.auction_wizards.get(tid)
    if wiz and (not msg.text or not msg.text.startswith("/")):
        step = wiz["step"]
        wiz["updated_at"] = time.monotonic()

        if step == 1:
            if msg.photo:
                wiz["photo_file_id"] = msg.photo[-1].file_id
                wiz["step"] = 2
                text, markup = build_wizard_step_view(wiz)
                await safe_reply(update, context, text, markup)
            else:
                await safe_reply(update, context, "⚠️ Please send a <b>card photo</b> image for Step 1.", kb([[btn("✕ Cancel", "wiz_cancel")]]))
            return

        if step == 2 and msg.text:
            parts = [p.strip() for p in msg.text.split("|", 1)]
            name = parts[0][:48]
            anime = parts[1][:36] if len(parts) > 1 and parts[1] else "Exclusive Drop"
            if len(name) < 2:
                await safe_reply(update, context, "⚠️ Card name must be at least 2 characters.", kb([[btn("‹ Back", "wiz_back_1"), btn("✕ Cancel", "wiz_cancel")]]))
                return
            wiz["name"] = name
            wiz["anime"] = anime
            wiz["step"] = 3
            text, markup = build_wizard_step_view(wiz)
            await safe_reply(update, context, text, markup)
            return

        if step == 3 and msg.text:
            cid = normalize_card_id(msg.text)
            if not cid:
                await safe_reply(update, context, "⚠️ Card ID must be 1–12 alphanumeric characters (e.g. <code>A1</code>).", kb([[btn("‹ Back", "wiz_back_2"), btn("✕ Cancel", "wiz_cancel")]]))
                return
            wiz["card_id"] = cid
            wiz["step"] = 4
            text, markup = build_wizard_step_view(wiz)
            await safe_reply(update, context, text, markup)
            return

        if step == 4 and msg.text:
            raw = msg.text.strip()
            cap = raw.capitalize()
            if cap in AUCTION_RARITIES:
                wiz["rarity"] = cap
                text, markup = build_wizard_step_view(wiz)
                await safe_reply(update, context, text, markup)
                return
            val = is_valid_int_amount(raw)
            if val is not None and val >= CONFIG["AUCTION_MIN_START_BID"]:
                wiz["starting_bid"] = val
                text, markup = build_wizard_step_view(wiz)
                await safe_reply(update, context, text, markup)
                return
            await safe_reply(
                update,
                context,
                f"⚠️ Enter a valid starting bid (min <code>${fmt(CONFIG['AUCTION_MIN_START_BID'])}</code>) or select a rarity button.",
                kb([[btn("‹ Back", "wiz_back_3"), btn("✕ Cancel", "wiz_cancel")]]),
            )
            return

    # 3) Group chat passive message XP (rate-limited per user)
    if update.effective_chat and update.effective_chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        if rt().sessions.xp_limiter.allow(tid):
            await rt().db.record_msg_xp(user)


# ============================================================================
# 9. CALLBACK ROUTER & INTERACTIVE SUB-HANDLERS
# ============================================================================

async def _resolve_duel_roll(update: Update, context: ContextTypes.DEFAULT_TYPE, duel: dict[str, Any], roller_slot: int) -> None:
    query = update.callback_query
    if duel.get("rolling") or duel["status"] != "playing":
        await safe_answer(query, "Wait for the current roll!")
        return
    duel["rolling"] = True
    duel["last_action_at"] = time.monotonic()
    await safe_answer(query, "Rolling dice…")

    try:
        dice_msg = await with_retry(lambda: context.bot.send_dice(chat_id=duel["chatId"], emoji="🎲"))
        val = int(dice_msg.dice.value) if dice_msg and dice_msg.dice else random.randint(1, 6)
        await asyncio.sleep(3.0)

        if roller_slot == 1:
            duel["p1Roll"] = val
            duel["turn"] = 2
            markup = kb([[btn(f"🎲 {trim_name(duel['p2Name'], 12)}'s Turn", f"atk_roll_{duel['id']}")]])
            await query.edit_message_text(text=build_attack_board(duel), parse_mode=ParseMode.HTML, reply_markup=markup)
            return

        r1, r2 = int(duel["p1Roll"] or 1), val
        p1_s, p2_s = esc(trim_name(duel["p1Name"], 10)), esc(trim_name(duel["p2Name"], 10))
        if r1 > r2:
            duel["p1Score"] += 1
            duel["history"].append(f"<code>R{duel['round']}</code> · <b>{r1}</b>–{r2} ({p1_s} +1)")
        elif r2 > r1:
            duel["p2Score"] += 1
            duel["history"].append(f"<code>R{duel['round']}</code> · {r1}–<b>{r2}</b> ({p2_s} +1)")
        else:
            duel["history"].append(f"<code>R{duel['round']}</code> · {r1}–{r2} (Draw)")

        duel["p1Roll"] = None
        duel["round"] += 1
        duel["turn"] = 1

        if duel["round"] > 5 and duel["p1Score"] != duel["p2Score"]:
            duel["status"] = "finished"
            rt().sessions.active_attacks.pop(duel["id"], None)
            p1_won = duel["p1Score"] > duel["p2Score"]
            w_id = duel["p1Id"] if p1_won else duel["p2Id"]
            l_id = duel["p2Id"] if p1_won else duel["p1Id"]
            w_name = duel["p1Name"] if p1_won else duel["p2Name"]
            refund = duel["p1Stake"] if p1_won else duel["p2Stake"]
            stolen = duel["p2Stake"] if p1_won else duel["p1Stake"]
            w_u, _ = await rt().db.settle_attack_duel(w_id, l_id, refund, stolen)
            final_text = (
                f"{header('🏆', 'Attack Finished!')}\n{TOP_BAR}\n"
                f"<b>{esc(trim_name(duel['p1Name'], 12))}</b> <code>[{duel['p1Score']}]</code> vs <code>[{duel['p2Score']}]</code> <b>{esc(trim_name(duel['p2Name'], 12))}</b>\n"
                f"{MID_BAR}\n" + "\n".join(duel["history"][-6:]) + f"\n{MID_BAR}\n"
                f"Winner · <b>{esc(trim_name(w_name, 16))}</b>\n"
                f"Spoils · <b>+${fmt(stolen)}</b>  ·  New Bal · <code>${fmt(w_u['balance'])}</code>"
            )
            await query.edit_message_text(text=final_text, parse_mode=ParseMode.HTML)
        else:
            markup = kb([[btn(f"🎲 {trim_name(duel['p1Name'], 12)}'s Turn", f"atk_roll_{duel['id']}")]])
            await query.edit_message_text(text=build_attack_board(duel), parse_mode=ParseMode.HTML, reply_markup=markup)
    finally:
        duel["rolling"] = False


async def _handle_wizard_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str, tid: str) -> None:
    query = update.callback_query
    if not await has_perm(tid, "auction"):
        await safe_answer(query, "Missing auction permission.", show_alert=True)
        return

    if data == "wiz_start":
        wiz: dict[str, Any] = {
            "step": 1,
            "photo_file_id": None,
            "name": "",
            "anime": "Exclusive Drop",
            "card_id": "",
            "rarity": "Epic",
            "starting_bid": 10_000,
            "duration_key": "6h",
            "updated_at": time.monotonic(),
        }
        rt().sessions.auction_wizards[tid] = wiz
        text, markup = build_wizard_step_view(wiz)
        await safe_edit(update, context, text, markup, "Step 1/4")
        return

    if data == "wiz_cancel":
        rt().sessions.auction_wizards.pop(tid, None)
        await safe_edit(update, context, "✕ Auction upload cancelled.", kb([[btn("‹ Auctions", "act_auction"), btn("⌂ Menu", "act_home")]]), "Cancelled")
        return

    wiz = rt().sessions.auction_wizards.get(tid)
    if not wiz:
        await safe_answer(query, "Wizard expired. Start again!", show_alert=True)
        return
    wiz["updated_at"] = time.monotonic()

    if data.startswith("wiz_back_"):
        wiz["step"] = max(1, min(4, int(data.split("_")[-1])))
        text, markup = build_wizard_step_view(wiz)
        await safe_edit(update, context, text, markup, f"Step {wiz['step']}/4")
        return

    if data.startswith("wiz_rar_"):
        rar = data[len("wiz_rar_") :]
        if rar in AUCTION_RARITIES:
            wiz["rarity"] = rar
        text, markup = build_wizard_step_view(wiz)
        await safe_edit(update, context, text, markup, f"Rarity: {rar}")
        return

    if data.startswith("wiz_dur_"):
        dk = data[len("wiz_dur_") :]
        if dk in DURATION_PRESETS:
            wiz["duration_key"] = dk
        text, markup = build_wizard_step_view(wiz)
        await safe_edit(update, context, text, markup, f"Duration: {DURATION_PRESETS[dk][0]}")
        return

    if data == "wiz_preview":
        if not wiz.get("photo_file_id") or not wiz.get("name") or not wiz.get("card_id"):
            await safe_answer(query, "Complete steps 1–3 first.", show_alert=True)
            return
        wiz["step"] = 5
        text, markup = build_wizard_step_view(wiz)
        if query.message and isinstance(query.message, Message) and not query.message.photo:
            try:
                await with_retry(
                    lambda: context.bot.send_photo(
                        chat_id=update.effective_chat.id,
                        photo=wiz["photo_file_id"],
                        caption=text,
                        parse_mode=ParseMode.HTML,
                        reply_markup=markup,
                    )
                )
                await safe_answer(query, "Preview ready")
                return
            except Exception:
                pass
        await safe_edit(update, context, text, markup, "Preview")
        return

    if data == "wiz_publish":
        if not wiz.get("photo_file_id") or not wiz.get("name") or not wiz.get("card_id"):
            await safe_answer(query, "Incomplete upload wizard.", show_alert=True)
            return
        secs = DURATION_PRESETS[wiz.get("duration_key", "6h")][1]
        ends_at_ts = (time.time() + secs) if secs > 0 else 0.0
        auc = await rt().db.create_auction(
            card_id=wiz["card_id"],
            name=wiz["name"],
            anime=wiz.get("anime") or "Exclusive Drop",
            rarity=wiz.get("rarity") or "Epic",
            photo_file_id=wiz["photo_file_id"],
            starting_bid=int(wiz.get("starting_bid") or 10_000),
            ends_at_ts=ends_at_ts,
            created_by=tid,
        )
        rt().sessions.auction_wizards.pop(tid, None)
        ch_ok, ch_info = await publish_auction_to_channel(context.bot, auc)
        notified = await notify_opt_in_users(
            context.bot,
            f"{header('🔔', 'New Card Auction Live!')}\n{MID_BAR}\n"
            f"⬡ <b>{esc(auc['card_name'])}</b> <code>[{esc(auc['card_id'])}]</code>\n"
            f"├─ Rarity    · {format_card_rarity(auc['card_rarity'])}\n"
            f"├─ Start Bid · <code>${fmt(auc['starting_bid'])}</code>\n"
            f"└─ Lot #     · <code>#{auc['id']}</code>",
            kb([[btn(f"🟠 Bid on Lot #{auc['id']}", f"auc_view_{auc['id']}")]]),
            exclude_id=tid,
        )
        ch_line = f"Posted to <code>{esc(ch_info)}</code>" if ch_ok else f"Channel skipped ({esc(ch_info)})"
        pub_title = f"Auction Lot #{auc['id']} Published!"
        await safe_edit(
            update,
            context,
            f"{header('✅', pub_title)}\n{TOP_BAR}\n"
            f"├─ Card   · <b>{esc(auc['card_name'])}</b> <code>[{esc(auc['card_id'])}]</code>\n"
            f"├─ Channel· {ch_line}\n"
            f"└─ Alerts · Sent to <code>{notified}</code> player(s)",
            kb([[btn(f"👁️ View Lot #{auc['id']}", f"auc_view_{auc['id']}"), btn("🔨 All Lots", "act_auction")], back_row("adm_home", "‹ Admin")]),
            "Published!",
        )


async def _handle_admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str, tid: str) -> None:
    query = update.callback_query
    is_owner = rt().settings.is_owner(tid)
    if data == "adm_home":
        if not is_owner and not await has_perm(tid, "auction") and not await has_perm(tid, "notify") and not await has_perm(tid, "stats"):
            await safe_answer(query, "Restricted access.", show_alert=True)
            return
        text, markup = await build_admin_home_view(tid)
        await safe_edit(update, context, text, markup, "Admin Panel")
        return

    if data == "adm_lots":
        if not await has_perm(tid, "auction"):
            await safe_answer(query, "Missing auction permission.", show_alert=True)
            return
        text, markup = await build_auction_hub_view(tid)
        await safe_edit(update, context, text, markup, "Auction Lots")
        return

    if data == "adm_stats":
        if not await has_perm(tid, "stats"):
            await safe_answer(query, "Missing stats permission.", show_alert=True)
            return
        s = await rt().db.get_admin_stats()
        text = (
            f"{header('📊', 'SQLite 3 System Stats')}\n{TOP_BAR}\n"
            f"├─ Players      · <code>{s['users']:,}</code>\n"
            f"├─ Guilds       · <code>{s['guilds']:,}</code>\n"
            f"├─ Catalog Cards· <code>{s['catalog_cards']:,}</code>\n"
            f"├─ Cards Owned  · <code>{s['owned_cards']:,}</code>\n"
            f"├─ Live Auctions· <code>{s['open_auctions']:,}</code>\n"
            f"├─ Total Bids   · <code>{s['total_bids']:,}</code>\n"
            f"├─ Ledger Rows  · <code>{s['transactions']:,}</code>\n"
            f"├─ Economy Sum  · <code>${fmt(s['economy_total'])}</code>\n"
            f"├─ Global Vault · <code>${fmt(s['vault'])}</code>\n"
            f"└─ DB Size      · <code>{s['db_bytes'] / 1024:.1f} KB</code>"
        )
        await safe_edit(update, context, text, kb([back_row("adm_home", "‹ Back to Admin")]), "Stats updated")
        return

    if data == "adm_broadcast":
        if not await has_perm(tid, "notify"):
            await safe_answer(query, "Missing notify permission.", show_alert=True)
            return
        rt().sessions.input_prompts[tid] = {"kind": "broadcast", "created_at": time.monotonic()}
        await safe_edit(update, context, f"{header('📨', 'Broadcast Alert')}\n{MID_BAR}\nSend your announcement text in chat (or type <code>cancel</code>).", kb([[btn("✕ Cancel", "adm_home")]]), "Waiting for message…")
        return

    # Owner-only actions below
    if not is_owner:
        await safe_answer(query, "Owner-only action.", show_alert=True)
        return

    if data == "adm_admins":
        text, markup = await build_admin_list_view()
        await safe_edit(update, context, text, markup, "Admins")
    elif data == "adm_addbal":
        rt().sessions.input_prompts[tid] = {"kind": "owner_add_bal", "created_at": time.monotonic()}
        await safe_edit(
            update,
            context,
            f"{header('💰', 'Owner Add Balance')}\n{MID_BAR}\n"
            "Send <code>&lt;user_id or @username&gt; &lt;amount&gt;</code> in chat.\n"
            "Example: <code>123456789 50000</code>\n\n"
            "<i>You can also reply directly to any user with</i> <code>/addbal 50000</code>.\n"
            "<i>Type <code>cancel</code> to abort.</i>",
            kb([[btn("✕ Cancel", "adm_home")]]),
            "Waiting for ID & amount…",
        )
    elif data == "adm_addprompt":
        rt().sessions.input_prompts[tid] = {"kind": "add_admin", "created_at": time.monotonic()}
        await safe_edit(update, context, f"{header('👮', 'Add Bot Admin')}\n{MID_BAR}\nSend the player's <code>@username</code> or numeric Telegram ID (or <code>cancel</code>).", kb([[btn("✕ Cancel", "adm_admins")]]), "Waiting for ID…")
    elif data == "adm_setchat":
        rt().sessions.input_prompts[tid] = {"kind": "set_auction_chat", "created_at": time.monotonic()}
        await safe_edit(update, context, f"{header('📢', 'Set AUCTION_CHAT_ID')}\n{MID_BAR}\nSend the group/channel ID (e.g. <code>-1001234567890</code> or <code>@mychannel</code>), or <code>cancel</code>.", kb([[btn("✕ Cancel", "adm_home")]]), "Waiting for chat ID…")
    elif data == "adm_tognotify":
        nxt = await rt().db.toggle_notify_enabled()
        text, markup = await build_admin_home_view(tid)
        await safe_edit(update, context, text, markup, f"Global alerts: {'ON' if nxt else 'OFF'}")
    elif data.startswith("adm_edit_"):
        target_id = data[len("adm_edit_") :]
        rec = await rt().db.get_admin_record(target_id)
        if not rec:
            await safe_answer(query, "Admin record not found.", show_alert=True)
            return
        text, markup = build_admin_detail_view(rec)
        await safe_edit(update, context, text, markup, "Admin details")
    elif data.startswith("adm_perm_"):
        parts = data.split("_")
        if len(parts) == 4:
            target_id, perm = parts[2], parts[3]
            rec = await rt().db.toggle_admin_perm(target_id, perm)
            if rec:
                text, markup = build_admin_detail_view(rec)
                await safe_edit(update, context, text, markup, f"Toggled {perm}")
                return
        await safe_answer(query, "Could not update permission.", show_alert=True)
    elif data.startswith("adm_del_"):
        target_id = data[len("adm_del_") :]
        await rt().db.remove_admin(target_id)
        text, markup = await build_admin_list_view()
        await safe_edit(update, context, text, markup, "Admin removed")


async def _handle_auction_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str, tid: str) -> None:
    query = update.callback_query
    is_mgr = await has_perm(tid, "auction")
    is_owner = rt().settings.is_owner(tid)

    if data == "act_auction":
        text, markup = await build_auction_hub_view(tid)
        await safe_edit(update, context, text, markup, "Auctions")
        return

    if data.startswith("auc_view_"):
        lot_id = int(data.split("_")[-1])
        auc = await rt().db.get_auction(lot_id)
        if not auc:
            await safe_answer(query, "Auction lot not found.", show_alert=True)
            return
        caption = format_auction_caption(auc)
        markup = build_auction_markup(auc, show_back=True, is_manager=is_mgr, is_owner=is_owner)
        msg = query.message
        if auc.get("card_photo") and isinstance(msg, Message) and not msg.photo:
            try:
                await with_retry(
                    lambda: context.bot.send_photo(
                        chat_id=update.effective_chat.id,
                        photo=auc["card_photo"],
                        caption=caption,
                        parse_mode=ParseMode.HTML,
                        reply_markup=markup,
                    )
                )
                await safe_answer(query, f"Lot #{lot_id}")
                return
            except Exception:
                pass
        await safe_edit(update, context, caption, markup, f"Lot #{lot_id}")
        return

    if data.startswith("auc_bid_"):
        parts = data.split("_")
        lot_id, amount = int(parts[2]), int(parts[3])
        status, note, auc = await _execute_auction_bid_flow(context.bot, tid, lot_id, amount)
        if status == "ok" and auc:
            show_back = not (str(update.effective_chat.id) == str(auc.get("channel_chat_id")))
            await safe_edit(
                update,
                context,
                format_auction_caption(auc),
                build_auction_markup(auc, show_back=show_back, is_manager=is_mgr and show_back, is_owner=is_owner and show_back),
                note,
            )
        else:
            await safe_answer(query, note, show_alert=True)
        return

    if data.startswith("auc_cust_"):
        lot_id = int(data.split("_")[-1])
        auc = await rt().db.get_auction(lot_id)
        if not auc or auc["status"] != "open":
            await safe_answer(query, "Lot is closed.", show_alert=True)
            return
        next_min = calc_next_min_bid(int(auc["current_bid"]), int(auc["starting_bid"]), int(auc["bid_count"]))
        rt().sessions.input_prompts[tid] = {"kind": "custom_bid", "auction_id": lot_id, "created_at": time.monotonic()}
        await safe_answer(query, "Type your bid in chat")
        await safe_reply(
            update,
            context,
            f"⟡ Enter your custom bid for Lot <code>#{lot_id}</code> (min <code>{format_bounty(next_min)}</code>), or type <code>cancel</code>.",
            reply_to_msg=False,
        )
        return

    if data.startswith("auc_close_") or data.startswith("auc_cancel_"):
        if not is_mgr:
            await safe_answer(query, "Missing auction permission.", show_alert=True)
            return
        cancel = data.startswith("auc_cancel_")
        lot_id = int(data.split("_")[-1])
        status, auc = await finalize_auction(context.bot, lot_id, cancel=cancel)
        if not auc:
            await safe_answer(query, "Auction not found.", show_alert=True)
            return
        await safe_edit(
            update,
            context,
            format_auction_caption(auc, closed_reason=status),
            build_auction_markup(auc, show_back=True, is_manager=False, is_owner=is_owner),
            f"Lot {status.upper()}",
        )
        return

    # OWNER OR ADMIN AUCTION DELETE
    if data.startswith("auc_del_"):
        if not is_owner and not is_mgr:
            await safe_answer(query, "Permission denied. Only Owner and authorized Auction Admins can delete auctions.", show_alert=True)
            return
        lot_id = int(data.split("_")[-1])
        await safe_edit(
            update,
            context,
            f"{header('⚠', f'Delete Auction Lot #{lot_id}?')}\n{MID_BAR}\n"
            "This permanently removes the lot and bid history from SQLite.\n"
            "Any active top bid is refunded automatically.",
            kb([[btn("☠ Confirm Delete", f"auc_delcfm_{lot_id}")], [btn("✕ Cancel", f"auc_view_{lot_id}")]]),
            "Confirm delete",
        )
        return

    if data.startswith("auc_delcfm_"):
        if not is_owner and not is_mgr:
            await safe_answer(query, "Permission denied. Only Owner and authorized Auction Admins can delete auctions.", show_alert=True)
            return
        lot_id = int(data.split("_")[-1])
        ok, deleted = await rt().db.delete_auction(lot_id)
        if not ok or not deleted:
            await safe_answer(query, "Lot not found.", show_alert=True)
            return
        await sync_auction_channel_message(context.bot, deleted, closed_reason="cancelled")
        actor_title = "Bot Owner" if is_owner else "Auction Admin"
        await safe_edit(
            update,
            context,
            f"☠ Auction Lot <code>#{lot_id}</code> permanently deleted by {actor_title}.",
            kb([[btn("‹ Auctions", "act_auction"), btn("< Menu", "act_home")]]),
            "Deleted",
        )
        return


async def _handle_guild_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str, tid: str) -> None:
    query = update.callback_query
    if data == "gld_noop":
        await safe_answer(query)
        return

    if data == "act_guild":
        u = await rt().db.find_user_by_id(tid)
        g = await rt().db.get_guild(u["guild_id"]) if u else None
        if g:
            text, markup = build_guild_panel_view(g, tid)
            await safe_edit(update, context, text, markup, "Guild")
        else:
            text = (
                f"{header('🛡️', 'Guild Hall')}\n{TOP_BAR}\n"
                "You are not in a guild yet.\n\n"
                f"▸ Found one: <code>/guild create MyGuild</code>\n"
                f"▸ Creation cost: <code>${fmt(CONFIG['GUILD_CREATE_COST'])}</code>\n"
                f"▸ Max roster: <code>{CONFIG['GUILD_MAX_MEMBERS']}</code> players"
            )
            await safe_edit(update, context, text, kb([[btn("🏆 Guild Rankings", "lb_p_2")], back_row("act_home")]), "Guild Hall")
        return

    if data.startswith("gld_join_") or data.startswith("gld_decline_"):
        inv_id = data.split("_", 2)[2]
        inv = rt().sessions.active_guild_invites.get(inv_id)
        if not inv:
            await safe_answer(query, "Invite expired.", show_alert=True)
            return
        if inv["target_id"] != tid:
            await safe_answer(query, "This invite is not for you.", show_alert=True)
            return
        rt().sessions.active_guild_invites.pop(inv_id, None)
        if data.startswith("gld_decline_"):
            await safe_edit(update, context, "✕ Guild invitation declined.", kb([back_row("act_home")]), "Declined")
            return
        status, g = await rt().db.join_guild(inv["guild_id"], tid)
        if status == "ok" and g:
            text, markup = build_guild_panel_view(g, tid)
            await safe_edit(update, context, text, markup, f"Joined {g['name']}!")
        else:
            await safe_answer(query, f"Could not join ({status}).", show_alert=True)
        return

    parts = data.split("_")
    action = parts[1]
    gid = int(parts[2])

    if action == "panel":
        g = await rt().db.get_guild(gid)
        if not g:
            await safe_answer(query, "Guild no longer exists.", show_alert=True)
            return
        text, markup = build_guild_panel_view(g, tid)
        await safe_edit(update, context, text, markup, "Guild")
    elif action == "titles":
        g = await rt().db.get_guild(gid)
        if g:
            text, markup = build_guild_titles_view(g, tid)
            await safe_edit(update, context, text, markup, "Guild Titles")
    elif action == "roles":
        g = await rt().db.get_guild(gid)
        if g and g["leader_id"] == tid:
            text, markup = build_guild_roles_view(g, int(parts[3]))
            await safe_edit(update, context, text, markup, "Roles")
        else:
            await safe_answer(query, "Leader only.", show_alert=True)
    elif action == "leave":
        status, gname = await rt().db.leave_guild(tid)
        await safe_edit(update, context, f"🛡️ You left <b>{esc(gname)}</b>." if status != "none" else "Not in a guild.", kb([back_row("act_home")]), "Left guild")
    elif action == "disband":
        status, gname = await rt().db.disband_guild(tid, gid)
        if status == "ok":
            await safe_edit(update, context, f"🛡️ Guild <b>{esc(gname)}</b> disbanded.", kb([back_row("act_home")]), "Disbanded")
        else:
            await safe_answer(query, "Leader only.", show_alert=True)
    elif action == "buytitle":
        title_obj = find_guild_title(parts[3])
        status, g = await rt().db.buy_guild_title(tid, gid, title_obj)
        if status in ("ok", "owned") and g:
            text, markup = build_guild_titles_view(g, tid)
            await safe_edit(update, context, text, markup, "Unlocked!" if status == "ok" else "Already owned")
        else:
            await safe_answer(query, f"Failed: {status}", show_alert=True)
    elif action == "settitle":
        status, g = await rt().db.set_guild_title(tid, gid, parts[3])
        if status == "ok" and g:
            text, markup = build_guild_titles_view(g, tid)
            await safe_edit(update, context, text, markup, "Title equipped")
        else:
            await safe_answer(query, f"Failed: {status}", show_alert=True)
    elif action == "vice":
        status, g = await rt().db.toggle_vice(tid, gid, parts[3])
        if g:
            text, markup = build_guild_roles_view(g, int(parts[4]))
            await safe_edit(update, context, text, markup, f"Role: {status}")
        else:
            await safe_answer(query, "Leader only.", show_alert=True)
    elif action == "lead":
        status, g = await rt().db.transfer_leader(tid, gid, parts[3])
        if status == "ok" and g:
            text, markup = build_guild_panel_view(g, tid)
            await safe_edit(update, context, text, markup, "Leadership transferred")
        else:
            await safe_answer(query, "Leader only.", show_alert=True)
    elif action == "kick":
        status, g = await rt().db.kick_member(tid, gid, parts[3])
        if status == "ok" and g:
            text, markup = build_guild_roles_view(g, int(parts[4]))
            await safe_edit(update, context, text, markup, "Member removed")
        else:
            await safe_answer(query, "Leader only.", show_alert=True)


async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Serialized per-user inline button router preventing rapid-tap race conditions."""
    query = update.callback_query
    user = update.effective_user
    if not query or not query.data or not user or is_anonymous_group_actor(user):
        return
    tid = str(user.id)
    async with rt().sessions.get_user_lock(tid):
        await _dispatch_callback_query(update, context, query, user)


async def _dispatch_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE, query: Any, user: TgUser) -> None:
    """Central inline button router with complete callback parity."""
    data = query.data
    u = await rt().db.get_user(user)
    tid = u["telegram_id"]

    # 1) Core Navigation & Profile
    if data == "act_home":
        text, markup = await build_home_view(u, context.bot.username)
        await safe_edit(update, context, text, markup, "Menu")
    elif data == "act_rank":
        msg = query.message
        if isinstance(msg, Message) and not msg.photo and update.effective_chat is not None:
            try:
                photos = await context.bot.get_user_profile_photos(user.id, limit=1)
                if photos.total_count > 0 and photos.photos:
                    file_id = photos.photos[0][-1].file_id
                    text, markup = await build_rank_view(tid)
                    await with_retry(
                        lambda: context.bot.send_photo(
                            chat_id=update.effective_chat.id,
                            photo=file_id,
                            caption=text,
                            parse_mode=ParseMode.HTML,
                            reply_markup=markup,
                        )
                    )
                    await safe_answer(query, "Profile")
                    return
            except Exception:
                pass
        text, markup = await build_rank_view(tid)
        await safe_edit(update, context, text, markup, "Profile")
    elif data == "act_wanted":
        text, markup = await build_wanted_poster_view(tid)
        await safe_edit(update, context, text, markup, "Wanted Poster")
    elif data == "act_switch":
        text, markup = build_faction_switch_view(u)
        await safe_edit(update, context, text, markup, "Factions")
    elif data.startswith("sw_sel_"):
        target_key = data[len("sw_sel_") :]
        if target_key not in FACTIONS:
            await safe_answer(query, "Invalid faction.", show_alert=True)
            return
        text, markup = build_faction_confirm_view(u, target_key)
        await safe_edit(update, context, text, markup, "Confirm switch")
    elif data.startswith("sw_cfm_"):
        target_key = data[len("sw_cfm_") :]
        status, updated, meta = await rt().db.switch_faction(tid, target_key)
        if status == "ok" and updated:
            fac = get_faction_info(target_key)
            join_title = f"Joined {fac['name']}"
            await safe_edit(
                update,
                context,
                f"{header(fac['icon'], join_title)}\n{MID_BAR}\n"
                f"Penalty paid · <code>-{format_bounty(meta['penalty'])}</code>\n"
                f"New Bounty   · <code>{format_bounty(updated['balance'])}</code>\n"
                "<i>Next faction switch unlocks in 24h.</i>",
                kb([[btn("☠ Wanted Poster", "act_wanted"), btn("< Menu", "act_home")]]),
                f"Switched to {fac['name']}!",
            )
        elif status == "cooldown":
            await safe_answer(query, f"Cooldown: {format_cooldown(meta['remaining'])} left.", show_alert=True)
        else:
            await safe_answer(query, f"Cannot switch ({status}).", show_alert=True)
    elif data == "act_inv":
        text, markup = build_inventory_view(u)
        await safe_edit(update, context, text, markup, "Inventory")
    elif data == "act_equip":
        text, markup = build_equip_view(u)
        await safe_edit(update, context, text, markup, "Equip Gear")
    elif data.startswith("inv_eq_"):
        _, _, cat_key, item_id = data.split("_", 3)
        updated = await rt().db.equip_cosmetic(tid, cat_key, item_id)
        if updated:
            text, markup = build_equip_view(updated)
            await safe_edit(update, context, text, markup, "Equipped!")
        else:
            await safe_answer(query, "Item not owned.", show_alert=True)
    elif data.startswith("inv_uneq_"):
        cat_key = data[len("inv_uneq_") :]
        updated = await rt().db.unequip_cosmetic(tid, cat_key)
        if updated:
            text, markup = build_equip_view(updated)
            await safe_edit(update, context, text, markup, "Unequipped")
        else:
            await safe_answer(query, "Nothing to unequip.")
    elif data == "act_games":
        text, markup = await build_games_hub_view(u)
        await safe_edit(update, context, text, markup, "Games")
    elif data == "gm_mine":
        text, markup = build_mine_picker_view(u)
        await safe_edit(update, context, text, markup, "Mine / Bid")
    elif data == "gm_quiz":
        text, markup = build_quiz_picker_view(u)
        await safe_edit(update, context, text, markup, "Quiz")
    elif data == "gm_dice":
        text, markup = build_dice_picker_view(u)
        await safe_edit(update, context, text, markup, "Dice")
    elif data == "gm_slots":
        text, markup = build_slots_picker_view(u)
        await safe_edit(update, context, text, markup, "Slots")
    elif data == "gm_roulette":
        text, markup = build_roulette_picker_view(u)
        await safe_edit(update, context, text, markup, "Roulette")
    elif data == "gm_hunt":
        await _do_hunt(update, context, edit=True)
    elif data == "gm_lost":
        await _do_lost(update, context, edit=True)
    elif data == "gm_poneglyph":
        await _start_poneglyph(update, context, tid, edit=True)
    elif data == "gm_wordgrid":
        await _start_wordgrid(update, context, tid, edit=True)
    elif data == "wg_cancel":
        rt().sessions.active_wordgrids.pop(tid, None)
        text, markup = await build_games_hub_view(u)
        await safe_edit(update, context, text, markup, "Cancelled")
    elif data == "boss_view":
        boss = await rt().db.get_active_boss()
        text, markup = build_boss_view(boss, u)
        await safe_edit(update, context, text, markup, "World Boss")
    elif data == "boss_hit":
        st, res = await rt().db.strike_boss(tid)
        if st == "cooldown":
            await safe_answer(query, f"Boss strike recharging: {format_cooldown(res['remaining'])}", show_alert=True)
        else:
            ko = f"\n<b>BOSS DEFEATED!</b> New foe spawned: {esc(res['next_boss']['name'])}" if res.get("defeated") and res.get("next_boss") else ""
            text = (
                f"{header('⚔', 'Boss Strike Landed!')}\n{TOP_BAR}\n"
                f"├─ Target · <b>{esc(res['boss_name'])}</b>\n"
                f"├─ Damage · <b>{fmt(res['dmg'])} DMG</b> (Total <code>{fmt(res['total_dmg'])}</code>)\n"
                f"├─ Reward · <b>+{format_bounty(res['reward'])}</b> + <code>+{res['xp']} XP</code>\n"
                f"└─ Boss HP· <code>{fmt(res['new_hp'])}/{fmt(res['max_hp'])}</code>{ko}"
            )
            await safe_edit(update, context, text, kb([[btn("♛ Boss Rankings", "lb_p_5"), btn("‹ Boss", "boss_view")], back_row("act_home", "< Menu")]), f"{fmt(res['dmg'])} DMG!")
    elif data.startswith("mp_"):
        _, mode, bet_s = data.split("_")
        bet = int(bet_s)
        active_mine = rt().sessions.find_active_mine(tid)
        if active_mine:
            gid = active_mine["id"]
            markup = kb([
                [btn("▶️ Resume Board", f"bid_resume_{gid}"), btn("✕ Cancel / Forfeit", f"bid_forfeit_{gid}")],
                [btn("‹ Back", "act_games"), btn("‹ Menu", "act_home")],
            ])
            await safe_edit(
                update,
                context,
                f"⚠️ You already have an unfinished <b>{esc(active_mine['modeLabel'])}</b> Mines board "
                f"(Stake: <code>${fmt(active_mine['bet'])}</code>, Cleared: <code>{len(active_mine['opened'])}/{active_mine['safeTotal']}</code>).\n"
                "Resume it or cancel/forfeit below to start a new game.",
                markup,
                "Active Mines board",
            )
            return
        ok, cur = await rt().db.try_start_bid(tid, bet)
        if not ok:
            await safe_answer(query, f"Need {format_bounty(bet)}.", show_alert=True)
            return
        cfg = CONFIG["BID_MODES"][mode]
        bombs = set(random.sample(range(9), cfg["bombs"]))
        gid = gen_short_id("m")
        game = {"id": gid, "uid": tid, "name": u["name"], "bet": bet, "mode": mode, "modeLabel": cfg["label"], "stepMult": cfg["step_mult"], "bombs": bombs, "opened": set(), "safeTotal": 9 - len(bombs), "finished": False, "created_at": time.monotonic()}
        rt().sessions.active_mines[gid] = game
        text, markup = build_mine_board(game, reveal=False)
        await safe_edit(update, context, text, markup, f"Mines {cfg['label']}")
    elif data.startswith("qp_"):
        _, mode, bet_s = data.split("_")
        bet = int(bet_s)
        if any(q["uid"] == tid for q in rt().sessions.active_quizzes.values()):
            await safe_answer(query, "Answer your active quiz first!", show_alert=True)
            return
        st, _ = await rt().db.try_start_quiz(tid, bet)
        if st != "ok":
            await safe_answer(query, "Daily limit reached!" if st == "limit" else f"Need {format_bounty(bet)}.", show_alert=True)
            return
        item = random.choice(QUIZ_BANK[mode])
        qid = gen_short_id("q")
        mult = CONFIG["QUIZ_MULTIPLIERS"][mode]
        rt().sessions.active_quizzes[qid] = {"id": qid, "uid": tid, "bet": bet, "mode": mode, "mult": mult, "ans": int(item["a"]), "options": item["o"], "q": item["q"], "created_at": time.monotonic()}
        text = f"{header(QUIZ_MODE_ICON[mode], f'Anime Quiz · {mode.upper()} ({mult}×)')}\n{TOP_BAR}\n<b>{esc(item['q'])}</b>\n{MID_BAR}\nStake · <code>{format_bounty(bet)}</code> · Win <b>{format_bounty(bet * mult)}</b>"
        rows = [[btn(f"{idx + 1}. {opt}", f"qz_ans_{qid}_{idx}")] for idx, opt in enumerate(item["o"])]
        await safe_edit(update, context, text, kb(rows), "Quiz started")
    elif data.startswith("dp_"):
        bet = int(data[len("dp_") :])
        st, _ = await rt().db.try_start_dice(tid, bet)
        if st != "ok":
            await safe_answer(query, "Daily limit reached!" if st == "limit" else f"Need {format_bounty(bet)}.", show_alert=True)
            return
        rolled = random.randint(1, 6)
        updated = await rt().db.settle_dice(tid, bet, rolled)
        payout = bet * rolled
        text = (
            f"{header('◈', f'Dice Result · {rolled}×')}\n{TOP_BAR}\n"
            f"├─ Rolled · <b>{rolled}</b>\n"
            f"├─ Stake  · <code>{format_bounty(bet)}</code>\n"
            f"├─ Payout · <b>{format_bounty(payout)}</b>\n"
            f"└─ Bounty · <code>{format_bounty(updated['balance'])}</code>"
        )
        await safe_edit(update, context, text, kb([[btn("↻ Roll Again", "gm_dice"), btn("< Menu", "act_home")]]), f"Rolled {rolled}!")
    elif data.startswith("sl_"):
        await _run_slots_spin(update, context, tid, int(data[len("sl_") :]), edit=True)
    elif data.startswith("rl_"):
        _, pick, bet_s = data.split("_")
        await _run_roulette_spin(update, context, tid, pick, int(bet_s))
    elif data.startswith("pg_a_"):
        _, _, pid, idx_s = data.split("_")
        pobj = rt().sessions.active_poneglyphs.get(pid)
        if not pobj or pobj["uid"] != tid:
            await safe_answer(query, "Cipher expired or not yours.", show_alert=True)
            return
        rt().sessions.active_poneglyphs.pop(pid, None)
        right = int(idx_s) == pobj["ans"]
        res = await rt().db.settle_poneglyph(tid, right)
        text = (
            f"{header('✦' if right else '✕', 'Poneglyph Decoded!' if right else 'Wrong Seal')}\n{TOP_BAR}\n"
            f"Answer · <b>{esc(pobj['options'][pobj['ans']])}</b>\n"
            f"Reward · <b>+{format_bounty(res['reward'])}</b> + <code>+{res['xp']} XP</code>\n"
            f"Bounty · <code>{format_bounty(res['balance'])}</code>"
        )
        await safe_edit(update, context, text, kb([[btn("< Back", "act_games"), btn("< Menu", "act_home")]]), "Decoded!" if right else "Wrong!")
    elif data.startswith("ttt_m_"):
        _, _, gid, cell_s = data.split("_")
        game = rt().sessions.active_ttt.get(gid)
        if not game or game.get("winner") or game.get("draw"):
            await safe_answer(query, "Game finished.", show_alert=True)
            return
        expected = game["p1Id"] if game["turn"] == 1 else game["p2Id"]
        if tid != expected:
            await safe_answer(query, "Not your turn!", show_alert=True)
            return
        cell = int(cell_s)
        if game["board"][cell] != 0:
            await safe_answer(query, "Cell taken.")
            return
        game["board"][cell] = game["turn"]
        b = game["board"]
        wins_lines = ((0,1,2),(3,4,5),(6,7,8),(0,3,6),(1,4,7),(2,5,8),(0,4,8),(2,4,6))
        if any(b[a] == b[c] == b[d] == game["turn"] for a, c, d in wins_lines):
            game["winner"] = game["p1Name"] if game["turn"] == 1 else game["p2Name"]
            rt().sessions.active_ttt.pop(gid, None)
            await rt().db.grant_minigame_reward(tid, "ttt", 2_500, 25, "Won Tic-Tac-Toe Attack")
        elif all(v != 0 for v in b):
            game["draw"] = True
            rt().sessions.active_ttt.pop(gid, None)
        else:
            game["turn"] = 2 if game["turn"] == 1 else 1
        text, markup = build_ttt_board_view(game)
        await safe_edit(update, context, text, markup, game["winner"] or ("Draw" if game["draw"] else "Move placed"))
    elif data.startswith("ref_rank_"):
        target_id = data[len("ref_rank_") :]
        text, markup = await build_rank_view(target_id)
        await safe_edit(update, context, text, markup, "Refreshed")
    elif data == "act_bal":
        text, markup = await build_wallet_view(tid)
        await safe_edit(update, context, text, markup, "Wallet")
    elif data == "act_history":
        text, markup = await build_history_view(tid, u["name"])
        await safe_edit(update, context, text, markup, "Ledger")
    elif data == "act_toggle_notify":
        nxt = await rt().db.toggle_user_notify(tid)
        u["notify_opt_in"] = 1 if nxt else 0
        text, markup = await build_home_view(u, context.bot.username)
        await safe_edit(update, context, text, markup, f"Alerts: {'ON' if nxt else 'OFF'}")
    elif data == "act_checkin":
        await _do_checkin(update, context, edit=True)

    # 2) Leaderboard (5 Pages incl. Top 3 By Title & Boss) & Guide (4 Pages)
    elif data == "act_lb":
        text, markup = await build_leaderboard_view(1, tid)
        await safe_edit(update, context, text, markup, "Rankings")
    elif data.startswith("lb_p_"):
        text, markup = await build_leaderboard_view(int(data.split("_")[-1]), tid)
        await safe_edit(update, context, text, markup, "Rankings")
    elif data == "act_guide":
        text, markup = build_guide_view(1)
        await safe_edit(update, context, text, markup, "Guide")
    elif data.startswith("gd_p_"):
        text, markup = build_guide_view(int(data.split("_")[-1]))
        await safe_edit(update, context, text, markup, "Guide")

    # 3) Cards Collection & Artwork Details
    elif data.startswith("act_cards_"):
        parts = data.split("_")
        rarity, page = parts[2], int(parts[3])
        text, markup = await build_cards_view(tid, u["name"], rarity, page, back_to="act_home", cb_prefix="act_cards")
        await safe_edit(update, context, text, markup, f"Cards · {rarity}")
    elif data.startswith("rcards_"):
        parts = data.split("_")
        target_id, rarity, page = parts[1], parts[2], int(parts[3])
        target = await rt().db.find_user_by_id(target_id) or u
        text, markup = await build_cards_view(target["telegram_id"], target["name"], rarity, page, back_to=f"ref_rank_{target_id}", cb_prefix=f"rcards_{target_id}")
        await safe_edit(update, context, text, markup, f"Cards · {rarity}")
    elif data.startswith("cinfo_"):
        cid = data[len("cinfo_") :]
        await safe_answer(query, f"Card {cid}")
        await send_card_info_msg(update, context, cid)

    # 4) STORE (4 Core Categories: Titles, Frames, Auras, Boosters w/ Confirm)
    elif data == "store_add_prompt":
        if not rt().settings.is_owner(tid):
            await safe_answer(query, "Owner-only action.", show_alert=True)
            return
        rt().sessions.input_prompts[tid] = {"kind": "add_store_item", "created_at": time.monotonic()}
        text = (
            f"{header('➕', 'Add Custom Store Item')}\n{MID_BAR}\n"
            "Send the item details in this exact format:\n"
            "<code>category | id | name | emoji | tier | price | description</code>\n\n"
            f"Categories: <code>{', '.join(STORE_ITEMS.keys())}</code>\n"
            "Example:\n"
            "<code>titles | T11 | Golden Emperor | ♛ | Mythic | 75000000 | Supreme emperor emblem</code>\n\n"
            "<i>Type 'cancel' to abort.</i>"
        )
        await safe_edit(update, context, text, kb([back_row("st_home", "‹ Store")]), "Add Store Item")
    elif data in ("act_store", "st_home"):
        text, markup = build_store_home_view(u)
        await safe_edit(update, context, text, markup, "Store")
    elif data.startswith("st_cat_"):
        cat_key = data[len("st_cat_") :]
        text, markup = build_store_cat_view(cat_key, u)
        await safe_edit(update, context, text, markup, STORE_CATEGORIES.get(cat_key, {}).get("title", "Store"))
    elif data.startswith("st_itm_"):
        _, _, cat_key, item_id = data.split("_", 3)
        text, markup = build_store_item_view(cat_key, item_id, u)
        await safe_edit(update, context, text, markup, "Item details")
    elif data.startswith("st_cfm_"):
        _, _, cat_key, item_id = data.split("_", 3)
        item = find_store_item(cat_key, item_id)
        if not item:
            await safe_answer(query, "Item not found.", show_alert=True)
            return
        price_txt = f"{format_bounty(item['price'])} ({item['price_label']})" if item.get("price_label") else format_bounty(item["price"])
        if cat_key == "boosters":
            title_lbl = "Confirm Booster Purchase"
            item_lbl = f"<b>{esc(item['name'])}</b> (+{item.get('xp_grant', 0)} XP)"
            hint = "<i>Confirm to apply instant XP to your level?</i>"
        else:
            title_lbl = "Confirm Store Purchase"
            item_lbl = f"{item['emoji']} <b>{esc(item['name'])}</b> ({esc(item['tier'])})"
            hint = "<i>Confirm to purchase this item with your bounty?</i>"
        text = (
            f"{header('◈', title_lbl)}\n{TOP_BAR}\n"
            f"├─ Item   · {item_lbl}\n"
            f"├─ Cost   · <code>{price_txt}</code>\n"
            f"└─ Bounty · <code>{format_bounty(u['balance'])}</code>\n{MID_BAR}\n{hint}"
        )
        await safe_edit(
            update,
            context,
            text,
            kb([[btn("✦ Confirm Purchase", f"st_buy_{cat_key}_{item_id}")], [btn("✕ Cancel", f"st_itm_{cat_key}_{item_id}")]]),
            "Confirm purchase",
        )
    elif data.startswith("st_eq_"):
        _, _, cat_key, item_id = data.split("_", 3)
        updated = await rt().db.equip_cosmetic(tid, cat_key, item_id)
        if updated:
            text, markup = build_store_item_view(cat_key, item_id, updated)
            await safe_edit(update, context, text, markup, "Equipped!")
        else:
            await safe_answer(query, "You do not own this item.", show_alert=True)
    elif data.startswith("st_buy_"):
        _, _, cat_key, item_id = data.split("_", 3)
        item = find_store_item(cat_key, item_id)
        if not item:
            await safe_answer(query, "Item not found.", show_alert=True)
            return
        if cat_key == "boosters":
            status, updated = await rt().db.buy_booster(tid, item)
            if status == "ok" and updated:
                lv = get_level_info(updated["xp"])
                await safe_edit(
                    update,
                    context,
                    f"{header('⚡', 'XP Booster Applied!')}\n{TOP_BAR}\n"
                    f"├─ Booster · <b>{esc(item['name'])}</b> (+{item['xp_grant']} XP)\n"
                    f"├─ Level   · <b>Lv.{lv['level']}</b> ({fmt(lv['currentXp'])}/{fmt(lv['neededXp'])} XP)\n"
                    f"└─ Bounty  · <code>{format_bounty(updated['balance'])}</code>",
                    kb([[btn("◆ Profile", "act_rank"), btn("‹ Boosters", "st_cat_boosters")]]),
                    f"+{item['xp_grant']} XP!",
                )
            else:
                await safe_answer(query, f"Need {format_bounty(item['price'])}.", show_alert=True)
            return
        status, updated = await rt().db.buy_store_item(tid, cat_key, item)
        if status == "ok" and updated:
            text, markup = build_store_item_view(cat_key, item_id, updated)
            await safe_edit(update, context, text, markup, f"Purchased {item['name']}!")
        elif status == "already_owned":
            await safe_answer(query, "You already own this item.", show_alert=True)
        else:
            await safe_answer(query, f"Need {format_bounty(item['price'])}.", show_alert=True)
    elif data.startswith("st_open_"):
        crate_id = data[len("st_open_") :]
        status, result, updated = await rt().db.open_crate(tid, crate_id)
        if status != "ok" or not updated:
            await safe_answer(query, "No unopened crate left!", show_alert=True)
            return
        inv_left = updated.get("inventory", {}).get(crate_id, 0)
        crate_item = find_store_item("crates", crate_id)
        crate_name = crate_item["name"] if crate_item else crate_id
        text = (
            f"{header('🎁', f'{crate_name} Opened!')}\n{TOP_BAR}\n"
            f"Reward · <b>{esc(result['label'])}</b>\n"
            f"Balance· <code>${fmt(updated['balance'])}</code>"
        )
        rows = []
        if inv_left > 0:
            rows.append([btn(f"🟣 Open Another ({inv_left} left)", f"st_open_{crate_id}")])
        rows.append([btn("🃏 My Cards", "act_cards_ALL_0"), btn("‹ Crates", "st_cat_crates")])
        await safe_edit(update, context, text, kb(rows), result["label"])

    # 5) 4-Step Auction Wizard, Admin Panel, Auctions, Guilds
    elif data.startswith("wiz_"):
        await _handle_wizard_callback(update, context, data, tid)
    elif data.startswith("adm_"):
        await _handle_admin_callback(update, context, data, tid)
    elif data == "act_auction" or data.startswith("auc_"):
        await _handle_auction_callback(update, context, data, tid)
    elif data == "act_guild" or data.startswith("gld_"):
        await _handle_guild_callback(update, context, data, tid)

    # 6) Mini-Games: Jackpot, Quiz, Mines (/bid), Attack, Transfers
    elif data.startswith("jp_again_"):
        owner_id = data[len("jp_again_") :]
        if tid != owner_id:
            await safe_answer(query, "Start your own spin with /jackpot!", show_alert=True)
            return
        await run_jackpot_spin(update, context, edit=True)

    elif data.startswith("qz_ans_"):
        _, _, qid, idx_s = data.split("_")
        qobj = rt().sessions.active_quizzes.get(qid)
        if not qobj:
            await safe_answer(query, "Quiz expired.", show_alert=True)
            return
        if qobj["uid"] != tid:
            await safe_answer(query, "This question belongs to another player!", show_alert=True)
            return
        rt().sessions.active_quizzes.pop(qid, None)
        pick = int(idx_s)
        is_right = pick == qobj["ans"]
        payout = qobj["bet"] * qobj["mult"] if is_right else 0
        updated = await rt().db.settle_quiz(tid, qobj["bet"], payout, is_right, qobj["mode"])
        correct_txt = qobj["options"][qobj["ans"]]
        text = (
            f"{header('✅' if is_right else '❌', 'Correct Answer!' if is_right else 'Wrong Answer')}\n{TOP_BAR}\n"
            f"<b>{esc(qobj['q'])}</b>\n"
            f"├─ Answer  · <b>{esc(correct_txt)}</b>\n"
            f"├─ Result  · <code>{'+$' + fmt(payout - qobj['bet']) if is_right else '-$' + fmt(qobj['bet'])}</code>\n"
            f"└─ Balance · <code>${fmt(updated['balance'])}</code>"
        )
        await safe_edit(update, context, text, kb([back_row("act_home")]), "Correct!" if is_right else "Wrong!")

    elif data.startswith("bid_resume_"):
        gid = data[len("bid_resume_") :]
        game = rt().sessions.active_mines.get(gid)
        if not game or game.get("finished"):
            await safe_answer(query, "Mines board already closed or expired.", show_alert=True)
            return
        if game["uid"] != tid:
            await safe_answer(query, "Start your own board with /bid!", show_alert=True)
            return
        text, markup = build_mine_board(game, reveal=False)
        await safe_edit(update, context, text, markup, "Resumed board")

    elif data.startswith("bid_forfeit_"):
        gid = data[len("bid_forfeit_") :]
        game = rt().sessions.active_mines.get(gid)
        if not game or game.get("finished"):
            await safe_answer(query, "Mines board already closed or expired.", show_alert=True)
            return
        if game["uid"] != tid:
            await safe_answer(query, "Start your own board with /bid!", show_alert=True)
            return
        game["finished"] = True
        rt().sessions.active_mines.pop(gid, None)
        updated = await rt().db.settle_bid(tid, game["bet"], 0, False, 0.0, game["mode"])
        text, _ = build_mine_board(game, reveal=True)
        text += f"\n{MID_BAR}\n✕ <b>Forfeited.</b> Lost <code>${fmt(game['bet'])}</code> · Bal <code>${fmt(updated['balance'])}</code>"
        await safe_edit(update, context, text, kb([[btn("💣 New Mines Game", "gm_mine"), btn("‹ Menu", "act_home")]]), "Board forfeited")

    elif data.startswith("bid_c_") or data.startswith("bid_out_"):
        parts = data.split("_")
        gid = parts[2]
        game = rt().sessions.active_mines.get(gid)
        if not game or game.get("finished"):
            await safe_answer(query, "Mines board already closed.", show_alert=True)
            return
        if game["uid"] != tid:
            await safe_answer(query, "Start your own board with /bid!", show_alert=True)
            return
        if data.startswith("bid_out_"):
            if not game["opened"]:
                await safe_answer(query, "Reveal at least 1 gem before cashing out!", show_alert=True)
                return
            game["finished"] = True
            rt().sessions.active_mines.pop(gid, None)
            mult, payout = calc_bid_multiplier(game), calc_bid_payout(game)
            updated = await rt().db.settle_bid(tid, game["bet"], payout, True, mult, game["mode"])
            text, markup = build_mine_board(game, reveal=True)
            text += f"\n{MID_BAR}\n🏆 <b>Cashed Out!</b> +<code>${fmt(payout - game['bet'])}</code> · Bal <code>${fmt(updated['balance'])}</code>"
            await safe_edit(update, context, text, markup, f"Cashed out ${fmt(payout)}!")
            return

        cell = int(parts[3])
        if cell in game["opened"]:
            await safe_answer(query, "Already opened.")
            return
        if cell in game["bombs"]:
            game["finished"] = True
            rt().sessions.active_mines.pop(gid, None)
            updated = await rt().db.settle_bid(tid, game["bet"], 0, False, 0.0, game["mode"])
            text, markup = build_mine_board(game, reveal=True)
            text += f"\n{MID_BAR}\n💥 <b>BOOM!</b> Lost <code>${fmt(game['bet'])}</code> · Bal <code>${fmt(updated['balance'])}</code>"
            await safe_edit(update, context, text, markup, "Hit a bomb!")
            return
        game["opened"].add(cell)
        if len(game["opened"]) >= game["safeTotal"]:
            game["finished"] = True
            rt().sessions.active_mines.pop(gid, None)
            mult, payout = calc_bid_multiplier(game), calc_bid_payout(game)
            updated = await rt().db.settle_bid(tid, game["bet"], payout, True, mult, game["mode"])
            text, markup = build_mine_board(game, reveal=True)
            text += f"\n{MID_BAR}\n💎 <b>Board Cleared!</b> +<code>${fmt(payout - game['bet'])}</code> · Bal <code>${fmt(updated['balance'])}</code>"
            await safe_edit(update, context, text, markup, "Board cleared!")
            return
        text, markup = build_mine_board(game, reveal=False)
        await safe_edit(update, context, text, markup, "Safe gem!")

    elif data.startswith("atk_"):
        _, act, duel_id = data.split("_", 2)
        duel = rt().sessions.active_attacks.get(duel_id)
        if not duel:
            await safe_answer(query, "Attack expired.", show_alert=True)
            return
        if act == "acc":
            if tid != duel["p2Id"]:
                await safe_answer(query, "Only the challenged player can accept.", show_alert=True)
                return
            if duel["status"] != "pending":
                await safe_answer(query, "Already started.")
                return
            duel["status"] = "locking"
            res, info = await rt().db.lock_attack_duel(duel["p1Id"], duel["p2Id"], CONFIG["ATTACK_MIN_BAL"])
            if res != "ok":
                rt().sessions.active_attacks.pop(duel_id, None)
                await safe_edit(update, context, f"⚠️ Attack cancelled ({res}).", None, "Cancelled")
                return
            duel["p1Stake"], duel["p2Stake"] = info["p1_stake"], info["p2_stake"]
            duel["status"] = "playing"
            duel["last_action_at"] = time.monotonic()
            await safe_edit(
                update,
                context,
                build_attack_board(duel),
                kb([[btn(f"🎲 {trim_name(duel['p1Name'], 12)}'s Turn", f"atk_roll_{duel_id}")]]),
                "Attack started!",
            )
        elif act == "dec":
            if tid != duel["p2Id"]:
                await safe_answer(query, "Only the challenged player can decline.", show_alert=True)
                return
            rt().sessions.active_attacks.pop(duel_id, None)
            penalty, new_bal = await rt().db.apply_attack_reject_penalty(duel["p2Id"])
            await safe_edit(
                update,
                context,
                f"{header('✕', 'Attack Declined')}\n{MID_BAR}\n<b>{esc(trim_name(duel['p2Name'], 16))}</b> declined.\n5% penalty (<code>${fmt(penalty)}</code>) sent to global vault.\nBalance · <code>${fmt(new_bal)}</code>",
                None,
                "Declined",
            )
        elif act == "roll":
            expected_id = duel["p1Id"] if duel["turn"] == 1 else duel["p2Id"]
            if tid != expected_id:
                await safe_answer(query, "Not your turn!", show_alert=True)
                return
            await _resolve_duel_roll(update, context, duel, duel["turn"])

    elif data.startswith("txn_"):
        _, act, txn_id = data.split("_", 2)
        txn = rt().sessions.active_transfers.get(txn_id)
        if not txn or txn["status"] != "pending":
            await safe_answer(query, "Transfer ticket expired.", show_alert=True)
            return
        if tid != txn["senderId"]:
            await safe_answer(query, "Only the sender can confirm.", show_alert=True)
            return
        rt().sessions.active_transfers.pop(txn_id, None)
        if act == "no":
            txn["status"] = "cancelled"
            await safe_edit(update, context, f"✕ Transfer <code>#{txn_id}</code> cancelled. Nothing was charged.", None, "Cancelled")
            return
        status, s_u, r_u = await rt().db.execute_transfer(txn["senderId"], txn["receiverId"], txn["amount"], txn["tax"], txn_id)
        if status == "ok" and s_u and r_u:
            txn["status"] = "done"
            text = (
                f"{header('✅', 'Transfer Complete')}\n{TOP_BAR}\n"
                f"├─ Ticket   · <code>#{txn_id}</code>\n"
                f"├─ To       · <b>{esc(trim_name(r_u['name'], 16))}</b>\n"
                f"├─ Sent     · <code>${fmt(txn['amount'])}</code> (Fee <code>${fmt(txn['tax'])}</code>)\n"
                f"├─ Received · <b>${fmt(txn['received'])}</b>\n"
                f"└─ Your Bal · <code>${fmt(s_u['balance'])}</code>"
            )
            await safe_edit(update, context, text, None, "Transfer sent!")
        else:
            await safe_edit(update, context, f"⚠️ Transfer failed ({status}).", None, "Failed")
    else:
        await safe_answer(query)


# ============================================================================
# 10. ERROR HANDLER, MAINTENANCE JOB, LIFECYCLE & ENTRY POINT
# ============================================================================

async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    err = context.error
    if isinstance(err, (NetworkError, TimedOut)):
        rt().log.warning("Transient network error: %s", err)
        return
    if isinstance(err, Forbidden):
        rt().log.debug("Bot blocked or lacks chat access: %s", err)
        return
    rt().log.exception("Unhandled bot exception", exc_info=err)


async def periodic_maintenance_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    await cleanup_expired_duels(app)
    await cleanup_expired_transfers(app)
    rt().sessions.cleanup_stale()
    for auction_id in await rt().db.get_expired_open_auction_ids():
        await finalize_auction(app.bot, auction_id, cancel=False)


async def post_init(app: Application) -> None:
    await rt().db.init()
    commands = [
        BotCommand("start", "🚀 Open dashboard & inline menu"),
        BotCommand("menu", "📋 Main button-driven menu"),
        BotCommand("rank", "👤 Profile card, ID, faction & stats"),
        BotCommand("wanted", "🏴‍☠️ One Piece Wanted Poster"),
        BotCommand("switch", "🔄 Switch faction (-10% · 24h cd)"),
        BotCommand("store", "🛍️ Store (Titles, Frames, Auras, Boosters)"),
        BotCommand("inv", "🎒 Inventory & owned items"),
        BotCommand("equip", "✨ Equip or unequip gear"),
        BotCommand("guild", "🛡️ Create or manage your guild"),
        BotCommand("games", "🎮 Games & World Boss hub"),
        BotCommand("mine", "💣 Button-first Mines / Bid"),
        BotCommand("quiz", "🎯 Button-first anime quiz"),
        BotCommand("hunt", "🏹 Cooldown bounty hunt"),
        BotCommand("lost", "🏝️ Risk/reward Lost Island"),
        BotCommand("dice", "🎲 Dice wager (button stakes)"),
        BotCommand("slots", "🎰 Grand Line 3-reel slots"),
        BotCommand("roulette", "🎡 Crimson/Obsidian/Gold roulette"),
        BotCommand("poneglyph", "🗿 Decode ancient cipher"),
        BotCommand("wordgrid", "🔤 Word scramble puzzle"),
        BotCommand("ttt", "⭕ Reply-based Tic-Tac-Toe"),
        BotCommand("boss", "👹 Strike active World Boss"),
        BotCommand("bosslb", "🏆 Boss damage rankings"),
        BotCommand("cards", "🃏 Card collection"),
        BotCommand("cardinfo", "🔍 Card details & artwork"),
        BotCommand("auction", "🔨 Live card auctions"),
        BotCommand("attack", "⚔️ Reply-based PvP duel"),
        BotCommand("leaderboard", "👑 Rich, Guild, Lv, Titles & Boss"),
        BotCommand("checkin", "🎁 Daily reward & streak"),
        BotCommand("notify", "🔔 Toggle auction alerts"),
        BotCommand("trade", "🔁 Card trading (Coming Soon)"),
        BotCommand("addbal", "💰 Owner: add balance to user"),
        BotCommand("admin", "⚙️ Admin panel & permissions"),
    ]
    try:
        await app.bot.set_my_commands(commands)
    except Exception as exc:
        rt().log.warning("Could not sync command menu: %s", exc)
    rt().log.info("Aniverse Arena initialized (SQLite WAL ready at %s)", rt().settings.db_path)


async def post_shutdown(app: Application) -> None:
    await rt().db.close()
    rt().log.info("Aniverse Arena shut down cleanly.")


def build_application(settings: Settings) -> Application:
    global RT
    log = configure_logging(settings.log_level)
    db = SQLiteDatabase(settings.db_path, default_auction_chat_id=settings.auction_chat_id)
    sessions = SessionStore(cooldown_sec=settings.command_cooldown_sec)
    RT = BotRuntime(settings=settings, db=db, sessions=sessions, log=log)

    app = (
        ApplicationBuilder()
        .token(settings.bot_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .concurrent_updates(True)
        .build()
    )

    handlers: list[tuple[str | tuple[str, ...], Callable[..., Awaitable[Any]]]] = [
        (("start", "menu"), cmd_start),
        (("rank", "profile"), cmd_rank),
        ("wanted", cmd_wanted),
        ("switch", cmd_switch),
        (("inv", "inventory"), cmd_inv),
        ("equip", cmd_equip),
        ("games", cmd_games),
        (("bal", "balance", "wallet"), cmd_bal),
        ("history", cmd_history),
        (("cards", "mycards"), cmd_cards),
        ("cardinfo", cmd_cardinfo),
        ("notify", cmd_notify),
        (("auction", "auctions"), cmd_auction),
        ("bidcard", cmd_bidcard),
        (("leaderboard", "lb", "top"), cmd_leaderboard),
        (("checkin", "daily"), cmd_checkin),
        (("guide", "help"), cmd_guide),
        ("dice", cmd_dice),
        ("jackpot", cmd_jackpot),
        ("slots", cmd_slots),
        ("roulette", cmd_roulette),
        ("hunt", cmd_hunt),
        ("lost", cmd_lost),
        ("poneglyph", cmd_poneglyph),
        ("wordgrid", cmd_wordgrid),
        ("ttt", cmd_ttt),
        ("boss", cmd_boss),
        ("bosslb", cmd_bosslb),
        ("quiz", cmd_quiz),
        (("bid", "mine"), cmd_bid),
        ("attack", cmd_attack),
        ("transfer", cmd_transfer),
        (("store", "shop"), cmd_store),
        ("guild", cmd_guild),
        ("trade", cmd_trade_coming_soon),
        ("admin", cmd_admin),
        (("addbal", "addbalance", "givebal"), cmd_addbal),
        ("gift", cmd_gift),
        ("stats", cmd_stats),
        ("backup", cmd_backup),
    ]
    for names, fn in handlers:
        app.add_handler(CommandHandler(names, fn))

    app.add_handler(CallbackQueryHandler(handle_callback_query))
    app.add_handler(MessageHandler((filters.PHOTO | (filters.TEXT & ~filters.COMMAND)), handle_incoming_message))
    app.add_error_handler(global_error_handler)

    if app.job_queue is not None:
        app.job_queue.run_repeating(periodic_maintenance_job, interval=30, first=20)
    else:
        log.warning("JobQueue unavailable — install python-telegram-bot[job-queue] for automatic auction expiry checks.")

    return app


def main() -> None:
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        sys.exit(1)

    app = build_application(settings)
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
